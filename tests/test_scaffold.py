"""Tests for the `ossemble scaffold` subcommand."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from scripts.ossemble import floor, scaffold
from tests.conftest import make_test_repo

REPO_ROOT = Path(__file__).resolve().parents[1]


def _this_repos_coverage_floor() -> str:
    """Read this repo's own live fail_under, so the floor can move without drift."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["tool"]["coverage"]["report"]["fail_under"])


def _this_repos_version() -> str:
    """Read this repo's own live version, so a release bump needs no test edit."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    return str(data["project"]["version"])


def _make_args(*, path=".", set_name="boot", variables=None, check=False) -> argparse.Namespace:
    return argparse.Namespace(
        path=path, set_name=set_name, variables=list(variables or []), check=check
    )


def _write_manifest(templates_root: Path, entries: list[dict]) -> None:
    (templates_root / "manifest.json").write_text(json.dumps(entries), encoding="utf-8")


@pytest.fixture
def custom_templates(tmp_path, monkeypatch):
    """Point scaffold at a throwaway templates/ tree instead of the real one."""
    templates_root = tmp_path / "templates"
    templates_root.mkdir()
    monkeypatch.setattr(scaffold, "_TEMPLATES_ROOT", templates_root)
    monkeypatch.setattr(scaffold, "_MANIFEST_PATH", templates_root / "manifest.json")
    return templates_root


def test_add_parser_registers_the_scaffold_subcommand_and_wires_it_to_run() -> None:
    parser = argparse.ArgumentParser(prog="ossemble")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    scaffold.add_parser(subparsers)

    args = parser.parse_args(["scaffold", "--set", "boot"])

    assert args.subcommand == "scaffold"
    assert args.run is scaffold.run
    assert args.set_name == "boot"
    assert args.path == "."
    assert args.variables == []
    assert args.check is False


def test_add_parser_requires_the_set_flag() -> None:
    parser = argparse.ArgumentParser(prog="ossemble")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    scaffold.add_parser(subparsers)

    with pytest.raises(SystemExit):
        parser.parse_args(["scaffold"])


def test_add_parser_accepts_a_path_repeated_vars_and_check(tmp_path) -> None:
    parser = argparse.ArgumentParser(prog="ossemble")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    scaffold.add_parser(subparsers)

    args = parser.parse_args(
        ["scaffold", str(tmp_path), "--set", "boot", "--var", "NAME=widget", "--check"]
    )

    assert args.path == str(tmp_path)
    assert args.variables == ["NAME=widget"]
    assert args.check is True


def test_an_unknown_set_and_the_help_both_list_every_set_name_in_the_manifest(capsys) -> None:
    set_names = sorted({entry["set"] for entry in scaffold._load_manifest()})
    parser = argparse.ArgumentParser(prog="ossemble")
    scaffold.add_parser(parser.add_subparsers(dest="subcommand"))

    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["scaffold", "--set", "nosuch", "."])
    assert exc_info.value.code == 2
    error = capsys.readouterr().err
    with pytest.raises(SystemExit):
        parser.parse_args(["scaffold", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())

    assert "invalid choice: 'nosuch'" in error
    for set_name in set_names:
        assert set_name in error
        assert set_name in help_text


def test_an_unreadable_manifest_leaves_set_unchecked_so_run_can_name_the_cause(
    custom_templates, capsys
) -> None:
    (custom_templates / "manifest.json").write_text("{not json", encoding="utf-8")
    parser = argparse.ArgumentParser(prog="ossemble")
    scaffold.add_parser(parser.add_subparsers(dest="subcommand"))

    args = parser.parse_args(["scaffold", "--set", "anything"])
    exit_code = args.run(args)

    assert exit_code == 1
    assert "manifest is not valid json" in capsys.readouterr().err


def test_run_fails_one_line_on_stderr_when_the_set_name_is_unknown(
    custom_templates, tmp_path, capsys
) -> None:
    _write_manifest(custom_templates, [])

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="ghost"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: no templates in set: ghost\n"


def test_run_fails_one_line_on_stderr_when_a_var_flag_has_no_equals_sign(
    custom_templates, tmp_path, capsys
) -> None:
    _write_manifest(custom_templates, [])

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot", variables=["NAME"]))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: --var must be KEY=VALUE, got: NAME\n"


def test_run_fails_one_line_on_stderr_when_a_var_flag_has_an_empty_key(
    custom_templates, tmp_path, capsys
) -> None:
    _write_manifest(custom_templates, [])

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot", variables=["=widget"]))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: --var must be KEY=VALUE, got: =widget\n"


def test_run_fails_one_line_on_stderr_when_a_needed_var_is_not_supplied(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello {{NAME}}\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": ["NAME"],
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: missing --var for NAME\n"


def test_run_fills_a_missing_var_from_the_entrys_default(custom_templates, tmp_path) -> None:
    (custom_templates / "greeting.txt").write_text("hello {{NAME}}\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": ["NAME"],
                "defaults": {"NAME": "world"},
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    assert exit_code == 0
    assert (tmp_path / "greeting.txt").read_text(encoding="utf-8") == "hello world\n"


def test_run_prefers_a_supplied_var_over_the_entrys_default(custom_templates, tmp_path) -> None:
    (custom_templates / "greeting.txt").write_text("hello {{NAME}}\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": ["NAME"],
                "defaults": {"NAME": "world"},
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(
        _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=widget"])
    )

    assert exit_code == 0
    assert (tmp_path / "greeting.txt").read_text(encoding="utf-8") == "hello widget\n"


def test_run_fails_one_line_on_stderr_when_a_var_with_no_default_is_not_supplied(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello {{NAME}} {{OTHER}}\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": ["NAME", "OTHER"],
                "defaults": {"NAME": "world"},
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: missing --var for OTHER\n"


def test_run_fails_one_line_on_stderr_when_the_manifest_file_is_missing(
    custom_templates, tmp_path, capsys
) -> None:
    # custom_templates creates the templates/ directory but never writes a
    # manifest.json into it, so the file is missing by construction.
    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.startswith("ossemble scaffold: cannot read manifest:")


def test_run_fails_one_line_on_stderr_when_the_manifest_is_not_valid_json(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "manifest.json").write_text("{not json", encoding="utf-8")

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.startswith("ossemble scaffold: manifest is not valid json:")


def test_run_fails_one_line_on_stderr_when_a_template_source_file_is_missing(
    custom_templates, tmp_path, capsys
) -> None:
    _write_manifest(
        custom_templates,
        [
            {
                "src": "missing.txt",
                "dest": "missing.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.startswith("ossemble scaffold: cannot read template missing.txt:")


def test_run_creates_a_new_file_from_a_template_and_renders_its_variable(
    custom_templates, tmp_path
) -> None:
    (custom_templates / "greeting.txt").write_text("hello {{NAME}}\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": ["NAME"],
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(
        _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=widget"])
    )

    assert exit_code == 0
    assert (tmp_path / "greeting.txt").read_text(encoding="utf-8") == "hello widget\n"


def test_run_creates_parent_directories_for_a_nested_destination(
    custom_templates, tmp_path
) -> None:
    (custom_templates / "workflow.yml").write_text("name: ci\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "workflow.yml",
                "dest": ".github/workflows/ci.yml",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    assert exit_code == 0
    assert (tmp_path / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    ) == "name: ci\n"


def test_run_is_idempotent_and_leaves_an_unchanged_file_untouched(
    custom_templates, tmp_path
) -> None:
    (custom_templates / "greeting.txt").write_text("hello {{NAME}}\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": ["NAME"],
                "rules": [],
            }
        ],
    )
    args = _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=widget"])

    first = scaffold.run(args)
    written_at = (tmp_path / "greeting.txt").stat().st_mtime_ns
    second = scaffold.run(args)

    assert first == 0
    assert second == 0
    assert (tmp_path / "greeting.txt").stat().st_mtime_ns == written_at
    assert (tmp_path / "greeting.txt").read_text(encoding="utf-8") == "hello widget\n"


def test_run_upgrades_a_file_from_an_older_known_stamp_of_the_same_destination(
    custom_templates, tmp_path
) -> None:
    (custom_templates / "boot.toml").write_text('stage = "boot"\n', encoding="utf-8")
    (custom_templates / "finish.toml").write_text('stage = "finish"\n', encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {"src": "boot.toml", "dest": "config.toml", "set": "boot", "vars": [], "rules": []},
            {
                "src": "finish.toml",
                "dest": "config.toml",
                "set": "finish",
                "vars": [],
                "rules": [],
            },
        ],
    )

    first = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))
    second = scaffold.run(_make_args(path=str(tmp_path), set_name="finish"))

    assert first == 0
    assert second == 0
    assert (tmp_path / "config.toml").read_text(encoding="utf-8") == 'stage = "finish"\n'


def test_run_ignores_a_sibling_sets_version_when_its_own_var_is_not_supplied(
    custom_templates, tmp_path
) -> None:
    # config.toml has two known stamps: boot (needs NAME, supplied here) and
    # finish (needs OTHER, never supplied in this call). The finish version
    # cannot be rendered, so it is skipped rather than failing the boot
    # stamp; a hand edit is still recognised as drift because it matches
    # neither stamp.
    (custom_templates / "boot.toml").write_text('stage = "{{NAME}}"\n', encoding="utf-8")
    (custom_templates / "finish.toml").write_text('stage = "{{OTHER}}"\n', encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "boot.toml",
                "dest": "config.toml",
                "set": "boot",
                "vars": ["NAME"],
                "rules": [],
            },
            {
                "src": "finish.toml",
                "dest": "config.toml",
                "set": "finish",
                "vars": ["OTHER"],
                "rules": [],
            },
        ],
    )

    exit_code = scaffold.run(
        _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=widget"])
    )

    assert exit_code == 0
    assert (tmp_path / "config.toml").read_text(encoding="utf-8") == 'stage = "widget"\n'


def test_run_refuses_to_overwrite_a_file_that_was_hand_edited(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello there\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )
    (tmp_path / "greeting.txt").write_text("a person wrote this by hand\n", encoding="utf-8")

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "drift: greeting.txt\n"
    assert (tmp_path / "greeting.txt").read_text(
        encoding="utf-8"
    ) == "a person wrote this by hand\n"


def test_run_keeps_a_bumped_action_pin_and_still_refuses_a_hand_edit_beside_it(
    custom_templates, tmp_path, capsys
) -> None:
    pinned = "      - uses: actions/checkout@" + "a" * 40 + " # v1.0.0\n"
    (custom_templates / "ci.yml").write_text("steps:\n" + pinned, encoding="utf-8")
    _write_manifest(
        custom_templates,
        [{"src": "ci.yml", "dest": "ci.yml", "set": "boot", "vars": [], "rules": []}],
    )
    bumped = "steps:\n      - uses: actions/checkout@" + "b" * 40 + " # v2.0.0\n"
    (tmp_path / "ci.yml").write_text(bumped, encoding="utf-8")

    assert scaffold.run(_make_args(path=str(tmp_path), set_name="boot")) == 0
    assert (tmp_path / "ci.yml").read_text(encoding="utf-8") == bumped

    (tmp_path / "ci.yml").write_text(bumped + "# hand edit\n", encoding="utf-8")
    assert scaffold.run(_make_args(path=str(tmp_path), set_name="boot")) == 1
    assert capsys.readouterr().err == "drift: ci.yml\n"


def test_drift_reads_pinned_version_as_placeholder(custom_templates, tmp_path) -> None:
    (custom_templates / "p.toml").write_text(
        'dev = ["pytest==9.2.0"]\nrev: v1.2.3\n', encoding="utf-8"
    )
    _write_manifest(
        custom_templates,
        [{"src": "p.toml", "dest": "p.toml", "set": "boot", "vars": [], "rules": []}],
    )
    bumped = 'dev = ["pytest==9.3.1"]\nrev: v1.4.0\n'
    (tmp_path / "p.toml").write_text(bumped, encoding="utf-8")

    assert scaffold.run(_make_args(path=str(tmp_path), set_name="boot")) == 0
    assert (tmp_path / "p.toml").read_text(encoding="utf-8") == bumped


@pytest.mark.parametrize(
    ("template_rev", "bumped_rev"),
    [
        ('"v1.2.3"', '"v1.4.0"'),
        ("'1.2.3'", "'1.4.0'"),
        ("v1.2.3", "a1" * 20 + "  # frozen: v1.4.0"),
    ],
)
def test_drift_reads_quoted_and_frozen_rev_as_placeholder(
    custom_templates, tmp_path, template_rev, bumped_rev
) -> None:
    bumped = f'dev = ["pytest==9.3.1"]\nrev: {bumped_rev}\n'
    (custom_templates / "p.toml").write_text(
        f'dev = ["pytest==9.2.0"]\nrev: {template_rev}\n', encoding="utf-8"
    )
    _write_manifest(
        custom_templates,
        [{"src": "p.toml", "dest": "p.toml", "set": "boot", "vars": [], "rules": []}],
    )
    (tmp_path / "p.toml").write_text(bumped, encoding="utf-8")

    assert scaffold.run(_make_args(path=str(tmp_path), set_name="boot")) == 0
    assert (tmp_path / "p.toml").read_text(encoding="utf-8") == bumped


def test_check_reads_single_number_rev_and_quoted_uses_as_placeholders(
    custom_templates, tmp_path
) -> None:
    stamped = 'dev = ["pytest==9"]\nrev: v1\nsteps:\n  - uses: "a/b@' + "a" * 40 + '" # v1\n'
    bumped = 'dev = ["pytest==10"]\nrev: v2\nsteps:\n  - uses: "a/b@' + "b" * 40 + '" # v2\n'
    (custom_templates / "p.toml").write_text(stamped, encoding="utf-8")
    _write_manifest(
        custom_templates,
        [{"src": "p.toml", "dest": "p.toml", "set": "boot", "vars": [], "rules": []}],
    )
    (tmp_path / "p.toml").write_text(bumped, encoding="utf-8")
    args = _make_args(path=str(tmp_path), set_name="boot", check=True)

    assert scaffold.run(args) == 0

    (tmp_path / "p.toml").write_text(bumped + "# hand edit\n", encoding="utf-8")
    assert scaffold.run(args) == 1


@pytest.mark.parametrize(
    "edited",
    [
        'dev = ["pytest==9.3.1", "extra"]\nrev: v1.4.0\n',
        'dev = ["pytest==9.3.1"]\nrev: v1.4.0\nx\n',
    ],
)
def test_drift_still_fires_on_a_non_pin_edit_next_to_a_pin(
    custom_templates, tmp_path, edited, capsys
) -> None:
    (custom_templates / "p.toml").write_text(
        'dev = ["pytest==9.2.0"]\nrev: v1.2.3\n', encoding="utf-8"
    )
    _write_manifest(
        custom_templates,
        [{"src": "p.toml", "dest": "p.toml", "set": "boot", "vars": [], "rules": []}],
    )
    (tmp_path / "p.toml").write_text(edited, encoding="utf-8")

    assert scaffold.run(_make_args(path=str(tmp_path), set_name="boot")) == 1
    assert capsys.readouterr().err == "drift: p.toml\n"
    assert (tmp_path / "p.toml").read_text(encoding="utf-8") == edited


def test_the_boot_gitignore_tracks_the_state_file_and_ignores_the_rest_of_its_folder(
    tmp_path,
) -> None:
    boot = _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=widget"])
    assert scaffold.run(boot) == 0
    make_test_repo(tmp_path)
    (tmp_path / ".ossemble").mkdir()
    (tmp_path / ".ossemble" / "state.json").write_text("{}\n", encoding="utf-8")
    (tmp_path / ".ossemble" / "scratch.tmp").write_text("scratch\n", encoding="utf-8")

    status = subprocess.run(
        ["git", "-C", str(tmp_path), "status", "--porcelain", "-uall", "--", ".ossemble"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    assert status.splitlines() == ["?? .ossemble/state.json"]


def test_run_with_check_reports_pending_creates_and_writes_nothing(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot", check=True))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == "create: greeting.txt\n"
    assert not (tmp_path / "greeting.txt").exists()


def test_run_with_check_reports_an_upgrade_without_writing_it(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "boot.toml").write_text('stage = "boot"\n', encoding="utf-8")
    (custom_templates / "finish.toml").write_text('stage = "finish"\n', encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {"src": "boot.toml", "dest": "config.toml", "set": "boot", "vars": [], "rules": []},
            {
                "src": "finish.toml",
                "dest": "config.toml",
                "set": "finish",
                "vars": [],
                "rules": [],
            },
        ],
    )
    scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="finish", check=True))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == "update: config.toml\n"
    assert (tmp_path / "config.toml").read_text(encoding="utf-8") == 'stage = "boot"\n'


def test_run_with_check_reports_drift_on_stderr_and_writes_nothing(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello there\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )
    (tmp_path / "greeting.txt").write_text("a person wrote this by hand\n", encoding="utf-8")

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot", check=True))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "drift: greeting.txt\n"
    assert (tmp_path / "greeting.txt").read_text(
        encoding="utf-8"
    ) == "a person wrote this by hand\n"


def test_run_with_check_on_an_already_stamped_tree_reports_nothing_and_exits_zero(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )
    scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot", check=True))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == ""
    assert captured.err == ""


def test_run_refuses_to_follow_a_symlinked_target_path(custom_templates, tmp_path, capsys) -> None:
    (custom_templates / "greeting.txt").write_text("hello\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)

    exit_code = scaffold.run(_make_args(path=str(link), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: refusing to follow a symlink as the target path\n"
    assert list(real_dir.iterdir()) == []


def test_run_refuses_to_write_through_a_symlinked_destination(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "greeting.txt").write_text("hello\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "greeting.txt",
                "dest": "greeting.txt",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )
    elsewhere = tmp_path.parent / "elsewhere.txt"
    elsewhere.write_text("not the template's business\n", encoding="utf-8")
    (tmp_path / "greeting.txt").symlink_to(elsewhere)

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble scaffold: refuses to write through a symlink: greeting.txt\n"
    assert elsewhere.read_text(encoding="utf-8") == "not the template's business\n"


def test_run_refuses_to_write_through_a_symlinked_parent_directory(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "workflow.yml").write_text("name: ci\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {
                "src": "workflow.yml",
                "dest": "workflows/ci.yml",
                "set": "boot",
                "vars": [],
                "rules": [],
            }
        ],
    )
    elsewhere = tmp_path.parent / "elsewhere_dir"
    elsewhere.mkdir()
    (tmp_path / "workflows").symlink_to(elsewhere)

    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="boot"))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert (
        captured.err == "ossemble scaffold: refuses to write through a symlink: workflows/ci.yml\n"
    )
    assert list(elsewhere.iterdir()) == []


class TestRealTemplatesMatchThisRepo:
    """The templates/ directory this builder owns, stamped against this repo's own stage.

    The stage is read from the achieved coverage floor, never assumed: a
    floor of 100 means this repo is at the finish stage, so pyproject.toml,
    ci.yml and the pre-commit config now come from the finish set (ty is a
    default, finish-stage pick for a Python repo, TST-008), while the boot
    files finish never replaces (gitignore, dependabot, the pull request
    template) still come from boot.
    """

    BOOT_ONLY_DESTS = (
        ".gitignore",
        ".github/dependabot.yml",
        ".github/pull_request_template.md",
    )
    FINISH_REPLACED_DESTS = (
        "pyproject.toml",
        ".github/workflows/ci.yml",
        ".pre-commit-config.yaml",
    )

    # A Dependabot bump moves a pin in the live file only, so the drift
    # check reads pins as placeholders through scaffold's own rule.

    # This repository's own ci.yml carries one extra block, the self-audit
    # steps, which no stamped repository has (they lack scripts/ossemble).
    # Its markers let the drift check set it aside; any other edit still drifts.
    @staticmethod
    def _without_self_audit(text: str) -> str:
        return re.sub(
            r"      # self-audit:begin.*?      # self-audit:end\n\n", "", text, flags=re.DOTALL
        )

    def _drifted(self, stamped_root: Path, live_root: Path) -> list[str]:
        def read(root: Path, dest: str) -> str:
            text = (root / dest).read_text(encoding="utf-8")
            return scaffold._without_pins(self._without_self_audit(text))

        return [
            dest
            for dest in self.BOOT_ONLY_DESTS + self.FINISH_REPLACED_DESTS
            if read(stamped_root, dest) != read(live_root, dest)
        ]

    def _stamp_this_repos_stage(self, root: Path) -> None:
        floor = _this_repos_coverage_floor()
        version = _this_repos_version()
        variables = ["NAME=ossemble", f"VERSION={version}"]

        boot_exit = scaffold.run(
            _make_args(
                path=str(root),
                set_name="boot",
                variables=[*variables, f"COVERAGE_FLOOR={floor}"],
            )
        )
        assert boot_exit == 0

        at_finish_stage = floor == "100"
        if at_finish_stage:
            # The finish stamp still needs COVERAGE_FLOOR so the current,
            # boot-stamped disk content is recognised as a known prior
            # stamp rather than reported as drift; finish's own template
            # ignores the variable, since it has no {{COVERAGE_FLOOR}}.
            finish_exit = scaffold.run(
                _make_args(
                    path=str(root),
                    set_name="finish",
                    variables=[*variables, f"COVERAGE_FLOOR={floor}"],
                )
            )
            assert finish_exit == 0

    def _live_copy(self, root: Path) -> Path:
        for dest in self.BOOT_ONLY_DESTS + self.FINISH_REPLACED_DESTS:
            (root / dest).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO_ROOT / dest, root / dest)
        return root

    def test_scaffold_reproduces_this_repos_own_gate_files_but_for_pins(self, tmp_path) -> None:
        self._stamp_this_repos_stage(tmp_path)

        assert self._drifted(tmp_path, REPO_ROOT) == []

    def test_a_dependabot_bump_of_one_action_pin_in_github_only_is_not_drift(
        self, tmp_path
    ) -> None:
        stamped = tmp_path / "stamped"
        stamped.mkdir()
        self._stamp_this_repos_stage(stamped)
        live = self._live_copy(tmp_path / "live")
        ci = live / ".github" / "workflows" / "ci.yml"
        text = ci.read_text(encoding="utf-8")
        bumped = re.sub(
            r"actions/checkout@[0-9a-f]{40} # \S+",
            "actions/checkout@" + "f" * 40 + " # v99.0.0",
            text,
        )
        assert bumped != text
        ci.write_text(bumped, encoding="utf-8")

        assert self._drifted(stamped, live) == []

    def test_a_change_beside_the_pins_is_still_drift(self, tmp_path) -> None:
        stamped = tmp_path / "stamped"
        stamped.mkdir()
        self._stamp_this_repos_stage(stamped)
        live = self._live_copy(tmp_path / "live")
        ci = live / ".github" / "workflows" / "ci.yml"
        ci.write_text(ci.read_text(encoding="utf-8") + "# hand edit\n", encoding="utf-8")

        assert self._drifted(stamped, live) == [".github/workflows/ci.yml"]

    def test_scaffold_boot_is_idempotent_on_this_repos_own_variables(self, tmp_path) -> None:
        args = _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=ossemble"])

        first = scaffold.run(args)
        second = scaffold.run(args)

        assert first == 0
        assert second == 0

    def test_scaffold_finish_upgrades_pyproject_toml_to_full_coverage_and_lint(
        self, tmp_path
    ) -> None:
        variables = ["NAME=ossemble"]
        scaffold.run(_make_args(path=str(tmp_path), set_name="boot", variables=variables))

        exit_code = scaffold.run(
            _make_args(path=str(tmp_path), set_name="finish", variables=variables)
        )

        assert exit_code == 0
        rendered = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
        assert "fail_under = 100" in rendered
        assert 'select = ["ALL"]' in rendered


def _jobs(workflow_text: str) -> dict[str, str]:
    """Split a workflow's jobs block into each job's own text, keyed by job id."""
    jobs_block = workflow_text.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", jobs_block)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


CI_FILES = (".github/workflows/ci.yml", "templates/finish/.github/workflows/ci.yml")
PRECOMMIT_FILES = (".pre-commit-config.yaml", "templates/finish/.pre-commit-config.yaml")
PYPROJECT_FILES = ("pyproject.toml", "templates/finish/pyproject.toml")


class TestFinishGateShape:
    """The finish-stage gate this repo runs and stamps: fast, parallel, no second patch gate."""

    @pytest.mark.parametrize("path", CI_FILES)
    def test_pinact_and_the_gitleaks_history_scan_run_outside_the_hooks_job(self, path) -> None:
        jobs = _jobs((REPO_ROOT / path).read_text(encoding="utf-8"))
        hooks = [job for job, text in jobs.items() if "pre-commit run" in text]
        scans = [job for job, text in jobs.items() if "gitleaks/gitleaks-action@" in text]
        pins = [job for job, text in jobs.items() if "suzuki-shunsuke/pinact-action@" in text]

        assert len(hooks) == 1
        assert scans
        assert pins
        assert hooks[0] not in scans + pins

    @pytest.mark.parametrize("path", CI_FILES + PYPROJECT_FILES)
    def test_no_diff_cover_in_the_finish_gate(self, path) -> None:
        assert "diff-cover" not in (REPO_ROOT / path).read_text(encoding="utf-8")

    @pytest.mark.parametrize("path", CI_FILES)
    def test_workflows_install_uv_from_pypi_at_an_exact_version(self, path) -> None:
        text = (REPO_ROOT / path).read_text(encoding="utf-8")

        assert "setup-uv" not in text
        assert re.search(r'pipx install "uv==\d+\.\d+\.\d+"', text)

    @pytest.mark.parametrize("path", PRECOMMIT_FILES)
    def test_ruff_runs_as_a_local_hook_from_the_dev_group(self, path) -> None:
        text = (REPO_ROOT / path).read_text(encoding="utf-8")

        assert "ruff-pre-commit" not in text
        assert "entry: uv run ruff check --fix" in text
        assert "entry: uv run ruff format" in text

    @pytest.mark.parametrize("path", PYPROJECT_FILES)
    def test_ruff_is_pinned_in_the_dev_group(self, path) -> None:
        assert re.search(r'"ruff==\d+\.\d+\.\d+"', (REPO_ROOT / path).read_text("utf-8"))

    @pytest.mark.parametrize("path", PRECOMMIT_FILES)
    def test_the_pre_commit_config_runs_pytest_on_pre_push(self, path) -> None:
        text = (REPO_ROOT / path).read_text(encoding="utf-8")
        hook = text.split("- id: pytest\n", 1)[1].split("\n\n", 1)[0]

        assert "default_install_hook_types: [pre-commit, pre-push]" in text
        assert "entry: uv run pytest" in hook
        assert "stages: [pre-push]" in hook

    @pytest.mark.parametrize(
        ("path", "job", "runs"),
        [
            (".github/workflows/ci.yml", "scans", "python3 scripts/ossemble audit"),
            (".github/workflows/consumers.yml", "consumers", "python3 tests/eval/consumers.py"),
        ],
    )
    def test_workflows_install_zizmor_at_the_pin_they_read_from_the_pre_commit_config(
        self, path, job, runs
    ) -> None:
        precommit = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        pin = re.search(r"zizmor-pre-commit\n    rev: v(\S+)", precommit)
        assert pin is not None
        steps = _jobs((REPO_ROOT / path).read_text(encoding="utf-8"))[job]
        read = re.search(r"(?m)^ +(version=.*\.pre-commit-config\.yaml\)\")$", steps)
        assert read is not None

        shell = subprocess.run(
            ["bash", "-c", f'{read.group(1)}\nprintf %s "$version"'],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )

        assert shell.stdout == pin.group(1)
        assert steps.index('pipx install "zizmor==$version"') < steps.index(runs)

    def test_the_self_audit_runs_inside_ci_and_has_no_workflow_of_its_own(self) -> None:
        assert not (REPO_ROOT / ".github/workflows/self-audit.yml").exists()
        ci = (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        gate = _jobs(ci)["ci"]
        assert "scans" in gate.split("needs:", 1)[1].split("\n", 1)[0]
        assert "python3 scripts/ossemble audit" in _jobs(ci)["scans"]

    def test_the_zizmor_version_lives_only_in_the_pre_commit_config(self) -> None:
        workflows = (REPO_ROOT / ".github/workflows").glob("*.yml")
        pinned = [w.name for w in workflows if re.search(r"zizmor==\d", w.read_text("utf-8"))]
        assert pinned == []

    def test_dependabot_bumps_the_pre_commit_hooks(self) -> None:
        dependabot = (REPO_ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
        assert '- package-ecosystem: "pre-commit"\n    directory: "/"\n' in dependabot


class TestNewOptionalSetsStampIdempotentlyAndPassCheck:
    """dependency-review and agents-md: each manifest entry stamps cleanly.

    Each is idempotent, and reports nothing pending under --check once
    stamped.
    """

    NEW_SETS = ("dependency-review", "agents-md")

    @pytest.mark.parametrize("set_name", NEW_SETS)
    def test_stamping_the_set_succeeds_and_stamping_again_changes_nothing(
        self, set_name, tmp_path
    ) -> None:
        args = _make_args(path=str(tmp_path), set_name=set_name, variables=["NAME=widget"])

        first = scaffold.run(args)
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        second = scaffold.run(args)
        after = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}

        assert first == 0
        assert second == 0
        assert before == after

    @pytest.mark.parametrize("set_name", NEW_SETS)
    def test_check_reports_nothing_pending_once_the_set_is_already_stamped(
        self, set_name, tmp_path, capsys
    ) -> None:
        variables = ["NAME=widget"]
        scaffold.run(_make_args(path=str(tmp_path), set_name=set_name, variables=variables))

        exit_code = scaffold.run(
            _make_args(path=str(tmp_path), set_name=set_name, variables=variables, check=True)
        )

        captured = capsys.readouterr()
        assert exit_code == 0
        assert captured.out == ""
        assert captured.err == ""

    def test_dependency_review_workflow_is_a_pinned_pull_request_only_gate(self, tmp_path) -> None:
        exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="dependency-review"))

        assert exit_code == 0
        rendered = (tmp_path / ".github" / "workflows" / "dependency-review.yml").read_text(
            encoding="utf-8"
        )
        assert "pull_request" in rendered
        assert "permissions: {}" in rendered
        assert "contents: read" in rendered
        assert "persist-credentials: false" in rendered
        assert (
            "actions/dependency-review-action@a1d282b36b6f3519aa1f3fc636f609c47dddb294 # v5.0.0"
            in rendered
        )
        assert "fail-on-severity: high" in rendered
        assert "comment-summary-in-pr: on-failure" in rendered
        assert "cancel-in-progress: true" in rendered

    def test_agents_md_renders_name_and_claude_md_is_a_one_line_pointer(self, tmp_path) -> None:
        exit_code = scaffold.run(
            _make_args(path=str(tmp_path), set_name="agents-md", variables=["NAME=widget"])
        )

        assert exit_code == 0
        agents = (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
        claude = (tmp_path / "CLAUDE.md").read_text(encoding="utf-8")
        assert "widget" in agents
        assert "CONTRIBUTING.md" in agents
        assert claude == "Read AGENTS.md; it is the one agent-instructions file for this repo.\n"


class TestExamplesMinimalRebuildsByteForByte:
    """examples/minimal/ is boot, stamped once and committed; scaffold must reproduce it."""

    EXAMPLE_ROOT = REPO_ROOT / "examples" / "minimal"
    EXAMPLE_DESTS = (
        "pyproject.toml",
        ".pre-commit-config.yaml",
        ".gitignore",
        ".github/workflows/ci.yml",
        ".github/dependabot.yml",
        ".github/pull_request_template.md",
    )

    def test_stamping_boot_with_name_minimal_reproduces_the_committed_example(
        self, tmp_path
    ) -> None:
        exit_code = scaffold.run(
            _make_args(path=str(tmp_path), set_name="boot", variables=["NAME=minimal"])
        )

        assert exit_code == 0
        for dest in self.EXAMPLE_DESTS:
            rebuilt = (tmp_path / dest).read_bytes()
            committed = (self.EXAMPLE_ROOT / dest).read_bytes()
            assert rebuilt == committed, f"examples/minimal/{dest} is not a byte-for-byte rebuild"

    def test_the_committed_example_has_no_extra_files(self) -> None:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "examples/minimal"],
            capture_output=True,
            text=True,
            check=True,
        )
        tracked = {
            line.removeprefix("examples/minimal/") for line in result.stdout.splitlines() if line
        }
        assert tracked == set(self.EXAMPLE_DESTS)


def _snapshot(root: Path) -> dict[str, bytes | str]:
    """Map every path under root to its bytes, or to its link target for a symlink."""
    snapshot: dict[str, bytes | str] = {}
    for path in sorted(root.rglob("*")):
        key = str(path.relative_to(root))
        if path.is_symlink():
            snapshot[key] = str(path.readlink())
        elif path.is_file():
            snapshot[key] = path.read_bytes()
    return snapshot


class TestFinishStampWritesAllOrNothing:
    """The tighten step's finish stamp writes every file or none, never half the set."""

    def _boot_then_raise_floor(self, root: Path, raised: int) -> None:
        boot_exit = scaffold.run(
            _make_args(
                path=str(root),
                set_name="boot",
                variables=["NAME=widget", "COVERAGE_FLOOR=70"],
            )
        )
        assert boot_exit == 0
        assert floor._raise_fail_under(root / "pyproject.toml", raised) is not None

    def test_finish_without_name_exits_nonzero_and_writes_nothing(self, tmp_path) -> None:
        exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name="finish"))

        assert exit_code == 1
        assert list(tmp_path.iterdir()) == []

    def test_finish_over_a_raised_floor_without_its_coverage_floor_writes_nothing(
        self, tmp_path
    ) -> None:
        self._boot_then_raise_floor(tmp_path, 85)
        before = _snapshot(tmp_path)

        exit_code = scaffold.run(
            _make_args(path=str(tmp_path), set_name="finish", variables=["NAME=widget"])
        )

        assert exit_code == 1
        assert _snapshot(tmp_path) == before

    def test_finish_with_one_destination_behind_a_symlink_writes_nothing(self, tmp_path) -> None:
        elsewhere = tmp_path.parent / "elsewhere.toml"
        elsewhere.write_text("not the template's business\n", encoding="utf-8")
        (tmp_path / "pyproject.toml").symlink_to(elsewhere)
        before = _snapshot(tmp_path)

        exit_code = scaffold.run(
            _make_args(path=str(tmp_path), set_name="finish", variables=["NAME=widget"])
        )

        assert exit_code == 1
        assert _snapshot(tmp_path) == before
        assert elsewhere.read_text(encoding="utf-8") == "not the template's business\n"

    def test_finish_over_a_raised_floor_with_its_coverage_floor_stamps_the_whole_set(
        self, tmp_path
    ) -> None:
        self._boot_then_raise_floor(tmp_path, 85)

        exit_code = scaffold.run(
            _make_args(
                path=str(tmp_path),
                set_name="finish",
                variables=["NAME=widget", "COVERAGE_FLOOR=85"],
            )
        )

        assert exit_code == 0
        data = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
        assert data["tool"]["coverage"]["report"]["fail_under"] == 100

    def test_finish_over_a_boot_stamp_with_a_bumped_action_pin_stamps_the_whole_set(
        self, tmp_path
    ) -> None:
        self._boot_then_raise_floor(tmp_path, 70)
        ci = tmp_path / ".github" / "workflows" / "ci.yml"
        text = ci.read_text(encoding="utf-8")
        bumped = re.sub(
            r"actions/checkout@[0-9a-f]{40} # \S+",
            "actions/checkout@" + "f" * 40 + " # v99.0.0",
            text,
        )
        assert bumped != text
        ci.write_text(bumped, encoding="utf-8")

        exit_code = scaffold.run(
            _make_args(
                path=str(tmp_path),
                set_name="finish",
                variables=["NAME=widget", "COVERAGE_FLOOR=70"],
            )
        )

        assert exit_code == 0
        assert "codecov/codecov-action@" in ci.read_text(encoding="utf-8")

    def test_the_build_runbook_tighten_step_passes_name_and_coverage_floor(self) -> None:
        runbook = (REPO_ROOT / "references" / "build-runbook.md").read_text(encoding="utf-8")
        finish_lines = [line for line in runbook.splitlines() if "scaffold --set finish" in line]

        assert finish_lines
        for line in finish_lines:
            assert "--var NAME=<name>" in line
            assert "--var COVERAGE_FLOOR=" in line


def test_run_fails_one_line_and_writes_nothing_when_a_destination_cannot_be_read(
    custom_templates, tmp_path, capsys
) -> None:
    (custom_templates / "a.txt").write_text("a\n", encoding="utf-8")
    _write_manifest(
        custom_templates,
        [{"src": "a.txt", "dest": "a.txt", "set": "boot", "vars": [], "rules": []}],
    )
    (tmp_path / "a.txt").mkdir()

    exit_code = scaffold.run(_make_args(path=str(tmp_path)))

    assert exit_code == 1
    assert capsys.readouterr().err.startswith("ossemble scaffold: cannot read a.txt: ")
    assert (tmp_path / "a.txt").is_dir()


def test_run_fails_one_line_and_leaves_no_partial_set_when_a_write_fails(
    custom_templates, tmp_path, monkeypatch, capsys
) -> None:
    """A set of an upgrade, a new file in a new directory and a file whose write fails."""
    for src, text in (("old.txt", "old\n"), ("new.txt", "new\n"), ("b.txt", "b\n")):
        (custom_templates / src).write_text(text, encoding="utf-8")
    _write_manifest(
        custom_templates,
        [
            {"src": "old.txt", "dest": "a.txt", "set": "early", "vars": [], "rules": []},
            {"src": "new.txt", "dest": "a.txt", "set": "boot", "vars": [], "rules": []},
            {"src": "b.txt", "dest": "deep/er/b.txt", "set": "boot", "vars": [], "rules": []},
            {"src": "b.txt", "dest": "z.txt", "set": "boot", "vars": [], "rules": []},
        ],
    )
    target = tmp_path / "target"
    target.mkdir()
    (target / "a.txt").write_text("old\n", encoding="utf-8")
    real_write_text = Path.write_text

    def write_text(path, *args, **kwargs):
        if path.name == "z.txt":
            raise PermissionError(13, "Permission denied", str(path))
        return real_write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", write_text)

    exit_code = scaffold.run(_make_args(path=str(target)))

    err = capsys.readouterr().err
    assert exit_code == 1
    assert err.startswith("ossemble scaffold: cannot write the set, nothing was changed: ")
    assert err.count("\n") == 1
    assert sorted(path.name for path in target.iterdir()) == ["a.txt"]
    assert (target / "a.txt").read_text(encoding="utf-8") == "old\n"
