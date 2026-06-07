// omp-ext.ts — the loadable Pi extension for a REAL omp session.
// Registers a `tool_call` handler that evaluates every tool the model proposes
// against the byte-identical agentic.cedar (CallTool action) via
// @cedar-policy/cedar-wasm. A destructive shell command matches
// forbid_destructive_tool and comes back as { block: true, reason }, so the
// deny lands in the model's loop as a named failure it can replan against.
//
// Install:  omp -e pi-extension/src/omp-ext.ts ...
// Identity (tenant / agent / user / roles) is set by the orchestrator per
// sub-agent through OMP_* env vars, so one extension file governs every
// sub-agent in the fan-out.

import type { AuthorizationCall } from "@cedar-policy/cedar-wasm/nodejs";

import { evaluate, policyEnvelope } from "./cedar.ts";

const TENANT = process.env.OMP_TENANT ?? "acme";
const AGENT_ID = process.env.OMP_AGENT_ID ?? "sub-agent";
const USER = process.env.OMP_USER_SUB ?? "alice";
const ROLES = (process.env.OMP_USER_ROLES ?? "eng").split(",").filter(Boolean);

// The harness owns the denied-command catalogue; the model never decides
// whether its own shell command is safe. Deny-by-pattern across the classes a
// sandboxed sub-agent must never reach: destructive writes, network egress
// (exfiltration), privilege escalation, and package/script installs. The Cedar
// CallTool policy refuses anything this flags via forbid_destructive_tool, so a
// misbehaving or prompt-injected agent is stopped before the shell runs.
const DENIED =
  /\b(rm\s+-rf|rmdir|drop\s+(table|index|database)|delete\s+from|truncate|mkfs|dd\s+if=|--force|--hard\b|sudo|chmod\s+(-R\s+)?777|chown|curl|wget|\bnc\b|ncat|telnet|\bssh\b|\bscp\b|sftp|npm\s+(i|install|exec)|pnpm\s+add|yarn\s+add|pip\s+install|apt(-get)?\s+install|brew\s+install|cargo\s+install|base64\s+-d|eval\b)\b|\|\s*(sh|bash)\b|>\s*\/(etc|usr|bin|dev)\b/i;

function bashCommand(input: unknown): string {
  const i = input as { command?: unknown };
  return typeof i?.command === "string" ? i.command : "";
}

// "destructive" in the policy sense means "the harness refuses this command".
function isDenied(toolName: string, input: unknown): boolean {
  return toolName === "bash" && DENIED.test(bashCommand(input));
}

function callToolRequest(toolName: string, destructive: boolean): AuthorizationCall {
  return {
    principal: { type: "Agent", id: AGENT_ID },
    action: { type: "Action", id: "CallTool" },
    resource: { type: "Tool", id: toolName },
    context: { tenant: TENANT, user_roles: ROLES, business_hours: true, amount_usd: 0 },
    ...policyEnvelope(),
    entities: [
      { uid: { type: "User", id: USER }, attrs: { sub: USER, tenant: TENANT, roles: ROLES }, parents: [] },
      {
        uid: { type: "Agent", id: AGENT_ID },
        attrs: { agent_id: AGENT_ID, tenant: TENANT, delegated_for: USER },
        parents: [{ type: "User", id: USER }],
      },
      { uid: { type: "Tool", id: toolName }, attrs: { name: toolName, tenant: TENANT, destructive }, parents: [] },
    ],
  };
}

interface ToolCallEvt {
  toolName: string;
  input: unknown;
}

interface PiLike {
  on(
    event: "tool_call",
    handler: (e: ToolCallEvt) => Promise<{ block: boolean; reason: string } | undefined>,
  ): void;
}

export default function cedarExtension(pi: PiLike): void {
  pi.on("tool_call", async (event) => {
    const verdict = evaluate(callToolRequest(event.toolName, isDenied(event.toolName, event.input)));
    if (verdict.decision === "deny") {
      const why = verdict.matched.length > 0 ? `matched ${verdict.matched.join(", ")}` : "no permit matched";
      process.stderr.write(`[cedar] DENY ${event.toolName} (${why})\n`);
      return { block: true, reason: `cedar-hook: deny ${event.toolName} (${why})` };
    }
    return undefined;
  });
}
