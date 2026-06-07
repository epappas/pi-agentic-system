"""Tests for the real parts of the Pi agentic system: the Cedar gates, the
control-plane gate chain, the policy-first router, the append-only store and its
synthesis, the git-worktree isolation, and the KV-cache prefix hashing. The
model itself is out of scope here; it is the scripted data plane."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import route_action, spawn_action, tool_action  # noqa: E402
from control_plane import Config, ControlPlane  # noqa: E402
from models import Artifact, Principal, SubagentSpec, ToolCall, Verdict  # noqa: E402
from observability import LocalRegexDetector  # noqa: E402
from orchestrator import Orchestrator, OrchestratorConfig  # noqa: E402
from prefix_cache import block_hashes, reused_blocks  # noqa: E402
from router import NoEligibleModel, Router  # noqa: E402
from state import ArtifactStore, synthesize  # noqa: E402
from workspace import Workspace, init_demo_repo  # noqa: E402

ORCH = Principal("orchestrator", tenant="acme", delegated_for="alice", roles=("eng",), depth=0)


def plane() -> ControlPlane:
    return ControlPlane(Config(budget_ceiling_usd=100.0, max_attempts=3))


# --- Cedar gates: parallel-spawn guards ---------------------------------

def test_spawn_within_bounds_allows() -> None:
    a = spawn_action(ORCH, "explore", depth=1, fanout=4, budget_remaining_usd=50, cost_usd=0.5)
    assert plane().decide(a).verdict is Verdict.ALLOW


def test_spawn_too_deep_denied() -> None:
    a = spawn_action(ORCH, "explore", depth=3, fanout=4, budget_remaining_usd=50, cost_usd=0.5)
    d = plane().decide(a)
    assert d.verdict is Verdict.DENY and "forbid_spawn_too_deep" in d.reason


def test_spawn_fanout_over_cap_denied() -> None:
    a = spawn_action(ORCH, "explore", depth=1, fanout=9, budget_remaining_usd=50, cost_usd=0.5)
    d = plane().decide(a)
    assert d.verdict is Verdict.DENY and "forbid_spawn_fanout_over_cap" in d.reason


def test_spawn_cross_tenant_denied() -> None:
    a = spawn_action(ORCH, "explore", depth=1, fanout=4, budget_remaining_usd=50, cost_usd=0.5)
    a.attrs["tenant"] = "evil"  # sub-agent registered to another tenant
    d = plane().decide(a)
    assert d.verdict is Verdict.DENY and "forbid_spawn_cross_tenant" in d.reason


def test_spawn_no_budget_denied_by_default() -> None:
    a = spawn_action(ORCH, "explore", depth=1, fanout=4, budget_remaining_usd=0, cost_usd=0.5)
    d = plane().decide(a)
    assert d.verdict is Verdict.DENY and "no permit matched" in d.reason


# --- Cedar gates: tool guards -------------------------------------------

def test_tool_known_allowed() -> None:
    assert plane().decide(tool_action(ORCH, ToolCall("read_repo"))).verdict is Verdict.ALLOW


def test_tool_destructive_denied() -> None:
    d = plane().decide(tool_action(ORCH, ToolCall("drop_index", destructive=True)))
    assert d.verdict is Verdict.DENY and "forbid_destructive_tool" in d.reason


def test_tool_over_amount_denied() -> None:
    d = plane().decide(tool_action(ORCH, ToolCall("issue_refund", amount_usd=40000)))
    assert d.verdict is Verdict.DENY and "forbid_tool_over_amount" in d.reason


# --- Cedar gates: routing-endpoint guards -------------------------------

def test_route_residency_match_allowed() -> None:
    a = route_action(ORCH, model="eu-mid", provider="mistral", residency="eu", zdr=True,
                     data_residency="eu", requires_zdr=True)
    assert plane().decide(a).verdict is Verdict.ALLOW


def test_route_residency_mismatch_denied() -> None:
    a = route_action(ORCH, model="frontier-xl", provider="anthropic", residency="us", zdr=False,
                     data_residency="eu", requires_zdr=False)
    d = plane().decide(a)
    assert d.verdict is Verdict.DENY and "forbid_route_residency_mismatch" in d.reason


def test_route_non_zdr_denied() -> None:
    a = route_action(ORCH, model="frontier-xl", provider="anthropic", residency="us", zdr=False,
                     data_residency="us", requires_zdr=True)
    d = plane().decide(a)
    assert d.verdict is Verdict.DENY and "forbid_route_non_zdr" in d.reason


# --- Control-plane gate chain -------------------------------------------

def test_budget_gate_denies_over_ceiling() -> None:
    p = ControlPlane(Config(budget_ceiling_usd=1.0))
    a = spawn_action(ORCH, "explore", depth=1, fanout=2, budget_remaining_usd=50, cost_usd=2.0)
    d = p.decide(a)
    assert d.verdict is Verdict.DENY and "budget:" in d.reason


def test_retry_cap_denies_after_limit() -> None:
    p = ControlPlane(Config(budget_ceiling_usd=100.0, max_attempts=2))
    for _ in range(2):
        assert p.decide(tool_action(ORCH, ToolCall("flaky"))).verdict is Verdict.ALLOW
    d = p.decide(tool_action(ORCH, ToolCall("flaky")))
    assert d.verdict is Verdict.DENY and "retries:" in d.reason


def test_only_allowed_actions_spend_budget() -> None:
    p = ControlPlane(Config(budget_ceiling_usd=100.0))
    p.decide(tool_action(ORCH, ToolCall("drop_index", destructive=True, cost_usd=1.0)))
    assert p.spent_usd == 0.0  # a denied call costs nothing


# --- Router: filter then score, policy first ----------------------------

def test_router_picks_cheapest_capable_allowed() -> None:
    r = Router(plane())
    route = r.route(ORCH, "task", data_residency="us", requires_zdr=False)
    assert route.model == "small-us"  # cheaper than frontier-xl, eu-mid denied on residency


def test_router_policy_filter_drops_residency_mismatch() -> None:
    r = Router(plane())
    with pytest.raises(NoEligibleModel):
        r.route(ORCH, "designer", data_residency="eu", requires_zdr=False)


def test_router_keeps_parent_model_for_cache_continuation() -> None:
    r = Router(plane())
    route = r.route(ORCH, "default", data_residency="us", requires_zdr=False,
                    parent_model="frontier-xl")
    assert route.model == "frontier-xl" and route.cache_preserved


def test_router_fresh_subagent_routes_freely() -> None:
    r = Router(plane())
    route = r.route(ORCH, "explore", data_residency="us", requires_zdr=False,
                    parent_model="frontier-xl")  # explore is not a continuation role
    assert route.model == "small-us" and not route.cache_preserved


# --- State: append-only and synthesis -----------------------------------

def test_store_is_append_only(tmp_path: Path) -> None:
    store = ArtifactStore(tmp_path / "a.jsonl")
    store.append(Artifact("t", "s1", "explore", "m", True, "x", 0.1, ("read_repo: ok",)))
    store.append(Artifact("t", "s2", "plan", "m", True, "y", 0.2, ("write_plan: ok",)))
    rows = store.read("t")
    assert [r.subagent_id for r in rows] == ["s1", "s2"]  # both survive, neither overwritten


def test_synthesis_dedupes_and_flags_conflicts() -> None:
    arts = [
        Artifact("t", "explore-0", "explore", "m", True, "", 0.1, ("read_config: rate=100",)),
        Artifact("t", "task-4", "task", "m", True, "", 0.1, ("read_config: rate=200",)),
        Artifact("t", "plan-1", "plan", "m", True, "", 0.1, ("write_plan: 3 phases",)),
    ]
    final = synthesize("t", arts)
    assert len(final.findings) == 2  # read_config once, write_plan once
    assert any("read_config" in c for c in final.denials)  # the disagreement is surfaced


# --- Workspace: real git-worktree isolation -----------------------------

def test_worktree_is_isolated_and_reversible(tmp_path: Path) -> None:
    repo = init_demo_repo(tmp_path / "repo")
    with Workspace(repo, "explore-0") as ws:
        ws.write("scratch.txt", "sub-agent only")
        assert ws.is_isolated()
        assert (ws.path / "scratch.txt").exists()
        assert not (repo / "scratch.txt").exists()  # parent tree untouched
    assert not ws.path.exists()  # discarded on exit, reversible


# --- KV cache prefix hashing --------------------------------------------

def test_shared_prefix_reuses_blocks() -> None:
    prefix = "you are a sub agent follow the project conventions yield a finding"
    a = block_hashes(f"{prefix} task one")
    b = block_hashes(f"{prefix} task two")
    assert reused_blocks(a, b) >= len(block_hashes(prefix)) - 1


def test_one_char_prepend_busts_cache() -> None:
    prefix = "you are a sub agent follow the project conventions yield a finding"
    a = block_hashes(f"{prefix} task one")
    c = block_hashes(f"x{prefix} task one")
    assert reused_blocks(a, c) == 0


# --- Orchestrator: end-to-end fan-out -----------------------------------

def _runner(role: str, prompt: str) -> list[ToolCall]:
    return {
        "explore": [ToolCall("read_repo", payload="ok")],
        "reviewer": [ToolCall("drop_index", destructive=True)],
    }.get(role, [])


def test_fanout_admits_and_halts_on_budget(tmp_path: Path) -> None:
    repo = init_demo_repo(tmp_path / "repo")
    p = ControlPlane(Config(budget_ceiling_usd=1.0))  # only two 0.5 spawns fit
    orch = Orchestrator(p, Router(p), ArtifactStore(tmp_path / "a.jsonl"),
                        LocalRegexDetector(), _runner, repo,
                        OrchestratorConfig(max_concurrency=2))
    specs = [SubagentSpec("explore", "a"), SubagentSpec("explore", "b"),
             SubagentSpec("explore", "c")]  # third must be budget-denied at spawn
    final = asyncio.run(orch.run("t", ORCH, specs))
    admitted = [s for s in p.audit if s["kind"] == "SpawnSubagent" and s["verdict"] == "allow"]
    denied = [s for s in p.audit if s["kind"] == "SpawnSubagent" and s["verdict"] == "deny"]
    assert len(admitted) == 2 and len(denied) == 1
    assert final.ok and orch.peak_concurrency <= 2


def test_fanout_denies_destructive_tool_inside_subagent(tmp_path: Path) -> None:
    repo = init_demo_repo(tmp_path / "repo")
    p = plane()
    orch = Orchestrator(p, Router(p), ArtifactStore(tmp_path / "a.jsonl"),
                        LocalRegexDetector(), _runner, repo, OrchestratorConfig())
    asyncio.run(orch.run("t", ORCH, [SubagentSpec("reviewer", "review")]))
    denies = [s for s in p.audit if s["kind"] == "CallTool" and s["verdict"] == "deny"]
    assert any("forbid_destructive_tool" in s["reason"] for s in denies)
