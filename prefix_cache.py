"""Why the fan-out shares one KV cache, and why mid-session model switches don't.

vLLM hashes each KV block by its content folded into the hash of every block
before it, so the first block that differs breaks every hash after it. Two
sub-agents that send the same stable system prefix hash the same leading blocks
and reuse the same physical KV state; prepend one character and the cache reuses
nothing. The orchestrator exploits this by holding the system prefix byte-stable
across the whole fan-out, and by never switching a running conversation's model
(each model keeps its own cache). This is the inference-economics piece's prefix
discipline, in code.
"""

from __future__ import annotations

import hashlib

BLOCK = 4  # tokens per block; vLLM defaults to 16


def block_hashes(prompt: str) -> list[str]:
    tokens = prompt.split()
    parent, out = "", []
    for i in range(0, len(tokens), BLOCK):
        block = " ".join(tokens[i : i + BLOCK])
        parent = hashlib.sha256(f"{parent}|{block}".encode()).hexdigest()[:8]
        out.append(parent)
    return out


def reused_blocks(a: list[str], b: list[str]) -> int:
    """How many leading blocks two prompts share, i.e. cache hits."""
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n
