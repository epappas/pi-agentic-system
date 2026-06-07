// agentic.cedar
// One policy file, three actions, deny-by-default. Every rule carries an
// @id so a refusal comes back to the model as a named reason it can read
// and replan against, not a bare 403. forbid always beats permit, and a
// request that matches no permit is denied. The same file drives the
// Python orchestrator (via cedarpy) and the Pi TypeScript extension (via
// @cedar-policy/cedar-wasm); the evaluation is the constant, the harness
// envelope is the variable.

// =====================================================================
// Parallel sub-agent fan-out: depth, fan-out width, tenant, budget
// =====================================================================

@id("permit_spawn_subagent")
permit (
  principal is Agent,
  action == Action::"SpawnSubagent",
  resource is Subagent
) when {
  principal.tenant == resource.tenant
  && principal.tenant == context.tenant
  && context.depth < 3
  && context.fanout <= 8
  && context.budget_remaining_cents > 0
};

@id("forbid_spawn_too_deep")
forbid (principal, action == Action::"SpawnSubagent", resource)
when { context.depth >= 3 };

@id("forbid_spawn_fanout_over_cap")
forbid (principal, action == Action::"SpawnSubagent", resource)
when { context.fanout > 8 };

@id("forbid_spawn_cross_tenant")
forbid (principal is Agent, action == Action::"SpawnSubagent", resource is Subagent)
when { principal.tenant != resource.tenant };

// =====================================================================
// Tool calls inside each sub-agent
// =====================================================================

@id("permit_call_known_tool")
permit (
  principal is Agent,
  action == Action::"CallTool",
  resource is Tool
) when {
  principal.tenant == resource.tenant
  && principal.tenant == context.tenant
  && !resource.destructive
};

@id("forbid_destructive_tool")
forbid (principal, action == Action::"CallTool", resource is Tool)
when { resource.destructive };

@id("forbid_tool_over_amount")
forbid (principal, action == Action::"CallTool", resource is Tool)
when { context.amount_usd > 10000 };

// =====================================================================
// Inference routing endpoints: data residency, ZDR, model allow-list
// =====================================================================

@id("permit_route_inference")
permit (
  principal is Agent,
  action == Action::"RouteInference",
  resource is Model
) when {
  resource.residency == context.data_residency
  && (resource.zdr || !context.requires_zdr)
};

@id("forbid_route_residency_mismatch")
forbid (principal, action == Action::"RouteInference", resource is Model)
when { resource.residency != context.data_residency };

@id("forbid_route_non_zdr")
forbid (principal, action == Action::"RouteInference", resource is Model)
when { context.requires_zdr && !resource.zdr };
