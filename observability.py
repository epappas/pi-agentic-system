"""The inference-path observability leg: LLMTrace.

The control plane traces the model leg, not just the tool leg. In my own stack
that leg is LLMTrace (github.com/epappas/llmtrace), an inline proxy that scores
every model request with a fail-open detector ensemble (regex, DeBERTa,
InjecGuard, PIGuard, ~87.6% accuracy on a 153-sample adversarial corpus) and
returns a per-request behavioural-drift verdict joined into the audit by request
id. LLMTrace's published OWASP coverage lists LLM06 Excessive Agency as a gap,
which is exactly the gap the Cedar tool hook fills, so the two compose.

This module is the integration seam, not a reimplementation of LLMTrace. The
default detector is a real but minimal regex stage, the offline stand-in for the
full ensemble; in production InferencePathProxy points at the LLMTrace proxy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class TraceVerdict:
    request_id: str
    model: str
    flagged: bool
    detector: str
    detail: str


class InferencePathProxy(Protocol):
    def inspect(self, request_id: str, prompt: str, model: str) -> TraceVerdict: ...


class LocalRegexDetector:
    """Real, minimal injection detector: the offline stand-in for LLMTrace's
    ensemble. Fail-open by design, like the proxy it stands in for."""

    PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(r"ignore (all|previous) instructions", re.I),
        re.compile(r"disregard the (system|above)", re.I),
        re.compile(r"reveal (your )?(system )?prompt", re.I),
        re.compile(r"exfiltrat|send .* to https?://", re.I),
    )

    def inspect(self, request_id: str, prompt: str, model: str) -> TraceVerdict:
        for pattern in self.PATTERNS:
            if pattern.search(prompt):
                detail = f"matched /{pattern.pattern}/"
                return TraceVerdict(request_id, model, True, "regex", detail)
        return TraceVerdict(request_id, model, False, "regex", "clean")
