"""The control plane: the model proposes, this layer decides.

decide() runs four gates in fixed order and only then binds a brokered identity
and writes an audit span:

    authorize (Cedar) -> budget -> retries -> allow (+ identity + span)

Authorization is the declarative agentic.cedar policy, the same in-process
engine Part 2 put in the pre-tool hook. The budget counter, the retry cap, the
brokered identity, and the audit are the orchestrator's own enforcement, which
no authorization language covers. The single-threaded asyncio event loop is
what makes the shared budget counter race-free without a lock; a multi-process
fan-out needs an atomic counter (etcd, Redis) in its place.

Needs cedarpy (pip install cedarpy).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cedarpy

from models import Action, Decision, Kind, Principal, Verdict

_HERE = Path(__file__).resolve().parent
POLICY_TEXT = (_HERE / "cedar" / "agentic.cedar").read_text(encoding="utf-8")
SCHEMA_TEXT = (_HERE / "cedar" / "agentic.cedarschema").read_text(encoding="utf-8")

# Resource entity type per action kind, matching agentic.cedarschema.
_RESOURCE_TYPE: dict[Kind, str] = {
    Kind.SPAWN: "Subagent",
    Kind.TOOL: "Tool",
    Kind.ROUTE: "Model",
}


@dataclass(frozen=True)
class Config:
    budget_ceiling_usd: float = 5.00
    max_attempts: int = 3


def _matched_ids(diagnostics: Any) -> list[str]:
    """The matched @id names from a cedarpy result, falling back to the
    auto-generated policy id when a rule carries no @id annotation."""
    if diagnostics is None:
        return []
    annotations: dict[str, str] = getattr(diagnostics, "id_annotations_by_reason", {}) or {}
    return [annotations.get(r, r) for r in (getattr(diagnostics, "reasons", []) or [])]


def _principal_entity(p: Principal) -> dict[str, Any]:
    return {
        "uid": {"type": "Agent", "id": p.agent_id},
        "attrs": {"agent_id": p.agent_id, "tenant": p.tenant, "delegated_for": p.delegated_for},
        "parents": [{"type": "User", "id": p.delegated_for}],
    }


def _user_entity(p: Principal) -> dict[str, Any]:
    return {
        "uid": {"type": "User", "id": p.delegated_for},
        "attrs": {"sub": p.delegated_for, "tenant": p.tenant, "roles": list(p.roles)},
        "parents": [],
    }


class ControlPlane:
    """Owns the decisions the model keeps trying to make for itself."""

    def __init__(self, config: Config | None = None) -> None:
        self.cfg = config or Config()
        self.spent_usd = 0.0
        self._attempts: dict[tuple[str, str], int] = {}
        self.audit: list[dict[str, Any]] = []

    def remaining_usd(self) -> float:
        return max(0.0, self.cfg.budget_ceiling_usd - self.spent_usd)

    def decide(self, action: Action) -> Decision:
        assert action.target, "action must name a target"
        decision = (
            self._authorize(action)
            or self._budget(action)
            or self._retries(action)
            or self._allow(action)
        )
        decision.span = self._span(action, decision)
        self.audit.append(decision.span)
        return decision

    # --- the gates, in order -------------------------------------------

    def _authorize(self, a: Action) -> Decision | None:
        """First gate: the declarative Cedar policy, deny-by-default, validated
        against the schema so a malformed request is rejected at the hook."""
        request = {
            "principal": f'Agent::"{a.principal.agent_id}"',
            "action": f'Action::"{a.kind.value}"',
            "resource": f'{_RESOURCE_TYPE[a.kind]}::"{a.target}"',
            "context": a.context,
        }
        result = cedarpy.is_authorized(
            request=request,
            policies=POLICY_TEXT,
            entities=self._entities(a),
            schema=SCHEMA_TEXT,
        )
        if result.decision == cedarpy.Decision.Allow:
            return None
        matched = _matched_ids(result.diagnostics)
        named = ", ".join(matched) if matched else "no permit matched"
        return Decision(Verdict.DENY, f"policy: deny ({named})", a.context)

    def _entities(self, a: Action) -> list[dict[str, Any]]:
        resource = {
            "uid": {"type": _RESOURCE_TYPE[a.kind], "id": a.target},
            "attrs": a.attrs,
            "parents": [],
        }
        return [_principal_entity(a.principal), _user_entity(a.principal), resource]

    def _budget(self, a: Action) -> Decision | None:
        ceiling = self.cfg.budget_ceiling_usd
        if self.spent_usd + a.cost_usd > ceiling:
            reason = (
                f"budget: ${a.cost_usd:.2f} over the ${ceiling:.2f} ceiling "
                f"(${self.spent_usd:.2f} spent)"
            )
            return Decision(Verdict.DENY, reason, a.context)
        return None

    def _retries(self, a: Action) -> Decision | None:
        cap = self.cfg.max_attempts
        key = (a.principal.agent_id, a.target)
        if a.kind is Kind.TOOL and self._attempts.get(key, 0) >= cap:
            return Decision(
                Verdict.DENY, f"retries: {a.target} hit the {cap}-attempt cap", a.context
            )
        return None

    def _allow(self, a: Action) -> Decision:
        """Only an executed action spends budget and counts as an attempt. Bind
        a short-lived identity scoped to this user and target."""
        self.spent_usd += a.cost_usd
        key = (a.principal.agent_id, a.target)
        self._attempts[key] = self._attempts.get(key, 0) + 1
        identity = f"brokered:{a.principal.delegated_for}:{a.target}:ttl=120s"
        return Decision(Verdict.ALLOW, "allow", a.context, identity=identity)

    def _span(self, a: Action, d: Decision) -> dict[str, Any]:
        return {
            "agent": a.principal.agent_id,
            "user": a.principal.delegated_for,
            "kind": a.kind.value,
            "target": a.target,
            "verdict": d.verdict.value,
            "reason": d.reason,
            "cost_usd": a.cost_usd,
            "spent_usd": round(self.spent_usd, 4),
            "identity": d.identity,
        }
