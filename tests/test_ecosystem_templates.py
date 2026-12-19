"""Tests for the readme-check and clonometer template sets and the scaffold's hero step."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from scripts.ossemble import scaffold

REPO_ROOT = Path(__file__).resolve().parents[1]
# Split so a search for the frozen renderer's name finds no instruction here.
OLD_HERO_RENDERER = "figure" + "head"
WORKFLOWS = ".github/workflows"
SET_FILES = {
    "readme-check": f"{WORKFLOWS}/readme-check.yml",
    "clonometer": f"{WORKFLOWS}/clonometer.yml",
}


def _make_args(*, path: str, set_name: str, variables: list[str]) -> argparse.Namespace:
    return argparse.Namespace(path=path, set_name=set_name, variables=variables, check=False)


@pytest.mark.parametrize(("set_name", "dest"), SET_FILES.items())
def test_stamping_the_set_writes_the_workflow_this_repo_runs_itself(
    set_name, dest, tmp_path
) -> None:
    exit_code = scaffold.run(_make_args(path=str(tmp_path), set_name=set_name, variables=[]))

    assert exit_code == 0
    stamped = (tmp_path / dest).read_bytes()
    assert stamped == (REPO_ROOT / dest).read_bytes()
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert written == [tmp_path / dest]


@pytest.mark.parametrize("set_name", ["boot", "finish"])
def test_the_default_sets_never_stamp_clonometer(set_name, tmp_path) -> None:
    args = _make_args(path=str(tmp_path), set_name=set_name, variables=["NAME=widget"])

    exit_code = scaffold.run(args)

    assert exit_code == 0
    assert not (tmp_path / SET_FILES["clonometer"]).exists()


def test_the_clonometer_template_names_the_secret_an_owner_must_add() -> None:
    manifest = json.loads((REPO_ROOT / "templates" / "manifest.json").read_text(encoding="utf-8"))
    entry = next(e for e in manifest if e["set"] == "clonometer")
    template = (REPO_ROOT / "templates" / entry["src"]).read_text(encoding="utf-8")

    assert "secrets.TRAFFIC_TOKEN" in template
    assert "schedule:" in template
    assert "workflow_dispatch:" in template


@pytest.mark.parametrize("set_name", ["boot", "finish"])
def test_a_scaffold_from_a_scope_holds_no_old_hero_renderer_file_or_step(
    set_name, tmp_path
) -> None:
    exit_code = scaffold.run(
        _make_args(path=str(tmp_path), set_name=set_name, variables=["NAME=widget"])
    )

    assert exit_code == 0
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert written
    assert not [p for p in written if p.name.endswith(".hero.json")]
    assert not [p for p in written if OLD_HERO_RENDERER in p.read_text(encoding="utf-8").lower()]


def test_the_runbook_names_no_old_hero_renderer_step() -> None:
    runbook = (REPO_ROOT / "references" / "build-runbook.md").read_text(encoding="utf-8")

    assert OLD_HERO_RENDERER not in runbook.lower()
    assert "screenshot of the repo's site, written by readmerlin" in runbook
