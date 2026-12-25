"""Shared fixtures: no test, in any file, ever runs a real zizmor or inherits a git identity."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from scripts.ossemble import audit

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def zizmor_absent_unless_faked(monkeypatch) -> None:
    monkeypatch.setattr(audit, "_ZIZMOR_COMMAND", "zizmor-absent-for-tests")


@pytest.fixture(autouse=True)
def git_identity_from_repo_config_only(monkeypatch) -> None:
    """A GIT_AUTHOR_* or GIT_COMMITTER_* variable outranks the test repo's own config."""
    for role in ("AUTHOR", "COMMITTER"):
        for field in ("NAME", "EMAIL"):
            monkeypatch.delenv(f"GIT_{role}_{field}", raising=False)


def make_test_repo(
    root: Path,
    *,
    remote: str | None = None,
    email: str | None = None,
    name: str | None = None,
    commit: bool = False,
) -> None:
    """The one place a test builds a git repository: init, origin, identity, README commit."""
    git = ["git", "-C", str(root)]
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    if remote is not None:
        subprocess.run([*git, "remote", "add", "origin", remote], check=True)
    if email is not None:
        subprocess.run([*git, "config", "user.email", email], check=True)
        subprocess.run([*git, "config", "user.name", name or "owner"], check=True)
    if commit:
        (root / "README.md").write_text("# repo\n", encoding="utf-8")
        subprocess.run([*git, "add", "README.md"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "Add the README"], check=True)
