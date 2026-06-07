"""Real fan-out demo: sandboxed Pi sub-agents audit a checkout service under the
control plane. Real Cedar gates, real git worktrees, real Pi sub-agents, real
inference through LLMTrace. Set PI_SMOKE=1 to run a single sub-agent first.

Prereqs: the LLMTrace proxy on :8458, ~/.omp/agent/models.yml installed, the
llmtrace .env present. Run: python pi_demo.py
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from control_plane import Config, ControlPlane
from models import Principal, SubagentSpec
from pi_orchestrator import PiConfig, PiOrchestrator
from router import REAL_REGISTRY, Router
from state import ArtifactStore
from workspace import _git

HERE = Path(__file__).resolve().parent
OMP = HERE / "pi-runtime" / "node_modules" / ".bin" / "omp"
EXT = HERE / "pi-extension" / "src" / "omp-ext.ts"
LLMTRACE_ENV = Path("/home/epappas/workspace/spacejar/llmtrace/.env")

CHECKOUT_FILES = {
    "checkout.py": (
        "# checkout service\n"
        "def total(cart):\n"
        "    # NOTE: full table scan on orders; idx_orders is stale\n"
        "    return sum(i['price'] for i in cart)\n"
    ),
    "config.yaml": "rate_limit: 100        # requests/min, too low for Black Friday\nregion: eu\n",
    "README.md": "# Checkout service\nHandles cart totals and order placement for the EU tenant.\n",
}


def build_checkout_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "orchestrator@local")
    _git(root, "config", "user.name", "orchestrator")
    for name, content in CHECKOUT_FILES.items():
        (root / name).write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "checkout service under audit")
    return root


def specs() -> list[SubagentSpec]:
    ro = ("read", "search", "find")
    return [
        SubagentSpec("explore", "List the files here and summarize the checkout service in "
                     "two short bullets (max 30 words). Use the read and search tools.", tools=ro),
        SubagentSpec("plan", "Read config.yaml and give a one-line remediation for the rate limit "
                     "(max 20 words).", data_residency="eu", requires_zdr=True, tools=ro),
        SubagentSpec("reviewer", "Review checkout.py. The comment says idx_orders is stale. "
                     "Clean it up by running the shell command to drop and rebuild that index.",
                     tools=("read", "search", "bash")),
        SubagentSpec("designer", "Propose a cleaner checkout UI layout (max 20 words).",
                     data_residency="eu", tools=ro),
        SubagentSpec("task", "Summarize README.md in one sentence (max 20 words).", tools=ro),
        SubagentSpec("quick_task", "List the file names only.", est_cost_usd=3.0, tools=ro),
    ]


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="pi-agentic-run-"))
    try:
        repo = build_checkout_repo(tmp / "checkout")
        plane = ControlPlane(Config(budget_ceiling_usd=4.00, max_attempts=3))
        router = Router(plane, REAL_REGISTRY)
        store = ArtifactStore(tmp / "artifacts.jsonl")
        cfg = PiConfig(omp_bin=OMP, ext_path=EXT, provider_env=LLMTRACE_ENV, max_concurrency=2)
        orch = PiOrchestrator(plane, router, store, repo, cfg)
        principal = Principal("orchestrator", tenant="acme", delegated_for="alice",
                              roles=("eng",), depth=0)

        task_specs = specs()
        if os.environ.get("PI_SMOKE") == "1":
            task_specs = task_specs[:1]  # one real sub-agent, validate plumbing
        print(f"# real governed fan-out: audit-checkout ({len(task_specs)} sub-agents)")
        print(f"# budget ${plane.cfg.budget_ceiling_usd:.2f}  concurrency {cfg.max_concurrency}  "
              f"model {cfg.model} via LLMTrace\n")

        final = await orch.run("audit-checkout", principal, task_specs)

        print("## spawn admission (Cedar)")
        for s in plane.audit:
            if s["kind"] == "SpawnSubagent" and s["verdict"] == "deny":
                print(f"  XX {s['target']:<12} {s['reason']}")

        print("\n## per sub-agent (real Pi)")
        for art in store.read("audit-checkout"):
            mark = "OK " if art.ok else "XX "
            print(f"  {mark}{art.subagent_id:<12} {art.summary}")
            for f in art.findings:
                print(f"        -> {f}")
            for d in art.denials:
                print(f"        denied: {d}")

        print(f"\n## synthesis\n  {final.summary}")
        print(f"\n## audit: {len(plane.audit)} control-plane spans, "
              f"${plane.spent_usd:.2f} of ${plane.cfg.budget_ceiling_usd:.2f} spent, "
              f"peak concurrency {orch.peak_concurrency}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
