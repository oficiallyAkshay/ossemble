"""The `ossemble scaffold` subcommand: stamps a template set into a repo."""

from __future__ import annotations

import contextlib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

_TEMPLATES_ROOT = Path(__file__).resolve().parents[2] / "templates"
_MANIFEST_PATH = _TEMPLATES_ROOT / "manifest.json"

# A Dependabot bump moves an action's commit SHA and its version comment in
# the live file only, so the drift check reads that pair as one placeholder.
_USES_PIN = re.compile(r"(uses:\s*[\"']?\S+@)[0-9a-f]{40}[\"']?(?:[ \t]+#[ \t]*\S+)?")
# Dependabot also bumps a dependency pinned with `==` and a pre-commit hook's
# `rev:`, so the drift check reads each version as a placeholder too.
# It reads a quoted value and the `rev: <sha>  # frozen: vX` form that
# `pre-commit autoupdate --freeze` writes.
_VERSION_PIN = re.compile(
    r"(==|\brev:[ \t]*[\"']?)"
    r"(?:v?\d+(?:\.\d+)*[A-Za-z0-9.+-]*|[0-9a-f]{40}(?:[ \t]+#[ \t]*frozen:[ \t]*\S+)?)"
)


class ScaffoldError(Exception):
    """A scaffold failure with a one-line message, printed and never raised past run()."""


def add_parser(subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
    """Register the `scaffold` subcommand and wire it to `run`."""
    parser = subparsers.add_parser("scaffold", help="stamp a template set into a repo")
    parser.add_argument("path", nargs="?", default=".", help="target repo root")
    set_names = _set_names()
    parser.add_argument(
        "--set",
        dest="set_name",
        required=True,
        choices=set_names,
        metavar="SET",
        help=f"template set to stamp, one of: {', '.join(set_names)}"
        if set_names
        else "template set to stamp",
    )
    parser.add_argument(
        "--var",
        dest="variables",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="a template variable, repeatable",
    )
    parser.add_argument(
        "--check", action="store_true", help="report what would change, write nothing"
    )
    parser.set_defaults(run=run)
    return parser


def _load_manifest() -> list[dict]:
    """Read and parse templates/manifest.json, failing with one clear line."""
    try:
        text = _MANIFEST_PATH.read_text(encoding="utf-8")
    except OSError as error:
        raise ScaffoldError(f"cannot read manifest: {error}") from error
    try:
        manifest = json.loads(text)
    except json.JSONDecodeError as error:
        raise ScaffoldError(f"manifest is not valid json: {error}") from error
    return manifest


def _set_names() -> list[str] | None:
    """List the set names in the manifest, or None when it cannot be read (run() then says why)."""
    try:
        return sorted({entry["set"] for entry in _load_manifest()})
    except ScaffoldError:
        return None


def _parse_variables(raw_variables: list[str]) -> dict[str, str]:
    """Turn a list of KEY=VALUE strings into a dict, or fail on a bad one."""
    variables: dict[str, str] = {}
    for item in raw_variables:
        key, separator, value = item.partition("=")
        if not separator or not key:
            raise ScaffoldError(f"--var must be KEY=VALUE, got: {item}")
        variables[key] = value
    return variables


def _render(text: str, variables: dict[str, str]) -> str:
    """Replace every {{KEY}} placeholder in text with its variable's value."""
    rendered = text
    for key, value in variables.items():
        rendered = rendered.replace("{{" + key + "}}", value)
    return rendered


def _stamped_content(entry: dict, variables: dict[str, str]) -> str:
    """Render one manifest entry's template file, failing if a var is missing.

    A var missing from `variables` falls back to the entry's `defaults` when
    one is set for it; only a var with neither a supplied value nor a
    default is a failure.
    """
    needed = entry.get("vars", [])
    defaults = entry.get("defaults", {})
    missing = sorted(name for name in needed if name not in variables and name not in defaults)
    if missing:
        raise ScaffoldError(f"missing --var for {', '.join(missing)}")
    effective = {**defaults, **variables}
    src_path = _TEMPLATES_ROOT / entry["src"]
    try:
        text = src_path.read_text(encoding="utf-8")
    except OSError as error:
        raise ScaffoldError(f"cannot read template {entry['src']}: {error}") from error
    return _render(text, effective)


def _entries_by_dest(manifest: list[dict]) -> dict[str, list[dict]]:
    """Group manifest entries by their destination path."""
    by_dest: dict[str, list[dict]] = {}
    for entry in manifest:
        by_dest.setdefault(entry["dest"], []).append(entry)
    return by_dest


def _is_symlink_in_path(root: Path, dest: str) -> bool:
    """Report whether any component of dest, under root, is a symlink."""
    current = root
    for part in Path(dest).parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _known_contents(
    by_dest: dict[str, list[dict]], dest: str, variables: dict[str, str]
) -> list[str]:
    """Render every version of dest that any set in the manifest can produce.

    A sibling entry that needs a variable this call did not supply cannot be
    a known prior stamp for this run, so it is skipped rather than failing
    the whole call.
    """
    contents = []
    for other in by_dest[dest]:
        try:
            contents.append(_stamped_content(other, variables))
        except ScaffoldError:
            continue
    return contents


def _plan_one(root: Path, dest: str, content: str, known_contents: list[str]) -> str:
    """Decide what stamping one destination file would do, writing nothing.

    Returns "unchanged", "create", "update" or "drift". "update" only
    happens when the file on disk equals a content this manifest is known to
    have stamped before; anything else on disk is drift, refused untouched.
    A `uses:` pin, an exact `==` version and a hook's `rev:` are compared as
    placeholders, so a bumped pin is no drift, and a file that differs from
    content only in its pins keeps them.
    """
    if _is_symlink_in_path(root, dest):
        raise ScaffoldError(f"refuses to write through a symlink: {dest}")
    full_dest = root / dest
    if not full_dest.exists():
        return "create"
    try:
        current_text = full_dest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ScaffoldError(f"cannot read {dest}: {error}") from error
    current = _without_pins(current_text)
    if current == _without_pins(content):
        return "unchanged"
    if current in (_without_pins(known) for known in known_contents):
        return "update"
    return "drift"


def _without_pins(text: str) -> str:
    """Replace every `uses:` pin, exact `==` version and hook `rev:` by one placeholder."""
    return _VERSION_PIN.sub(r"\1<pin>", _USES_PIN.sub(r"\1<pin>", text))


def _scaffold(args: argparse.Namespace) -> int:
    """Do the actual work of run(), raising ScaffoldError on any failure."""
    if Path(args.path).is_symlink():
        raise ScaffoldError("refusing to follow a symlink as the target path")

    manifest = _load_manifest()
    variables = _parse_variables(args.variables)
    selected = sorted(
        (entry for entry in manifest if entry["set"] == args.set_name),
        key=lambda entry: entry["dest"],
    )
    if not selected:
        raise ScaffoldError(f"no templates in set: {args.set_name}")

    root = Path(args.path).resolve()
    by_dest = _entries_by_dest(manifest)

    # Every selected entry is checked before the first write, so a missing
    # var, a symlink or drift in any one of them leaves the whole set unwritten.
    any_drift = False
    pending: list[tuple[Path, str]] = []
    for entry in selected:
        content = _stamped_content(entry, variables)
        known = _known_contents(by_dest, entry["dest"], variables)
        status = _plan_one(root, entry["dest"], content, known)
        if status == "drift":
            print(f"drift: {entry['dest']}", file=sys.stderr)
            any_drift = True
        elif status != "unchanged":
            if args.check:
                print(f"{status}: {entry['dest']}")
            pending.append((root / entry["dest"], content))

    if any_drift or (args.check and pending):
        return 1
    _write_set(pending)
    return 0


def _write_set(pending: list[tuple[Path, str]]) -> None:
    """Write every pending file, or on a failed write put back what was there and raise.

    Each file's earlier text (None when it did not exist) and each directory
    made for it are recorded before the write, so a failure part way through
    the set undoes the writes before it and leaves no partial set behind.
    """
    written: list[tuple[Path, str | None]] = []
    made_dirs: list[Path] = []
    try:
        for full_dest, content in pending:
            new_dirs = [parent for parent in full_dest.parents if not parent.exists()]
            full_dest.parent.mkdir(parents=True, exist_ok=True)
            made_dirs.extend(reversed(new_dirs))
            previous = full_dest.read_text(encoding="utf-8") if full_dest.exists() else None
            written.append((full_dest, previous))
            full_dest.write_text(content, encoding="utf-8")
    except OSError as error:
        for path, previous in reversed(written):
            with contextlib.suppress(OSError):
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(previous, encoding="utf-8")
        for directory in reversed(made_dirs):
            with contextlib.suppress(OSError):
                directory.rmdir()
        raise ScaffoldError(f"cannot write the set, nothing was changed: {error}") from error


def run(args: argparse.Namespace) -> int:
    """Stamp, or with --check report drift for, one template set."""
    try:
        return _scaffold(args)
    except ScaffoldError as error:
        print(f"ossemble scaffold: {error}", file=sys.stderr)
        return 1
