// driver.ts
// Headless test driver for the Pi agentic Cedar extension. Stands up a minimal
// ExtensionAPI shim that satisfies the documented `pi.on("tool_call", ...)`
// contract, then drives three surfaces against the one agentic.cedar:
//   - the tool_call hook (CallTool) via the real registered handler,
//   - the inference router (RouteInference) via routeInference(),
//   - sub-agent admission (SpawnSubagent) via evaluate() directly.
// Cedar evaluation runs for real via @cedar-policy/cedar-wasm; only the harness
// invocation surface is simulated. Prints one JSON line per fixture and writes
// the run to results/fixture.txt.

import { writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import type { AuthorizationCall } from "@cedar-policy/cedar-wasm/nodejs";

import { evaluate, policyEnvelope } from "./cedar.js";
import { createCedarHook, type ToolRegistry } from "./index.js";
import { NoEligibleModel, routeInference, type RoutePrincipal } from "./router.js";
import type {
  ExtensionAPI,
  PolicyContext,
  ToolCallBlockResult,
  ToolCallEvent,
  ToolCallHandler,
} from "./types.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT_PATH = join(HERE, "..", "results", "fixture.txt");

const AGENT: RoutePrincipal = {
  agentId: "agent-orchestrator",
  tenant: "acme",
  delegatedFor: "alice@acme.example",
};

// The governed tool catalogue: name -> resource attrs the CallTool policy reads.
const TOOLS: ToolRegistry = new Map([
  ["read_repo", { tenant: "acme", destructive: false }],
  ["drop_index", { tenant: "acme", destructive: true }],
  ["issue_refund", { tenant: "acme", destructive: false }],
]);

type Line = Record<string, unknown>;
const lines: Line[] = [];

function emit(line: Line): void {
  lines.push(line);
  console.log(JSON.stringify(line));
}

function buildPi(context: PolicyContext, handlers: ToolCallHandler[]): ExtensionAPI {
  return {
    session: {
      agentId: AGENT.agentId,
      tenant: AGENT.tenant,
      delegatedFor: AGENT.delegatedFor,
      async policyContext() {
        return context;
      },
    },
    on(event, handler) {
      if (event !== "tool_call") return;
      handlers.push(handler);
    },
  };
}

async function fireTool(
  context: PolicyContext,
  event: ToolCallEvent
): Promise<ToolCallBlockResult | undefined> {
  const handlers: ToolCallHandler[] = [];
  const pi = buildPi(context, handlers);
  createCedarHook({ tools: TOOLS })(pi);
  for (const handler of handlers) {
    const result = await handler(event);
    if (result && (result as ToolCallBlockResult).block === true) {
      return result as ToolCallBlockResult;
    }
  }
  return undefined;
}

function toolContext(overrides: Partial<PolicyContext>): PolicyContext {
  return {
    user_sub: AGENT.delegatedFor,
    user_tenant: AGENT.tenant,
    tenant: AGENT.tenant,
    user_roles: ["task"],
    business_hours: true,
    amount_usd: 0,
    ...overrides,
  };
}

async function runToolCase(
  name: string,
  toolName: string,
  context: PolicyContext
): Promise<void> {
  const result = await fireTool(context, { toolName, input: {} });
  if (result === undefined) {
    emit({ case: name, surface: "tool_call", tool: toolName, decision: "allow", reason: null });
  } else {
    emit({ case: name, surface: "tool_call", tool: toolName, decision: "deny", reason: result.reason });
  }
}

function runRouteCase(name: string, role: string, residency: string, zdr: boolean): void {
  try {
    const route = routeInference(AGENT, role, { dataResidency: residency, requiresZdr: zdr });
    emit({ case: name, surface: "route", role, decision: "allow", model: route.model, reason: route.reason });
  } catch (err) {
    if (!(err instanceof NoEligibleModel)) throw err;
    emit({ case: name, surface: "route", role, decision: "deny", model: null, reason: err.message });
  }
}

function spawnCall(depth: number, fanout: number, budgetCents: number): AuthorizationCall {
  return {
    principal: { type: "Agent", id: AGENT.agentId },
    action: { type: "Action", id: "SpawnSubagent" },
    resource: { type: "Subagent", id: "explore" },
    context: { depth, fanout, tenant: AGENT.tenant, budget_remaining_cents: budgetCents },
    ...policyEnvelope(),
    entities: [
      {
        uid: { type: "User", id: AGENT.delegatedFor },
        attrs: { sub: AGENT.delegatedFor, tenant: AGENT.tenant, roles: [] as string[] },
        parents: [],
      },
      {
        uid: { type: "Agent", id: AGENT.agentId },
        attrs: { agent_id: AGENT.agentId, tenant: AGENT.tenant, delegated_for: AGENT.delegatedFor },
        parents: [{ type: "User", id: AGENT.delegatedFor }],
      },
      {
        uid: { type: "Subagent", id: "explore" },
        attrs: { role: "explore", tenant: AGENT.tenant },
        parents: [],
      },
    ],
  };
}

function runSpawnCase(name: string, depth: number, fanout: number, budgetCents: number): void {
  const verdict = evaluate(spawnCall(depth, fanout, budgetCents));
  if (verdict.decision === "deny") {
    const named = verdict.matched.length > 0 ? verdict.matched.join(", ") : "no permit matched";
    emit({ case: name, surface: "spawn", decision: "deny", reason: `cedar: deny (matched ${named})` });
  } else {
    emit({ case: name, surface: "spawn", decision: "allow", reason: null });
  }
}

async function main(): Promise<void> {
  console.log("# agentic.cedar fixture run — Pi extension");
  console.log("# @cedar-policy/cedar-wasm = 4.11.0");
  console.log("# one policy file, three actions: CallTool, RouteInference, SpawnSubagent");
  console.log("");

  await runToolCase("tool-permit", "read_repo", toolContext({}));
  await runToolCase("tool-destructive", "drop_index", toolContext({}));
  await runToolCase("tool-over-amount", "issue_refund", toolContext({ amount_usd: 40000 }));

  runRouteCase("route-allow", "plan", "eu", true);
  runRouteCase("route-deny", "designer", "eu", false);

  runSpawnCase("spawn-allow", 1, 4, 5000);
  runSpawnCase("spawn-deny", 3, 4, 5000);

  console.log("");
  const allows = lines.filter((l) => l.decision === "allow").length;
  const denies = lines.filter((l) => l.decision === "deny").length;
  console.log(`# summary: ${lines.length} fixtures, ${allows} allow, ${denies} deny`);

  writeOut();
  assertExpected();
}

function writeOut(): void {
  const header = [
    "# agentic.cedar fixture run — Pi extension",
    "# @cedar-policy/cedar-wasm = 4.11.0",
    "# one policy file, three actions: CallTool, RouteInference, SpawnSubagent",
    "",
  ];
  const body = lines.map((l) => JSON.stringify(l));
  const allows = lines.filter((l) => l.decision === "allow").length;
  const denies = lines.filter((l) => l.decision === "deny").length;
  const footer = ["", `# summary: ${lines.length} fixtures, ${allows} allow, ${denies} deny`, ""];
  writeFileSync(OUT_PATH, [...header, ...body, ...footer].join("\n"), "utf8");
}

// Pin the expected verdicts so a policy drift breaks the test loudly. These
// must match the Python engine's Cedar verdicts for the same cases.
function assertExpected(): void {
  const want: Record<string, string> = {
    "tool-permit": "allow",
    "tool-destructive": "deny",
    "tool-over-amount": "deny",
    "route-allow": "allow",
    "route-deny": "deny",
    "spawn-allow": "allow",
    "spawn-deny": "deny",
  };
  const ids: Record<string, string> = {
    "tool-destructive": "forbid_destructive_tool",
    "tool-over-amount": "forbid_tool_over_amount",
    "spawn-deny": "forbid_spawn_too_deep",
  };
  for (const line of lines) {
    const name = line.case as string;
    if (line.decision !== want[name]) {
      throw new Error(`case ${name}: expected ${want[name]}, got ${line.decision}`);
    }
    const expectId = ids[name];
    if (expectId && !String(line.reason).includes(expectId)) {
      throw new Error(`case ${name}: expected matched id ${expectId}, got ${line.reason}`);
    }
  }
  if (!String(lines.find((l) => l.case === "route-allow")?.model) .includes("eu-mid")) {
    throw new Error("route-allow: expected model eu-mid");
  }
  if (!String(lines.find((l) => l.case === "route-deny")?.reason).includes("residency_mismatch")) {
    throw new Error("route-deny: expected residency mismatch denial");
  }
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
