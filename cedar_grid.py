"""Real Cedar verdicts across the three actions of agentic.cedar, via cedarpy.

Every line below is a live is_authorized() call against the byte-identical policy
the Pi extension also loads. Run: python cedar_grid.py
"""

from __future__ import annotations

from actions import spawn_action, tool_action
from control_plane import Config, ControlPlane
from models import Principal, ToolCall, Verdict
from router import REAL_REGISTRY, NoEligibleModel, Router

ORCH = Principal("orchestrator", "acme", "alice", ("eng",), 0)


def show(label: str, verdict: Verdict, deny: str = "", allow: str = "") -> None:
    if verdict is Verdict.ALLOW:
        print(f"  {label:<40} allow {allow}".rstrip())
    else:
        print(f"  {label:<40} deny  {deny}".rstrip())


def _id(reason: str) -> str:
    return reason[reason.index("(") + 1 : -1] if reason.endswith(")") else reason


def main() -> None:
    plane = ControlPlane(Config(budget_ceiling_usd=100.0))

    for depth in (1, 3):
        d = plane.decide(spawn_action(ORCH, "explore", depth=depth, fanout=4,
                                      budget_remaining_usd=50, cost_usd=0.5))
        show(f"SpawnSubagent   depth={depth}", d.verdict, deny=_id(d.reason))

    for call in (ToolCall("read_repo"), ToolCall("drop_index", destructive=True)):
        tag = " (destructive)" if call.destructive else ""
        d = plane.decide(tool_action(ORCH, call))
        show(f"CallTool        {call.name}{tag}", d.verdict, deny=_id(d.reason))

    router = Router(plane, REAL_REGISTRY)
    r = router.route(ORCH, "plan", data_residency="eu", requires_zdr=True)
    show("RouteInference  plan (eu, zdr)", Verdict.ALLOW, allow=f"-> {r.model}")
    try:
        router.route(ORCH, "designer", data_residency="eu", requires_zdr=False)
    except NoEligibleModel:
        show("RouteInference  designer (eu)", Verdict.DENY, deny="forbid_route_residency_mismatch")


if __name__ == "__main__":
    main()
