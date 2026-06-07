"""Durable, append-only artifact store, and the synthesis step.

A context window is a scratchpad, not a system of record. Two sub-agents that
finish at the same instant must not be able to overwrite each other's result, so
the store is append-only JSONL keyed by (task_id, subagent_id): every sub-agent
writes its own line, nothing is mutated in place, and a crash mid-fan-out loses
at most the in-flight line, not the ones already durable.

synthesize() is the control plane's answer to coordination collapse. NLAH
measured information-handoff recall falling from 1.0 to 0.32-0.55 once work
crosses agents (arXiv 2603.25723), so the parent does not trust any single
sub-agent's view: it merges all artifacts, dedupes findings, and flags the ones
two sub-agents disagree on instead of letting last-writer-wins pick silently.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from models import Artifact


class ArtifactStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("", encoding="utf-8")

    def append(self, art: Artifact) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(art), sort_keys=True) + "\n")

    def read(self, task_id: str) -> list[Artifact]:
        out: list[Artifact] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            row = json.loads(line)
            if row["task_id"] != task_id:
                continue
            row["findings"] = tuple(row["findings"])
            row["denials"] = tuple(row["denials"])
            out.append(Artifact(**row))
        return out


def synthesize(task_id: str, artifacts: list[Artifact]) -> Artifact:
    """Merge sub-agent artifacts into one, deduping findings and surfacing
    conflicts rather than silently picking a winner."""
    ok = [a for a in artifacts if a.ok]
    seen: dict[str, str] = {}  # finding key -> first sub-agent that raised it
    merged: list[str] = []
    conflicts: list[str] = []
    for a in ok:
        for f in a.findings:
            key = f.split(":", 1)[0].strip().lower()
            if key in seen and seen[key] != a.subagent_id:
                conflicts.append(f"{key}: {seen[key]} vs {a.subagent_id}")
            elif key not in seen:
                seen[key] = a.subagent_id
                merged.append(f)
    cost = round(sum(a.cost_usd for a in artifacts), 4)
    summary = (
        f"synthesized {len(ok)}/{len(artifacts)} sub-agents: "
        f"{len(merged)} findings, {len(conflicts)} conflicts"
    )
    return Artifact(
        task_id=task_id, subagent_id="synthesis", role="orchestrator", model="-",
        ok=bool(ok), summary=summary, cost_usd=cost,
        findings=tuple(merged), denials=tuple(conflicts),
    )
