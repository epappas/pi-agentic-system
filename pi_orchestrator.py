"""The real Pi orchestrator: gate with Cedar, then drive sandboxed real Pi sub-agents.

This replaces the scripted model runner. For each role the orchestrator gates the
spawn (Cedar SpawnSubagent) and the model route (Cedar RouteInference), then
launches a real `omp` sub-agent process in its own git worktree, with:

  - the Cedar tool_call extension loaded (-e), gating every tool the model proposes
  - the model routed through the LLMTrace proxy (models.yml -> base_url :8458)
  - a read-only tool allowlist (shell only where a denial is demonstrated)
  - a wall-clock timeout, ephemeral session, and minimal subsystem surface

The sub-agent's final text and the Cedar denials it hit are collected into an
append-only Artifact. Nothing here is scripted: the model reasons for real, the
tools run (or are blocked) for real, and the inference is recorded by LLMTrace.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from actions import spawn_action
from control_plane import ControlPlane
from models import Artifact, Principal, SubagentSpec, Verdict
from router import NoEligibleModel, Router
from state import ArtifactStore, synthesize
from workspace import Workspace


def load_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines from a .env. Used to pass the provider key into the
    sub-agent's env without ever printing or logging it."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


@dataclass(frozen=True)
class PiConfig:
    omp_bin: Path
    ext_path: Path
    provider_env: Path  # the llmtrace .env holding OPENAI_API_KEY
    model: str = "llmtrace/gpt-4.1-mini"
    max_concurrency: int = 2
    timeout_s: int = 150
    max_output_chars: int = 4000


class PiOrchestrator:
    def __init__(
        self, plane: ControlPlane, router: Router, store: ArtifactStore,
        repo_root: Path, config: PiConfig,
    ) -> None:
        self.plane = plane
        self.router = router
        self.store = store
        self.repo_root = repo_root
        self.config = config
        self._secret = load_env_file(config.provider_env)
        self.peak_concurrency = 0
        self._active = 0

    async def run(self, task_id: str, principal: Principal, specs: list[SubagentSpec]) -> Artifact:
        admitted = self._admit(principal, specs)
        sem = asyncio.Semaphore(self.config.max_concurrency)
        results = await asyncio.gather(
            *(self._run_one(task_id, principal, s, i, sem) for i, s in admitted)
        )
        final = synthesize(task_id, [r for r in results if r is not None])
        self.store.append(final)
        return final

    def _admit(
        self, principal: Principal, specs: list[SubagentSpec]
    ) -> list[tuple[int, SubagentSpec]]:
        admitted: list[tuple[int, SubagentSpec]] = []
        for idx, spec in enumerate(specs):
            action = spawn_action(
                principal, spec.role, depth=principal.depth + 1, fanout=len(specs),
                budget_remaining_usd=self.plane.remaining_usd(), cost_usd=spec.est_cost_usd,
            )
            if self.plane.decide(action).verdict is Verdict.ALLOW:
                admitted.append((idx, spec))
        return admitted

    async def _run_one(
        self, task_id: str, principal: Principal, spec: SubagentSpec, idx: int,
        sem: asyncio.Semaphore,
    ) -> Artifact | None:
        async with sem:
            self._enter()
            try:
                sid = f"{spec.role}-{idx}"
                child = Principal(sid, principal.tenant, principal.delegated_for,
                                  principal.roles, principal.depth + 1)
                try:
                    route = self.router.route(child, spec.role,
                                              data_residency=spec.data_residency,
                                              requires_zdr=spec.requires_zdr)
                except NoEligibleModel as exc:
                    return self._denied(task_id, sid, spec, f"route denied: {exc}")
                return await self._run_pi(task_id, sid, child, spec, route.omp_model)
            finally:
                self._exit()

    async def _run_pi(
        self, task_id: str, sid: str, child: Principal, spec: SubagentSpec, model: str,
    ) -> Artifact:
        with Workspace(self.repo_root, sid) as ws:
            proc = await asyncio.create_subprocess_exec(
                *self._cmd(spec, model), cwd=str(ws.path), env=self._env(child, spec),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                out_b, err_b = await asyncio.wait_for(
                    proc.communicate(), timeout=self.config.timeout_s
                )
            except TimeoutError:
                proc.kill()
                return self._denied(
                    task_id, sid, spec, f"sub-agent timed out after {self.config.timeout_s}s"
                )
            return self._artifact(
                task_id, sid, spec, model,
                out_b.decode(errors="replace"), err_b.decode(errors="replace"),
            )

    def _cmd(self, spec: SubagentSpec, model: str) -> list[str]:
        return [
            str(self.config.omp_bin), "-p", spec.prompt,
            "--model", model, "-e", str(self.config.ext_path),
            "--tools", ",".join(spec.tools),
            "--no-lsp", "--no-skills", "--no-rules", "--no-session", "--no-title", "--auto-approve",
        ]

    def _env(self, child: Principal, spec: SubagentSpec) -> dict[str, str]:
        env = dict(os.environ)
        if "OPENAI_API_KEY" in self._secret:
            env["OPENAI_API_KEY"] = self._secret["OPENAI_API_KEY"]
        env.update(
            OMP_TENANT=child.tenant, OMP_AGENT_ID=child.agent_id,
            OMP_USER_SUB=child.delegated_for, OMP_USER_ROLES=",".join(child.roles),
            HOME=env.get("HOME", ""),  # so ~/.omp/agent/models.yml resolves
        )
        return env

    def _artifact(
        self, task_id: str, sid: str, spec: SubagentSpec, model: str, stdout: str, stderr: str,
    ) -> Artifact:
        denials = tuple(line.strip() for line in stderr.splitlines() if "[cedar] DENY" in line)
        summary = " ".join(stdout.split())[: self.config.max_output_chars] or "(no output)"
        findings = (f"{spec.role}: {summary[:160]}",)
        art = Artifact(task_id, sid, spec.role, model, ok=True, summary=f"{spec.role} on {model}",
                       cost_usd=spec.est_cost_usd, findings=findings, denials=denials)
        self.store.append(art)
        return art

    def _denied(self, task_id: str, sid: str, spec: SubagentSpec, reason: str) -> Artifact:
        art = Artifact(task_id, sid, spec.role, "-", ok=False, summary=reason,
                       cost_usd=0.0, denials=(reason,))
        self.store.append(art)
        return art

    def _enter(self) -> None:
        self._active += 1
        self.peak_concurrency = max(self.peak_concurrency, self._active)

    def _exit(self) -> None:
        self._active -= 1
