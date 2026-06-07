// index.ts
// Cedar-policy Pi extension. The default-exported factory registers a
// `tool_call` handler that loads agentic.cedar once at module load and
// evaluates every tool call against the CallTool action via
// @cedar-policy/cedar-wasm. Deny verdicts come back as { block: true, reason }
// so the model sees a named failure (the matched @id) and replans against it,
// not a bare 403. This is the same agentic.cedar the Python control plane runs;
// the evaluation is the constant, the harness envelope is the variable.
//
// Drop this into ~/.omp/agent/extensions/cedar-policy/ to install inside a
// real Pi session. The driver in src/driver.ts simulates the harness
// invocation for headless test runs.

import type { AuthorizationCall } from "@cedar-policy/cedar-wasm/nodejs";

import { evaluate, policyEnvelope } from "./cedar.js";
import type { ExtensionAPI, PolicyContext, ToolCallEvent } from "./types.js";

// The in-extension tool registry: tool name -> the Cedar resource attrs the
// CallTool policy reads. In a real deployment this is the harness's tool
// catalogue; the policy decision reflects the registered tool, not model input.
export interface ToolRecord {
  tenant: string;
  destructive: boolean;
}

export type ToolRegistry = Map<string, ToolRecord>;

export function buildToolCall(
  toolName: string,
  tool: ToolRecord,
  agentId: string,
  context: PolicyContext
): AuthorizationCall {
  return {
    principal: { type: "Agent", id: agentId },
    action: { type: "Action", id: "CallTool" },
    resource: { type: "Tool", id: toolName },
    context: {
      tenant: context.tenant,
      user_roles: context.user_roles,
      business_hours: context.business_hours,
      amount_usd: context.amount_usd,
    },
    ...policyEnvelope(),
    entities: [
      {
        uid: { type: "User", id: context.user_sub },
        attrs: { sub: context.user_sub, tenant: context.user_tenant, roles: context.user_roles },
        parents: [],
      },
      {
        uid: { type: "Agent", id: agentId },
        attrs: { agent_id: agentId, tenant: context.tenant, delegated_for: context.user_sub },
        parents: [{ type: "User", id: context.user_sub }],
      },
      {
        uid: { type: "Tool", id: toolName },
        attrs: { name: toolName, tenant: tool.tenant, destructive: tool.destructive },
        parents: [],
      },
    ],
  };
}

export interface CedarHookOptions {
  tools: ToolRegistry;
}

export function createCedarHook(options: CedarHookOptions) {
  return function cedarHook(pi: ExtensionAPI): void {
    pi.on("tool_call", async (event: ToolCallEvent) => {
      const tool = options.tools.get(event.toolName);
      // Tools outside the registry are not governed by this policy; let them
      // pass to whatever other hooks or the dispatcher decide.
      if (!tool) return undefined;

      const context = await pi.session.policyContext();
      const call = buildToolCall(event.toolName, tool, pi.session.agentId, context);

      const verdict = evaluate(call);
      if (verdict.decision === "deny") {
        const reason =
          verdict.matched.length > 0
            ? `cedar-hook: deny (matched ${verdict.matched.join(", ")})`
            : "cedar-hook: deny (no permit matched)";
        return { block: true, reason };
      }
      return undefined;
    });
  };
}

// Default export is the factory shape Pi expects. For driver-driven testing
// the consumer calls createCedarHook(options) directly so the tool registry
// can be injected per case. A real install seeds the registry from the
// harness's tool catalogue.
export default function cedarPolicyExtension(pi: ExtensionAPI): void {
  createCedarHook({ tools: new Map() })(pi);
}
