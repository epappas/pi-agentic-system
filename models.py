"""Shared types for the Pi agentic system.

One Action type carries the three decisions the orchestrator gates: spawning a
parallel sub-agent, calling a tool, routing an inference request. Each Action
already holds the Cedar `context` and resource `attrs` for its kind, so the
control plane builds the authorization request without a second translation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Verdict(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REWRITE = "rewrite"


class Kind(StrEnum):
    """Mirrors the three Cedar action ids in agentic.cedarschema."""

    SPAWN = "SpawnSubagent"
    TOOL = "CallTool"
    ROUTE = "RouteInference"


# The eight Pi model roles, the routing substrate. The six that bundle as
# sub-agents (explore/plan/designer/reviewer/task/quick_task) fan out; the
# rest (default/smol/slow/vision/commit) name a model tier the router serves.
SUBAGENT_ROLES: frozenset[str] = frozenset(
    {"explore", "plan", "designer", "reviewer", "task", "quick_task"}
)


@dataclass(frozen=True)
class Principal:
    """The Agent acting on behalf of a User. depth is the fan-out depth, the
    bound MiHoYo's overnight run never had."""

    agent_id: str
    tenant: str
    delegated_for: str  # the authenticated user's OIDC sub
    roles: tuple[str, ...] = ()
    depth: int = 0


@dataclass(frozen=True)
class Action:
    kind: Kind
    principal: Principal
    target: str  # subagent role | tool name | model name
    context: dict[str, Any]  # the Cedar context for this action
    attrs: dict[str, Any] = field(default_factory=dict)  # the resource entity attrs
    cost_usd: float = 0.0


@dataclass
class Decision:
    verdict: Verdict
    reason: str
    context: dict[str, Any]
    identity: str | None = None
    span: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolCall:
    name: str
    tenant: str = "acme"
    destructive: bool = False
    amount_usd: int = 0
    cost_usd: float = 0.01
    payload: str = ""


@dataclass(frozen=True)
class SubagentSpec:
    """One leaf of the fan-out. data_residency and requires_zdr flow into the
    RouteInference policy; est_cost_usd is what the spawn charges the budget.
    The tool calls a sub-agent proposes come from the model (model_runner),
    not from the spec."""

    role: str
    prompt: str
    data_residency: str = "us"
    requires_zdr: bool = False
    est_cost_usd: float = 0.5
    # The sandboxed tool allowlist for this sub-agent's real Pi process.
    # Read-only by default; shell is granted only where a denial is demonstrated.
    tools: tuple[str, ...] = ("read", "grep", "find", "search")


@dataclass
class Artifact:
    """A sub-agent's structured return, the `yield` payload. Append-only in the
    store, so two sub-agents finishing at once cannot overwrite each other."""

    task_id: str
    subagent_id: str
    role: str
    model: str
    ok: bool
    summary: str
    cost_usd: float
    findings: tuple[str, ...] = ()
    denials: tuple[str, ...] = ()
