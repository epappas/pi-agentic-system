# Pi Agentic System — runnable code

A governed parallel sub-agent harness. The orchestrator (control plane) decides;
the model (data plane) proposes. Every sub-agent spawn, every tool call, and
every model route passes one Cedar policy file before it runs.

<img width="1672" height="941" alt="image" src="https://github.com/user-attachments/assets/ca5e0b61-7248-4bb4-86b2-b6296625241c" />


## What is real, and what is scripted

Real: the Cedar engine (`cedarpy`), the asyncio fan-out, git-worktree workspace
isolation, the policy-first router, the KV-cache prefix hashing, the budget
counter, and the audit log. Scripted (the data-plane stand-in): the model
output, in `demo.py:SCRIPT`. The boundary is deliberate, so the demo is
deterministic and offline while every governing decision is genuinely enforced.

<img width="1456" height="1826" alt="image" src="https://github.com/user-attachments/assets/ea1afaa7-c687-4240-b3fc-7cf0fb2a5942" />


## Layout

| File | Role |
| --- | --- |
| `cedar/agentic.cedar` | One policy file, three actions, deny-by-default |
| `cedar/agentic.cedarschema` | Typed Principal / Action / Resource / Context |
| `models.py` | Shared types (Principal, Action, SubagentSpec, Artifact) |
| `actions.py` | Builders: domain event -> Cedar-shaped Action |
| `control_plane.py` | The `decide()` gate chain (authorize -> budget -> retries -> allow) |
| `router.py` | Inference router: role -> model, filter then score, policy first |
| `workspace.py` | Reversible sub-agent isolation via real git worktrees |
| `state.py` | Append-only artifact store + the synthesis step |
| `observability.py` | The LLMTrace inference-path leg (offline regex stand-in) |
| `orchestrator.py` | The parallel fan-out engine |
| `prefix_cache.py` | vLLM-style KV-cache block hashing |
| `demo.py` | End-to-end: a governed six-way fan-out |
| `tests/test_system.py` | 25 tests over the real parts |

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python demo.py          # the governed fan-out, output in sample-output.txt
pytest tests/ -q        # 25 tests
ruff check . && mypy --strict *.py
```

`demo.py` needs `git` on PATH (it builds a throwaway repo for the worktrees).

## The same policy file in Pi

`pi-extension/` loads the byte-identical `cedar/agentic.cedar` into a real Pi
`tool_call` hook via `@cedar-policy/cedar-wasm`, and runs the routing policy in
TypeScript. The Cedar evaluation is the constant; the harness envelope is the
variable.
