"""The one git subprocess wrapper `audit` and `resume` both run commands through.

Both modules need to run a handful of git subcommands against a target
path and treat "git itself could not run" the same way; this is that one
place, so the timeout, the captured output and the error handling match
everywhere a git command is run.
"""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_TIMEOUT_SECONDS = 10


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess | None:
    """Run `git -C root <args>`, or None when git could not run or timed out.

    A timeout also prints one stderr line naming the command, so the caller's
    own "could not read" result has a cause beside it.
    """
    try:
        return subprocess.run(  # noqa: S603 -- fixed argv, never a shell
            ["git", "-C", str(root), *args],  # noqa: S607 -- git is a trusted binary name
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(
            f"ossemble: git {' '.join(args)} timed out after {_TIMEOUT_SECONDS} seconds",
            file=sys.stderr,
        )
        return None
    except OSError:
        return None
