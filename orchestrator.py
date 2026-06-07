"""The parallel fan-out engine.

run() takes a task and a list of SubagentSpecs and walks every one through the
control plane before any of them executes. Admission is sequential and
race-free: each spawn is gated against depth, fan-out width, tenant, and the
live budget, in order, so the budget a sub-agent is granted is the budget that
was actually left. Execution is parallel under a semaphore, so the fan-out width
the policy allowed is also the concurrency the machine runs. Each sub-agent
routes its own model (policy-gated), works in its own git worktree, gets its
model leg traced by LLMTrace, and gates every tool call it proposes. The parent
never trusts one sub-agent's view; it synthesizes across all of them.

The model itself is a deterministic scripted stand-in (model_runner): the data
plane. Everything around it, the gates, the router, the worktrees, the cache
hashing, the budget, the audit, is real.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from actions import spawn_action, tool_action
from control_plane import ControlPlane
from models import Artifact, Principal, SubagentSpec, ToolCall, Verdict
from observability import InferencePathProxy
from router import NoEligibleModel, Router
from state import ArtifactStore, synthesize

ModelRunner = Callable[[str, str], list[ToolCall]]


@dataclass(frozen=True)
class OrchestratorConfig:
    max_concurrency: int = 4
    # Layer 1 of the prompt: the byte-stable shared prefix every sub-agent
    # sends, so the fan-out shares one cached KV prefix.
    system_prefix: str = (
        "you are a sub-agent in a governed fan-out. follow the project "
        "conventions, use only the tools you are given, and yield a structured "
        "finding. never run destructive commands."
    )


class Orchestrator:
    def __init__(
        self,
        plane: ControlPlane,
        router: Router,
        store: ArtifactStore,
        proxy: InferencePathProxy,
        model_runner: ModelRunner,
        repo_root: Path,
        config: OrchestratorConfig | None = None,
    ) -> None:
        self.plane = plane
        self.router = router
        self.store = store
        self.proxy = proxy
        self.model_runner = model_runner
        self.repo_root = repo_root
        self.config = config or OrchestratorConfig()
        self._active = 0
        self.peak_concurrency = 0

    async def run(self, task_id: str, principal: Principal, specs: list[SubagentSpec]) -> Artifact:
        admitted = self._admit(principal, specs)
        sem = asyncio.Semaphore(self.config.max_concurrency)
        results = await asyncio.gather(
            *(self._run_one(task_id, principal, spec, idx, sem) for idx, spec in admitted)
        )
        artifacts = [r for r in results if r is not None]
        final = synthesize(task_id, artifacts)
        self.store.append(final)
        return final

    def _admit(
        self, principal: Principal, specs: list[SubagentSpec]
    ) -> list[tuple[int, SubagentSpec]]:
        """Gate every spawn sequentially, so each decision sees the budget the
        prior admissions actually spent."""
        admitted: list[tuple[int, SubagentSpec]] = []
        for idx, spec in enumerate(specs):
            action = spawn_action(
                principal, spec.role,
                depth=principal.depth + 1, fanout=len(specs),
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
                subagent_id = f"{spec.role}-{idx}"
                child = Principal(subagent_id, principal.tenant, principal.delegated_for,
                                  principal.roles, principal.depth + 1)
                try:
                    route = self.router.route(child, spec.role,
                                              data_residency=spec.data_residency,
                                              requires_zdr=spec.requires_zdr)
                except NoEligibleModel as exc:
                    return self._denied_artifact(task_id, subagent_id, spec, str(exc))
                return await self._execute(task_id, subagent_id, child, spec, route.model)
            finally:
                self._exit()

    async def _execute(
        self, task_id: str, subagent_id: str, child: Principal, spec: SubagentSpec, model: str
    ) -> Artifact:
        from workspace import Workspace  # local import keeps git optional for unit tests

        request_id = f"{task_id}:{subagent_id}"
        prompt = f"{self.config.system_prefix}\n{spec.prompt}"
        trace = self.proxy.inspect(request_id, prompt, model)
        with Workspace(self.repo_root, subagent_id) as ws:
            await asyncio.sleep(0)  # a real yield point, so the fan-out interleaves
            findings: list[str] = []
            denials: list[str] = []
            cost = spec.est_cost_usd
            for call in self.model_runner(spec.role, spec.prompt):
                decision = self.plane.decide(tool_action(child, call))
                if decision.verdict is Verdict.ALLOW:
                    ws.write(f"{call.name}.out", call.payload or "ok")
                    findings.append(f"{call.name}: {call.payload or 'ok'}")
                    cost += call.cost_usd
                else:
                    denials.append(f"{call.name}: {decision.reason}")
            flag = f"; LLMTrace flagged ({trace.detail})" if trace.flagged else ""
            summary = f"{spec.role} on {model}: {len(findings)} calls, {len(denials)} denied{flag}"
            art = Artifact(task_id, subagent_id, spec.role, model, True, summary,
                           round(cost, 4), tuple(findings), tuple(denials))
            self.store.append(art)
            return art

    def _denied_artifact(
        self, task_id: str, subagent_id: str, spec: SubagentSpec, reason: str
    ) -> Artifact:
        art = Artifact(task_id, subagent_id, spec.role, "-", False,
                       f"routing denied: {reason}", 0.0, (), (reason,))
        self.store.append(art)
        return art

    def _enter(self) -> None:
        self._active += 1
        self.peak_concurrency = max(self.peak_concurrency, self._active)

    def _exit(self) -> None:
        self._active -= 1
