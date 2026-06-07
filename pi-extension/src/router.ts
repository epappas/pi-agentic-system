// router.ts
// The inference router, in TypeScript, gated by the SAME agentic.cedar the
// Python router (code/router.py) and the tool_call hook run. Filter then score,
// policy first: a hard capability filter (role) and a hard Cedar policy filter
// (RouteInference: data residency + ZDR), then a soft score (cost dollars
// dominate, latency breaks ties at $1/100ms). This proves the one policy file
// gates routing in TS exactly as it gates it in Python.

import type { AuthorizationCall } from "@cedar-policy/cedar-wasm/nodejs";

import { evaluate, policyEnvelope } from "./cedar.js";

export interface ModelCard {
  name: string;
  provider: string;
  costPerMtok: number; // blended $/1M tokens
  latencyMs: number; // typical time-to-first-token
  residency: string; // 'us' | 'eu' | 'local'
  zdr: boolean; // zero data retention
  contextWindow: number;
  roles: ReadonlySet<string>; // roles this model is eligible to serve
}

// Byte-for-byte the same four cards as code/router.py REGISTRY:
// provider, cost, latency, residency, zdr, context window, and role set.
export const REGISTRY: readonly ModelCard[] = [
  {
    name: "frontier-xl", provider: "anthropic", costPerMtok: 9.0, latencyMs: 700,
    residency: "us", zdr: false, contextWindow: 200_000,
    roles: new Set(["default", "plan", "designer", "reviewer", "task", "slow"]),
  },
  {
    name: "small-us", provider: "openai", costPerMtok: 0.5, latencyMs: 300,
    residency: "us", zdr: false, contextWindow: 128_000,
    roles: new Set(["smol", "quick_task", "explore", "task", "commit"]),
  },
  {
    name: "eu-mid", provider: "mistral", costPerMtok: 1.5, latencyMs: 450,
    residency: "eu", zdr: true, contextWindow: 128_000,
    roles: new Set(["default", "plan", "reviewer", "task", "explore"]),
  },
  {
    name: "local-q", provider: "ollama", costPerMtok: 0.0, latencyMs: 900,
    residency: "local", zdr: true, contextWindow: 32_000,
    roles: new Set(["smol", "quick_task", "explore", "commit"]),
  },
];

export interface RoutePrincipal {
  agentId: string;
  tenant: string;
  delegatedFor: string;
}

export interface RouteOptions {
  dataResidency: string;
  requiresZdr: boolean;
}

export interface RouteResult {
  model: string;
  reason: string;
  deniedByPolicy: string[];
}

export class NoEligibleModel extends Error {
  constructor(message: string) {
    super(message);
    this.name = "NoEligibleModel";
  }
}

function routeCall(
  principal: RoutePrincipal,
  m: ModelCard,
  opts: RouteOptions
): AuthorizationCall {
  return {
    principal: { type: "Agent", id: principal.agentId },
    action: { type: "Action", id: "RouteInference" },
    resource: { type: "Model", id: m.name },
    context: {
      tenant: principal.tenant,
      data_residency: opts.dataResidency,
      requires_zdr: opts.requiresZdr,
    },
    ...policyEnvelope(),
    entities: [
      {
        uid: { type: "User", id: principal.delegatedFor },
        attrs: { sub: principal.delegatedFor, tenant: principal.tenant, roles: [] as string[] },
        parents: [],
      },
      {
        uid: { type: "Agent", id: principal.agentId },
        attrs: {
          agent_id: principal.agentId,
          tenant: principal.tenant,
          delegated_for: principal.delegatedFor,
        },
        parents: [{ type: "User", id: principal.delegatedFor }],
      },
      {
        uid: { type: "Model", id: m.name },
        attrs: { name: m.name, provider: m.provider, residency: m.residency, zdr: m.zdr },
        parents: [],
      },
    ],
  };
}

// Lower is better: dollars dominate, latency breaks ties at $1 per 100ms.
function score(m: ModelCard): number {
  return m.costPerMtok + m.latencyMs / 100.0;
}

export function routeInference(
  principal: RoutePrincipal,
  role: string,
  opts: RouteOptions
): RouteResult {
  const capable = REGISTRY.filter((m) => m.roles.has(role));
  if (capable.length === 0) {
    throw new NoEligibleModel(`no model serves role '${role}'`);
  }

  const allowed: ModelCard[] = [];
  const denied: string[] = [];
  for (const m of capable) {
    const verdict = evaluate(routeCall(principal, m, opts));
    if (verdict.decision === "allow") {
      allowed.push(m);
    } else {
      const named = verdict.matched.length > 0 ? verdict.matched.join(", ") : "no permit matched";
      denied.push(`${m.name}: policy: deny (${named})`);
    }
  }

  if (allowed.length === 0) {
    throw new NoEligibleModel(
      `role '${role}': ${capable.length} capable, all denied by policy (${denied.join("; ")})`
    );
  }

  const best = allowed.reduce((a, b) => (score(a) <= score(b) ? a : b));
  return {
    model: best.name,
    reason: `scored ${best.name} (cost ${best.costPerMtok}/Mtok, ${best.latencyMs}ms)`,
    deniedByPolicy: denied,
  };
}
