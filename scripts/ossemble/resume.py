"""The `ossemble resume` subcommand.

Every sitting starts here: a cheap, deterministic check of the
environment, the repo's stage (read from its coverage floor, never
stored), the regressions a live audit finds, any gate the agent lowered,
and the next runbook step. `audit` is never imported at module import
time: the import happens inside `_audit_check`, lazily, so a missing or
broken sibling module degrades this one check instead of breaking every
other subcommand.

Regressions are found by comparing the current gap ids from
`audit.gaps_and_zizmor_missing` (the gap rows plus the zizmor-fed rule ids left
out when zizmor is missing) against the baseline recorded the last time `resume` ran, stored in
`.ossemble/state.json` under `checks.audit`. A gap id present now and
absent from that baseline is a regression, unless the rules changed
since (the stored rules hash differs) and its rule was not in the
baseline's rule list: then it is a new-rule gap, listed apart. With no
stored audit the regressions read "no baseline". After reporting, the
baseline is written back for next time.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse
    from types import ModuleType

try:
    from . import _git
except ImportError:
    import _git

_TOOLS = ("git", "gh", "uv")
_NOREPLY_SUFFIX = "@users.noreply.github.com"
# Top-level domains reserved by RFC 2606 and RFC 6761: no mail is ever
# delivered there, so an address under one names nobody.
_RESERVED_TLDS = frozenset({"invalid", "example", "test", "localhost"})
_STATE_RELATIVE_PATH = ".ossemble/state.json"
ALLOWED_STATE_KEYS = frozenset(
    {
        "scope",
        "shapes",
        "optins",
        "prior_art",
        "gos",
        "lowered",
        "findings",
        "checks",
        "noreply_since",
    }
)
# The keys a reader relies on, and the shape each must have, down to its entries.
_STATE_SHAPES = {
    "lowered": lambda value: (
        isinstance(value, list) and all(isinstance(entry, dict) for entry in value)
    ),
    "checks": lambda value: (
        isinstance(value, dict) and all(isinstance(entry, dict) for entry in value.values())
    ),
    "optins": lambda value: (
        isinstance(value, dict)
        or (isinstance(value, list) and all(isinstance(entry, str) for entry in value))
    ),
    # A commit id only, so git can never read it as an option such as --output.
    "noreply_since": lambda value: (
        isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{7,40}", value) is not None
    ),
}
_FINISH_COVERAGE_FLOOR = 100


def add_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the `resume` subcommand and wire it to `run`."""
    parser = subparsers.add_parser("resume", help="check the environment, stage and next step")
    parser.add_argument("path", nargs="?", default=".", help="the repo to resume (default: .)")
    parser.add_argument(
        "--json", action="store_true", help="print machine-readable JSON instead of lines"
    )
    parser.set_defaults(run=run)
    return parser


def run(args: argparse.Namespace) -> int:
    """Print the environment, stage, regressions, lowered gates and next step."""
    path = Path(args.path)
    if path.is_symlink():
        print("ossemble resume: refusing to follow a symlink as the target path", file=sys.stderr)
        return 1
    if not path.is_dir():
        print(f"ossemble resume: {args.path} is not a directory", file=sys.stderr)
        return 1
    state, state_error = _read_state(path)
    if state_error:
        print(f"ossemble resume: {state_error}", file=sys.stderr)
        return 1

    environment = _check_environment(path)
    stage, coverage_floor = _read_stage(path)
    lowered = state.get("lowered", [])
    regressions, new_rule_gaps, gap_count, new_baseline, audit_error = _audit_check(path, state)
    next_step = _next_step(environment, stage, lowered)

    report = {
        "environment": environment,
        "stage": stage,
        "coverage_floor": coverage_floor,
        "regressions": regressions,
        "new_rule_gaps": new_rule_gaps,
        "gaps": gap_count,
        "lowered": lowered,
        "next_step": next_step,
    }

    if audit_error:
        print(f"ossemble resume: {audit_error}", file=sys.stderr)

    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for line in _format_report(report):
            print(line)

    if new_baseline is not None and not audit_error:
        _write_baseline(path, new_baseline)

    return 0 if environment["ok"] and not audit_error else 1


def _check_environment(path: Path) -> dict:
    """Report which required tools are on PATH and whether identity is set."""
    tools = {tool: shutil.which(tool) is not None for tool in _TOOLS}
    identity = tools["git"] and _has_noreply_identity(path)
    return {**tools, "identity": identity, "ok": all(tools.values()) and identity}


def is_noreply_email(email: str) -> bool:
    """The one no-reply test, shared with `audit`.

    A GitHub no-reply address passes, and so does any address whose domain
    ends in a reserved top-level domain; a real domain that only reads
    "noreply" does not.
    """
    address = email.strip().lower()
    if address.endswith(_NOREPLY_SUFFIX):
        return True
    _local, at, domain = address.rpartition("@")
    return bool(at) and domain.rstrip(".").rpartition(".")[2] in _RESERVED_TLDS


def _has_noreply_identity(path: Path) -> bool:
    """Check that the repo-local git identity is a no-reply GitHub address."""
    result = _git.run_git(path, "config", "user.email")
    if result is None or result.returncode != 0:
        return False
    return is_noreply_email(result.stdout)


def _read_stage(path: Path) -> tuple[str, float | None]:
    """Read the coverage floor from pyproject.toml and derive the stage from it."""
    pyproject = path / "pyproject.toml"
    if pyproject.is_symlink():
        return "unknown", None
    try:
        with pyproject.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return "unknown", None
    return stage_from_config(data)


def stage_from_config(config: dict | None) -> tuple[str, float | None]:
    """The one stage rule, shared with `audit`: unknown without a numeric coverage floor."""
    if config is None:
        return "unknown", None
    fail_under = config.get("tool", {}).get("coverage", {}).get("report", {}).get("fail_under")
    if not isinstance(fail_under, (int, float)) or isinstance(fail_under, bool):
        return "unknown", None
    stage = "finish" if fail_under >= _FINISH_COVERAGE_FLOOR else "build"
    return stage, fail_under


def _read_state(path: Path) -> tuple[dict, str | None]:
    """The one reader of .ossemble/state.json: parse and shape-check it, empty if absent.

    `resume` and every `audit` probe that reads the state file go through
    here, so a file that is not a JSON object, or a key of the wrong type,
    reads the same way everywhere: the keys that are fine, and one error.
    """
    state_file = path / _STATE_RELATIVE_PATH
    if state_file.is_symlink():
        return {}, f"{_STATE_RELATIVE_PATH} is a symlink, refused"
    if not state_file.exists():
        return {}, None
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return {}, f"{_STATE_RELATIVE_PATH} could not be read: {error}"
    if not isinstance(data, dict):
        return {}, f"{_STATE_RELATIVE_PATH} must hold a JSON object"
    problems = sorted(
        key for key, has_shape in _STATE_SHAPES.items() if key in data and not has_shape(data[key])
    )
    if problems:
        kept = {key: value for key, value in data.items() if key not in problems}
        return kept, f"{_STATE_RELATIVE_PATH} has the wrong shape for: {', '.join(problems)}"
    return data, None


def _audit_check(path: Path, state: dict) -> tuple[str, str, int, dict | None, str | None]:
    """Run a live audit and compare it, like with like, to the recorded baseline.

    Returns (regressions text, new-rule gaps text, current gap count, the
    new `checks.audit` baseline to write back or None when there is
    nothing to write, and the cause when the audit itself failed, such as
    a malformed rules.json or a file that is not UTF-8). A gap absent from
    the baseline is a regression only when its rule was scored there too:
    when the rules hash differs, a gap from a rule the baseline did not
    list is a new-rule gap instead.
    """
    try:
        import audit as audit_module
    except ImportError:
        return "audit not available", "none", 0, None, None

    try:
        gap_rows, skipped = audit_module.gaps_and_zizmor_missing(path)
        gap_ids = sorted(row["id"] for row in gap_rows)
    except (AttributeError, TypeError, ValueError, KeyError, RuntimeError, OSError) as error:
        return "audit failed", "none", 0, None, f"audit failed: {error}"

    rules_hash, rule_ids = _rules_fingerprint(audit_module)
    # Rules zizmor feeds were not scored when zizmor is missing: keep them out
    # of the baseline so a later run with zizmor lists them as new-rule gaps.
    rule_ids = [rule_id for rule_id in rule_ids if rule_id not in set(skipped)]
    commit = _head_commit(path)
    if commit is None:
        return "no baseline", "none", len(gap_ids), None, None

    baseline = state.get("checks", {}).get("audit")
    new_rule_ids: list[str] = []
    if baseline is None:
        regressions = "no baseline"
    else:
        new_ids = sorted(set(gap_ids) - set(baseline.get("gaps", [])))
        old_listed = baseline.get("rules")
        unscored_before = old_listed is not None and bool(set(rule_ids) - set(old_listed))
        if baseline.get("hash") != rules_hash or unscored_before:
            old_rules = set(baseline.get("rules", []))
            new_rule_ids = [gap_id for gap_id in new_ids if gap_id not in old_rules]
            new_ids = [gap_id for gap_id in new_ids if gap_id in old_rules]
        regressions = ", ".join(new_ids) or "none"

    new_baseline = {
        "commit": commit,
        "hash": rules_hash,
        "rules": rule_ids,
        "gaps": gap_ids,
    }
    return regressions, ", ".join(new_rule_ids) or "none", len(gap_ids), new_baseline, None


def _head_commit(path: Path) -> str | None:
    """The repo's current commit sha, or None when it has no commits yet."""
    result = _git.run_git(path, "rev-parse", "HEAD")
    if result is None or result.returncode != 0:
        return None
    return result.stdout.strip()


def _rules_fingerprint(audit_module: ModuleType) -> tuple[str | None, list[str]]:
    """A sha256 of the rules.json audit scored against, and the rule ids it holds.

    Called only after `audit.gaps_and_zizmor_missing` succeeded, so the file has already
    parsed as a list of rule objects.
    """
    try:
        text = audit_module.rules_path().read_text(encoding="utf-8")
    except OSError:
        return None, []
    rule_ids = sorted(str(rule.get("id")) for rule in json.loads(text))
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), rule_ids


def _write_baseline(path: Path, new_baseline: dict) -> None:
    """Write the new audit baseline into .ossemble/state.json, keeping every other key."""
    state_file = path / _STATE_RELATIVE_PATH
    if state_file.is_symlink():
        return
    data, _error = _read_state(path)
    data.setdefault("checks", {})["audit"] = new_baseline

    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError:
        pass


def _next_step(environment: dict, stage: str, lowered: list) -> str:
    """Name the single next action for this sitting."""
    if not environment["ok"]:
        parts = []
        missing = [tool for tool in _TOOLS if not environment[tool]]
        if missing:
            parts.append(f"install {', '.join(missing)}")
        if not environment["identity"]:
            parts.append("set a no-reply git identity")
        return "fix the environment: " + "; ".join(parts)
    if stage == "unknown":
        return (
            "no ossemble scaffolding found; read references/build-runbook.md for a new repo "
            "or references/modify-runbook.md for an existing one"
        )
    if lowered:
        names = ", ".join(sorted(str(entry.get("gate", "?")) for entry in lowered))
        return f"raise the lowered gate(s) ({names}) back to their finish value"
    if stage == "finish":
        return (
            "the repo is at the finish stage; read references/build-runbook.md "
            "from the review step on"
        )
    return "continue the build stage; read references/build-runbook.md"


def _format_report(report: dict) -> list[str]:
    """Turn the report dict into the fixed set of human-readable lines."""
    env = report["environment"]
    lines = [f"environment: {'ok' if env['ok'] else 'not ok'}"]
    if not env["ok"]:
        missing = [tool for tool in _TOOLS if not env[tool]]
        if missing:
            lines.append(f"  missing: {', '.join(missing)}")
        if not env["identity"]:
            lines.append("  identity: not a no-reply git identity")
    floor_text = (
        f" (coverage floor {report['coverage_floor']})"
        if report["coverage_floor"] is not None
        else ""
    )
    lines.append(f"stage: {report['stage']}{floor_text}")
    lines.append(f"gaps: {report['gaps']}")
    lines.append(f"regressions: {report['regressions']}")
    lines.append(f"new-rule gaps: {report['new_rule_gaps']}")
    if report["lowered"]:
        entries = "; ".join(_format_lowered_entry(entry) for entry in report["lowered"])
        lines.append(f"lowered: {entries}")
    else:
        lines.append("lowered: none")
    lines.append(f"next step: {report['next_step']}")
    return lines


def _format_lowered_entry(entry: dict) -> str:
    """Format one `lowered` state entry as `gate (from -> to): why`."""
    gate = entry.get("gate", "?")
    from_value = entry.get("from", "?")
    to_value = entry.get("to", "?")
    why = entry.get("why", "")
    return f"{gate} ({from_value} -> {to_value}): {why}"
