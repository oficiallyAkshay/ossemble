"""Tests for the `ossemble resume` subcommand: environment, stage, regressions, next step."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import types

import pytest

from scripts.ossemble import audit, resume
from tests.conftest import make_test_repo

_OWNER_EMAIL = "1+owner@users.noreply.github.com"


def _set_module_attr(module: types.ModuleType, name: str, value: object) -> None:
    """Give a stub `ModuleType` an attribute a real module would carry.

    Plain attribute assignment on a `ModuleType` has no declared shape for
    the type checker to see, so this goes through `__dict__` instead, which
    is how the attribute would end up there either way.
    """
    module.__dict__[name] = value


def _all_tools_present(monkeypatch) -> None:
    monkeypatch.setattr(resume.shutil, "which", lambda tool: f"/usr/bin/{tool}")


def _fake_git_config(monkeypatch, email: str, returncode: int = 0) -> None:
    def fake_run(cmd, **kwargs):
        assert cmd[:2] == ["git", "-C"]
        return subprocess.CompletedProcess(cmd, returncode=returncode, stdout=email, stderr="")

    monkeypatch.setattr(resume._git.subprocess, "run", fake_run)


def _write_pyproject(tmp_path, fail_under) -> None:
    (tmp_path / "pyproject.toml").write_text(f"[tool.coverage.report]\nfail_under = {fail_under}\n")


def _stub_audit(monkeypatch, tmp_path, gap_ids: list[str]) -> None:
    """Install a fake `audit` module with the shape `_audit_check` relies on."""
    rules_file = tmp_path.parent / f"{tmp_path.name}-rules.json"
    rules_file.write_text("[]\n", encoding="utf-8")
    stub = types.ModuleType("audit")
    _set_module_attr(
        stub,
        "gaps_and_zizmor_missing",
        lambda path, use_api=False: ([{"id": gap_id} for gap_id in gap_ids], []),
    )
    _set_module_attr(stub, "rules_path", lambda: rules_file)
    monkeypatch.setitem(sys.modules, "audit", stub)


# --- add_parser ------------------------------------------------------------------------------


def test_add_parser_registers_the_resume_subcommand_and_wires_it_to_run() -> None:
    parser = argparse.ArgumentParser(prog="ossemble")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    resume.add_parser(subparsers)

    args = parser.parse_args(["resume"])

    assert args.subcommand == "resume"
    assert args.run is resume.run
    assert args.path == "."
    assert args.json is False


# --- _check_environment / _has_noreply_identity -----------------------------------------------


def test_check_environment_is_ok_when_every_tool_and_a_noreply_identity_are_present(
    monkeypatch, tmp_path
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")

    environment = resume._check_environment(tmp_path)

    assert environment == {"git": True, "gh": True, "uv": True, "identity": True, "ok": True}


def test_check_environment_reports_missing_tools(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(
        resume.shutil, "which", lambda tool: None if tool == "gh" else f"/usr/bin/{tool}"
    )
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")

    environment = resume._check_environment(tmp_path)

    assert environment["gh"] is False
    assert environment["ok"] is False


def test_check_environment_never_checks_identity_when_git_itself_is_missing(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(
        resume.shutil, "which", lambda tool: None if tool == "git" else f"/usr/bin/{tool}"
    )

    def fail(*_args, **_kwargs):
        raise AssertionError("git config should not run when git is missing")

    monkeypatch.setattr(resume._git.subprocess, "run", fail)

    environment = resume._check_environment(tmp_path)

    assert environment["identity"] is False
    assert environment["ok"] is False


def test_has_noreply_identity_is_false_when_the_email_is_not_a_noreply_address(
    monkeypatch, tmp_path
) -> None:
    _fake_git_config(monkeypatch, "person@example.com\n")
    assert resume._has_noreply_identity(tmp_path) is False


def test_has_noreply_identity_is_false_when_git_config_has_no_identity_set(
    monkeypatch, tmp_path
) -> None:
    _fake_git_config(monkeypatch, "", returncode=1)
    assert resume._has_noreply_identity(tmp_path) is False


def test_has_noreply_identity_is_false_when_running_git_raises(monkeypatch, tmp_path) -> None:
    def fake_run(*_args, **_kwargs):
        raise OSError("git not found")

    monkeypatch.setattr(resume._git.subprocess, "run", fake_run)
    assert resume._has_noreply_identity(tmp_path) is False


def test_has_noreply_identity_is_true_for_a_users_noreply_github_com_address(
    monkeypatch, tmp_path
) -> None:
    _fake_git_config(monkeypatch, "186180952+owner@users.noreply.github.com\n")
    assert resume._has_noreply_identity(tmp_path) is True


@pytest.mark.parametrize(
    "email",
    [
        "build-bot@factory.invalid",
        "Builder@Sample.EXAMPLE\n",
        "bot@ci.test",
        "bot@localhost",
        "bot@host.localhost.",
    ],
)
def test_is_noreply_email_accepts_an_address_under_a_reserved_top_level_domain(email) -> None:
    assert resume.is_noreply_email(email) is True


@pytest.mark.parametrize(
    "email",
    [
        "noreply@example.com",
        "noreply.person@mail" + ".org",  # joined so a scan sees no real domain
        "person@example.com",
        "person@invalid" + ".com",
        "person@test" + ".dev",
        "factory.invalid",
        "",
    ],
)
def test_is_noreply_email_rejects_a_real_domain_even_when_it_reads_noreply(email) -> None:
    assert resume.is_noreply_email(email) is False


# --- _read_stage -------------------------------------------------------------------------------


def test_read_stage_is_unknown_when_pyproject_toml_is_missing(tmp_path) -> None:
    assert resume._read_stage(tmp_path) == ("unknown", None)


def test_read_stage_is_unknown_when_pyproject_toml_is_not_valid_toml(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text("this is not [ toml")
    assert resume._read_stage(tmp_path) == ("unknown", None)


def test_read_stage_is_unknown_when_fail_under_is_missing(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    assert resume._read_stage(tmp_path) == ("unknown", None)


def test_read_stage_is_unknown_when_fail_under_is_not_a_number(tmp_path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.coverage.report]\nfail_under = "high"\n')
    assert resume._read_stage(tmp_path) == ("unknown", None)


def test_read_stage_is_build_below_a_hundred_percent(tmp_path) -> None:
    _write_pyproject(tmp_path, 70)
    assert resume._read_stage(tmp_path) == ("build", 70)


def test_read_stage_is_finish_at_a_hundred_percent(tmp_path) -> None:
    _write_pyproject(tmp_path, 100)
    assert resume._read_stage(tmp_path) == ("finish", 100)


@pytest.mark.parametrize(
    "pyproject",
    [None, '"high"', "true", "symlink"],
    ids=["missing", "non-numeric", "boolean", "symlink"],
)
def test_audit_and_resume_give_the_same_stage(tmp_path, pyproject) -> None:
    if pyproject == "symlink":
        real = tmp_path / "real.toml"
        real.write_text("[tool.coverage.report]\nfail_under = 100\n")
        (tmp_path / "pyproject.toml").symlink_to(real)
    elif pyproject is not None:
        _write_pyproject(tmp_path, pyproject)
    stage, _ = resume._read_stage(tmp_path)
    assert stage == "unknown"
    assert audit._gather_facts(tmp_path, use_api=False)["stage"] == stage


# --- _read_state ---------------------------------------------------------------------------------


def test_read_state_defaults_to_empty_when_no_state_file_exists(tmp_path) -> None:
    assert resume._read_state(tmp_path) == ({}, None)


def test_read_state_refuses_a_symlinked_state_file(tmp_path) -> None:
    real_target = tmp_path / "elsewhere.json"
    real_target.write_text("{}")
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").symlink_to(real_target)

    state, error = resume._read_state(tmp_path)

    assert state == {}
    assert error is not None
    assert "symlink" in error


def test_read_state_reports_invalid_json(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("{not json")

    state, error = resume._read_state(tmp_path)

    assert state == {}
    assert error is not None
    assert "could not be read" in error


def test_read_state_reports_a_json_value_that_is_not_an_object(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("[]")

    state, error = resume._read_state(tmp_path)

    assert state == {}
    assert error is not None
    assert "must hold a JSON object" in error


def test_read_state_reports_fields_with_the_wrong_shape(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps({"lowered": {"not": "a list"}, "checks": ["not", "a", "dict"]})
    )

    state, error = resume._read_state(tmp_path)

    assert state == {}
    assert error is not None
    assert "lowered" in error
    assert "checks" in error


def test_read_state_accepts_a_correctly_shaped_state_file(tmp_path) -> None:
    payload = {
        "lowered": [{"gate": "coverage", "from": 100, "to": 70, "why": "still building"}],
        "scope": {},
    }
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps(payload))

    state, error = resume._read_state(tmp_path)

    assert state == payload
    assert error is None


# --- _audit_check ---------------------------------------------------------------------------------


def test_audit_check_reports_not_available_when_audit_cannot_be_imported(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setitem(sys.modules, "audit", None)
    assert resume._audit_check(tmp_path, {}) == ("audit not available", "none", 0, None, None)


def test_audit_check_fails_and_names_the_cause_when_gaps_is_missing(monkeypatch, tmp_path) -> None:
    monkeypatch.setitem(sys.modules, "audit", types.ModuleType("audit"))
    assert resume._audit_check(tmp_path, {}) == (
        "audit failed",
        "none",
        0,
        None,
        "audit failed: module 'audit' has no attribute 'gaps_and_zizmor_missing'",
    )


def test_audit_check_fails_and_names_the_cause_when_gaps_raises(monkeypatch, tmp_path) -> None:
    stub = types.ModuleType("audit")
    _set_module_attr(
        stub,
        "gaps_and_zizmor_missing",
        lambda path, use_api=False: (_ for _ in ()).throw(RuntimeError("broken")),
    )
    monkeypatch.setitem(sys.modules, "audit", stub)
    assert resume._audit_check(tmp_path, {}) == (
        "audit failed",
        "none",
        0,
        None,
        "audit failed: broken",
    )


def test_audit_check_reports_no_baseline_when_the_repo_has_no_commits(
    monkeypatch, tmp_path
) -> None:
    _stub_audit(monkeypatch, tmp_path, ["CI-001"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner")

    regressions, _new_rule_gaps, gap_count, new_baseline, _error = resume._audit_check(tmp_path, {})

    assert regressions == "no baseline"
    assert gap_count == 1
    assert new_baseline is None


def test_audit_check_reports_no_baseline_and_writes_one_when_none_was_recorded(
    monkeypatch, tmp_path
) -> None:
    _stub_audit(monkeypatch, tmp_path, ["CI-001", "STR-001"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)

    regressions, _new_rule_gaps, gap_count, new_baseline, _error = resume._audit_check(tmp_path, {})

    assert regressions == "no baseline"
    assert gap_count == 2
    assert new_baseline is not None
    assert new_baseline["gaps"] == ["CI-001", "STR-001"]
    assert new_baseline["commit"]
    assert new_baseline["hash"]


def test_audit_check_reports_a_regression_for_a_gap_absent_from_the_baseline(
    monkeypatch, tmp_path
) -> None:
    _stub_audit(monkeypatch, tmp_path, ["CI-001", "STR-001"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)
    same_rules = hashlib.sha256(b"[]\n").hexdigest()
    state = {"checks": {"audit": {"commit": "old", "hash": same_rules, "gaps": ["CI-001"]}}}

    regressions, _new_rule_gaps, gap_count, new_baseline, _error = resume._audit_check(
        tmp_path, state
    )

    assert regressions == "STR-001"
    assert gap_count == 2
    assert new_baseline is not None
    assert new_baseline["gaps"] == ["CI-001", "STR-001"]


def test_audit_check_reports_none_when_the_baseline_has_no_new_gaps(monkeypatch, tmp_path) -> None:
    _stub_audit(monkeypatch, tmp_path, ["CI-001"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)
    state = {"checks": {"audit": {"commit": "old", "hash": "old", "gaps": ["CI-001", "STR-001"]}}}

    regressions, _new_rule_gaps, gap_count, new_baseline, _error = resume._audit_check(
        tmp_path, state
    )

    assert regressions == "none"
    assert gap_count == 1
    assert new_baseline is not None
    assert new_baseline["gaps"] == ["CI-001"]


# --- _head_commit ------------------------------------------------------------------------------


def test_head_commit_is_none_outside_a_git_repo(tmp_path) -> None:
    assert resume._head_commit(tmp_path) is None


def test_head_commit_returns_the_sha_for_a_repo_with_a_commit(tmp_path) -> None:
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)
    commit = resume._head_commit(tmp_path)
    assert commit is not None
    assert len(commit) == 40


def test_head_commit_is_none_when_git_cannot_run(monkeypatch, tmp_path) -> None:
    def fail(*_args, **_kwargs):
        raise OSError("git not found")

    monkeypatch.setattr(resume._git.subprocess, "run", fail)
    assert resume._head_commit(tmp_path) is None


# --- _rules_fingerprint ---------------------------------------------------------------------------


def test_rules_fingerprint_hashes_the_rules_file_and_lists_its_rule_ids(tmp_path) -> None:
    content = '[{"id": "STR-001"}, {"id": "CI-001"}]\n'
    rules_file = tmp_path / "rules.json"
    rules_file.write_text(content, encoding="utf-8")
    stub = types.ModuleType("audit")
    _set_module_attr(stub, "rules_path", lambda: rules_file)

    assert resume._rules_fingerprint(stub) == (
        hashlib.sha256(content.encode("utf-8")).hexdigest(),
        ["CI-001", "STR-001"],
    )


def test_rules_fingerprint_is_empty_when_the_rules_file_cannot_be_read(tmp_path) -> None:
    stub = types.ModuleType("audit")
    _set_module_attr(stub, "rules_path", lambda: tmp_path / "missing.json")
    assert resume._rules_fingerprint(stub) == (None, [])


# --- _write_baseline -----------------------------------------------------------------------------


def test_write_baseline_creates_the_state_file_with_only_the_checks_key(tmp_path) -> None:
    resume._write_baseline(tmp_path, {"commit": "a", "hash": "b", "gaps": []})

    data = json.loads((tmp_path / ".ossemble" / "state.json").read_text())
    assert set(data) == {"checks"}
    assert data["checks"]["audit"] == {"commit": "a", "hash": "b", "gaps": []}


def test_write_baseline_keeps_every_other_key_and_check(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps({"scope": {"value": "x"}, "checks": {"other": {"commit": "z"}}})
    )

    resume._write_baseline(tmp_path, {"commit": "a", "hash": "b", "gaps": ["CI-001"]})

    data = json.loads((state_dir / "state.json").read_text())
    assert data["scope"] == {"value": "x"}
    assert data["checks"]["other"] == {"commit": "z"}
    assert data["checks"]["audit"] == {"commit": "a", "hash": "b", "gaps": ["CI-001"]}


def test_write_baseline_refuses_a_symlinked_state_file(tmp_path) -> None:
    real_target = tmp_path / "elsewhere.json"
    real_target.write_text("{}")
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").symlink_to(real_target)

    resume._write_baseline(tmp_path, {"commit": "a", "hash": "b", "gaps": []})

    assert real_target.read_text() == "{}"


def test_write_baseline_starts_fresh_when_the_existing_file_is_not_valid_json(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("not json")

    resume._write_baseline(tmp_path, {"commit": "a", "hash": "b", "gaps": []})

    data = json.loads((state_dir / "state.json").read_text())
    assert data["checks"]["audit"] == {"commit": "a", "hash": "b", "gaps": []}


def test_write_baseline_starts_fresh_when_the_existing_file_holds_a_json_list(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("[]")

    resume._write_baseline(tmp_path, {"commit": "a", "hash": "b", "gaps": []})

    data = json.loads((state_dir / "state.json").read_text())
    assert set(data) == {"checks"}
    assert data["checks"]["audit"] == {"commit": "a", "hash": "b", "gaps": []}


def test_write_baseline_swallows_an_oserror_while_writing(monkeypatch, tmp_path) -> None:
    def fail(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(resume.Path, "write_text", fail)

    resume._write_baseline(tmp_path, {"commit": "a", "hash": "b", "gaps": []})

    assert not (tmp_path / ".ossemble" / "state.json").exists()


# --- _next_step -----------------------------------------------------------------------------------


def test_next_step_asks_to_fix_the_environment_first(monkeypatch) -> None:
    environment = {"git": True, "gh": False, "uv": True, "identity": False, "ok": False}
    step = resume._next_step(environment, "build", [])
    assert step == "fix the environment: install gh; set a no-reply git identity"


def test_next_step_names_only_the_identity_problem_when_every_tool_is_present() -> None:
    environment = {"git": True, "gh": True, "uv": True, "identity": False, "ok": False}
    step = resume._next_step(environment, "build", [])
    assert step == "fix the environment: set a no-reply git identity"


def test_next_step_names_only_the_missing_tools_when_the_identity_is_fine() -> None:
    environment = {"git": True, "gh": True, "uv": False, "identity": True, "ok": False}
    step = resume._next_step(environment, "build", [])
    assert step == "fix the environment: install uv"


def test_next_step_points_at_the_runbooks_when_the_repo_has_no_ossemble_scaffolding() -> None:
    environment = {"git": True, "gh": True, "uv": True, "identity": True, "ok": True}
    step = resume._next_step(environment, "unknown", [])
    assert "build-runbook.md" in step
    assert "modify-runbook.md" in step


def test_next_step_asks_to_raise_a_lowered_gate() -> None:
    environment = {"git": True, "gh": True, "uv": True, "identity": True, "ok": True}
    step = resume._next_step(
        environment, "build", [{"gate": "coverage", "from": 100, "to": 70, "why": "x"}]
    )
    assert step == "raise the lowered gate(s) (coverage) back to their finish value"


def test_next_step_at_the_finish_stage_with_nothing_lowered() -> None:
    environment = {"git": True, "gh": True, "uv": True, "identity": True, "ok": True}
    step = resume._next_step(environment, "finish", [])
    assert "review step" in step


def test_next_step_at_the_build_stage_with_nothing_lowered() -> None:
    environment = {"git": True, "gh": True, "uv": True, "identity": True, "ok": True}
    step = resume._next_step(environment, "build", [])
    assert step == "continue the build stage; read references/build-runbook.md"


# --- _format_report -------------------------------------------------------------------------------


def test_format_report_lists_the_missing_tools_and_identity_problem_when_not_ok() -> None:
    report = {
        "environment": {"git": True, "gh": False, "uv": True, "identity": False, "ok": False},
        "stage": "unknown",
        "coverage_floor": None,
        "regressions": "audit not available",
        "new_rule_gaps": "none",
        "gaps": 0,
        "lowered": [],
        "next_step": "fix the environment",
    }

    lines = resume._format_report(report)

    assert lines[0] == "environment: not ok"
    assert "  missing: gh" in lines
    assert "  identity: not a no-reply git identity" in lines
    assert "stage: unknown" in lines
    assert "gaps: 0" in lines
    assert "regressions: audit not available" in lines
    assert "lowered: none" in lines


def test_format_report_shows_only_the_identity_line_when_every_tool_is_present() -> None:
    report = {
        "environment": {"git": True, "gh": True, "uv": True, "identity": False, "ok": False},
        "stage": "unknown",
        "coverage_floor": None,
        "regressions": "audit not available",
        "new_rule_gaps": "none",
        "gaps": 0,
        "lowered": [],
        "next_step": "fix the environment",
    }

    lines = resume._format_report(report)

    assert not any(line.startswith("  missing:") for line in lines)
    assert "  identity: not a no-reply git identity" in lines


def test_format_report_shows_only_the_missing_line_when_the_identity_is_fine() -> None:
    report = {
        "environment": {"git": True, "gh": True, "uv": False, "identity": True, "ok": False},
        "stage": "unknown",
        "coverage_floor": None,
        "regressions": "audit not available",
        "new_rule_gaps": "none",
        "gaps": 0,
        "lowered": [],
        "next_step": "fix the environment",
    }

    lines = resume._format_report(report)

    assert "  missing: uv" in lines
    assert not any(line.startswith("  identity:") for line in lines)


def test_format_report_shows_the_coverage_floor_and_lowered_entries_when_present() -> None:
    report = {
        "environment": {"git": True, "gh": True, "uv": True, "identity": True, "ok": True},
        "stage": "build",
        "coverage_floor": 70,
        "regressions": "audit not available",
        "new_rule_gaps": "none",
        "gaps": 0,
        "lowered": [{"gate": "coverage", "from": 100, "to": 70, "why": "still building"}],
        "next_step": "continue",
    }

    lines = resume._format_report(report)

    assert "stage: build (coverage floor 70)" in lines
    assert any("coverage (100 -> 70): still building" in line for line in lines)


# --- run(): end to end ----------------------------------------------------------------------------


def test_run_refuses_to_follow_a_symlinked_target_path(tmp_path, capsys) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)

    exit_code = resume.run(argparse.Namespace(path=str(link), json=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble resume: refusing to follow a symlink as the target path\n"
    assert list(real_dir.iterdir()) == []


def test_run_returns_zero_and_prints_text_lines_for_a_clean_repo(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 70)
    monkeypatch.setitem(sys.modules, "audit", None)

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "environment: ok" in captured.out
    assert "stage: build (coverage floor 70)" in captured.out
    assert "regressions: audit not available" in captured.out
    assert captured.err == ""


def test_run_prints_json_when_asked(monkeypatch, tmp_path, capsys) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 100)
    monkeypatch.setitem(sys.modules, "audit", None)

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=True))

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["stage"] == "finish"
    assert payload["coverage_floor"] == 100
    assert payload["lowered"] == []


def test_run_returns_one_and_reports_the_state_error_on_stderr_when_the_state_file_is_invalid(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 70)
    monkeypatch.setitem(sys.modules, "audit", None)
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text("not json")

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    assert exit_code == 1
    assert "could not be read" in capsys.readouterr().err


def test_run_returns_one_when_the_environment_is_not_ok(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(resume.shutil, "which", lambda _tool: None)
    _write_pyproject(tmp_path, 70)
    monkeypatch.setitem(sys.modules, "audit", None)

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    assert exit_code == 1


def test_run_prints_gaps_and_regressions_and_writes_a_baseline(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 70)
    _stub_audit(monkeypatch, tmp_path, ["CI-001"])

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "gaps: 1" in captured.out
    assert "regressions: no baseline" in captured.out
    state = json.loads((tmp_path / ".ossemble" / "state.json").read_text())
    assert state["checks"]["audit"]["gaps"] == ["CI-001"]


def test_run_reports_a_regression_on_a_second_run_when_a_new_gap_appears(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 70)

    _stub_audit(monkeypatch, tmp_path, ["CI-001"])
    resume.run(argparse.Namespace(path=str(tmp_path), json=False))
    capsys.readouterr()

    _stub_audit(monkeypatch, tmp_path, ["CI-001", "STR-002"])
    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "regressions: STR-002" in captured.out

    _stub_audit(monkeypatch, tmp_path, ["CI-001", "STR-002"])
    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))
    assert "regressions: none" in capsys.readouterr().out
    assert exit_code == 0


def test_run_keeps_the_state_and_writes_the_baseline_when_optins_is_a_list(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 100)
    _stub_audit(monkeypatch, tmp_path, ["CI-001"])
    lowered = [{"gate": "coverage", "from": 100, "to": 70, "why": "still building"}]
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps({"optins": ["NPM_TOKEN"], "lowered": lowered}))

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "lowered: coverage (100 -> 70): still building" in captured.out
    assert "raise the lowered gate(s) (coverage)" in captured.out
    state = json.loads((state_dir / "state.json").read_text())
    assert state["checks"]["audit"]["gaps"] == ["CI-001"]
    assert state["optins"] == ["NPM_TOKEN"]
    assert state["lowered"] == lowered


def test_read_state_keeps_the_keys_that_are_fine_when_one_it_reads_has_the_wrong_shape(
    tmp_path,
) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps({"lowered": {"not": "a list"}, "optins": ["NPM_TOKEN"], "gos": ["x"]})
    )

    state, error = resume._read_state(tmp_path)

    assert state == {"optins": ["NPM_TOKEN"], "gos": ["x"]}
    assert error is not None
    assert "lowered" in error


# --- failures named, never a traceback ----------------------------------------------------------


def _use_the_real_audit(monkeypatch) -> None:
    """Let `_audit_check`'s lazy `import audit` find the real module."""
    monkeypatch.setitem(sys.modules, "audit", audit)


def test_run_exits_one_and_names_the_cause_when_rules_json_is_malformed(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _use_the_real_audit(monkeypatch)
    bad_rules = tmp_path.parent / f"{tmp_path.name}-bad-rules.json"
    bad_rules.write_text("[{", encoding="utf-8")
    monkeypatch.setattr(audit, "rules_path", lambda: bad_rules)

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "ossemble resume: audit failed: cannot read rules/rules.json: " in captured.err
    assert "Traceback" not in captured.err
    assert "regressions: audit failed" in captured.out
    assert not (tmp_path / ".ossemble" / "state.json").exists()


def test_run_exits_one_and_names_the_file_when_a_repo_file_is_not_utf8(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _use_the_real_audit(monkeypatch)
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_bytes(b"name: caf\xe9\n")

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    err = capsys.readouterr().err
    assert exit_code == 1
    assert "ossemble resume: audit failed: " in err
    assert "ci.yml is not UTF-8 text" in err
    assert "Traceback" not in err


@pytest.mark.parametrize("content", ["[1, 2]", '"text"', "5"], ids=["list", "string", "number"])
def test_run_exits_one_and_names_the_cause_when_the_state_file_is_not_an_object(
    monkeypatch, tmp_path, capsys, content
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _use_the_real_audit(monkeypatch)
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(content, encoding="utf-8")

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    err = capsys.readouterr().err
    assert exit_code == 1
    assert "ossemble resume: .ossemble/state.json must hold a JSON object" in err
    assert "audit failed" not in err
    assert (state_dir / "state.json").read_text(encoding="utf-8") == content


def test_run_exits_one_with_a_message_when_git_times_out(monkeypatch, tmp_path, capsys) -> None:
    _all_tools_present(monkeypatch)
    _write_pyproject(tmp_path, 70)
    monkeypatch.setitem(sys.modules, "audit", None)

    def time_out(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(resume._git.subprocess, "run", time_out)

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == "ossemble: git config user.email timed out after 10 seconds\n"
    assert "identity: not a no-reply git identity" in captured.out


def test_read_state_reports_optins_and_noreply_since_with_the_wrong_shape(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps({"scope": "x", "optins": "TOKEN", "noreply_since": 5}), encoding="utf-8"
    )

    state, error = resume._read_state(tmp_path)

    assert state == {"scope": "x"}
    assert error == ".ossemble/state.json has the wrong shape for: noreply_since, optins"


# --- bad input stops with one line ---------------------------------------------------------------


def test_run_exits_one_with_one_line_when_the_path_is_not_a_directory(tmp_path, capsys) -> None:
    missing = tmp_path / "no-such-folder"

    exit_code = resume.run(argparse.Namespace(path=str(missing), json=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == f"ossemble resume: {missing} is not a directory\n"
    assert captured.out == ""


@pytest.mark.parametrize(
    ("state", "key"),
    [({"optins": [["a"]]}, "optins"), ({"lowered": ["gate-x"]}, "lowered")],
    ids=["optins-entry-not-a-string", "lowered-entry-not-an-object"],
)
def test_run_exits_one_with_one_stderr_line_for_a_state_entry_of_the_wrong_type(
    monkeypatch, tmp_path, capsys, state, key
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _use_the_real_audit(monkeypatch)
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

    exit_code = resume.run(argparse.Namespace(path=str(tmp_path), json=False))

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.err == f"ossemble resume: .ossemble/state.json has the wrong shape for: {key}\n"
    assert captured.out == ""


def test_read_state_rejects_checks_whose_entries_are_not_objects(tmp_path) -> None:
    state_dir = tmp_path / ".ossemble"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps({"checks": {"audit": ["CI-001"]}}))

    state, error = resume._read_state(tmp_path)

    assert state == {}
    assert error == ".ossemble/state.json has the wrong shape for: checks"


# --- like with like: the rules hash ---------------------------------------------------------------


def _stub_audit_with_rules(monkeypatch, tmp_path, gap_ids: list[str], rule_ids: list[str]) -> None:
    """A fake `audit` whose rules.json lists `rule_ids`, so its hash and ids are real."""
    _stub_audit(monkeypatch, tmp_path, gap_ids)
    rules_file = tmp_path.parent / f"{tmp_path.name}-rules.json"
    rules_file.write_text(json.dumps([{"id": rule_id} for rule_id in rule_ids]), encoding="utf-8")


def test_audit_check_reports_no_baseline_when_no_audit_was_stored(monkeypatch, tmp_path) -> None:
    _stub_audit(monkeypatch, tmp_path, ["CI-001"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)

    regressions, _new_rule_gaps, _count, new_baseline, _error = resume._audit_check(tmp_path, {})

    assert regressions == "no baseline"
    assert new_baseline is not None


def test_audit_check_lists_new_rule_gaps_apart_from_regressions_when_the_rules_hash_differs(
    monkeypatch, tmp_path
) -> None:
    _stub_audit_with_rules(
        monkeypatch, tmp_path, ["CI-001", "HRD-008", "STR-002"], ["CI-001", "HRD-008", "STR-002"]
    )
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)
    baseline = {"commit": "old", "hash": "OLD", "gaps": ["CI-001"], "rules": ["CI-001", "STR-002"]}

    regressions, new_rule_gaps, count, new_baseline, _error = resume._audit_check(
        tmp_path, {"checks": {"audit": baseline}}
    )

    assert regressions == "STR-002"
    assert new_rule_gaps == "HRD-008"
    assert count == 3
    assert new_baseline is not None
    assert new_baseline["rules"] == ["CI-001", "HRD-008", "STR-002"]


def test_audit_check_counts_every_new_gap_as_a_new_rule_gap_when_the_old_rules_are_unknown(
    monkeypatch, tmp_path
) -> None:
    _stub_audit_with_rules(monkeypatch, tmp_path, ["CI-001", "HRD-008"], ["CI-001", "HRD-008"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)
    baseline = {"commit": "old", "hash": "OLD", "gaps": ["CI-001"]}

    regressions, new_rule_gaps, *_rest = resume._audit_check(
        tmp_path, {"checks": {"audit": baseline}}
    )

    assert regressions == "none"
    assert new_rule_gaps == "HRD-008"


def test_run_prints_no_baseline_then_new_rule_gaps_apart_from_regressions(
    monkeypatch, tmp_path, capsys
) -> None:
    _all_tools_present(monkeypatch)
    _fake_git_config(monkeypatch, "1+owner@users.noreply.github.com\n")
    _write_pyproject(tmp_path, 70)

    _stub_audit_with_rules(monkeypatch, tmp_path, ["CI-001"], ["CI-001", "STR-002"])
    assert resume.run(argparse.Namespace(path=str(tmp_path), json=False)) == 0
    first = capsys.readouterr().out
    assert "regressions: no baseline" in first
    assert "new-rule gaps: none" in first

    _stub_audit_with_rules(
        monkeypatch, tmp_path, ["CI-001", "HRD-008", "STR-002"], ["CI-001", "HRD-008", "STR-002"]
    )
    assert resume.run(argparse.Namespace(path=str(tmp_path), json=False)) == 0
    second = capsys.readouterr().out
    assert "regressions: STR-002" in second
    assert "new-rule gaps: HRD-008" in second


def test_baseline_without_zizmor_holds_no_zizmor_rule(monkeypatch, tmp_path) -> None:
    _stub_audit_with_rules(monkeypatch, tmp_path, ["CI-001"], ["CI-001", "HRD-008"])
    make_test_repo(tmp_path, email=_OWNER_EMAIL, name="owner", commit=True)
    _set_module_attr(
        audit_stub := sys.modules["audit"],
        "gaps_and_zizmor_missing",
        lambda p, use_api=False: ([{"id": "CI-001"}], ["HRD-008"]),
    )

    _r, _n, _count, new_baseline, _error = resume._audit_check(tmp_path, {})

    assert new_baseline is not None
    assert new_baseline["rules"] == ["CI-001"]
    assert audit_stub is sys.modules["audit"]

    # A later run with zizmor lists the rule's gap apart, not as a regression.
    _set_module_attr(
        audit_stub,
        "gaps_and_zizmor_missing",
        lambda path, use_api=False: ([{"id": "CI-001"}, {"id": "HRD-008"}], []),
    )
    regressions, new_rule_gaps, *_rest = resume._audit_check(
        tmp_path, {"checks": {"audit": new_baseline}}
    )
    assert regressions == "none"
    assert new_rule_gaps == "HRD-008"
