"""Builders that turn a domain event into a Cedar-shaped Action.

Keeping these in one place means the orchestrator, the router, and the tests
all construct the same authorization request shape, and the resource attrs
always match agentic.cedarschema.
"""

from __future__ import annotations

from models import Action, Kind, Principal, ToolCall


def spawn_action(
    principal: Principal,
    role: str,
    *,
    depth: int,
    fanout: int,
    budget_remaining_usd: float,
    cost_usd: float,
) -> Action:
    return Action(
        kind=Kind.SPAWN,
        principal=principal,
        target=role,
        attrs={"role": role, "tenant": principal.tenant},
        context={
            "depth": depth,
            "fanout": fanout,
            "tenant": principal.tenant,
            # Cents, not floored dollars: a $0.50 balance must read as 50, not 0.
            "budget_remaining_cents": int(round(budget_remaining_usd * 100)),
        },
        cost_usd=cost_usd,
    )


def tool_action(principal: Principal, call: ToolCall, *, business_hours: bool = True) -> Action:
    return Action(
        kind=Kind.TOOL,
        principal=principal,
        target=call.name,
        attrs={"name": call.name, "tenant": call.tenant, "destructive": call.destructive},
        context={
            "tenant": principal.tenant,
            "user_roles": list(principal.roles),
            "business_hours": business_hours,
            "amount_usd": call.amount_usd,
        },
        cost_usd=call.cost_usd,
    )


def route_action(
    principal: Principal,
    *,
    model: str,
    provider: str,
    residency: str,
    zdr: bool,
    data_residency: str,
    requires_zdr: bool,
) -> Action:
    return Action(
        kind=Kind.ROUTE,
        principal=principal,
        target=model,
        attrs={"name": model, "provider": provider, "residency": residency, "zdr": zdr},
        context={
            "tenant": principal.tenant,
            "data_residency": data_residency,
            "requires_zdr": requires_zdr,
        },
        cost_usd=0.0,  # routing is a decision; the inference it selects is billed elsewhere
    )
