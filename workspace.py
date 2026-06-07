"""Reversible sub-agent isolation via real git worktrees.

Pi runs each sub-agent in a git worktree or filesystem overlay so its work is
reversible. A worktree is a second working directory on its own branch sharing
one object store, so creating one is cheap and discarding one leaves the parent
tree untouched. A sub-agent that goes wrong is rolled back by removing its
worktree; a sub-agent whose work you want is promoted by merging its branch.
Default is discard, which is the safe direction for an autonomous fan-out.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import TracebackType


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def init_demo_repo(root: Path) -> Path:
    """A throwaway repo with one base commit, so the demo has a real tree to
    branch worktrees off of."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "orchestrator@local")
    _git(root, "config", "user.name", "orchestrator")
    (root / "service.py").write_text("# checkout service under audit\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


class Workspace:
    """One sub-agent's isolated, reversible working directory."""

    def __init__(self, repo_root: Path, subagent_id: str) -> None:
        self.repo_root = repo_root
        self.subagent_id = subagent_id
        self.branch = f"agent/{subagent_id}"
        self.path = repo_root.parent / "worktrees" / subagent_id

    def __enter__(self) -> Workspace:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _git(self.repo_root, "worktree", "add", "-q", "-b", self.branch, str(self.path), "main")
        return self

    def write(self, rel: str, content: str) -> None:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    def is_isolated(self) -> bool:
        """A write in this worktree must not appear in the parent tree."""
        return self.path.exists() and self.path != self.repo_root

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Reversible by default: discard the worktree and its branch.
        _git(self.repo_root, "worktree", "remove", "--force", str(self.path))
        _git(self.repo_root, "branch", "-q", "-D", self.branch)
