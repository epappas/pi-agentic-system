# Security: supply-chain scan and runtime sandbox

This system runs LLM-driven sub-agents that execute real tools. Two controls
apply: the dependency tree is scanned for supply-chain risk, and the runtime is
scoped so a misbehaving or prompt-injected agent cannot do anything disruptive.

## Supply-chain scan (run 2026-06-06)

| Tree | Tool | Result |
| --- | --- | --- |
| `pi-extension/` (cedar-wasm, tsx, typescript, esbuild) | `npm audit` | 0 vulnerabilities |
| `code/.venv` (cedarpy, pytest) | `pip-audit` | 0 known vulnerabilities |
| `pi-runtime/` (Pi + 183 transitive deps) | `npm audit` | 4 high: node-tar path-traversal CVEs (GHSA-qffp-2rhf-9h96, -9ppj-qmqm-q256, -r6q2-hw4h-h46w) |
| `llmtrace/` (Rust) | `cargo audit` | 0 vulnerabilities; 3 advisory warnings (`number_prefix`/`paste` unmaintained, `rand` custom-logger edge case), non-exploitable here |

**Install scripts that ran** in the Pi tree: `onnxruntime-node`, `protobufjs`,
`sharp` — all standard native-build scripts, no obfuscated payloads. No malware
indicators anywhere.

**node-tar finding + mitigation.** The node-tar CVEs are pulled in transitively
through `fastembed -> @oh-my-pi/pi-mnemopi`, Pi's optional memory/embedding
feature, and are only exploitable when extracting a hostile tar archive. We
never enable Pi memory and never download embedding models (`tiny-models`), so
the vulnerable extraction path is never exercised. Sub-agents run with
`--no-session --no-title`, which keeps the memory pipeline dormant.

## Runtime sandbox (the larger risk: agents running tools)

Cedar deny-by-default gates the *decisions*; these controls bound the *blast
radius* if the model misbehaves or is injected.

1. **Throwaway isolation.** Every sub-agent runs in a git worktree under a
   per-run `/tmp` directory, never the repo or `$HOME`. Worktrees are discarded
   on exit (reversible).
2. **Least-tool.** Exploration sub-agents get a read-only tool set
   (`--tools read,grep,find,search`). Shell access is granted only to the one
   sub-agent that demonstrates the destructive-deny, and that shell is
   Cedar-gated.
3. **Denied-command catalogue.** The Cedar `tool_call` extension
   (`pi-extension/src/omp-ext.ts`) refuses bash commands matching destructive
   writes, network egress (curl/wget/nc/ssh/scp), privilege escalation
   (sudo/chmod 777/chown), and installs (npm/pip/apt/cargo). A refused command
   never runs; the named deny returns into the model's loop.
4. **Inference-path enforcement.** All model calls flow through the LLMTrace
   proxy, which runs the injection ensemble (regex + DeBERTa + InjecGuard +
   PIGuard) and a per-agent budget. The showcase run enables enforcement
   (`mode: block`) so a detected injection is refused on the model leg.
5. **Spend + time caps.** Cedar `SpawnSubagent` bounds fan-out depth and width;
   the orchestrator holds a global budget ceiling; each sub-agent runs under a
   wall-clock `timeout`; LLMTrace caps per-agent cost.
6. **Minimal surface.** `--no-lsp --no-skills --no-rules --no-pty --no-session`
   removes unused subsystems from each sub-agent process.

## Honest limits

Network isolation is enforced by command-pattern denial, not a network
namespace; true egress isolation would require a container or netns per
sub-agent. The denied-command regex is a denylist, not a proof. For production,
run each sub-agent in a container with no outbound network and a read-only root
filesystem; the controls here are the in-process equivalent.
