"""The inference router: role -> model, filter then score, policy first.

The academic routers (RouteLLM, FrugalGPT, Hybrid LLM) learn a strong/weak or
cascade decision from preference data and optimize cost against quality. This
router is deterministic and policy-first, because the constraint that matters in
a multi-tenant agent stack, data residency and zero-data-retention, is absent
from that literature (the closest published work is chunk-level privacy routing,
Privacy-R1, arXiv 2510.16054). The shape is kube-scheduler's: a hard filter
(capability, then Cedar policy) followed by a soft score (cost, then latency).

The KV-cache rule comes from the inference-economics piece: each model keeps its
own cache, so switching a running conversation's model rebuilds the whole prefix
from scratch. A fresh sub-agent gets its own cache and routes freely; a
continuation keeps the model it is already cached on.
"""

from __future__ import annotations

from dataclasses import dataclass

from actions import route_action
from control_plane import ControlPlane
from models import Principal, Verdict


@dataclass(frozen=True)
class ModelCard:
    name: str
    provider: str
    cost_per_mtok: float  # blended $/1M tokens
    latency_ms: int  # typical time-to-first-token
    residency: str  # 'us' | 'eu' | ...
    zdr: bool  # zero data retention
    context_window: int
    roles: frozenset[str]  # the roles this model is eligible to serve
    omp_model: str = ""  # the real Pi model id to invoke (e.g. 'llmtrace/gpt-4.1-mini')


# A small, deliberately heterogeneous registry: a frontier model, a cheap small
# model, an EU-resident model, and a local model with ZDR by construction.
REGISTRY: tuple[ModelCard, ...] = (
    ModelCard("frontier-xl", "anthropic", 9.00, 700, "us", False, 200_000,
              frozenset({"default", "plan", "designer", "reviewer", "task", "slow"})),
    ModelCard("small-us", "openai", 0.50, 300, "us", False, 128_000,
              frozenset({"smol", "quick_task", "explore", "task", "commit"})),
    ModelCard("eu-mid", "mistral", 1.50, 450, "eu", True, 128_000,
              frozenset({"default", "plan", "reviewer", "task", "explore"})),
    ModelCard("local-q", "ollama", 0.00, 900, "local", True, 32_000,
              frozenset({"smol", "quick_task", "explore", "commit"})),
)


@dataclass(frozen=True)
class Route:
    role: str
    model: str
    reason: str
    considered: int
    denied_by_policy: tuple[str, ...]
    cache_preserved: bool
    omp_model: str = ""  # the real Pi model id to invoke for this route


# Two residency-tagged cards backed by the one real model behind LLMTrace. The
# Cedar RouteInference decision is genuine (a real allow/deny per residency/ZDR);
# the model invoked is the real gpt-4.1-mini. The 'eu' card omits 'designer', so
# a designer sub-agent on EU data has no eligible model and the route is denied.
REAL_REGISTRY: tuple[ModelCard, ...] = (
    ModelCard("gpt-4.1-mini-us", "openai", 0.40, 300, "us", False, 1_000_000,
              frozenset({"default", "explore", "plan", "designer", "reviewer",
                         "task", "quick_task", "smol", "commit"}),
              omp_model="llmtrace/gpt-4.1-mini"),
    ModelCard("gpt-4.1-mini-eu", "openai", 0.40, 300, "eu", True, 1_000_000,
              frozenset({"default", "explore", "plan", "reviewer", "task", "quick_task"}),
              omp_model="llmtrace/gpt-4.1-mini"),
)


class NoEligibleModel(Exception):
    """No model both serves the role and clears the residency/ZDR policy."""


# Continuation roles share the parent's conversation, so the cache rule applies.
_CONTINUATION_ROLES: frozenset[str] = frozenset({"default", "slow", "commit"})


class Router:
    def __init__(self, plane: ControlPlane, registry: tuple[ModelCard, ...] = REGISTRY) -> None:
        self.plane = plane
        self.registry = registry

    def route(
        self,
        principal: Principal,
        role: str,
        *,
        data_residency: str,
        requires_zdr: bool,
        parent_model: str | None = None,
    ) -> Route:
        capable = [m for m in self.registry if role in m.roles]
        if not capable:
            raise NoEligibleModel(f"no model serves role '{role}'")

        allowed, denied = self._policy_filter(principal, capable, data_residency, requires_zdr)
        if not allowed:
            raise NoEligibleModel(
                f"role '{role}': {len(capable)} capable, all denied by policy ({'; '.join(denied)})"
            )

        kept = self._keep_cache(role, parent_model, allowed)
        if kept is not None:
            card = next(m for m in allowed if m.name == kept)
            return Route(role, kept, f"kept {kept} to preserve KV cache", len(capable),
                         tuple(denied), cache_preserved=True, omp_model=card.omp_model or card.name)

        best = min(allowed, key=self._score)
        return Route(role, best.name, f"scored {best.name} (cost {best.cost_per_mtok}/Mtok, "
                     f"{best.latency_ms}ms)", len(capable), tuple(denied), cache_preserved=False,
                     omp_model=best.omp_model or best.name)

    def _policy_filter(
        self, principal: Principal, capable: list[ModelCard], residency: str, requires_zdr: bool
    ) -> tuple[list[ModelCard], list[str]]:
        allowed: list[ModelCard] = []
        denied: list[str] = []
        for m in capable:
            action = route_action(
                principal, model=m.name, provider=m.provider, residency=m.residency,
                zdr=m.zdr, data_residency=residency, requires_zdr=requires_zdr,
            )
            decision = self.plane.decide(action)
            if decision.verdict is Verdict.ALLOW:
                allowed.append(m)
            else:
                denied.append(f"{m.name}: {decision.reason}")
        return allowed, denied

    @staticmethod
    def _keep_cache(role: str, parent_model: str | None, allowed: list[ModelCard]) -> str | None:
        if role not in _CONTINUATION_ROLES or parent_model is None:
            return None
        return parent_model if any(m.name == parent_model for m in allowed) else None

    @staticmethod
    def _score(m: ModelCard) -> float:
        # Lower is better: dollars dominate, latency breaks ties at $1/100ms.
        return m.cost_per_mtok + m.latency_ms / 100.0
