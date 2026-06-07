# code/pi-extension — agentic.cedar in a Pi (oh-my-pi) extension

A TypeScript Pi extension that proves the **same** `code/cedar/agentic.cedar`
policy file driving the Python orchestrator also drives a real Pi `tool_call`
hook and the inference router — in process, via `@cedar-policy/cedar-wasm`. The
policy file loaded here is **byte-identical** to the one the Python control
plane (`code/control_plane.py`) reads; it is loaded directly from
`../cedar/agentic.cedar`, never duplicated into TypeScript. Verify with
`sha256sum ../cedar/agentic.cedar`.

The evaluation is the constant; the harness envelope is the variable. Python
reaches Cedar through `cedarpy`, this extension through `cedar-wasm`, and both
get the same verdicts and the same matched `@id` names.

## Layout

```
src/cedar.ts        loads agentic.cedar + schema once, splits + re-keys by @id, one evaluate()
src/types.ts        minimal ExtensionAPI shim mirroring oh-my-pi's documented shape
src/index.ts        the extension (default export = factory); registers the CallTool tool_call hook
src/router.ts       routeInference(): the 4-model REGISTRY, filter-then-score, RouteInference policy gate
src/driver.ts       headless driver — fires 7 fixtures across CallTool / RouteInference / SpawnSubagent
package.json        manifest with @cedar-policy/cedar-wasm = 4.11.0
tsconfig.json       strict TS config
results/fixture.txt captured stdout from `npm test`
```

## Run

```bash
npm install        # installs @cedar-policy/cedar-wasm and tsx
npm test           # runs src/driver.ts; prints seven JSON verdict lines
```

Use Node (npm) to run. Bun's resolver does not currently follow the
`@cedar-policy/cedar-wasm/nodejs` `./cjs/index.cjs` subpath, so `bun run test`
fails at module load; the code itself is runtime-agnostic.

## What the driver proves

Three policy actions from one file, seven fixtures:

| fixture            | surface         | expected                                   |
| ------------------ | --------------- | ------------------------------------------ |
| tool-permit        | `CallTool` hook | allow (`read_repo`)                         |
| tool-destructive   | `CallTool` hook | deny `forbid_destructive_tool`             |
| tool-over-amount   | `CallTool` hook | deny `forbid_tool_over_amount` (amount 40000) |
| route-allow        | `RouteInference`| allow → `eu-mid` (eu residency, ZDR)       |
| route-deny         | `RouteInference`| `NoEligibleModel` (designer, residency mismatch) |
| spawn-allow        | `SpawnSubagent` | allow (depth 1, fanout 4, budget 5000c)    |
| spawn-deny         | `SpawnSubagent` | deny `forbid_spawn_too_deep` (depth 3)     |

The `tool_call` cases run through the **real** registered hook: the driver
builds a minimal `ExtensionAPI` shim, calls `createCedarHook({ tools })`, and
fires a `tool_call` event so the handler builds the Cedar request, calls
`isAuthorized(...)`, and returns `{ block: true, reason }` on deny. The route
cases call `routeInference(...)`; the spawn cases evaluate `SpawnSubagent`
directly. `results/fixture.txt` is captured stdout from the most recent run.

## Installing into a real Pi session

The factory in `src/index.ts` is the shape Pi expects:

```bash
mkdir -p ~/.omp/agent/extensions/cedar-policy
cp -r src ~/.omp/agent/extensions/cedar-policy/
cp package.json tsconfig.json ~/.omp/agent/extensions/cedar-policy/
cd ~/.omp/agent/extensions/cedar-policy && npm install
```

Then start a Pi session and call a registered tool. The extension intercepts on
the `tool_call` event, runs the Cedar evaluation in process, and returns the
verdict to Pi's dispatcher, which surfaces the `reason` text back to the model
as the tool error.

## Honest scope

- `@oh-my-pi/extension-api` is not published as a separate npm package at the
  time of writing; `src/types.ts` is a minimal interface that mirrors the
  documented shape. The extension *code* drops into a real Pi session
  unmodified; the *driver* is what simulates the harness invocation for
  headless test runs.
- The Cedar evaluation happens for real via the AWS-published
  `@cedar-policy/cedar-wasm = 4.11.0`. No stub or mock in the evaluation path.
- `policySetTextToParts` + `policyToJson` split the policy file and re-key it by
  `@id("...")` annotation so matched output uses named identifiers
  (`forbid_destructive_tool`) rather than the auto-generated `policy0/policy1`.
- The `src/router.ts` REGISTRY matches `code/router.py` REGISTRY card for card:
  same provider, cost, latency, residency, ZDR, context window, and role set.
