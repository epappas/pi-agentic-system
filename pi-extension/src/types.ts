// types.ts
// Minimal Pi (oh-my-pi) ExtensionAPI interface. The shape mirrors the
// documented contract in oh-my-pi's docs/extensions.md. A full Pi
// installation supplies the runtime; this file declares only what the
// cedar-policy extension uses: a `tool_call` event and the per-session
// policy context the hook reads to build a CallTool authorization request.

export interface ToolCallEvent {
  toolName: string;
  input: unknown;
}

export interface ToolCallBlockResult {
  block: true;
  reason: string;
}

export type ToolCallHandler = (
  event: ToolCallEvent
) => Promise<ToolCallBlockResult | undefined | void> | ToolCallBlockResult | undefined | void;

// The CallTool context (agentic.cedarschema): the tenant the agent runs in,
// the delegating user's roles, whether it is business hours, and the dollar
// amount the tool call would move. user_sub/user_tenant identify the User the
// Agent is delegated for so the entity graph can be built.
export interface PolicyContext {
  user_sub: string;
  user_tenant: string;
  tenant: string;
  user_roles: string[];
  business_hours: boolean;
  amount_usd: number;
}

export interface ExtensionSession {
  readonly agentId: string;
  readonly tenant: string;
  readonly delegatedFor: string;
  policyContext(): Promise<PolicyContext>;
}

export interface ExtensionAPI {
  readonly session: ExtensionSession;
  on(event: "tool_call", handler: ToolCallHandler): void;
}
