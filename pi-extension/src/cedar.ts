// cedar.ts
// Loads the byte-identical agentic.cedar + agentic.cedarschema the Python
// engine uses (code/cedar/), splits the policy set, and re-keys it by each
// rule's @id annotation so matched-policy output is human-readable. Every
// caller in this package (the tool_call hook and the inference router) shares
// this one policy text and the same evaluation surface — the evaluation is the
// constant, the harness envelope is the variable.

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  isAuthorized,
  policySetTextToParts,
  policyToJson,
  type AuthorizationAnswer,
  type AuthorizationCall,
} from "@cedar-policy/cedar-wasm/nodejs";

const HERE = dirname(fileURLToPath(import.meta.url));
// The Cedar policy and schema live under code/cedar/, a sibling of this
// package. Loaded directly so the file is the exact same bytes the Python
// control plane reads — never duplicated into TypeScript.
const POLICY_PATH = join(HERE, "..", "..", "cedar", "agentic.cedar");
const SCHEMA_PATH = join(HERE, "..", "..", "cedar", "agentic.cedarschema");

export const POLICY_TEXT = readFileSync(POLICY_PATH, "utf8");
export const SCHEMA_TEXT = readFileSync(SCHEMA_PATH, "utf8");

// Cedar WASM auto-generates policy IDs ("policy0", ...) when staticPolicies is
// raw text. Split the set and re-key by each policy's @id("...") annotation so
// matched-policies output reads e.g. "forbid_destructive_tool".
function parseNamedPolicies(text: string): Record<string, string> {
  const split = policySetTextToParts(text);
  if (split.type !== "success") {
    const errors = split.errors.map((e) => e.message).join("; ");
    throw new Error(`failed to split policy set: ${errors}`);
  }
  const named: Record<string, string> = {};
  let auto = 0;
  for (const policyText of split.policies) {
    const json = policyToJson(policyText);
    if (json.type !== "success") {
      throw new Error(`failed to parse policy: ${policyText.slice(0, 80)}`);
    }
    const id = json.json.annotations?.["id"] ?? `policy${auto++}`;
    named[id] = policyText;
  }
  return named;
}

export const NAMED_POLICIES = parseNamedPolicies(POLICY_TEXT);

export interface Verdict {
  decision: "allow" | "deny";
  matched: string[];
}

// Single evaluation entry point. Every authorization request in this package
// flows through here, so the policy/schema and named-policy set are identical
// across the hook and the router.
export function evaluate(call: AuthorizationCall): Verdict {
  const answer: AuthorizationAnswer = isAuthorized(call);
  if (answer.type !== "success") {
    const message = answer.errors.map((e) => e.message).join("; ");
    throw new Error(`cedar evaluation failed: ${message}`);
  }
  const response = answer.response;
  return { decision: response.decision, matched: response.diagnostics.reason };
}

// Builds the `staticPolicies` block plus schema/validation shared by all calls.
export function policyEnvelope(): Pick<
  AuthorizationCall,
  "schema" | "validateRequest" | "policies"
> {
  return {
    schema: SCHEMA_TEXT,
    validateRequest: true,
    policies: { staticPolicies: NAMED_POLICIES },
  };
}
