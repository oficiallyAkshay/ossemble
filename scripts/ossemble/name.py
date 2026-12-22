"""The `ossemble name` subcommand.

Screens each candidate name against npm, PyPI (and its normalised twins),
a GitHub user or org, and an exact-name GitHub repository search. A
candidate is free only when every check comes back free on every
candidate; a taken, invalid or errored check exits 1. A candidate's four
checks run in parallel, and GitHub calls go through `gh api` when it is on
PATH. When `gh api` itself is refused or otherwise fails for a GitHub
check, that check falls back once to a plain unauthenticated request
against the public GitHub API before it is counted as an error.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse
    import http.client
    from collections.abc import Callable
    from typing import IO

_CANDIDATE_RE = re.compile(r"^[a-z][a-z0-9]*$")
# An owner-picked name may break the one-word rule but must still be a valid package and repo name.
_OWNER_PICK_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
_TIMEOUT_SECONDS = 10
_USER_AGENT = "ossemble-name-check"
_CHECK_ORDER = ("npm", "pypi", "github_user", "github_repo")
_CHECK_LABELS = {
    "npm": "npm",
    "pypi": "PyPI",
    "github_user": "GitHub user",
    "github_repo": "GitHub repo",
}
# What each check result reads as in a row, in the order the groups are printed.
_RESULT_WORDS = (("taken", "taken on"), ("error", "check failed on"), ("free", "free on"))
_HTTP_OK = 200
_HTTP_NOT_FOUND = 404

# Anything that means "the check could not be completed", never "it is
# taken" or "it is free". Caught in one place so every network path fails
# the same graceful way: one stderr line, never a traceback.
_CHECK_ERRORS = (
    OSError,
    RuntimeError,
    ValueError,
    subprocess.SubprocessError,
    json.JSONDecodeError,
)


def add_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the `name` subcommand and wire it to `run`."""
    parser = subparsers.add_parser(
        "name", help="screen candidate repo names on npm, PyPI and GitHub"
    )
    parser.add_argument(
        "candidates", metavar="CANDIDATE", nargs="+", help="a candidate name to screen"
    )
    parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of rows"
    )
    parser.add_argument(
        "--owner-pick",
        action="store_true",
        help="screen a name the owner picked against the one-word rule (hyphens, a leading digit)",
    )
    parser.set_defaults(run=run)
    return parser


def run(args: argparse.Namespace) -> int:
    """Validate every candidate, screen each one, and print the results."""
    owner_pick = getattr(args, "owner_pick", False)
    for candidate in args.candidates:
        if _CANDIDATE_RE.match(candidate):
            continue
        if owner_pick and _OWNER_PICK_RE.match(candidate):
            print(
                f"ossemble name: '{candidate}' breaks the one-word rule; screened as an owner pick",
                file=sys.stderr,
            )
            continue
        hint = "" if owner_pick else "; if the owner picked it, rerun with --owner-pick"
        print(
            f"ossemble name: '{candidate}' is not one lowercase word of letters and digits{hint}",
            file=sys.stderr,
        )
        return 1

    use_gh = shutil.which("gh") is not None
    results = sorted(
        (_screen(candidate, use_gh=use_gh) for candidate in args.candidates),
        key=lambda r: r["candidate"],
    )

    if args.json:
        print(json.dumps(results, indent=2, sort_keys=True))
    else:
        width = max(len(result["candidate"]) for result in results)
        for result in results:
            print(_format_row(result, width=width))

    return 0 if all(result["free"] for result in results) else 1


def _screen(candidate: str, *, use_gh: bool) -> dict:
    """Run every check for one candidate, in parallel, and combine them into one result."""
    probes: dict[str, Callable[[], str]] = {
        "npm": lambda: _check_npm(candidate),
        "pypi": lambda: _check_pypi(candidate),
        "github_user": lambda: _check_github_user(candidate, use_gh=use_gh),
        "github_repo": lambda: _check_github_repo(candidate, use_gh=use_gh),
    }
    with ThreadPoolExecutor(max_workers=len(probes)) as pool:
        futures = {check: pool.submit(probe) for check, probe in probes.items()}
        checks = {check: future.result() for check, future in futures.items()}
    if any(checks[name] == "taken" for name in _CHECK_ORDER):
        status = "taken"
    elif any(checks[name] == "error" for name in _CHECK_ORDER):
        status = "error"
    else:
        status = "free"
    return {"candidate": candidate, "status": status, "free": status == "free", "checks": checks}


def _format_row(result: dict, *, width: int = 0) -> str:
    """Format one candidate's result as a row naming each registry by what it found there."""
    groups = []
    for check_result, words in _RESULT_WORDS:
        labels = [
            _CHECK_LABELS[check]
            for check in _CHECK_ORDER
            if result["checks"].get(check) == check_result
        ]
        if labels:
            groups.append(f"{words} {', '.join(labels)}")
    return f"{result['candidate']:<{width}}  {'; '.join(groups)}".rstrip()


def _run_check(candidate: str, check_name: str, probe: Callable[[], str]) -> str:
    """Run one probe, turning any failure into a single stderr line."""
    try:
        return probe()
    except _CHECK_ERRORS as error:
        print(
            f"ossemble name: {check_name} check failed for '{candidate}': {error}", file=sys.stderr
        )
        return "error"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect instead of following it."""

    def redirect_request(  # noqa: PLR0913, PLR0917 -- must match the base class exactly
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """Match `HTTPRedirectHandler`'s exact signature; every redirect is refused."""
        del req, fp, code, msg, headers
        raise urllib.error.URLError(f"refusing to follow a redirect to {newurl}")


def _fetch(url: str) -> tuple[int, bytes]:
    """GET an https URL with no redirects, returning its status and body."""
    if not url.startswith("https://"):
        raise ValueError(f"refusing a non-https URL: {url}")
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(  # noqa: S310 -- https is checked just above
        url, headers={"User-Agent": _USER_AGENT}
    )
    try:
        with opener.open(request, timeout=_TIMEOUT_SECONDS) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, b""


def _status_from_code(code: int) -> str:
    """Map an HTTP status code to taken, free or error for an existence check."""
    if code == _HTTP_OK:
        return "taken"
    if code == _HTTP_NOT_FOUND:
        return "free"
    return "error"


def _check_npm(candidate: str) -> str:
    """Check whether a package of this name is registered on npm."""

    def probe() -> str:
        url = f"https://registry.npmjs.org/{urllib.parse.quote(candidate, safe='')}"
        status, _ = _fetch(url)
        return _status_from_code(status)

    return _run_check(candidate, "npm", probe)


def _pypi_names(candidate: str) -> list[str]:
    """List the names to check on PyPI: the candidate and its plural twin.

    A validated candidate never contains a hyphen or underscore, so PyPI's
    own hyphen/underscore normalisation has nothing to fold together here;
    the transforms are kept so the function still does the right thing if
    that validation is ever relaxed.
    """
    variants = [
        candidate,
        candidate.replace("-", "_"),
        candidate.replace("_", "-"),
        f"{candidate}s",
    ]
    return list(dict.fromkeys(variants))


def _check_pypi(candidate: str) -> str:
    """Check the candidate and its normalised twins (hyphen, underscore, plural) on PyPI."""

    def probe() -> str:
        statuses = []
        for variant in _pypi_names(candidate):
            url = f"https://pypi.org/pypi/{urllib.parse.quote(variant, safe='')}/json"
            status, _ = _fetch(url)
            statuses.append(_status_from_code(status))
        if "taken" in statuses:
            return "taken"
        if "error" in statuses:
            return "error"
        return "free"

    return _run_check(candidate, "pypi", probe)


def _run_gh(path_and_query: str) -> subprocess.CompletedProcess:
    """Run `gh api <path>`, never raising for a non-zero exit."""
    return subprocess.run(  # noqa: S603 -- fixed argv, never a shell
        ["gh", "api", path_and_query],  # noqa: S607 -- gh is a trusted binary name
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )


def _note_fallback(candidate: str, check_name: str, reason: str) -> None:
    """Print the one stderr line announcing that a check is using the fallback route."""
    print(
        f"ossemble name: {check_name} check for '{candidate}': gh api refused ({reason}), "
        "falling back to the public GitHub API",
        file=sys.stderr,
    )


def _repo_names(payload: dict) -> set[str]:
    """Lower-case the repository names in a GitHub search response payload."""
    return {item["name"].lower() for item in payload.get("items", [])}


def _check_github_user(candidate: str, *, use_gh: bool) -> str:
    """Check whether a GitHub user or org owns this exact login, gh first then the API."""

    def probe() -> str:
        encoded = urllib.parse.quote(candidate, safe="")
        if use_gh:
            result = _run_gh(f"users/{encoded}")
            if result.returncode == 0:
                return "taken"
            if "404" in result.stderr:
                return "free"
            _note_fallback(candidate, "github_user", result.stderr.strip() or "gh api users failed")
        status, _ = _fetch(f"https://api.github.com/users/{encoded}")
        return _status_from_code(status)

    return _run_check(candidate, "github_user", probe)


def _check_github_repo(candidate: str, *, use_gh: bool) -> str:
    """Check GitHub for a repository whose name matches the candidate, gh first then the API."""

    def probe() -> str:
        query = urllib.parse.quote(f"{candidate} in:name", safe="")
        if use_gh:
            result = _run_gh(f"search/repositories?q={query}")
            if result.returncode == 0:
                payload = json.loads(result.stdout)
                return "taken" if candidate in _repo_names(payload) else "free"
            _note_fallback(
                candidate, "github_repo", result.stderr.strip() or "gh api search failed"
            )
        status, body = _fetch(f"https://api.github.com/search/repositories?q={query}")
        if status != _HTTP_OK:
            return "error"
        payload = json.loads(body.decode("utf-8"))
        return "taken" if candidate in _repo_names(payload) else "free"

    return _run_check(candidate, "github_repo", probe)
