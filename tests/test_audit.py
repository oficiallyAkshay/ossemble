"""Tests for the `ossemble audit` subcommand.

Each probe gets one repo where the rule holds and one where it does not.
Filesystem probes are called directly against a small temp-dir repo;
`gh api` probes are called against a `facts` dict built by hand, since
`audit._gh_api` is the only network-shaped call and tests never touch it.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

import pytest

from scripts.ossemble import audit, resume

BASE_FACTS = {
    "has_workflows": False,
    "language": None,
    "shape": None,
    "public": None,
    "stage": "build",
    "repo_settings": None,
    "ruleset": None,
    "automated_security_fixes": None,
}


def facts(**overrides) -> dict:
    return {**BASE_FACTS, **overrides}


def write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def workflow(root: Path, content: str, name: str = "ci.yml") -> Path:
    return write(root, f".github/workflows/{name}", content)


def stub_rules(monkeypatch, tmp_path: Path, rules: list[dict]) -> Path:
    """Point `audit` at a rules.json of our own instead of ossemble's real one.

    The stub lives outside the target repo, under a directory named for
    the target so several stubs in one test never collide.
    """
    rules_path = write(tmp_path.parent, f"{tmp_path.name}-rules/rules.json", json.dumps(rules))
    monkeypatch.setattr(audit, "rules_path", lambda: rules_path)
    return rules_path


def init_git_repo(
    root: Path, author_email: str = "154273+octocat@users.noreply.github.com"
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", author_email], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "octocat"], cwd=root, check=True)
    write(root, "README.md", "# repo\n")
    subprocess.run(["git", "add", "README.md"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add the README"], cwd=root, check=True)


# --------------------------------------------------------- add_parser / run


def test_add_parser_registers_the_audit_subcommand_and_wires_it_to_run() -> None:
    parser = argparse.ArgumentParser(prog="ossemble")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    audit.add_parser(subparsers)

    args = parser.parse_args(["audit"])

    assert args.subcommand == "audit"
    assert args.run is audit.run
    assert args.path == "."
    assert args.as_json is False
    assert args.api is False


def test_run_returns_one_and_prints_one_line_when_the_path_is_not_a_directory(capsys) -> None:
    exit_code = audit.run(argparse.Namespace(path="/no/such/path", as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err.strip() == "ossemble audit: /no/such/path is not a directory"


def test_run_refuses_to_follow_a_symlink_as_the_target_path(tmp_path, capsys) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)

    exit_code = audit.run(argparse.Namespace(path=str(link), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "symlink" in captured.err


def test_run_returns_one_when_rules_json_is_missing(tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(audit, "rules_path", lambda: tmp_path / "missing" / "rules.json")

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "no rules/rules.json" in captured.err


def test_run_returns_one_when_rules_json_is_not_valid_json(tmp_path, capsys, monkeypatch) -> None:
    bad_rules = write(tmp_path.parent, f"{tmp_path.name}-rules/rules.json", "not json")
    monkeypatch.setattr(audit, "rules_path", lambda: bad_rules)

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "cannot read rules/rules.json" in captured.err


def test_run_returns_one_and_names_the_rule_when_a_probe_is_unknown(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(
        monkeypatch,
        tmp_path,
        [
            {
                "id": "ZZ-001",
                "text": "made up",
                "basis": "test",
                "category": "made up",
                "kind": "default",
                "stage": "build",
                "check": "audit",
                "probe": "nonexistent_probe",
            }
        ],
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "ZZ-001" in captured.err
    assert "nonexistent_probe" in captured.err


def test_run_returns_one_and_names_the_rule_when_a_required_field_is_missing(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(kind=None)])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "STR-001" in captured.err
    assert "kind" in captured.err


def test_run_names_a_rule_by_its_position_when_even_its_id_is_missing(
    tmp_path, capsys, monkeypatch
) -> None:
    broken = _rule()
    del broken["id"]
    stub_rules(monkeypatch, tmp_path, [broken])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "#0" in captured.err
    assert "'id'" in captured.err


def test_run_returns_one_when_a_rules_text_field_is_an_empty_string(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(text="")])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "'text'" in captured.err


def test_run_returns_one_when_a_rules_stage_is_not_build_or_finish(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(stage="someday")])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "'stage'" in captured.err


def test_run_returns_one_when_a_rules_check_is_not_a_known_value(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(check="vibes")])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "'check'" in captured.err


def test_run_returns_one_when_an_audit_rule_names_no_probe(tmp_path, capsys, monkeypatch) -> None:
    broken = _rule()
    del broken["probe"]
    stub_rules(monkeypatch, tmp_path, [broken])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "'probe'" in captured.err


def test_run_scores_a_judgment_rule_with_no_probe_without_a_traceback(
    tmp_path, capsys, monkeypatch
) -> None:
    """A `check: judgment` rule needs no probe and never reaches the probe check."""
    stub_rules(
        monkeypatch,
        tmp_path,
        [
            {
                "id": "REV-001",
                "text": "a human reviews this",
                "basis": "test",
                "category": "review",
                "kind": "recommendation",
                "stage": "build",
                "check": "judgment",
            }
        ],
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    assert exit_code == 0
    assert capsys.readouterr().out == "0 gaps from 0 rules checked at the build stage\n"


def test_run_turns_a_probes_os_error_into_a_gap_row_instead_of_a_traceback(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(
        monkeypatch, tmp_path, [_rule(id="STR-001", probe="stdlib_only_runtime_dependencies")]
    )

    def failing_probe(root, facts):
        raise OSError("permission denied")

    monkeypatch.setitem(audit.PROBES, "stdlib_only_runtime_dependencies", failing_probe)

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "the probe could not read the repo" in captured.out


def _rule(**overrides) -> dict:
    rule = {
        "id": "STR-001",
        "text": "stdlib only",
        "basis": "test",
        "category": "structure and leanness",
        "kind": "default",
        "stage": "build",
        "check": "audit",
        "probe": "stdlib_only_runtime_dependencies",
    }
    rule.update(overrides)
    return rule


def test_run_prints_a_gap_row_and_returns_one_when_a_default_rule_fails(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule()])
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out.splitlines() == [
        "Gaps from build-stage rules",
        "  ID       FILE            MESSAGE",
        "  STR-001  pyproject.toml  [project] dependencies is not empty: ['requests']",
        "1 gap from 1 rule checked at the build stage",
    ]


def test_run_prints_one_summary_line_and_returns_zero_when_every_rule_passes(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule()])
    write(tmp_path, "pyproject.toml", "[project]\ndependencies = []\n")

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "0 gaps from 1 rule checked at the build stage\n"


def test_run_ends_an_empty_folder_with_the_summary_line_under_the_real_rules(
    tmp_path, capsys
) -> None:
    """The shipped rules always check some rule, so an empty folder gets the summary line."""
    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    last_line = capsys.readouterr().out.splitlines()[-1]
    assert exit_code == 1
    assert re.fullmatch(
        r"[1-9]\d* gaps? from [1-9]\d* rules? checked at the build stage", last_line
    )


def test_run_ends_with_the_summary_line_when_no_rule_fits_the_repo(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(when={"language": "python"})])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "0 gaps from 0 rules checked at the build stage\n"


def test_run_json_prints_an_empty_list_and_no_summary_when_no_rule_applies(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(when={"language": "python"})])

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(captured.out) == []


def test_run_json_prints_a_sorted_list_of_gap_objects(tmp_path, capsys, monkeypatch) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule()])
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    rows = json.loads(captured.out)
    assert rows == [
        {
            "id": "STR-001",
            "kind": "default",
            "stage": "build",
            "file": "pyproject.toml",
            "message": "[project] dependencies is not empty: ['requests']",
        }
    ]


def test_run_prints_a_failing_recommendation_under_its_own_heading_without_changing_the_exit_code(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(id="DST-777", kind="recommendation")])
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    lines = captured.out.strip().splitlines()
    assert lines[0] == "Recommendations from build-stage rules"
    assert lines[2].startswith("  DST-777  pyproject.toml  ")
    assert lines[-1] == "0 gaps from 1 rule checked at the build stage"


def test_run_heading_names_the_rule_stage_and_summary_names_the_run_stage(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule()])
    write(
        tmp_path,
        "pyproject.toml",
        '[project]\ndependencies = ["requests"]\n\n[tool.coverage.report]\nfail_under = 100\n',
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 1
    assert lines[0] == "Gaps from build-stage rules"
    assert lines[-1] == "1 gap from 1 rule checked at the finish stage"
    assert not any("build stage" in line for line in lines)


def test_run_skips_a_rule_whose_when_condition_is_not_met(tmp_path, capsys, monkeypatch) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(when={"has_workflows": True})])
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "0 gaps from 0 rules checked at the build stage\n"


def test_run_skips_a_finish_stage_rule_while_the_repo_is_still_at_the_build_stage(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(stage="finish")])
    write(
        tmp_path,
        "pyproject.toml",
        '[project]\ndependencies = ["requests"]\n\n[tool.coverage.report]\nfail_under = 70\n',
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "0 gaps from 0 rules checked at the build stage\n"


def test_run_evaluates_a_finish_stage_rule_once_the_coverage_floor_reaches_100(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule(stage="finish")])
    write(
        tmp_path,
        "pyproject.toml",
        '[project]\ndependencies = ["requests"]\n\n[tool.coverage.report]\nfail_under = 100\n',
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    assert exit_code == 1


def test_run_skips_an_api_rule_when_the_api_flag_is_not_given(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(
        monkeypatch, tmp_path, [_rule(check="api", probe="auto_merge_and_delete_branch_enabled")]
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out == "0 gaps from 0 rules checked at the build stage\n"


def test_run_evaluates_an_api_rule_when_the_api_flag_is_given(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(
        monkeypatch, tmp_path, [_rule(check="api", probe="auto_merge_and_delete_branch_enabled")]
    )
    monkeypatch.setattr(audit, "_remote_owner_repo", lambda root: "octocat/repo")
    monkeypatch.setattr(
        audit,
        "_gh_api",
        lambda path: (
            {"allow_auto_merge": False}
            if path.startswith("repos/") and "rulesets" not in path
            else []
        ),
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=True))

    assert exit_code == 1


def _stub_unverified_probe(_root, facts):
    """An api probe that cannot reach a verdict: it records itself unverified."""
    facts.setdefault("unverified_probes", set()).add("stub_unverified_probe")


def test_run_json_with_api_nests_gaps_and_names_an_unverified_rule_id(
    tmp_path, capsys, monkeypatch
) -> None:
    """A probe that records itself unverified never becomes a gap row; `--api --json` names it."""
    stub_rules(
        monkeypatch,
        tmp_path,
        [_rule(id="CI-099", check="api", probe="stub_unverified_probe")],
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )
    monkeypatch.setitem(audit.PROBES, "stub_unverified_probe", _stub_unverified_probe)

    def fake_gh_api(path):
        raise RuntimeError("gh: not authenticated")

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=True))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(captured.out) == {"gaps": [], "unverified": ["CI-099"]}


def test_run_json_without_api_stays_a_plain_list_even_with_a_stubbed_api_rule(
    tmp_path, capsys, monkeypatch
) -> None:
    """`--json` alone never nests: an api-check rule cannot run, so nothing is ever unverified."""
    stub_rules(
        monkeypatch,
        tmp_path,
        [_rule(id="CI-099", check="api", probe="stub_unverified_probe")],
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(captured.out) == []


def test_run_prints_an_unverified_line_in_text_mode(tmp_path, capsys, monkeypatch) -> None:
    stub_rules(
        monkeypatch,
        tmp_path,
        [_rule(id="CI-099", check="api", probe="stub_unverified_probe")],
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )
    monkeypatch.setitem(audit.PROBES, "stub_unverified_probe", _stub_unverified_probe)
    monkeypatch.setattr(
        audit, "_gh_api", lambda path: (_ for _ in ()).throw(RuntimeError("gh: not authenticated"))
    )

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=True))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.splitlines() == [
        "Unverified: CI-099",
        "0 gaps from 0 rules checked at the build stage; 1 unverified",
    ]


def test_gaps_never_includes_an_unverified_probes_marker(tmp_path, monkeypatch) -> None:
    """The public `gaps()` helper (used by `resume`) only ever returns gap rows."""
    stub_rules(
        monkeypatch,
        tmp_path,
        [_rule(id="CI-099", check="api", probe="stub_unverified_probe")],
    )
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )
    monkeypatch.setitem(audit.PROBES, "stub_unverified_probe", _stub_unverified_probe)
    monkeypatch.setattr(
        audit, "_gh_api", lambda path: (_ for _ in ()).throw(RuntimeError("gh: not authenticated"))
    )

    rows = audit.gaps(tmp_path, use_api=True)

    assert rows == []


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("HTTP 403: Forbidden"),
        subprocess.TimeoutExpired(["gh", "api"], 30),
    ],
    ids=["refused", "timed-out"],
)
def test_run_with_api_lists_every_api_rule_as_unverified_when_the_github_read_fails(
    tmp_path, capsys, monkeypatch, error
) -> None:
    """A failed or slow GitHub read never turns an unread setting into a gap."""
    init_git_repo(tmp_path)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        raise error

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)
    api_ids = sorted(rule["id"] for rule in audit._load_rules() if rule.get("check") == "api")

    audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=True))

    report = json.loads(capsys.readouterr().out)
    assert report["unverified"] == api_ids
    assert not {row["id"] for row in report["gaps"]} & set(api_ids)


def test_run_with_api_keeps_a_ruleset_that_was_read_but_is_absent_as_a_gap(
    tmp_path, capsys, monkeypatch
) -> None:
    init_git_repo(tmp_path)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        if path == "repos/an-owner/a-repo":
            return {"private": True}
        if path == "repos/an-owner/a-repo/rulesets":
            return []
        return {"enabled": True, "paused": False}

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=True))

    report = json.loads(capsys.readouterr().out)
    assert "CI-001" in {row["id"] for row in report["gaps"]}
    assert report["unverified"] == []


def test_gather_facts_marks_only_the_ruleset_probes_unverified_when_the_ruleset_read_fails(
    tmp_path, monkeypatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        if path == "repos/an-owner/a-repo":
            return {"private": True}
        if path == "repos/an-owner/a-repo/rulesets":
            raise RuntimeError("HTTP 403: Forbidden")
        return {"enabled": True, "paused": False}

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    result = audit._gather_facts(tmp_path, use_api=True)

    assert result["repo_settings"] == {"private": True}
    assert result["unverified_probes"] == set(audit._RULESET_PROBES)


def test_run_reads_rules_from_ossemble_not_the_target_even_without_a_rules_dir(
    tmp_path, capsys
) -> None:
    """A target repo with no rules/ directory of its own still audits fine."""
    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert "no rules/rules.json" not in captured.err
    assert exit_code in (0, 1)


def test_gaps_returns_the_same_rows_run_prints(tmp_path, capsys, monkeypatch) -> None:
    stub_rules(
        monkeypatch,
        tmp_path,
        [_rule(), _rule(id="STR-002", stage="finish")],
    )
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')

    rows = audit.gaps(tmp_path)
    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=False))

    printed_rows = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert rows == printed_rows
    assert rows == [
        {
            "id": "STR-001",
            "kind": "default",
            "stage": "build",
            "file": "pyproject.toml",
            "message": "[project] dependencies is not empty: ['requests']",
        }
    ]


def test_gaps_resolves_a_relative_path(tmp_path, monkeypatch) -> None:
    stub_rules(monkeypatch, tmp_path, [_rule()])
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')
    monkeypatch.chdir(tmp_path)

    rows = audit.gaps(Path())

    assert [row["id"] for row in rows] == ["STR-001"]


# ------------------------------------------------------------------- facts


def test_applies_returns_true_when_no_when_conditions_are_given() -> None:
    assert audit._applies({}, facts()) is True


def test_applies_returns_false_when_a_when_condition_does_not_match_the_facts() -> None:
    assert audit._applies({"public": True}, facts(public=False)) is False


def test_has_workflows_is_false_when_the_workflows_directory_is_absent(tmp_path) -> None:
    assert audit._gather_facts(tmp_path, use_api=False)["has_workflows"] is False


def test_has_workflows_is_true_when_a_workflow_file_exists(tmp_path) -> None:
    workflow(tmp_path, "name: ci\n")
    assert audit._gather_facts(tmp_path, use_api=False)["has_workflows"] is True


def test_workflow_files_is_empty_when_the_workflows_directory_is_absent(tmp_path) -> None:
    assert audit._workflow_files(tmp_path) == []


def test_workflow_files_skips_a_symlinked_workflow(tmp_path) -> None:
    real = workflow(tmp_path, "name: ci\n")
    link = tmp_path / ".github" / "workflows" / "link.yml"
    link.symlink_to(real)

    files = audit._workflow_files(tmp_path)

    assert files == [real]


def test_stage_is_unknown_when_pyproject_toml_is_missing(tmp_path) -> None:
    assert audit._gather_facts(tmp_path, use_api=False)["stage"] == "unknown"


def test_stage_is_finish_once_the_coverage_floor_reaches_100(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[tool.coverage.report]\nfail_under = 100\n")
    assert audit._gather_facts(tmp_path, use_api=False)["stage"] == "finish"


def test_stage_is_build_below_the_coverage_floor_of_100(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[tool.coverage.report]\nfail_under = 99\n")
    assert audit._gather_facts(tmp_path, use_api=False)["stage"] == "build"


def test_load_toml_returns_none_for_a_symlink(tmp_path) -> None:
    real = write(tmp_path, "real.toml", "a = 1\n")
    link = tmp_path / "link.toml"
    link.symlink_to(real)
    assert audit._load_toml(link) is None


def test_load_toml_returns_none_for_invalid_toml(tmp_path) -> None:
    path = write(tmp_path, "bad.toml", "not = [valid")
    assert audit._load_toml(path) is None


def test_read_text_returns_none_when_the_file_is_missing(tmp_path) -> None:
    assert audit._read_text(tmp_path / "missing.txt") is None


def test_read_text_returns_none_when_reading_raises_an_os_error(tmp_path, monkeypatch) -> None:
    path = write(tmp_path, "file.txt", "content\n")

    def raise_os_error(self, encoding=None):
        raise OSError("boom")

    monkeypatch.setattr(Path, "read_text", raise_os_error)

    assert audit._read_text(path) is None


def test_run_git_returns_none_when_git_itself_cannot_run(tmp_path, monkeypatch) -> None:
    def raise_os_error(*args, **kwargs):
        raise OSError("git not found")

    monkeypatch.setattr(audit.subprocess, "run", raise_os_error)

    assert audit._run_git(tmp_path, "status") is None


def test_git_run_git_is_the_one_wrapper_audit_and_resume_both_share(tmp_path) -> None:
    """`audit._run_git` is `_git.run_git` itself, the one place this is tested."""
    init_git_repo(tmp_path)

    assert audit._run_git is audit._git.run_git
    result = audit._git.run_git(tmp_path, "rev-parse", "--is-inside-work-tree")

    assert result is not None
    assert result.returncode == 0
    assert result.stdout.strip() == "true"


def test_steps_splits_multiple_list_items_by_dedent() -> None:
    text = "steps:\n  - one\n    detail one\n  - two\n    detail two\n  - three\n"

    chunks = audit._steps(text)

    assert len(chunks) == 3
    assert chunks[0] == "  - one\n    detail one\n"
    assert chunks[1] == "  - two\n    detail two\n"
    assert chunks[2] == "  - three\n"


def test_steps_keeps_a_more_indented_nested_item_inside_its_own_step(tmp_path) -> None:
    """A step's own nested `- ` (a `with:` list, say) is not a step of its own."""
    text = "steps:\n  - one\n    - nested\n  - two\n"

    chunks = audit._steps(text)

    assert chunks == ["  - one\n    - nested\n", "  - two\n"]


def test_steps_stops_at_the_next_job_and_ignores_shallower_dashes_elsewhere() -> None:
    """A matrix entry or a later job's own `steps:` never fragments or extends this one."""
    text = (
        "jobs:\n"
        "  build:\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: [ubuntu-latest, windows-latest]\n"
        "    steps:\n"
        "      - run: echo hi\n"
        "  other:\n"
        "    steps:\n"
        "      - run: echo bye\n"
    )

    chunks = audit._steps(text)

    assert chunks == ["      - run: echo hi\n", "      - run: echo bye\n"]


def test_steps_returns_nothing_for_text_with_no_steps_key() -> None:
    assert audit._steps("- one\n  detail one\n- two\n") == []


def test_run_value_returns_none_for_a_step_with_no_run_key() -> None:
    assert audit._run_value("- uses: actions/checkout@v4\n") is None


def test_run_value_stops_at_a_sibling_key_after_an_inline_run(tmp_path) -> None:
    step = "      - run: echo hi\n        shell: bash\n"
    assert audit._run_value(step) == "echo hi\n"


def test_run_value_keeps_a_block_scalar_body_and_stops_at_the_next_step() -> None:
    step = "  - run: |\n      echo one\n      echo two\n  - run: echo three\n"
    assert audit._run_value(step) == "\n      echo one\n      echo two\n"


def test_jobs_returns_an_empty_mapping_when_there_is_no_jobs_key() -> None:
    assert audit._jobs("name: ci\n") == {}


def test_jobs_splits_the_text_by_top_level_job_name() -> None:
    text = "jobs:\n  a:\n    runs-on: ubuntu-latest\n  b:\n    runs-on: ubuntu-latest\n"
    jobs = audit._jobs(text)
    assert set(jobs) == {"a", "b"}
    assert "runs-on: ubuntu-latest" in jobs["a"]


def test_remote_owner_repo_returns_none_when_there_is_no_git_remote(tmp_path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    assert audit._remote_owner_repo(tmp_path) is None


def test_remote_owner_repo_parses_a_github_https_remote(tmp_path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )
    assert audit._remote_owner_repo(tmp_path) == "an-owner/a-repo"


def test_remote_owner_repo_keeps_a_dot_in_the_repository_name(tmp_path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "git@github.com:an-owner/dotted.name.git"],
        cwd=tmp_path,
        check=True,
    )
    assert audit._remote_owner_repo(tmp_path) == "an-owner/dotted.name"


def test_unverified_probe_sets_hold_every_api_rule() -> None:
    api_probes = {rule["probe"] for rule in audit._load_rules() if rule.get("check") == "api"}
    assert api_probes == {*audit._SETTINGS_PROBES, *audit._RULESET_PROBES}


def test_remote_owner_repo_returns_none_for_a_non_github_remote(tmp_path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://example.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )
    assert audit._remote_owner_repo(tmp_path) is None


def test_gh_api_returns_the_parsed_json_on_success(monkeypatch) -> None:
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(audit.subprocess, "run", fake_run)

    assert audit._gh_api("repos/an-owner/a-repo") == {"ok": True}


def test_gh_api_raises_runtime_error_with_stderr_on_a_non_zero_exit(monkeypatch) -> None:
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="not found")

    monkeypatch.setattr(audit.subprocess, "run", fake_run)

    with pytest.raises(RuntimeError, match="not found"):
        audit._gh_api("repos/an-owner/a-repo")


def test_gather_facts_leaves_public_and_settings_unset_without_the_api_flag(tmp_path) -> None:
    result = audit._gather_facts(tmp_path, use_api=False)
    assert result["public"] is None
    assert result["repo_settings"] is None
    assert result["ruleset"] is None
    assert result["automated_security_fixes"] is None


def test_gather_facts_reads_repo_settings_the_main_ruleset_and_security_fixes_with_the_api_flag(
    tmp_path, monkeypatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        if path == "repos/an-owner/a-repo":
            return {"private": False}
        if path == "repos/an-owner/a-repo/rulesets":
            return [{"id": 1, "name": "main"}]
        if path == "repos/an-owner/a-repo/rulesets/1":
            return {"enforcement": "active"}
        if path == "repos/an-owner/a-repo/automated-security-fixes":
            return {"enabled": True, "paused": False}
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    result = audit._gather_facts(tmp_path, use_api=True)

    assert result["public"] is True
    assert result["repo_settings"] == {"private": False}
    assert result["ruleset"] == {"enforcement": "active"}
    assert result["automated_security_fixes"] == {"enabled": True, "paused": False}


def test_gather_facts_skips_a_non_main_ruleset_before_finding_the_main_one(
    tmp_path, monkeypatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        if path == "repos/an-owner/a-repo":
            return {"private": False}
        if path == "repos/an-owner/a-repo/rulesets":
            return [{"id": 1, "name": "other"}, {"id": 2, "name": "main"}]
        if path == "repos/an-owner/a-repo/rulesets/2":
            return {"enforcement": "active"}
        if path == "repos/an-owner/a-repo/automated-security-fixes":
            return {"enabled": True, "paused": False}
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    result = audit._gather_facts(tmp_path, use_api=True)

    assert result["ruleset"] == {"enforcement": "active"}


def test_gather_facts_leaves_the_ruleset_unset_when_none_is_named_main(
    tmp_path, monkeypatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        if path == "repos/an-owner/a-repo":
            return {"private": False}
        if path == "repos/an-owner/a-repo/rulesets":
            return [{"id": 1, "name": "other"}]
        if path == "repos/an-owner/a-repo/automated-security-fixes":
            return {"enabled": True, "paused": False}
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    result = audit._gather_facts(tmp_path, use_api=True)

    assert result["ruleset"] is None


def test_gather_facts_tolerates_a_failing_gh_api_call(tmp_path, monkeypatch) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        raise RuntimeError("gh: not authenticated")

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    result = audit._gather_facts(tmp_path, use_api=True)

    assert result["repo_settings"] is None
    assert result["ruleset"] is None
    assert result["automated_security_fixes"] is None


def test_gather_facts_tolerates_a_failing_automated_security_fixes_call(
    tmp_path, monkeypatch
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/an-owner/a-repo.git"],
        cwd=tmp_path,
        check=True,
    )

    def fake_gh_api(path):
        if path == "repos/an-owner/a-repo":
            return {"private": True}
        if path == "repos/an-owner/a-repo/rulesets":
            return []
        if path == "repos/an-owner/a-repo/automated-security-fixes":
            raise RuntimeError("gh: not found")
        raise AssertionError(f"unexpected path {path}")

    monkeypatch.setattr(audit, "_gh_api", fake_gh_api)

    result = audit._gather_facts(tmp_path, use_api=True)

    assert result["repo_settings"] == {"private": True}
    assert result["automated_security_fixes"] is None


def test_gather_facts_reads_each_workflow_file_pyproject_and_tracked_files_exactly_once(
    tmp_path, monkeypatch
) -> None:
    workflow(tmp_path, "on:\n  push:\njobs:\n  build:\n    steps: []\n")
    workflow(tmp_path, "on:\n  push:\njobs:\n  build:\n    steps: []\n", name="other.yml")
    write(tmp_path, "pyproject.toml", "[project]\ndependencies = []\n")
    init_git_repo(tmp_path)

    read_calls: list[Path] = []
    original_read_text = audit._read_text

    def counting_read_text(path: Path) -> str | None:
        read_calls.append(path)
        return original_read_text(path)

    monkeypatch.setattr(audit, "_read_text", counting_read_text)

    load_toml_calls: list[Path] = []
    original_load_toml = audit._load_toml

    def counting_load_toml(path: Path) -> dict | None:
        load_toml_calls.append(path)
        return original_load_toml(path)

    monkeypatch.setattr(audit, "_load_toml", counting_load_toml)

    tracked_files_calls: list[Path] = []
    original_tracked_files = audit._tracked_files

    def counting_tracked_files(root: Path) -> set[str] | None:
        tracked_files_calls.append(root)
        return original_tracked_files(root)

    monkeypatch.setattr(audit, "_tracked_files", counting_tracked_files)

    facts = audit._gather_facts(tmp_path, use_api=False)

    workflow_reads = [path for path in read_calls if path.parent.name == "workflows"]
    assert sorted(workflow_reads) == sorted(path for path, _text in facts["workflow_items"])
    assert len(workflow_reads) == 2
    assert load_toml_calls == [tmp_path / "pyproject.toml"]
    assert tracked_files_calls == [tmp_path]


def test_run_reads_each_workflow_file_and_parses_pyproject_exactly_once_per_run(
    tmp_path, monkeypatch
) -> None:
    """Several probes need workflow text or pyproject; each reads its input once, not once each."""
    workflow(
        tmp_path,
        "permissions: {}\n"
        "on:\n  push:\njobs:\n  build:\n    permissions: {}\n"
        "    timeout-minutes: 5\n"
        "    steps:\n"
        "      - uses: actions/checkout@"
        + "a" * 40
        + " # v4\n"
        + "        with:\n          persist-credentials: false\n",
    )
    write(tmp_path, "pyproject.toml", "[project]\ndependencies = []\n")
    init_git_repo(tmp_path)

    read_calls: list[Path] = []
    original_read_text = audit._read_text

    def counting_read_text(path: Path) -> str | None:
        read_calls.append(path)
        return original_read_text(path)

    monkeypatch.setattr(audit, "_read_text", counting_read_text)

    load_toml_calls: list[Path] = []
    original_load_toml = audit._load_toml

    def counting_load_toml(path: Path) -> dict | None:
        load_toml_calls.append(path)
        return original_load_toml(path)

    monkeypatch.setattr(audit, "_load_toml", counting_load_toml)

    stub_rules(
        monkeypatch,
        tmp_path,
        [
            _rule(id="CI-001", probe="workflow_top_level_permissions_empty"),
            _rule(id="CI-002", probe="job_level_permissions_declared"),
            _rule(id="CI-003", probe="job_timeout_minutes_set"),
            _rule(id="CI-004", probe="checkout_persist_credentials_false"),
            _rule(id="CI-005", probe="actions_pinned_to_full_sha_with_version_comment"),
            _rule(id="CI-006", probe="concurrency_keyed_by_ref_on_pr_and_sha_on_push"),
            _rule(id="STR-005", probe="stdlib_only_runtime_dependencies"),
            _rule(id="STR-006", probe="coverage_floor_at_least_seventy"),
        ],
    )

    audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    workflow_reads = [path for path in read_calls if path.parent.name == "workflows"]
    assert len(workflow_reads) == 1
    assert load_toml_calls == [tmp_path / "pyproject.toml"]


# ------------------------------------------------------------------- probes


def test_stdlib_only_runtime_dependencies_passes_when_the_dependency_list_is_empty(
    tmp_path,
) -> None:
    write(tmp_path, "pyproject.toml", "[project]\ndependencies = []\n")
    assert audit.stdlib_only_runtime_dependencies(tmp_path, facts()) is None


def test_stdlib_only_runtime_dependencies_fails_when_a_dependency_is_listed(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", '[project]\ndependencies = ["requests"]\n')
    assert audit.stdlib_only_runtime_dependencies(tmp_path, facts()) is not None


def test_dev_tooling_in_dependency_group_passes_with_a_dev_group_and_no_build_backend(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        '[dependency-groups]\ndev = ["pytest"]\n\n[tool.uv]\npackage = false\n',
    )
    assert audit.dev_tooling_in_dependency_group(tmp_path, facts()) is None


def test_dev_tooling_in_dependency_group_fails_without_a_dev_group(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[tool.uv]\npackage = false\n")
    assert audit.dev_tooling_in_dependency_group(tmp_path, facts()) is not None


def test_dev_tooling_in_dependency_group_fails_when_package_is_not_false(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", '[dependency-groups]\ndev = ["pytest"]\n')
    assert audit.dev_tooling_in_dependency_group(tmp_path, facts()) is not None


def test_docs_under_300_lines_passes_for_a_short_readme(tmp_path) -> None:
    write(tmp_path, "README.md", "one line\n")
    assert audit.docs_under_300_lines(tmp_path, facts()) is None


def test_docs_under_300_lines_fails_for_a_long_readme(tmp_path) -> None:
    write(tmp_path, "README.md", "\n".join(f"line {n}" for n in range(400)))
    assert audit.docs_under_300_lines(tmp_path, facts()) is not None


def test_docs_under_300_lines_ignores_a_long_file_under_references(tmp_path) -> None:
    write(tmp_path, "README.md", "one line\n")
    write(tmp_path, "references/long.md", "\n".join(f"line {n}" for n in range(400)))
    assert audit.docs_under_300_lines(tmp_path, facts()) is None


def test_docs_under_300_lines_ignores_a_long_file_under_agents(tmp_path) -> None:
    write(tmp_path, "README.md", "one line\n")
    write(tmp_path, "agents/long.md", "\n".join(f"line {n}" for n in range(400)))
    assert audit.docs_under_300_lines(tmp_path, facts()) is None


def test_leanness_tool_never_wired_into_ci_passes_without_ponytail(tmp_path) -> None:
    workflow(tmp_path, "name: ci\njobs:\n  test:\n    runs-on: ubuntu-latest\n")
    assert audit.leanness_tool_never_wired_into_ci(tmp_path, facts()) is None


def test_leanness_tool_never_wired_into_ci_fails_when_a_workflow_mentions_ponytail(
    tmp_path,
) -> None:
    workflow(tmp_path, "name: ci\njobs:\n  lean:\n    steps:\n      - run: ponytail --check\n")
    assert audit.leanness_tool_never_wired_into_ci(tmp_path, facts()) is not None


def test_workflow_top_level_permissions_empty_passes_when_declared(tmp_path) -> None:
    workflow(tmp_path, "name: ci\npermissions: {}\njobs: {}\n")
    assert audit.workflow_top_level_permissions_empty(tmp_path, facts()) is None


def test_workflow_top_level_permissions_empty_fails_when_missing(tmp_path) -> None:
    workflow(tmp_path, "name: ci\njobs: {}\n")
    assert audit.workflow_top_level_permissions_empty(tmp_path, facts()) is not None


# These fixtures are written by hand in the shape zizmor's documentation shows
# (docs.zizmor.sh/usage). They prove the mapping from finding ids to rule ids,
# not zizmor's real behaviour.
def zfinding(ident: str, route: tuple = ("jobs", "build"), *, ignored: bool = False) -> dict:
    related = {"symbolic": {"key": {"Local": {"given_path": "other.yml"}}, "kind": "Related"}}
    primary = {
        "symbolic": {
            "key": {"Local": {"given_path": ".github/workflows/ci.yml"}},
            "annotation": "this job",
            "route": {"route": [{"Key": name} for name in route]},
            "feature_kind": "Normal",
            "kind": "Primary",
        },
        "concrete": {"feature": "build:"},
    }
    return {
        "ident": ident,
        "desc": f"{ident} desc",
        "url": f"https://docs.zizmor.sh/audits/#{ident}",
        "determinations": {"confidence": "High", "severity": "Medium", "persona": "Pedantic"},
        "locations": [related, primary],
        "ignored": ignored,
    }


def test_top_level_permissions_fails_on_a_workflow_level_excessive_permissions_finding(
    tmp_path,
) -> None:
    workflow(tmp_path, "name: ci\npermissions: {}\njobs: {}\n")
    found = [zfinding("excessive-permissions", ("permissions",))]
    result = audit.workflow_top_level_permissions_empty(tmp_path, facts(zizmor=found))
    expected = "zizmor excessive-permissions: excessive-permissions desc"
    assert result == (".github/workflows/ci.yml", expected)


def test_top_level_permissions_ignores_a_job_level_finding(tmp_path) -> None:
    workflow(tmp_path, "name: ci\npermissions: {}\njobs: {}\n")
    found = [zfinding("excessive-permissions", ("jobs", "build", "permissions"))]
    assert audit.workflow_top_level_permissions_empty(tmp_path, facts(zizmor=found)) is None


def test_job_level_permissions_fails_on_a_job_level_excessive_permissions_finding(
    tmp_path,
) -> None:
    found = [zfinding("excessive-permissions", ("jobs", "build", "permissions"))]
    assert audit.job_level_permissions_declared(tmp_path, facts(zizmor=found)) is not None


def test_job_level_permissions_ignores_a_workflow_level_finding(tmp_path) -> None:
    found = [zfinding("excessive-permissions", ("permissions",))]
    assert audit.job_level_permissions_declared(tmp_path, facts(zizmor=found)) is None


def test_a_missing_zizmor_reports_nothing_and_is_run_once(tmp_path, monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(audit, "_run_zizmor", calls.append)
    shared = facts()
    assert audit.job_level_permissions_declared(tmp_path, shared) is None
    assert audit.checkout_persist_credentials_false(tmp_path, shared) is None
    assert calls == [tmp_path]


def test_a_zizmor_finding_with_no_primary_location_names_the_workflows_folder(tmp_path) -> None:
    found = [{"ident": "artipacked", "desc": "d", "locations": [], "ignored": False}]
    result = audit.checkout_persist_credentials_false(tmp_path, facts(zizmor=found))
    assert result == (".github/workflows", "zizmor artipacked: d")


def test_a_zizmor_finding_names_its_file_by_verbatim_path_when_given_path_is_absent(
    tmp_path,
) -> None:
    found = [
        {
            "ident": "artipacked",
            "desc": "d",
            "locations": [
                {"symbolic": {"kind": "Primary", "key": {"Local": {"verbatim_path": "a.yml"}}}}
            ],
        }
    ]
    result = audit.checkout_persist_credentials_false(tmp_path, facts(zizmor=found))
    assert result == ("a.yml", "zizmor artipacked: d")


def test_zizmor_findings_with_another_id_or_an_ignore_report_nothing(tmp_path) -> None:
    found = [zfinding("template-injection"), zfinding("artipacked", ignored=True)]
    assert audit.checkout_persist_credentials_false(tmp_path, facts(zizmor=found)) is None


def test_run_zizmor_asks_for_pedantic_json_and_returns_the_findings(tmp_path, monkeypatch) -> None:
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["cwd"] = kwargs["cwd"]
        return subprocess.CompletedProcess(argv, 14, stdout='[{"ident": "artipacked"}]', stderr="")

    monkeypatch.setattr(audit.subprocess, "run", fake_run)
    assert audit._run_zizmor(tmp_path) == [{"ident": "artipacked"}]
    assert "--persona=pedantic" in seen["argv"]
    assert "--format=json" in seen["argv"]
    assert seen["cwd"] == tmp_path


@pytest.mark.parametrize("stdout", ["", "not json", '{"ident": "artipacked"}'])
def test_run_zizmor_returns_none_for_output_that_is_not_a_findings_list(
    tmp_path, monkeypatch, stdout
) -> None:
    monkeypatch.setattr(
        audit.subprocess,
        "run",
        lambda argv, **kwargs: subprocess.CompletedProcess(argv, 1, stdout=stdout, stderr=""),
    )
    assert audit._run_zizmor(tmp_path) is None


def test_run_zizmor_returns_none_when_the_command_is_missing(tmp_path) -> None:
    assert audit._run_zizmor(tmp_path) is None


def test_run_zizmor_returns_none_on_a_timeout(tmp_path, monkeypatch) -> None:
    def time_out(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 120)

    monkeypatch.setattr(audit.subprocess, "run", time_out)
    assert audit._run_zizmor(tmp_path) is None


def test_run_says_once_on_stderr_that_a_missing_zizmor_left_its_part_unchecked(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(audit, "_run_zizmor", lambda root: None)
    workflow(tmp_path, "name: ci\npermissions: {}\njobs: {}\n")
    audit.run(argparse.Namespace(path=str(tmp_path), api=False, as_json=False))
    captured = capsys.readouterr()
    assert captured.err.count("zizmor is not installed") == 1
    assert "HRD-006" in captured.err


def test_run_with_zizmor_missing_lists_its_rules_as_unverified_never_beside_their_gap(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(audit, "_run_zizmor", lambda root: None)
    # No top-level `permissions: {}`: HRD-001's own part finds a gap without zizmor.
    workflow(tmp_path, "name: ci\non: push\njobs: {}\n")

    audit.run(argparse.Namespace(path=str(tmp_path), api=False, as_json=False))

    captured = capsys.readouterr()
    lines = captured.out.splitlines()
    assert any(line.startswith("  HRD-001  ") for line in lines)
    unverified = next(line for line in lines if line.startswith("Unverified: "))
    unverified_ids = unverified.removeprefix("Unverified: ").split(", ")
    assert {"HRD-002", "HRD-004", "HRD-005", "HRD-006"} <= set(unverified_ids)
    assert "HRD-001" not in unverified_ids
    assert "skipped" not in captured.err
    assert "HRD-001" not in captured.err
    assert "the zizmor part of HRD-002" in captured.err
    assert re.search(r"; \d+ unverified$", lines[-1])


def test_run_on_the_minimal_example_ends_with_one_summary_line_and_keeps_its_json(
    capsys,
) -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "minimal"

    audit.run(argparse.Namespace(path=str(example), api=False, as_json=False))
    lines = capsys.readouterr().out.splitlines()
    audit.run(argparse.Namespace(path=str(example), api=False, as_json=True))
    json_out = capsys.readouterr().out

    assert re.fullmatch(
        r"\d+ gaps? from \d+ rules?"
        r" checked at the build stage(; \d+ unverified)?",
        lines[-1],
    )
    assert sum("checked at the" in line for line in lines) == 1
    assert json_out == json.dumps(audit.gaps(example), indent=2, sort_keys=True) + "\n"


def test_run_with_gaps_prints_a_header_a_total_and_rows_within_80_columns(
    tmp_path, capsys, monkeypatch
) -> None:
    stub_rules(
        monkeypatch,
        tmp_path,
        [
            _rule(),
            _rule(id="STR-006", probe="coverage_floor_at_least_seventy"),
        ],
    )
    deps = ", ".join(f'"a-long-dependency-name-{index}"' for index in range(6))
    write(tmp_path, "pyproject.toml", f"[project]\ndependencies = [{deps}]\n")

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    lines = capsys.readouterr().out.splitlines()
    assert exit_code == 1
    assert lines[0] == "Gaps from build-stage rules"
    assert lines[1].split() == ["ID", "FILE", "MESSAGE"]
    assert lines[-1] == "2 gaps from 2 rules checked at the build stage"
    assert all(len(line) <= 80 for line in lines)
    assert not any("None" in line for line in lines)
    assert any(line.startswith("  STR-006  pyproject.toml  ") for line in lines)
    assert "fail_under is not set, below 70" in " ".join(line.strip() for line in lines)


GOOD_JOB = (
    "jobs:\n  build:\n    runs-on: ubuntu-latest\n    timeout-minutes: 10\n"
    "    permissions:\n      contents: read\n"
)


def test_job_level_permissions_declared_passes_when_every_job_has_one(tmp_path) -> None:
    workflow(tmp_path, GOOD_JOB)
    assert audit.job_level_permissions_declared(tmp_path, facts()) is None


def test_job_timeout_minutes_set_passes_when_every_job_has_one(tmp_path) -> None:
    workflow(tmp_path, GOOD_JOB)
    assert audit.job_timeout_minutes_set(tmp_path, facts()) is None


def test_job_timeout_minutes_set_fails_when_a_job_has_none(tmp_path) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    runs-on: ubuntu-latest\n    permissions:\n      contents: read\n",
    )
    assert audit.job_timeout_minutes_set(tmp_path, facts()) is not None


def test_job_timeout_minutes_set_skips_a_job_that_calls_a_reusable_workflow(tmp_path) -> None:
    workflow(
        tmp_path,
        "jobs:\n  release:\n    permissions:\n      contents: read\n"
        "    uses: ./.github/workflows/release.yml\n",
    )
    assert audit.job_timeout_minutes_set(tmp_path, facts()) is None


CHECKOUT_GOOD = (
    "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@"
    "3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
    "        with:\n          persist-credentials: false\n"
)
CHECKOUT_BAD = (
    "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@"
    "3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
)


def test_checkout_persist_credentials_false_passes_when_set(tmp_path) -> None:
    workflow(tmp_path, CHECKOUT_GOOD)
    assert audit.checkout_persist_credentials_false(tmp_path, facts()) is None


def test_checkout_persist_credentials_false_fails_on_an_explicit_true(tmp_path) -> None:
    workflow(tmp_path, CHECKOUT_BAD + "        with:\n          persist-credentials: true\n")
    assert audit.checkout_persist_credentials_false(tmp_path, facts()) is not None


def test_checkout_persist_credentials_false_fails_on_an_artipacked_finding(tmp_path) -> None:
    workflow(tmp_path, CHECKOUT_BAD)
    found = [zfinding("artipacked", ("jobs", "build", "steps"))]
    assert audit.checkout_persist_credentials_false(tmp_path, facts(zizmor=found)) is not None


def test_actions_pinned_to_full_sha_with_version_comment_passes_for_a_pinned_action(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@"
        "3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_fails_on_an_unpinned_uses_finding(
    tmp_path,
) -> None:
    workflow(tmp_path, "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@v4\n")
    found = [zfinding("unpinned-uses", ("jobs", "build", "steps"))]
    result = audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts(zizmor=found))
    assert result is not None
    assert "unpinned-uses" in result[1]


def test_actions_pinned_to_full_sha_with_version_comment_ignores_uses_mentioned_in_a_comment(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "# every `uses:` must be a full commit SHA\n"
        "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@"
        "3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_passes_for_a_justified_self_reference(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        "      - uses: acme/acme@main # zizmor: ignore[unpinned-uses] this repo is acme\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_fails_for_an_ignore_with_no_reason(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        "      - uses: acme/acme@main # zizmor: ignore[unpinned-uses]\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is not None


def test_actions_pinned_to_full_sha_with_version_comment_skips_a_local_path_reference(
    tmp_path,
) -> None:
    """A local path cannot carry a commit-SHA pin, so it is exempt, not a gap."""
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - uses: ./.github/workflows/update-docs.yml\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_skips_a_docker_reference(
    tmp_path,
) -> None:
    workflow(tmp_path, "jobs:\n  build:\n    steps:\n      - uses: docker://alpine:3.18\n")
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_still_fails_with_no_pin_at_all(
    tmp_path,
) -> None:
    """Exempting local paths and docker refs must not exempt a bare third-party reference."""
    workflow(tmp_path, "jobs:\n  build:\n    steps:\n      - uses: actions/checkout\n")
    found = [zfinding("unpinned-uses", ("jobs", "build", "steps"))]
    result = audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts(zizmor=found))
    assert result is not None


def test_actions_pinned_to_full_sha_with_version_comment_passes_when_zizmor_is_missing(
    tmp_path,
) -> None:
    workflow(tmp_path, "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@v4\n")
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_passes_for_a_quoted_ratchet_pin(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        "      - uses: 'docker/setup-qemu-action@"
        "96fe6ef7f33517b61c61be40b68a1882f3264fb8' # ratchet:docker/setup-qemu-action@v4\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_fails_for_a_quoted_pin_with_no_comment(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        '      - uses: "docker/setup-qemu-action@'
        '96fe6ef7f33517b61c61be40b68a1882f3264fb8"\n',
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is not None


def test_actions_pinned_to_full_sha_with_version_comment_ignores_a_key_ending_in_uses(
    tmp_path,
) -> None:
    """`statuses: write` must never be mistaken for a `uses:` key."""
    workflow(
        tmp_path,
        "jobs:\n  build:\n    permissions:\n      statuses: write\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


def test_actions_pinned_to_full_sha_with_version_comment_ignores_uses_inside_prose(
    tmp_path,
) -> None:
    """`uses:` written inside a body/run block scalar is text, not a YAML key."""
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "      - run: |\n"
        "          echo 'Update `uses: astral-sh/setup-uv@...` in the docs.'\n",
    )
    assert audit.actions_pinned_to_full_sha_with_version_comment(tmp_path, facts()) is None


# --- pinact_verify_runs_on_pull_request -----------------------------------------------------


def test_pinact_verify_runs_on_pull_request_passes_when_a_pull_request_workflow_verifies(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n  checks:\n    steps:\n"
        "      - uses: suzuki-shunsuke/pinact-action@896d595f299e71d65b9d28349d6956abe144390a"
        " # v3.0.0\n"
        "        with:\n"
        '          verify: "true"\n',
    )
    assert audit.pinact_verify_runs_on_pull_request(tmp_path, facts()) is None


def test_pinact_verify_runs_on_pull_request_fails_when_no_workflow_triggers_on_pull_request(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  push:\njobs:\n  checks:\n    steps:\n"
        "      - uses: suzuki-shunsuke/pinact-action@896d595f299e71d65b9d28349d6956abe144390a"
        " # v3.0.0\n"
        "        with:\n"
        '          verify: "true"\n',
    )
    assert audit.pinact_verify_runs_on_pull_request(tmp_path, facts()) is not None


def test_pinact_verify_runs_on_pull_request_fails_when_the_step_is_missing(tmp_path) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n  checks:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n",
    )
    assert audit.pinact_verify_runs_on_pull_request(tmp_path, facts()) is not None


def test_pinact_verify_runs_on_pull_request_fails_when_verify_is_not_true(tmp_path) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n  checks:\n    steps:\n"
        "      - uses: suzuki-shunsuke/pinact-action@896d595f299e71d65b9d28349d6956abe144390a"
        " # v3.0.0\n"
        "        with:\n"
        '          fix: "true"\n'
        '          verify: "false"\n',
    )
    assert audit.pinact_verify_runs_on_pull_request(tmp_path, facts()) is not None


# --- zizmor_runs_in_precommit_or_ci ----------------------------------------------------------


def test_zizmor_runs_in_precommit_or_ci_passes_with_the_pre_commit_hook(tmp_path) -> None:
    write(
        tmp_path,
        ".pre-commit-config.yaml",
        "repos:\n  - repo: https://github.com/woodruffw/zizmor-pre-commit\n"
        "    rev: v1.31.1\n    hooks:\n      - id: zizmor\n",
    )
    assert audit.zizmor_runs_in_precommit_or_ci(tmp_path, facts()) is None


def test_zizmor_runs_in_precommit_or_ci_passes_with_a_ci_step(tmp_path) -> None:
    workflow(
        tmp_path,
        "jobs:\n  checks:\n    steps:\n      - run: uvx zizmor .\n",
    )
    assert audit.zizmor_runs_in_precommit_or_ci(tmp_path, facts()) is None


def test_zizmor_runs_in_precommit_or_ci_fails_when_neither_is_configured(tmp_path) -> None:
    write(tmp_path, ".pre-commit-config.yaml", "repos:\n  - repo: https://example.com/ruff\n")
    workflow(tmp_path, "jobs:\n  checks:\n    steps:\n      - run: echo hi\n")
    assert audit.zizmor_runs_in_precommit_or_ci(tmp_path, facts()) is not None


def test_zizmor_runs_in_precommit_or_ci_ignores_a_mention_that_is_not_the_hook_id(
    tmp_path,
) -> None:
    """A comment that merely mentions zizmor is not the `- id: zizmor` hook itself."""
    write(
        tmp_path,
        ".pre-commit-config.yaml",
        "# zizmor runs in CI instead of here\nrepos:\n  - repo: https://example.com/ruff\n",
    )
    assert audit.zizmor_runs_in_precommit_or_ci(tmp_path, facts()) is not None


def test_no_expression_interpolation_in_run_steps_passes_when_env_carries_the_value(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - env:\n          VALUE: ${{ github.sha }}\n"
        '        run: echo "$VALUE"\n',
    )
    assert audit.no_expression_interpolation_in_run_steps(tmp_path, facts()) is None


def test_no_expression_interpolation_in_run_steps_fails_when_run_interpolates_directly(
    tmp_path,
) -> None:
    workflow(tmp_path, 'jobs:\n  build:\n    steps:\n      - run: echo "${{ github.sha }}"\n')
    found = [zfinding("template-injection", ("jobs", "build", "steps"))]
    assert audit.no_expression_interpolation_in_run_steps(tmp_path, facts(zizmor=found)) is not None


def test_no_expression_interpolation_in_run_steps_passes_for_a_step_with_no_run_key(
    tmp_path,
) -> None:
    workflow(tmp_path, "jobs:\n  build:\n    steps:\n      - uses: actions/checkout@v4\n")
    assert audit.no_expression_interpolation_in_run_steps(tmp_path, facts()) is None


def test_no_expression_interpolation_in_run_steps_ignores_a_shallow_dash_before_the_jobs(
    tmp_path,
) -> None:
    """A schedule cron or a matrix list, shallower than `steps:`, must never widen a step.

    A later step's own `${{ }}` in `with:`, not `run:`, must not be swept
    into an earlier step's run block either.
    """
    workflow(
        tmp_path,
        "on:\n  schedule:\n    - cron: '0 0 * * *'\n"
        "jobs:\n"
        "  build:\n"
        "    strategy:\n"
        "      matrix:\n"
        "        os: [ubuntu-latest, windows-latest]\n"
        "    steps:\n"
        "      - run: echo hi\n"
        "      - name: use a secret\n"
        "        if: ${{ failure() }}\n"
        "        with:\n"
        "          token: ${{ secrets.TOKEN }}\n",
    )
    assert audit.no_expression_interpolation_in_run_steps(tmp_path, facts()) is None


def test_no_expression_interpolation_in_run_steps_still_fails_inside_a_real_run_block(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  schedule:\n    - cron: '0 0 * * *'\n"
        "jobs:\n  build:\n    steps:\n"
        '      - run: echo "${{ github.sha }}"\n',
    )
    found = [zfinding("template-injection", ("jobs", "build", "steps"))]
    assert audit.no_expression_interpolation_in_run_steps(tmp_path, facts(zizmor=found)) is not None


def test_secrets_scan_configured_over_full_history_fails_when_no_workflow_runs_it(
    tmp_path,
) -> None:
    write(
        tmp_path,
        ".pre-commit-config.yaml",
        "repos:\n  - repo: https://github.com/gitleaks/gitleaks\n",
    )
    workflow(tmp_path, "jobs:\n  build:\n    steps:\n      - run: pytest\n")
    assert audit.secrets_scan_configured_over_full_history(tmp_path, facts()) is not None


def test_secrets_scan_configured_over_full_history_passes_with_gitleaks_and_full_history(
    tmp_path,
) -> None:
    write(
        tmp_path,
        ".pre-commit-config.yaml",
        "repos:\n  - repo: https://github.com/gitleaks/gitleaks\n",
    )
    workflow(
        tmp_path,
        "jobs:\n  checks:\n    steps:\n      - uses: gitleaks/gitleaks-action@x\n"
        "        with:\n          fetch-depth: 0\n",
    )
    assert audit.secrets_scan_configured_over_full_history(tmp_path, facts()) is None


def test_secrets_scan_configured_over_full_history_fails_without_a_gitleaks_hook(tmp_path) -> None:
    write(
        tmp_path,
        ".pre-commit-config.yaml",
        "repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n",
    )
    assert audit.secrets_scan_configured_over_full_history(tmp_path, facts()) is not None


DEPENDABOT_GOOD = (
    "version: 2\nupdates:\n"
    '  - package-ecosystem: "github-actions"\n    schedule:\n      interval: "weekly"\n'
    '    cooldown:\n      default-days: 7\n    groups:\n      actions:\n        patterns: ["*"]\n'
    '  - package-ecosystem: "pip"\n    schedule:\n      interval: "weekly"\n'
    '    cooldown:\n      default-days: 7\n    groups:\n      python:\n        patterns: ["*"]\n'
)


def test_dependabot_grouped_weekly_with_cooldown_passes_for_a_well_formed_config(tmp_path) -> None:
    write(tmp_path, ".github/dependabot.yml", DEPENDABOT_GOOD)
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


def test_dependabot_grouped_weekly_with_cooldown_fails_when_the_file_is_missing(tmp_path) -> None:
    """A workflow exists, so Dependabot would have something to update."""
    assert (
        audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts(has_workflows=True))
        is not None
    )


def test_dependabot_grouped_weekly_with_cooldown_passes_with_no_workflow_and_no_manifest(
    tmp_path,
) -> None:
    """No workflow and no dependency manifest: a dependabot file would configure nothing."""
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


def test_dependabot_grouped_weekly_with_cooldown_fails_when_a_manifest_exists(tmp_path) -> None:
    """A tracked manifest means Dependabot has something to update, even with no workflow."""
    init_git_repo(tmp_path)
    write(tmp_path, "pyproject.toml", '[project]\nname = "x"\n')
    subprocess.run(["git", "add", "pyproject.toml"], cwd=tmp_path, check=True)
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_finds_a_manifest_nested_under_a_subdirectory(
    tmp_path,
) -> None:
    """A manifest need not sit at the root: a monorepo package's own manifest counts too."""
    init_git_repo(tmp_path)
    write(tmp_path, "packages/widget/requirements-dev.txt", "requests\n")
    subprocess.run(["git", "add", "packages"], cwd=tmp_path, check=True)
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_passes_with_tracked_files_but_no_manifest(
    tmp_path,
) -> None:
    """A git repo with tracked files that match no manifest pattern still gets a pass."""
    init_git_repo(tmp_path)
    write(tmp_path, "README.md", "hello\n")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True)
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


def test_dependabot_grouped_weekly_with_cooldown_fails_without_a_weekly_interval(
    tmp_path,
) -> None:
    write(tmp_path, ".github/dependabot.yml", DEPENDABOT_GOOD.replace('"weekly"', '"daily"'))
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_fails_without_a_cooldown(tmp_path) -> None:
    write(tmp_path, ".github/dependabot.yml", DEPENDABOT_GOOD.replace("cooldown:", "chill:"))
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_fails_without_groups(tmp_path) -> None:
    write(tmp_path, ".github/dependabot.yml", DEPENDABOT_GOOD.replace("groups:", "bunches:"))
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_passes_for_any_well_configured_ecosystem(
    tmp_path,
) -> None:
    """Not only github-actions and pip: any ecosystem that is grouped weekly with a cooldown."""
    write(
        tmp_path,
        ".github/dependabot.yml",
        DEPENDABOT_GOOD.replace('package-ecosystem: "pip"', 'package-ecosystem: "npm"'),
    )
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


def test_dependabot_grouped_weekly_with_cooldown_fails_for_a_cooldown_under_seven_days(
    tmp_path,
) -> None:
    write(
        tmp_path,
        ".github/dependabot.yml",
        DEPENDABOT_GOOD.replace("default-days: 7", "default-days: 3"),
    )
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_reads_the_yaml_spelling_too(tmp_path) -> None:
    write(tmp_path, ".github/dependabot.yaml", DEPENDABOT_GOOD)
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


def test_dependabot_grouped_weekly_with_cooldown_fails_when_no_updates_are_configured(
    tmp_path,
) -> None:
    write(tmp_path, ".github/dependabot.yml", "version: 2\nupdates:\n")
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is not None


def test_dependabot_grouped_weekly_with_cooldown_prefers_yml_when_both_exist(tmp_path) -> None:
    write(tmp_path, ".github/dependabot.yml", DEPENDABOT_GOOD)
    write(tmp_path, ".github/dependabot.yaml", DEPENDABOT_GOOD.replace('"weekly"', '"daily"'))
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


def test_dependabot_grouped_weekly_with_cooldown_reads_entries_flush_with_updates(
    tmp_path,
) -> None:
    """YAML allows `- ` at the same indent as its own key, not only more indented."""
    write(
        tmp_path,
        ".github/dependabot.yml",
        "version: 2\nupdates:\n"
        '- package-ecosystem: "npm"\n  schedule:\n    interval: "weekly"\n'
        '  cooldown:\n    default-days: 7\n  groups:\n    npm:\n      patterns: ["*"]\n',
    )
    assert audit.dependabot_grouped_weekly_with_cooldown(tmp_path, facts()) is None


RUFF_GOOD = (
    "[tool.ruff.lint]\n"
    'select = ["ALL"]\n'
    'ignore = [\n    "COM812",  # formatter owns trailing commas\n]\n\n'
    "[tool.ruff.lint.per-file-ignores]\n"
    '"tests/*" = ["S101"]\n'
)


def test_ruff_select_all_with_ignores_justified_passes_for_a_well_commented_config(
    tmp_path,
) -> None:
    write(tmp_path, "pyproject.toml", RUFF_GOOD)
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is None


def test_ruff_select_all_with_ignores_justified_fails_when_pyproject_toml_is_missing(
    tmp_path,
) -> None:
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is not None


def test_ruff_select_all_with_ignores_justified_passes_for_a_non_security_per_file_ignore(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        '[tool.ruff.lint]\nselect = ["ALL"]\n\n[tool.ruff.lint.per-file-ignores]\n'
        '"scripts/*" = ["D103", "ANN001"]\n',
    )
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is None


def test_ruff_select_all_with_ignores_justified_fails_when_select_is_not_all(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", '[tool.ruff.lint]\nselect = ["E"]\n')
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is not None


def test_ruff_select_all_with_ignores_justified_fails_for_an_uncommented_ignore(tmp_path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        '[tool.ruff.lint]\nselect = ["ALL"]\nignore = [\n    "COM812",\n]\n',
    )
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is not None


def test_ruff_select_all_with_ignores_justified_fails_for_a_security_ignore_outside_tests(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        '[tool.ruff.lint]\nselect = ["ALL"]\n\n[tool.ruff.lint.per-file-ignores]\n'
        '"scripts/*" = ["S101"]\n',
    )
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is not None


def test_ruff_select_all_with_ignores_justified_passes_for_a_non_security_rule_starting_with_s(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        '[tool.ruff.lint]\nselect = ["ALL"]\n\n[tool.ruff.lint.per-file-ignores]\n'
        '"scripts/*" = ["SIM108", "SLF001"]\n',
    )
    assert audit.ruff_select_all_with_ignores_justified(tmp_path, facts()) is None


def test_on_triggers_returns_empty_when_there_is_no_on_line() -> None:
    assert audit._on_triggers("jobs: {}\n") == set()


def test_on_triggers_reads_a_single_inline_trigger() -> None:
    assert audit._on_triggers("on: push\njobs: {}\n") == {"push"}


def test_on_triggers_reads_an_inline_list_of_triggers() -> None:
    assert audit._on_triggers("on: [push, pull_request]\njobs: {}\n") == {"push", "pull_request"}


def test_on_triggers_reads_a_block_of_triggers() -> None:
    text = 'on:\n  schedule:\n    - cron: "0 0 * * 1"\n  workflow_dispatch:\njobs: {}\n'
    assert audit._on_triggers(text) == {"schedule", "workflow_dispatch"}


def test_on_triggers_returns_empty_when_the_on_block_ends_the_file_with_no_newline() -> None:
    assert audit._on_triggers("jobs: {}\non:") == set()


ON_PULL_REQUEST_AND_PUSH = "on:\n  pull_request:\n  push:\n    branches: [main]\n"

CONCURRENCY_GOOD = (
    ON_PULL_REQUEST_AND_PUSH + "concurrency:\n"
    "  group: ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}\n"
    "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n"
    "jobs: {}\n"
)


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_passes_for_the_standard_shape(
    tmp_path,
) -> None:
    workflow(tmp_path, CONCURRENCY_GOOD)
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_fails_when_missing(tmp_path) -> None:
    workflow(tmp_path, ON_PULL_REQUEST_AND_PUSH + "jobs: {}\n")
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is not None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_reads_a_flow_style_block(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        ON_PULL_REQUEST_AND_PUSH + "concurrency: { group: "
        "\"ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}\", "
        "cancel-in-progress: true }\njobs: {}\n",
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_fails_when_not_keyed_by_both(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        ON_PULL_REQUEST_AND_PUSH + "concurrency:\n  group: ci-${{ github.ref }}\njobs: {}\n",
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is not None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_fails_without_cancel_in_progress(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        ON_PULL_REQUEST_AND_PUSH + "concurrency:\n"
        "  group: ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}\n"
        "jobs: {}\n",
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is not None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_passes_for_pull_request_only_keyed_by_ref(
    tmp_path,
) -> None:
    """A pull_request-only workflow, such as a dependency audit, needs no sha key: no push."""
    workflow(
        tmp_path,
        "on:\n"
        '  schedule:\n    - cron: "51 6 * * 2"\n'
        "  pull_request:\n    paths:\n      - pyproject.toml\n"
        "concurrency:\n"
        "  group: audit-${{ github.event_name == 'pull_request' && github.ref || 'schedule' }}\n"
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n"
        "jobs: {}\n",
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_exempts_a_schedule_only_workflow(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        'on:\n  schedule:\n    - cron: "0 0 * * 1"\n  workflow_dispatch:\njobs: {}\n',
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_does_not_exempt_pull_request_plus_schedule(
    tmp_path,
) -> None:
    """Adding schedule alongside pull_request does not exempt the workflow."""
    workflow(
        tmp_path,
        'on:\n  schedule:\n    - cron: "0 0 * * 1"\n  pull_request:\njobs: {}\n',
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is not None


def test_concurrency_keyed_by_ref_on_pr_and_sha_on_push_fails_when_pull_request_lacks_a_ref_key(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\n"
        "concurrency:\n  group: audit\n  cancel-in-progress: true\njobs: {}\n",
    )
    assert audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push(tmp_path, facts()) is not None


CI_GATE_GOOD = (
    "on:\n  pull_request:\njobs:\n"
    "  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    "  ci:\n    needs: [test]\n    if: always()\n"
    '    steps:\n      - run: |\n          if [ "${R}" != "success" ]; then exit 1; fi\n'
)


def test_ci_gate_job_fails_closed_passes_for_the_standard_gate_job(tmp_path) -> None:
    workflow(tmp_path, CI_GATE_GOOD)
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is None


def test_ci_gate_job_fails_closed_passes_when_the_workflow_has_a_single_job(tmp_path) -> None:
    """A workflow with exactly one job is itself the one required context; no gate needed."""
    workflow(tmp_path, "on:\n  pull_request:\njobs:\n  test:\n    runs-on: ubuntu-latest\n")
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is None


def test_ci_gate_job_fails_closed_fails_when_there_is_no_always_gate_job(tmp_path) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "  build:\n    runs-on: ubuntu-latest\n",
    )
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is not None


def test_ci_gate_job_fails_closed_fails_when_the_gate_job_never_checks_the_result(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "  ci:\n    needs: [test]\n    if: always()\n"
        "    steps:\n      - run: echo done\n",
    )
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is not None


def test_ci_gate_job_fails_closed_passes_for_the_alls_green_gate_job(tmp_path) -> None:
    """Job name does not matter, and neither does the shape of the if: guard."""
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n"
        "  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo lint\n"
        "  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo test\n"
        "  all-tests-pass:\n    needs: [lint, test]\n"
        "    if: ${{ !cancelled() }}\n    steps:\n"
        "      - uses: re-actors/alls-green@b5b5b37504aa4183270bd3d855c52a67f212be35 # v1.3.0\n"
        "        with:\n          jobs: ${{ toJSON(needs) }}\n",
    )
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is None


def test_ci_gate_job_fails_closed_fails_when_the_gate_job_skips_a_dependency(tmp_path) -> None:
    """Delegating to alls-green is not enough if the gate job does not need every job."""
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n"
        "  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo lint\n"
        "  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo test\n"
        "  all-tests-pass:\n    needs: [lint]\n    if: always()\n    steps:\n"
        "      - uses: re-actors/alls-green@b5b5b37504aa4183270bd3d855c52a67f212be35 # v1.3.0\n",
    )
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is not None


def test_needs_parses_a_block_style_list() -> None:
    body = "    needs:\n      - lint\n      - test\n    if: always()\n"
    assert audit._needs(body) == {"lint", "test"}


def test_needs_returns_an_empty_set_with_no_needs_key() -> None:
    assert audit._needs("    if: always()\n") == set()


def test_ci_gate_job_fails_closed_passes_with_a_block_style_needs_list(tmp_path) -> None:
    workflow(
        tmp_path,
        "on:\n  pull_request:\njobs:\n"
        "  lint:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo lint\n"
        "  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo test\n"
        "  ci:\n    needs:\n      - lint\n      - test\n    if: always()\n"
        "    steps:\n      - uses: re-actors/alls-green@abcdef\n",
    )
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is None


def test_ci_gate_job_fails_closed_ignores_a_workflow_with_no_pull_request_trigger(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  schedule:\n    - cron: '0 0 * * *'\njobs:\n"
        "  a:\n    runs-on: ubuntu-latest\n  b:\n    runs-on: ubuntu-latest\n",
    )
    assert audit.ci_gate_job_fails_closed(tmp_path, facts()) is None


def test_dependency_audit_workflow_separate_and_scheduled_passes_for_a_scheduled_pip_audit(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "on:\n  schedule:\n    - cron: '0 0 * * 1'\n"
        "  pull_request:\n    paths: ['pyproject.toml']\n"
        "jobs:\n  audit:\n    steps:\n      - run: pip-audit\n",
        name="pip-audit.yml",
    )
    assert audit.dependency_audit_workflow_separate_and_scheduled(tmp_path, facts()) is None


def test_dependency_audit_workflow_separate_and_scheduled_fails_when_absent(tmp_path) -> None:
    workflow(tmp_path, "jobs:\n  test:\n    runs-on: ubuntu-latest\n")
    assert audit.dependency_audit_workflow_separate_and_scheduled(tmp_path, facts()) is not None


def test_dependency_audit_workflow_separate_and_scheduled_keeps_looking_past_an_unscheduled_one(
    tmp_path,
) -> None:
    workflow(tmp_path, "jobs:\n  audit:\n    steps:\n      - run: pip-audit\n", name="a.yml")
    workflow(tmp_path, "jobs:\n  test:\n    runs-on: ubuntu-latest\n", name="ci.yml")
    assert audit.dependency_audit_workflow_separate_and_scheduled(tmp_path, facts()) is not None


def test_coverage_uploads_on_one_ci_leg_passes_when_a_step_uploads_to_codecov(tmp_path) -> None:
    workflow(
        tmp_path,
        "jobs:\n  test:\n    steps:\n      - uses: codecov/codecov-action@abc # v7\n",
    )
    assert audit.coverage_uploads_on_one_ci_leg(tmp_path, facts()) is None


def test_coverage_uploads_on_one_ci_leg_fails_when_only_diff_cover_runs(tmp_path) -> None:
    workflow(tmp_path, "jobs:\n  test:\n    steps:\n      - run: diff-cover coverage.xml\n")
    assert audit.coverage_uploads_on_one_ci_leg(tmp_path, facts()) == (
        ".github/workflows",
        "no workflow uploads coverage to Codecov",
    )


def test_full_interpreter_matrix_everywhere_passes_for_an_unconditional_matrix(tmp_path) -> None:
    workflow(
        tmp_path,
        "jobs:\n  test:\n    strategy:\n      matrix:\n"
        '        python-version: ["3.11", "3.12", "3.14"]\n',
    )
    assert audit.full_interpreter_matrix_everywhere(tmp_path, facts()) is None


def test_full_interpreter_matrix_everywhere_fails_when_still_narrowed_on_pull_requests(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  test:\n    strategy:\n      matrix:\n"
        "        python-version: ${{ github.event_name == 'pull_request' && "
        "fromJson('[\"3.12\"]') || fromJson('[\"3.11\"]') }}\n",
    )
    assert audit.full_interpreter_matrix_everywhere(tmp_path, facts()) is not None


def test_readme_has_no_ci_badge_code_or_workflow_link_before_content_passes_for_a_clean_hero(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "README.md",
        "# ossemble\n\nAssembles a finished open-source repo.\n\n## Features\n\nstuff\n",
    )
    assert (
        audit.readme_has_no_ci_badge_code_or_workflow_link_before_content(tmp_path, facts()) is None
    )


def test_readme_has_no_ci_badge_code_or_workflow_link_before_content_fails_for_a_leading_code_block(
    tmp_path,
) -> None:
    write(tmp_path, "README.md", "# ossemble\n\n```\npip install\n```\n\n## Features\n")
    assert (
        audit.readme_has_no_ci_badge_code_or_workflow_link_before_content(tmp_path, facts())
        is not None
    )


def test_readme_has_no_ci_badge_code_or_workflow_link_before_content_fails_when_missing(
    tmp_path,
) -> None:
    assert (
        audit.readme_has_no_ci_badge_code_or_workflow_link_before_content(tmp_path, facts())
        is not None
    )


def test_readme_has_no_ci_badge_code_or_workflow_link_before_content_fails_for_a_workflow_link(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "README.md",
        "# ossemble\n\nSee .github/workflows/ci.yml for the gate.\n\n## Features\n",
    )
    assert (
        audit.readme_has_no_ci_badge_code_or_workflow_link_before_content(tmp_path, facts())
        is not None
    )


def test_readme_headings_are_only_the_fixed_set_passes_for_allowed_headings(tmp_path) -> None:
    write(tmp_path, "README.md", "# ossemble\n\n## Features\n\n## Security and limits\n")
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is None


def test_readme_headings_are_only_the_fixed_set_fails_for_a_forbidden_heading(tmp_path) -> None:
    write(tmp_path, "README.md", "# ossemble\n\n## Quick start\n")
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is not None


def test_readme_headings_are_only_the_fixed_set_skips_lines_inside_code_fences(tmp_path) -> None:
    write(
        tmp_path,
        "README.md",
        "# ossemble\n\n## Features\n\n```markdown\n## Quick start\n```\n\n~~~\n## Another\n~~~\n",
    )
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is None


def test_readme_headings_are_only_the_fixed_set_fails_for_the_old_bare_security_heading(
    tmp_path,
) -> None:
    write(tmp_path, "README.md", "# ossemble\n\n## Security\n")
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is not None


def test_readme_headings_are_only_the_fixed_set_fails_when_missing(tmp_path) -> None:
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is not None


def test_readme_headings_are_only_the_fixed_set_passes_for_all_six_headings_in_order(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "README.md",
        "# ossemble\n\n"
        "## Features\n\n## In action\n\n## Fit\n\n## How it compares\n\n"
        "## Security and limits\n\n## Badges\n",
    )
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is None


def test_readme_headings_are_only_the_fixed_set_passes_for_a_subset_in_order(tmp_path) -> None:
    write(
        tmp_path,
        "README.md",
        "# ossemble\n\n## Features\n\n## How it compares\n\n## Badges\n",
    )
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is None


def test_readme_headings_are_only_the_fixed_set_fails_when_out_of_order(tmp_path) -> None:
    write(tmp_path, "README.md", "# ossemble\n\n## Badges\n\n## Features\n")
    assert audit.readme_headings_are_only_the_fixed_set(tmp_path, facts()) is not None


def test_readme_security_section_is_never_only_fails_when_missing(tmp_path) -> None:
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is not None


def test_readme_security_section_is_never_only_passes_without_a_security_section(
    tmp_path,
) -> None:
    write(tmp_path, "README.md", "# ossemble\n\n## Features\n\nstuff\n")
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is None


def test_readme_security_section_is_never_only_passes_for_the_old_bare_security_heading(
    tmp_path,
) -> None:
    write(tmp_path, "README.md", "## Security\n\n- Uses a token\n")
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is None


def test_readme_security_section_is_never_only_fails_with_no_never_items(tmp_path) -> None:
    write(tmp_path, "README.md", "## Security and limits\n\nNothing to see here.\n")
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is not None


def test_readme_security_section_is_never_only_passes_for_a_never_only_checklist(tmp_path) -> None:
    write(
        tmp_path,
        "README.md",
        "## Security and limits\n\n- Never sends a token to a URL\n- ❌ Never phones home\n",
    )
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is None


def test_readme_security_section_is_never_only_passes_for_a_plain_list_after_a_never_lead_in(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "README.md",
        "## Security and limits\n\nThe credential is a token. The tool never:\n\n"
        "- sends telemetry\n- stores a token\n",
    )
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is None


def test_readme_security_section_is_never_only_fails_a_never_lead_in_with_no_list_after_it(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "README.md",
        "## Security and limits\n\nWe will never: say. It also publishes packages.\n",
    )
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is not None


def test_readme_security_section_is_never_only_fails_a_paragraph_between_the_lead_in_and_the_list(
    tmp_path,
) -> None:
    write(
        tmp_path,
        "README.md",
        "## Security and limits\n\nThe tool never:\n\n"
        "It also publishes packages.\n\n- sends telemetry\n",
    )
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is not None


def test_readme_security_section_is_never_only_fails_a_thematic_break_after_the_lead_in(
    tmp_path,
) -> None:
    for rule in ("- - -", "* * *", "-  -  -"):
        write(tmp_path, "README.md", f"## Security and limits\n\nThe tool never:\n\n{rule}\n")
        assert audit.readme_security_section_is_never_only(tmp_path, facts()) is not None


def test_readme_security_section_is_never_only_passes_the_repo_readme() -> None:
    root = Path(__file__).resolve().parents[1]
    assert audit.readme_security_section_is_never_only(root, facts()) is None


def test_readme_security_section_is_never_only_fails_when_a_checked_item_appears(tmp_path) -> None:
    write(
        tmp_path,
        "README.md",
        "## Security and limits\n\n- ✅ Uses a token\n- ❌ Never phones home\n",
    )
    assert audit.readme_security_section_is_never_only(tmp_path, facts()) is not None


# --- readme_check_exec_flag_is_true ----------------------------------------------------------


def test_readme_check_exec_flag_is_true_passes_when_the_workflow_is_missing(tmp_path) -> None:
    assert audit.readme_check_exec_flag_is_true(tmp_path, facts()) is None


def test_readme_check_exec_flag_is_true_passes_when_readmerlin_is_not_used(tmp_path) -> None:
    write(
        tmp_path,
        ".github/workflows/readme-check.yml",
        "jobs:\n  readmerlin:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n",
    )
    assert audit.readme_check_exec_flag_is_true(tmp_path, facts()) is None


def test_readme_check_exec_flag_is_true_passes_when_exec_is_true(tmp_path) -> None:
    write(
        tmp_path,
        ".github/workflows/readme-check.yml",
        "jobs:\n  readmerlin:\n    steps:\n"
        "      - uses: oficiallyAkshay/readmerlin@63f78b5379bcdeff23a443ecf165ceb43544eebb"
        " # v1.0.2\n"
        "        with:\n"
        '          exec: "true"\n',
    )
    assert audit.readme_check_exec_flag_is_true(tmp_path, facts()) is None


def test_readme_check_exec_flag_is_true_fails_when_exec_is_missing(tmp_path) -> None:
    write(
        tmp_path,
        ".github/workflows/readme-check.yml",
        "jobs:\n  readmerlin:\n    steps:\n"
        "      - uses: oficiallyAkshay/readmerlin@63f78b5379bcdeff23a443ecf165ceb43544eebb"
        " # v1.0.2\n",
    )
    assert audit.readme_check_exec_flag_is_true(tmp_path, facts()) is not None


def test_readme_check_exec_flag_is_true_fails_when_exec_is_false(tmp_path) -> None:
    write(
        tmp_path,
        ".github/workflows/readme-check.yml",
        "jobs:\n  readmerlin:\n    steps:\n"
        "      - uses: oficiallyAkshay/readmerlin@63f78b5379bcdeff23a443ecf165ceb43544eebb"
        " # v1.0.2\n"
        "        with:\n"
        '          exec: "false"\n',
    )
    assert audit.readme_check_exec_flag_is_true(tmp_path, facts()) is not None


def test_no_lockfile_committed_passes_without_a_lockfile(tmp_path) -> None:
    assert audit.no_lockfile_committed(tmp_path, facts()) is None


def test_no_lockfile_committed_fails_when_uv_lock_is_present_outside_a_git_repo(tmp_path) -> None:
    write(tmp_path, "uv.lock", "")
    assert audit.no_lockfile_committed(tmp_path, facts()) is not None


def test_no_lockfile_committed_passes_when_a_lockfile_exists_but_is_gitignored_and_untracked(
    tmp_path,
) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, ".gitignore", "uv.lock\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Ignore uv.lock"], cwd=tmp_path, check=True)
    write(tmp_path, "uv.lock", "# untracked, local only\n")

    assert audit.no_lockfile_committed(tmp_path, facts()) is None


def test_no_lockfile_committed_fails_when_a_lockfile_is_tracked_by_git(tmp_path) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "uv.lock", "# tracked\n")
    subprocess.run(["git", "add", "uv.lock"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add uv.lock"], cwd=tmp_path, check=True)

    assert audit.no_lockfile_committed(tmp_path, facts()) is not None


# --- only_clonometer_pushes_to_badges_branch --------------------------------------------------


def test_only_clonometer_pushes_to_badges_branch_passes_with_no_badges_push_at_all(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "      - run: uv run pytest\n",
    )
    assert audit.only_clonometer_pushes_to_badges_branch(tmp_path, facts()) is None


def test_only_clonometer_pushes_to_badges_branch_exempts_a_workflow_that_uses_clonometer(
    tmp_path,
) -> None:
    """Exempt by file, per the rule text: this workflow's own git commands never matter."""
    workflow(
        tmp_path,
        "jobs:\n  badges:\n    steps:\n"
        "      - uses: oficiallyAkshay/clonometer@2c82a8779a68d2babb1e5e856d2ae69253dcd611"
        " # v1\n"
        "      - run: git push origin HEAD:badges\n",
    )
    assert audit.only_clonometer_pushes_to_badges_branch(tmp_path, facts()) is None


def test_only_clonometer_pushes_to_badges_branch_fails_on_a_head_colon_badges_push(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "      - run: git push origin HEAD:badges\n",
    )
    result = audit.only_clonometer_pushes_to_badges_branch(tmp_path, facts())
    assert result is not None
    file_, _message = result
    assert file_ == ".github/workflows/ci.yml"


def test_only_clonometer_pushes_to_badges_branch_fails_on_git_init_dash_b_badges(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - run: git init -b badges\n",
    )
    assert audit.only_clonometer_pushes_to_badges_branch(tmp_path, facts()) is not None


def test_only_clonometer_pushes_to_badges_branch_fails_on_a_forced_push_to_badges(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - run: git push --force origin badges\n",
    )
    assert audit.only_clonometer_pushes_to_badges_branch(tmp_path, facts()) is not None


def test_no_001_does_not_fire_on_a_javascript_repo_with_a_committed_package_lock(
    tmp_path,
) -> None:
    """NO-001's basis is uv resolving a Python dev group; it must not bind a JS action."""
    init_git_repo(tmp_path)
    write(tmp_path, "action.yml", "runs:\n  using: node20\n  main: dist/index.js\n")
    write(tmp_path, "package-lock.json", "{}\n")
    subprocess.run(["git", "add", "action.yml", "package-lock.json"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add the action"], cwd=tmp_path, check=True)

    rows = audit.gaps(tmp_path)

    assert "NO-001" not in {row["id"] for row in rows}


def test_no_001_still_fires_on_a_python_repo_with_a_committed_lockfile(tmp_path) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "pyproject.toml", "[project]\nname = 'x'\nversion = '0'\n")
    write(tmp_path, "uv.lock", "# tracked\n")
    subprocess.run(["git", "add", "pyproject.toml", "uv.lock"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add uv.lock"], cwd=tmp_path, check=True)

    rows = audit.gaps(tmp_path)

    assert "NO-001" in {row["id"] for row in rows}


def test_tracked_files_returns_none_outside_a_git_repo(tmp_path) -> None:
    assert audit._tracked_files(tmp_path) is None


def test_tracked_files_returns_none_when_git_ls_files_fails(tmp_path, monkeypatch) -> None:
    init_git_repo(tmp_path)

    def failing_run_git(root, *args):
        return subprocess.CompletedProcess(args, 1, stdout="", stderr="fatal: error")

    monkeypatch.setattr(audit, "_run_git", failing_run_git)

    assert audit._tracked_files(tmp_path) is None


def test_zero_tokens_beyond_builtin_github_token_passes_with_only_the_built_in_token(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - env:\n          T: ${{ secrets.GITHUB_TOKEN }}\n",
    )
    assert audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts()) is None


def test_zero_tokens_beyond_builtin_github_token_fails_for_another_secret(tmp_path) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - env:\n          T: ${{ secrets.NPM_TOKEN }}\n",
    )
    result = audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts())
    assert result is not None
    assert "unless recorded under optins in .ossemble/state.json" in result[1]


def test_zero_tokens_beyond_builtin_github_token_passes_for_a_secret_listed_under_optins_as_a_list(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - env:\n          T: ${{ secrets.NPM_TOKEN }}\n",
    )
    write(tmp_path, ".ossemble/state.json", json.dumps({"optins": ["NPM_TOKEN"]}))
    assert audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts()) is None


def test_zero_tokens_beyond_builtin_github_token_passes_for_a_secret_listed_under_optins_object(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - env:\n          T: ${{ secrets.NPM_TOKEN }}\n",
    )
    write(
        tmp_path,
        ".ossemble/state.json",
        json.dumps({"optins": {"NPM_TOKEN": "needed to publish"}}),
    )
    assert audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts()) is None


def test_zero_tokens_beyond_builtin_github_token_fails_for_a_secret_not_listed_under_optins(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  build:\n    steps:\n      - env:\n          T: ${{ secrets.NPM_TOKEN }}\n",
    )
    write(tmp_path, ".ossemble/state.json", json.dumps({"optins": ["OTHER_TOKEN"]}))
    assert audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts()) is not None


def test_commit_identity_is_noreply_passes_for_a_noreply_author(tmp_path) -> None:
    init_git_repo(tmp_path)
    assert audit.commit_identity_is_noreply(tmp_path, facts()) is None


def test_commit_identity_is_noreply_fails_for_a_personal_looking_email(tmp_path) -> None:
    init_git_repo(tmp_path, author_email="person@example.com")
    assert audit.commit_identity_is_noreply(tmp_path, facts()) is not None


def test_commit_identity_is_noreply_passes_for_an_author_under_a_reserved_domain(
    tmp_path,
) -> None:
    init_git_repo(tmp_path, author_email="build-bot@factory.invalid")
    assert audit.commit_identity_is_noreply(tmp_path, facts()) is None


def test_commit_identity_is_noreply_fails_for_a_real_domain_that_reads_noreply(tmp_path) -> None:
    init_git_repo(tmp_path, author_email="noreply@gmail.com")
    assert audit.commit_identity_is_noreply(tmp_path, facts()) is not None


def test_audit_reports_a_gap_for_a_company_domain_noreply_author(tmp_path) -> None:
    init_git_repo(tmp_path, author_email="noreply@mycompany.com")

    assert "PRV-001" in [row["id"] for row in audit.gaps(tmp_path)]


def test_commit_identity_is_noreply_fails_when_git_cannot_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(audit, "_run_git", lambda root, *args: None)
    assert audit.commit_identity_is_noreply(tmp_path, facts()) is not None


def test_state_file_holds_only_allowed_keys_passes_without_a_state_file(tmp_path) -> None:
    assert audit.state_file_holds_only_allowed_keys(tmp_path, facts()) is None


def test_state_file_holds_only_allowed_keys_passes_with_only_allowed_keys(tmp_path) -> None:
    write(tmp_path, ".ossemble/state.json", json.dumps({"scope": {}, "lowered": []}))
    assert audit.state_file_holds_only_allowed_keys(tmp_path, facts()) is None


def test_state_file_holds_only_allowed_keys_fails_for_an_undeclared_key(tmp_path) -> None:
    write(tmp_path, ".ossemble/state.json", json.dumps({"scope": {}, "mystery": 1}))
    assert audit.state_file_holds_only_allowed_keys(tmp_path, facts()) is not None


def test_no_gate_lowering_left_open_at_finish_stage_passes_with_an_empty_state_file(
    tmp_path,
) -> None:
    write(tmp_path, ".ossemble/state.json", "{}")
    assert audit.no_gate_lowering_left_open_at_finish_stage(tmp_path, facts()) is None


def test_no_gate_lowering_left_open_at_finish_stage_passes_without_a_lowered_entry(
    tmp_path,
) -> None:
    write(tmp_path, ".ossemble/state.json", json.dumps({"lowered": []}))
    assert audit.no_gate_lowering_left_open_at_finish_stage(tmp_path, facts()) is None


def test_no_gate_lowering_left_open_at_finish_stage_fails_when_a_gate_is_still_lowered(
    tmp_path,
) -> None:
    write(tmp_path, ".ossemble/state.json", json.dumps({"lowered": [{"gate": "coverage"}]}))
    assert audit.no_gate_lowering_left_open_at_finish_stage(tmp_path, facts()) is not None


def test_coverage_floor_at_least_seventy_passes_at_the_floor(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[tool.coverage.report]\nfail_under = 70\n")
    assert audit.coverage_floor_at_least_seventy(tmp_path, facts()) is None


def test_coverage_floor_at_least_seventy_fails_when_pyproject_toml_is_missing(tmp_path) -> None:
    assert audit.coverage_floor_at_least_seventy(tmp_path, facts()) is not None


def test_coverage_floor_at_least_seventy_fails_below_the_floor(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[tool.coverage.report]\nfail_under = 50\n")
    assert audit.coverage_floor_at_least_seventy(tmp_path, facts()) is not None


def test_coverage_floor_is_100_line_and_branch_passes_at_100_with_branch_on(tmp_path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        "[tool.coverage.report]\nfail_under = 100\n\n[tool.coverage.run]\nbranch = true\n",
    )
    assert audit.coverage_floor_is_100_line_and_branch(tmp_path, facts()) is None


def test_coverage_floor_is_100_line_and_branch_fails_when_pyproject_toml_is_missing(
    tmp_path,
) -> None:
    assert audit.coverage_floor_is_100_line_and_branch(tmp_path, facts()) is not None


def test_coverage_floor_is_100_line_and_branch_fails_below_100(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[tool.coverage.report]\nfail_under = 91\n")
    assert audit.coverage_floor_is_100_line_and_branch(tmp_path, facts()) is not None


def test_coverage_floor_is_100_line_and_branch_fails_when_branch_coverage_is_off(tmp_path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        "[tool.coverage.report]\nfail_under = 100\n\n[tool.coverage.run]\nbranch = false\n",
    )
    assert audit.coverage_floor_is_100_line_and_branch(tmp_path, facts()) is not None


def test_pragma_no_cover_only_on_main_guard_with_reason_passes_on_a_main_guard(tmp_path) -> None:
    write(
        tmp_path,
        "m.py",
        'if __name__ == "__main__":  # pragma: no cover -- exercised'
        " by running the script\n    pass\n",
    )
    assert audit.pragma_no_cover_only_on_main_guard_with_reason(tmp_path, facts()) is None


def test_pragma_no_cover_only_on_main_guard_with_reason_fails_outside_a_main_guard(
    tmp_path,
) -> None:
    # Built by concatenation, not one literal, so this repo's own audit does
    # not read the marker below as a pragma comment in this test file.
    marker = "# pragma" + ": no cover -- unreachable"
    write(tmp_path, "m.py", f"def f():  {marker}\n    pass\n")
    assert audit.pragma_no_cover_only_on_main_guard_with_reason(tmp_path, facts()) is not None


def test_pragma_no_cover_only_on_main_guard_with_reason_fails_without_a_trailing_reason(
    tmp_path,
) -> None:
    marker = "# pragma" + ": no cover"
    write(tmp_path, "m.py", f'if __name__ == "__main__":  {marker}\n    pass\n')
    assert audit.pragma_no_cover_only_on_main_guard_with_reason(tmp_path, facts()) is not None


def test_pragma_no_cover_only_on_main_guard_with_reason_skips_a_symlinked_py_file(
    tmp_path,
) -> None:
    marker = "# pragma" + ": no cover"
    outside = write(
        tmp_path.parent, f"{tmp_path.name}-outside.py", f"def f():  {marker}\n    pass\n"
    )
    link = tmp_path / "link.py"
    link.symlink_to(outside)
    assert audit.pragma_no_cover_only_on_main_guard_with_reason(tmp_path, facts()) is None


def test_pragma_no_cover_only_on_main_guard_with_reason_skips_a_directory_named_like_a_py_file(
    tmp_path,
) -> None:
    (tmp_path / "weird.py").mkdir()
    assert audit.pragma_no_cover_only_on_main_guard_with_reason(tmp_path, facts()) is None


def test_pragma_no_cover_only_on_main_guard_with_reason_scans_only_git_tracked_py_files(
    tmp_path,
) -> None:
    # A dependency under .venv/ is never tracked, so a git-tracked repo must
    # never see it, even though a plain filesystem walk would.
    init_git_repo(tmp_path)
    marker = "# pragma" + ": no cover -- unreachable"
    write(tmp_path, ".venv/lib/dep.py", f"def f():  {marker}\n    pass\n")
    write(tmp_path, "real.py", "def f():\n    pass\n")
    subprocess.run(["git", "add", "real.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "Add real.py"], cwd=tmp_path, check=True)

    assert audit.pragma_no_cover_only_on_main_guard_with_reason(tmp_path, facts()) is None


# --------------------------------------------------------------- api probes


def test_auto_merge_and_delete_branch_enabled_passes_when_both_are_on(tmp_path) -> None:
    settings = {"allow_auto_merge": True, "delete_branch_on_merge": True}
    assert (
        audit.auto_merge_and_delete_branch_enabled(tmp_path, facts(repo_settings=settings)) is None
    )


def test_auto_merge_and_delete_branch_enabled_fails_when_auto_merge_is_off(tmp_path) -> None:
    settings = {"allow_auto_merge": False, "delete_branch_on_merge": True}
    assert (
        audit.auto_merge_and_delete_branch_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


def test_auto_merge_and_delete_branch_enabled_fails_when_delete_branch_is_off(tmp_path) -> None:
    settings = {"allow_auto_merge": True, "delete_branch_on_merge": False}
    assert (
        audit.auto_merge_and_delete_branch_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


def test_merge_strategy_is_rebase_only_passes_for_rebase_only(tmp_path) -> None:
    settings = {
        "allow_rebase_merge": True,
        "allow_squash_merge": False,
        "allow_merge_commit": False,
    }
    assert audit.merge_strategy_is_rebase_only(tmp_path, facts(repo_settings=settings)) is None


def test_merge_strategy_is_rebase_only_fails_when_rebase_merge_is_off(tmp_path) -> None:
    settings = {
        "allow_rebase_merge": False,
        "allow_squash_merge": False,
        "allow_merge_commit": False,
    }
    assert audit.merge_strategy_is_rebase_only(tmp_path, facts(repo_settings=settings)) is not None


def test_merge_strategy_is_rebase_only_fails_when_squash_is_also_allowed(tmp_path) -> None:
    settings = {"allow_rebase_merge": True, "allow_squash_merge": True, "allow_merge_commit": False}
    assert audit.merge_strategy_is_rebase_only(tmp_path, facts(repo_settings=settings)) is not None


def test_merge_strategy_is_rebase_only_fails_when_merge_commit_is_also_allowed(tmp_path) -> None:
    settings = {"allow_rebase_merge": True, "allow_squash_merge": False, "allow_merge_commit": True}
    assert audit.merge_strategy_is_rebase_only(tmp_path, facts(repo_settings=settings)) is not None


def test_wiki_and_projects_disabled_passes_when_both_are_off(tmp_path) -> None:
    settings = {"has_wiki": False, "has_projects": False}
    assert audit.wiki_and_projects_disabled(tmp_path, facts(repo_settings=settings)) is None


def test_wiki_and_projects_disabled_fails_when_the_wiki_is_on(tmp_path) -> None:
    settings = {"has_wiki": True, "has_projects": False}
    assert audit.wiki_and_projects_disabled(tmp_path, facts(repo_settings=settings)) is not None


def test_wiki_and_projects_disabled_fails_when_the_projects_tab_is_on(tmp_path) -> None:
    settings = {"has_wiki": False, "has_projects": True}
    assert audit.wiki_and_projects_disabled(tmp_path, facts(repo_settings=settings)) is not None


def test_dependabot_alerts_and_security_updates_enabled_passes_when_enabled(tmp_path) -> None:
    settings = {"security_and_analysis": {"dependabot_security_updates": {"status": "enabled"}}}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings)
        )
        is None
    )


def test_dependabot_alerts_and_security_updates_enabled_fails_when_disabled(tmp_path) -> None:
    settings = {"security_and_analysis": {"dependabot_security_updates": {"status": "disabled"}}}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings)
        )
        is not None
    )


def test_dependabot_alerts_and_security_updates_enabled_passes_via_the_private_repo_fallback(
    tmp_path,
) -> None:
    """A private repo without Advanced Security omits security_and_analysis entirely."""
    settings: dict = {}
    fallback = {"enabled": True, "paused": False}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings, automated_security_fixes=fallback)
        )
        is None
    )


def test_dependabot_alerts_and_security_updates_enabled_fails_when_the_fallback_is_disabled(
    tmp_path,
) -> None:
    settings: dict = {}
    fallback = {"enabled": False, "paused": False}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings, automated_security_fixes=fallback)
        )
        is not None
    )


def test_dependabot_alerts_and_security_updates_enabled_fails_when_the_fallback_is_paused(
    tmp_path,
) -> None:
    settings: dict = {}
    fallback = {"enabled": True, "paused": True}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings, automated_security_fixes=fallback)
        )
        is not None
    )


def test_dependabot_alerts_and_security_updates_enabled_fails_when_the_fallback_is_unreadable(
    tmp_path,
) -> None:
    settings: dict = {}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings, automated_security_fixes=None)
        )
        is not None
    )


def test_dependabot_alerts_and_security_updates_enabled_treats_null_analysis_as_missing(
    tmp_path,
) -> None:
    settings = {"security_and_analysis": None}
    fallback = {"enabled": True, "paused": False}
    assert (
        audit.dependabot_alerts_and_security_updates_enabled(
            tmp_path, facts(repo_settings=settings, automated_security_fixes=fallback)
        )
        is None
    )


def test_topics_are_set_passes_with_topics(tmp_path) -> None:
    settings = {"topics": ["skill", "agent"]}
    assert audit.topics_are_set(tmp_path, facts(repo_settings=settings)) is None


def test_topics_are_set_fails_without_topics(tmp_path) -> None:
    settings = {"topics": []}
    assert audit.topics_are_set(tmp_path, facts(repo_settings=settings)) is not None


def test_secret_scanning_and_push_protection_enabled_passes_when_both_are_on(tmp_path) -> None:
    settings = {
        "security_and_analysis": {
            "secret_scanning": {"status": "enabled"},
            "secret_scanning_push_protection": {"status": "enabled"},
        }
    }
    assert (
        audit.secret_scanning_and_push_protection_enabled(tmp_path, facts(repo_settings=settings))
        is None
    )


def test_secret_scanning_and_push_protection_enabled_fails_when_secret_scanning_is_off(
    tmp_path,
) -> None:
    settings = {
        "security_and_analysis": {
            "secret_scanning": {"status": "disabled"},
            "secret_scanning_push_protection": {"status": "enabled"},
        }
    }
    assert (
        audit.secret_scanning_and_push_protection_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


def test_secret_scanning_and_push_protection_enabled_fails_when_push_protection_is_off(
    tmp_path,
) -> None:
    settings = {
        "security_and_analysis": {
            "secret_scanning": {"status": "enabled"},
            "secret_scanning_push_protection": {"status": "disabled"},
        }
    }
    assert (
        audit.secret_scanning_and_push_protection_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


def test_secret_scanning_and_push_protection_enabled_fails_when_security_and_analysis_is_null(
    tmp_path,
) -> None:
    settings = {"security_and_analysis": None}
    assert (
        audit.secret_scanning_and_push_protection_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


def test_copilot_autofix_for_codeql_enabled_passes_when_enabled(tmp_path) -> None:
    settings = {"security_and_analysis": {"copilot_autofix": {"status": "enabled"}}}
    assert audit.copilot_autofix_for_codeql_enabled(tmp_path, facts(repo_settings=settings)) is None


def test_copilot_autofix_for_codeql_enabled_fails_when_disabled(tmp_path) -> None:
    settings = {"security_and_analysis": {"copilot_autofix": {"status": "disabled"}}}
    assert (
        audit.copilot_autofix_for_codeql_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


def test_copilot_autofix_for_codeql_enabled_fails_when_security_and_analysis_is_null(
    tmp_path,
) -> None:
    settings = {"security_and_analysis": None}
    assert (
        audit.copilot_autofix_for_codeql_enabled(tmp_path, facts(repo_settings=settings))
        is not None
    )


GOOD_RULESET = {
    "enforcement": "active",
    "bypass_actors": [],
    "rules": [
        {"type": "pull_request", "parameters": {}},
        {
            "type": "required_status_checks",
            "parameters": {"required_status_checks": [{"context": "ci"}]},
        },
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "required_linear_history"},
    ],
}


def test_ruleset_requires_ci_check_passes_for_the_standard_ruleset(tmp_path) -> None:
    assert audit.ruleset_requires_ci_check(tmp_path, facts(ruleset=GOOD_RULESET)) is None


def test_ruleset_requires_ci_check_fails_when_no_ruleset_was_found(tmp_path) -> None:
    assert audit.ruleset_requires_ci_check(tmp_path, facts()) is not None


def test_ruleset_requires_ci_check_fails_when_the_ci_context_is_missing(tmp_path) -> None:
    broken = {**GOOD_RULESET, "rules": [{"type": "pull_request", "parameters": {}}]}
    assert audit.ruleset_requires_ci_check(tmp_path, facts(ruleset=broken)) is not None


def test_ruleset_requires_ci_check_fails_when_not_active(tmp_path) -> None:
    broken = {**GOOD_RULESET, "enforcement": "disabled"}
    assert audit.ruleset_requires_ci_check(tmp_path, facts(ruleset=broken)) is not None


def test_ruleset_requires_ci_check_fails_when_it_has_bypass_actors(tmp_path) -> None:
    broken = {**GOOD_RULESET, "bypass_actors": [{"actor_id": 1}]}
    assert audit.ruleset_requires_ci_check(tmp_path, facts(ruleset=broken)) is not None


def test_ruleset_requires_ci_check_fails_when_it_does_not_require_a_pull_request(tmp_path) -> None:
    broken = {
        **GOOD_RULESET,
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {"required_status_checks": [{"context": "ci"}]},
            }
        ],
    }
    assert audit.ruleset_requires_ci_check(tmp_path, facts(ruleset=broken)) is not None


def test_ruleset_blocks_history_rewrites_passes_for_the_standard_ruleset(tmp_path) -> None:
    assert audit.ruleset_blocks_history_rewrites(tmp_path, facts(ruleset=GOOD_RULESET)) is None


def test_ruleset_blocks_history_rewrites_fails_when_deletion_is_not_blocked(tmp_path) -> None:
    broken = {
        **GOOD_RULESET,
        "rules": [{"type": "non_fast_forward"}, {"type": "required_linear_history"}],
    }
    assert audit.ruleset_blocks_history_rewrites(tmp_path, facts(ruleset=broken)) is not None


def test_ruleset_blocks_history_rewrites_fails_when_no_ruleset_was_found(tmp_path) -> None:
    assert audit.ruleset_blocks_history_rewrites(tmp_path, facts()) is not None


def test_ruleset_never_requires_reviews_or_thread_resolution_passes_for_the_standard_ruleset(
    tmp_path,
) -> None:
    assert (
        audit.ruleset_never_requires_reviews_or_thread_resolution(
            tmp_path, facts(ruleset=GOOD_RULESET)
        )
        is None
    )


def test_ruleset_never_requires_reviews_or_thread_resolution_fails_when_no_ruleset_was_found(
    tmp_path,
) -> None:
    assert audit.ruleset_never_requires_reviews_or_thread_resolution(tmp_path, facts()) is not None


def test_ruleset_never_requires_reviews_or_thread_resolution_fails_when_threads_must_resolve(
    tmp_path,
) -> None:
    broken = {
        "rules": [
            {"type": "pull_request", "parameters": {"required_review_thread_resolution": True}},
        ]
    }
    assert (
        audit.ruleset_never_requires_reviews_or_thread_resolution(tmp_path, facts(ruleset=broken))
        is not None
    )


def test_ruleset_never_requires_reviews_or_thread_resolution_fails_when_reviews_are_required(
    tmp_path,
) -> None:
    broken = {
        "rules": [
            {"type": "pull_request", "parameters": {"required_approving_review_count": 1}},
        ]
    }
    assert (
        audit.ruleset_never_requires_reviews_or_thread_resolution(tmp_path, facts(ruleset=broken))
        is not None
    )


def test_ruleset_never_requires_reviews_or_thread_resolution_fails_when_branches_must_be_up_to_date(
    tmp_path,
) -> None:
    broken = {
        "rules": [
            {
                "type": "required_status_checks",
                "parameters": {"strict_required_status_checks_policy": True},
            },
        ]
    }
    assert (
        audit.ruleset_never_requires_reviews_or_thread_resolution(tmp_path, facts(ruleset=broken))
        is not None
    )


# --------------------------------------------------------- language scoping


def test_gather_facts_sets_language_to_python_when_pyproject_toml_exists(tmp_path) -> None:
    write(tmp_path, "pyproject.toml", "[project]\ndependencies = []\n")

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "python"


def test_gather_facts_sets_language_to_other_without_pyproject_or_git(tmp_path) -> None:
    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "other"


def test_gather_facts_sets_language_to_python_from_a_tracked_py_file_outside_tests(
    tmp_path,
) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "scripts/tool.py", "print('hi')\n")
    subprocess.run(["git", "add", "scripts/tool.py"], cwd=tmp_path, check=True)

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "python"


def test_gather_facts_sets_language_to_other_when_the_only_py_file_is_under_tests(
    tmp_path,
) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "tests/test_thing.py", "def test_it(): pass\n")
    write(tmp_path, "notes.txt", "not python\n")
    subprocess.run(["git", "add", "tests/test_thing.py", "notes.txt"], cwd=tmp_path, check=True)

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "other"


def test_gather_facts_sets_language_to_other_when_the_only_py_file_is_under_a_dot_dir(
    tmp_path,
) -> None:
    """A `.py` file under a dot-prefixed directory, a plugin shim say, is not the repo's source."""
    init_git_repo(tmp_path)
    write(tmp_path, ".hermes-plugin/__init__.py", "print('hi')\n")
    subprocess.run(["git", "add", ".hermes-plugin/__init__.py"], cwd=tmp_path, check=True)

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "other"


def test_audit_of_a_non_python_repo_has_no_pyproject_rows(tmp_path) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "README.md", "# a markdown-only repo\n")

    rows = audit.gaps(tmp_path)

    assert {row["id"] for row in rows}.isdisjoint({"STR-001", "STR-002", "TST-001", "TST-002"})


def test_gather_facts_sets_language_to_other_when_py_files_are_a_typescript_actions_helpers(
    tmp_path,
) -> None:
    """A TypeScript action with a handful of helper `.py` scripts is not a Python repo."""
    init_git_repo(tmp_path)
    write(tmp_path, "src/main.ts", "export {}\n")
    write(tmp_path, "src/other.ts", "export {}\n")
    write(tmp_path, "src/setup.ts", "export {}\n")
    write(tmp_path, "__tests__/helpers/one.py", "print('one')\n")
    write(tmp_path, "__tests__/helpers/two.py", "print('two')\n")
    subprocess.run(
        [
            "git",
            "add",
            "src/main.ts",
            "src/other.ts",
            "src/setup.ts",
            "__tests__/helpers/one.py",
            "__tests__/helpers/two.py",
        ],
        cwd=tmp_path,
        check=True,
    )

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "other"


def test_gather_facts_sets_language_to_python_when_py_is_the_majority_extension(
    tmp_path,
) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "src/a.py", "print('a')\n")
    write(tmp_path, "src/b.py", "print('b')\n")
    write(tmp_path, "src/c.sh", "echo c\n")
    subprocess.run(["git", "add", "src/a.py", "src/b.py", "src/c.sh"], cwd=tmp_path, check=True)

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "python"


def test_gather_facts_sets_language_to_python_from_a_top_level_requirements_file(
    tmp_path,
) -> None:
    write(tmp_path, "requirements-dev.txt", "pytest\n")

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "python"


def test_gather_facts_sets_language_to_python_from_setup_py(tmp_path) -> None:
    write(tmp_path, "setup.py", "from setuptools import setup\nsetup()\n")

    result = audit._gather_facts(tmp_path, use_api=False)

    assert result["language"] == "python"


def test_audit_of_a_python_repo_without_pyproject_still_flags_str_001(tmp_path) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, "app.py", "print('hi')\n")
    subprocess.run(["git", "add", "app.py"], cwd=tmp_path, check=True)

    rows = audit.gaps(tmp_path)

    assert "STR-001" in {row["id"] for row in rows}


# ------------------------------------------- unverified GitHub settings without an origin to read

_API_RULE_IDS = [
    "CI-001",
    "CI-002",
    "NO-004",
    "SET-001",
    "SET-002",
    "SET-003",
    "SET-004",
    "SET-005",
    "SET-006",
    "SET-007",
]


@pytest.mark.parametrize(
    "origin",
    [None, "https://github.com/octocat/repo/"],
    ids=["no-origin", "trailing-slash"],
)
def test_run_with_api_lists_every_settings_and_ruleset_rule_unverified_without_a_readable_origin(
    tmp_path, capsys, monkeypatch, origin
) -> None:
    init_git_repo(tmp_path)
    if origin is not None:
        subprocess.run(["git", "remote", "add", "origin", origin], cwd=tmp_path, check=True)

    def no_gh(path):
        raise AssertionError(f"gh api {path} was called")

    monkeypatch.setattr(audit, "_gh_api", no_gh)

    audit.run(argparse.Namespace(path=str(tmp_path), as_json=True, api=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["unverified"] == _API_RULE_IDS
    assert not {row["id"] for row in payload["gaps"]} & set(_API_RULE_IDS)


# ------------------------------------------- workflow rules at any indentation

_TWO_SPACE_WORKFLOW = """\
name: ci
on:
  pull_request:
  push:
    branches: [main]
permissions: {}
concurrency:
  group: ci-${{ github.event_name == 'pull_request' && github.ref || github.sha }}
  cancel-in-progress: true
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: suzuki-shunsuke/pinact-action@0123456789abcdef0123456789abcdef01234567 # v1
        with:
          verify: "true"
# a comment at the left edge does not end the jobs block
  lint:
    runs-on: ubuntu-latest
    steps:
      - run: echo lint
"""

_WORKFLOW_PROBES = {
    "HRD-003": audit.job_timeout_minutes_set,
    "CI-003": audit.concurrency_keyed_by_ref_on_pr_and_sha_on_push,
    "CI-004": audit.ci_gate_job_fails_closed,
    "HRD-014": audit.pinact_verify_runs_on_pull_request,
}


def _workflow_rule_results(root: Path, text: str) -> dict:
    workflow(root, text)
    return {rule_id: probe(root, facts()) for rule_id, probe in _WORKFLOW_PROBES.items()}


def test_workflow_rules_give_the_same_results_at_two_and_four_spaces(tmp_path) -> None:
    four_space = re.sub(
        r"^( +)", lambda match: match.group(1) * 2, _TWO_SPACE_WORKFLOW, flags=re.MULTILINE
    )
    (tmp_path / "two").mkdir()
    (tmp_path / "four").mkdir()

    two = _workflow_rule_results(tmp_path / "two", _TWO_SPACE_WORKFLOW)
    four = _workflow_rule_results(tmp_path / "four", four_space)

    assert two == {
        "HRD-003": (".github/workflows/ci.yml", "job 'lint' has no timeout-minutes"),
        "CI-003": None,
        "CI-004": (".github/workflows/ci.yml", "no job runs regardless of its dependencies"),
        "HRD-014": None,
    }
    assert four == two


def test_jobs_ends_at_the_next_top_level_key(tmp_path) -> None:
    text = "jobs:\n    build:\n        runs-on: x\nenv:\n    FOO: bar\n"
    assert list(audit._jobs(text)) == ["build"]


def test_jobs_is_empty_for_a_jobs_key_with_nothing_under_it() -> None:
    assert audit._jobs("jobs:\nname: ci\n") == {}


# ------------------------------------------- no-reply author email over the history


def _commit(root: Path, email: str, message: str) -> str:
    subprocess.run(["git", "config", "user.email", email], cwd=root, check=True)
    write(root, "log.txt", message)
    subprocess.run(["git", "add", "log.txt"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _history_with_a_personal_commit_under_the_newest(root: Path) -> dict[str, str]:
    """First (personal) -> start (no-reply) -> middle (personal) -> newest (no-reply)."""
    init_git_repo(root, author_email="person@example.com")
    shas = {
        "start": _commit(root, "1+owner@users.noreply.github.com", "start"),
        "middle": _commit(root, "person@example.com", "middle"),
    }
    shas["newest"] = _commit(root, "1+owner@users.noreply.github.com", "newest")
    return shas


def test_commit_identity_is_noreply_fails_on_a_commit_older_than_the_newest(tmp_path) -> None:
    shas = _history_with_a_personal_commit_under_the_newest(tmp_path)

    result = audit.commit_identity_is_noreply(tmp_path, facts())

    assert result == (
        ".",
        (
            f"commit {shas['middle'][:12]} has an author email that is not a no-reply address: "
            "person@example.com"
        ),
    )


def test_commit_identity_is_noreply_fails_on_an_older_commit_after_the_starting_commit(
    tmp_path,
) -> None:
    shas = _history_with_a_personal_commit_under_the_newest(tmp_path)
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": shas["start"]}))

    result = audit.commit_identity_is_noreply(tmp_path, facts())

    assert result is not None
    assert result[1].startswith(f"commit {shas['middle'][:12]} ")


def test_commit_identity_is_noreply_passes_when_every_commit_after_the_start_is_noreply(
    tmp_path,
) -> None:
    shas = _history_with_a_personal_commit_under_the_newest(tmp_path)
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": shas["middle"]}))

    assert audit.commit_identity_is_noreply(tmp_path, facts()) is None


def test_commit_identity_is_noreply_fails_when_the_starting_commit_is_unknown(tmp_path) -> None:
    init_git_repo(tmp_path)
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": "0" * 40}))

    result = audit.commit_identity_is_noreply(tmp_path, facts())

    assert result == (".", f"cannot read the commits after noreply_since {'0' * 40}")


def test_commit_identity_is_noreply_fails_for_a_repo_with_no_commits(tmp_path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    result = audit.commit_identity_is_noreply(tmp_path, facts())

    assert result == (".", "no commit history found to check the author identity")


# ------------------------------------------- clear errors, one state-file reader


def test_state_file_holds_only_allowed_keys_fails_for_a_state_file_that_is_not_an_object(
    tmp_path,
) -> None:
    write(tmp_path, ".ossemble/state.json", "[1, 2]")

    result = audit.state_file_holds_only_allowed_keys(tmp_path, facts())

    assert result == (".ossemble/state.json", ".ossemble/state.json must hold a JSON object")


def test_state_probes_read_a_list_state_file_without_raising(tmp_path) -> None:
    write(tmp_path, ".ossemble/state.json", '["lowered"]')
    workflow(tmp_path, "jobs:\n  a:\n    env:\n      T: ${{ secrets.NPM_TOKEN }}\n")

    assert audit.no_gate_lowering_left_open_at_finish_stage(tmp_path, facts()) is None
    assert audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts()) is not None


def test_read_text_raises_a_value_error_naming_a_file_that_is_not_utf8(tmp_path) -> None:
    path = tmp_path / "bad.md"
    path.write_bytes(b"caf\xe9\n")

    with pytest.raises(ValueError, match=r"bad\.md is not UTF-8 text"):
        audit._read_text(path)


def test_run_fails_one_line_on_stderr_when_a_workflow_is_not_utf8(tmp_path, capsys) -> None:
    write(tmp_path, ".github/workflows/ci.yml", "")
    (tmp_path / ".github" / "workflows" / "ci.yml").write_bytes(b"name: caf\xe9\n")

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    err = capsys.readouterr().err
    assert exit_code == 1
    assert err.startswith("ossemble audit: ")
    assert "ci.yml is not UTF-8 text" in err
    assert err.count("\n") == 1


@pytest.mark.parametrize("rules", [{"id": "X"}, ["X"]], ids=["object", "string-rule"])
def test_run_fails_one_line_on_stderr_for_rules_json_of_the_wrong_shape(
    tmp_path, capsys, monkeypatch, rules
) -> None:
    rules_file = write(tmp_path.parent, f"{tmp_path.name}-shape/rules.json", json.dumps(rules))
    monkeypatch.setattr(audit, "rules_path", lambda: rules_file)

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    assert exit_code == 1
    assert capsys.readouterr().err == (
        "ossemble audit: rules/rules.json must hold a list of JSON objects\n"
    )


# --- readme_hero_is_a_site_screenshot_or_an_existing_spec_hero (DOC-010) -----------------

HERO_RULE = "DOC-010"


def _hero_readme(root: Path, image: str | None) -> None:
    picture = f'<p align="center"><img alt="hero" src="{image}"></p>\n\n' if image else ""
    shield = "https://img.shields.io/badge/license-MIT-blue"
    badge = f'<a href="LICENSE"><img alt="MIT" src="{shield}"></a>\n\n'
    write(root, "README.md", f"# widget\n\n**Does one thing.**\n\n{picture}{badge}## Features\n")


def _hero_gap_ids(root: Path) -> list[str]:
    return [row["id"] for row in audit.gaps(root) if row["id"] == HERO_RULE]


def test_the_hero_rule_passes_a_repo_with_no_hero(tmp_path) -> None:
    _hero_readme(tmp_path, None)
    assert _hero_gap_ids(tmp_path) == []


def test_the_hero_rule_passes_a_repo_with_no_readme(tmp_path) -> None:
    assert _hero_gap_ids(tmp_path) == []


def test_the_hero_rule_passes_a_readmerlin_site_screenshot_hero(tmp_path) -> None:
    write(tmp_path, "assets/readme/hero.png", "png bytes")
    _hero_readme(tmp_path, "assets/readme/hero.png")
    assert _hero_gap_ids(tmp_path) == []


def test_the_hero_rule_passes_an_existing_spec_hero(tmp_path) -> None:
    write(tmp_path, "assets/readme/hero.svg", "<svg/>")
    write(tmp_path, "assets/readme/hero.hero.json", "{}")
    _hero_readme(tmp_path, "assets/readme/hero.svg")
    assert _hero_gap_ids(tmp_path) == []


def test_the_hero_rule_passes_a_logo_svg_as_no_hero(tmp_path) -> None:
    write(tmp_path, "docs/_static/logo.svg", "<svg/>")
    _hero_readme(tmp_path, "docs/_static/logo.svg")
    assert _hero_gap_ids(tmp_path) == []


def test_the_hero_rule_resolves_a_leading_slash_from_the_repo_root(tmp_path) -> None:
    write(tmp_path, "assets/shot.png", "png bytes")
    _hero_readme(tmp_path, "/assets/shot.png")
    assert _hero_gap_ids(tmp_path) == []


def test_the_hero_rule_unquotes_a_percent_encoded_path(tmp_path) -> None:
    write(tmp_path, "assets/site shot.png", "png bytes")
    _hero_readme(tmp_path, "assets/site%20shot.png")
    assert _hero_gap_ids(tmp_path) == []


@pytest.mark.parametrize(
    "source", ["assets/readme/missing.png", "../outside.png", "/missing.png", "/../outside.png"]
)
def test_the_hero_rule_fails_a_hero_that_is_not_a_file_in_the_repo(tmp_path, source) -> None:
    write(tmp_path.parent, "outside.png", "png bytes")
    _hero_readme(tmp_path, source)
    assert _hero_gap_ids(tmp_path) == [HERO_RULE]


def test_the_hero_rule_reads_a_markdown_image_and_ignores_a_remote_one(tmp_path) -> None:
    write(tmp_path, "shot.webp", "webp bytes")
    write(
        tmp_path,
        "README.md",
        "# widget\n\n![site](shot.webp?raw=1)\n\n![remote](//example.com/x.svg)\n\n## Features\n",
    )
    assert _hero_gap_ids(tmp_path) == []


@pytest.mark.parametrize(
    ("state", "key"),
    [({"optins": [["a"]]}, "optins"), ({"lowered": ["gate-x"]}, "lowered")],
    ids=["optins-entry-not-a-string", "lowered-entry-not-an-object"],
)
def test_run_exits_one_with_one_stderr_line_for_a_state_entry_of_the_wrong_type(
    tmp_path, capsys, state, key
) -> None:
    write(tmp_path, ".ossemble/state.json", json.dumps(state))

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == f"ossemble audit: .ossemble/state.json has the wrong shape for: {key}\n"
    assert captured.out == ""


# ------------------------------- no-reply range, shared no-reply test, every secrets form


def test_run_reports_a_state_error_and_writes_no_file_for_an_option_shaped_noreply_since(
    tmp_path, capsys
) -> None:
    init_git_repo(tmp_path)
    planted = tmp_path / "planted"
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": f"--output={planted}"}))

    exit_code = audit.run(argparse.Namespace(path=str(tmp_path), as_json=False, api=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == (
        "ossemble audit: .ossemble/state.json has the wrong shape for: noreply_since\n"
    )
    assert list(tmp_path.glob("planted*")) == []


@pytest.mark.parametrize("since", ["-abc1234", "HEAD~3", "main", "abc12", "g" * 40, "a" * 41])
def test_commit_identity_is_noreply_runs_no_git_log_with_a_noreply_since_that_is_not_a_sha(
    tmp_path, monkeypatch, since
) -> None:
    init_git_repo(tmp_path)
    calls = []
    monkeypatch.setattr(audit, "_run_git", lambda root, *args: calls.append(args))
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": since}))

    audit.commit_identity_is_noreply(tmp_path, facts())

    assert all(f"{since}..HEAD" not in args for args in calls)
    assert audit._target_error(tmp_path, str(tmp_path)) == (
        ".ossemble/state.json has the wrong shape for: noreply_since"
    )


def test_commit_identity_is_noreply_accepts_an_upper_case_sha_as_noreply_since(
    tmp_path, monkeypatch
) -> None:
    init_git_repo(tmp_path)
    calls = []
    monkeypatch.setattr(audit, "_run_git", lambda root, *args: calls.append(args))
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": "ABC1234"}))

    audit.commit_identity_is_noreply(tmp_path, facts())

    assert calls == [("log", "--format=%H %ae", "--end-of-options", "ABC1234..HEAD")]


def test_commit_identity_is_noreply_never_lets_git_read_noreply_since_as_an_option(
    tmp_path, monkeypatch
) -> None:
    init_git_repo(tmp_path)
    calls = []
    monkeypatch.setattr(audit, "_run_git", lambda root, *args: calls.append(args))
    write(tmp_path, ".ossemble/state.json", json.dumps({"noreply_since": "abc1234"}))

    audit.commit_identity_is_noreply(tmp_path, facts())

    assert calls == [("log", "--format=%H %ae", "--end-of-options", "abc1234..HEAD")]


def test_prv_001_row_for_a_personal_email_that_contains_the_word_noreply(tmp_path) -> None:
    init_git_repo(tmp_path, author_email="jane.noreply@gmail.com")

    assert "PRV-001" in [row["id"] for row in audit.gaps(tmp_path)]


def test_audit_and_resume_share_one_noreply_test() -> None:
    assert audit.is_noreply_email is resume.is_noreply_email


@pytest.mark.parametrize(
    "expression",
    [
        "${{ toJSON(secrets) }}",
        "${{ secrets['NPM_TOKEN'] }}",
        '${{ secrets["NPM_TOKEN"] }}',
        "${{ secrets[matrix.name] }}",
        "${{ secrets }}",
    ],
    ids=["tojson", "single-quoted-index", "double-quoted-index", "dynamic-index", "whole-object"],
)
def test_no_003_row_for_each_other_form_of_reading_a_secret(tmp_path, expression) -> None:
    workflow(tmp_path, f"jobs:\n  a:\n    steps:\n      - env:\n          T: {expression}\n")

    assert "NO-003" in [row["id"] for row in audit.gaps(tmp_path)]


def test_no_003_row_for_a_reusable_workflow_called_with_secrets_inherit(tmp_path) -> None:
    workflow(tmp_path, "jobs:\n  a:\n    uses: ./.github/workflows/x.yml\n    secrets: inherit\n")

    assert "NO-003" in [row["id"] for row in audit.gaps(tmp_path)]


def test_no_003_passes_an_indexed_secret_listed_under_optins_and_the_built_in_token(
    tmp_path,
) -> None:
    workflow(
        tmp_path,
        "jobs:\n  a:\n    env:\n      A: ${{ secrets['NPM_TOKEN'] }}\n"
        '      B: ${{ secrets["GITHUB_TOKEN"] }}\n',
    )
    write(tmp_path, ".ossemble/state.json", json.dumps({"optins": ["NPM_TOKEN"]}))

    assert audit.zero_tokens_beyond_builtin_github_token(tmp_path, facts()) is None


def test_print_report_starts_every_message_at_the_same_column(capsys) -> None:
    def row(id_: str, file_: str, message: str) -> dict:
        return {"id": id_, "kind": "default", "stage": "build", "file": file_, "message": message}

    gap_rows = [
        row("A-1", "x", "first"),
        row("B-22", "pyproject.toml", "second"),
        row("C-333", ".github/dependabot.yml", "third"),
        row("D-4", "", "fourth"),
    ]

    audit._print_report(gap_rows, [], [], checked=4, stage="build")

    lines = capsys.readouterr().out.splitlines()
    ids = {"A-1", "B-22", "C-333", "D-4"}
    rows = [line for line in lines if line.lstrip().split(" ")[0] in ids]
    words = ("first", "second", "third", "fourth")
    columns = {line.index(word) for line, word in zip(rows, words, strict=True)}
    assert len(columns) == 1
    assert lines[-1] == "4 gaps from 4 rules checked at the build stage"
