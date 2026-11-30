"""Tests für den PR-Lauf ``pr-pytest-linux`` (#988): stabiler Check-Name + Testauswahl."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
WORKFLOWS = SKILL / ".github" / "workflows"
TESTS_YML = WORKFLOWS / "tests.yml"


def _lade_auswahl():
    spec = importlib.util.spec_from_file_location("pr_testauswahl_988", WORKFLOWS / "pr_testauswahl.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def test_job_hat_stabilen_namen_und_laeuft_auf_jedem_pr_nur_linux() -> None:
    """Der Takt filtert auf den Check-Namen ``pr-pytest-linux`` — Name und Bedingung festhalten."""
    text = TESTS_YML.read_text(encoding="utf-8")
    block = text.split("\n  pr-pytest-linux:\n", 1)
    assert len(block) == 2, "Job pr-pytest-linux fehlt in tests.yml"
    job = block[1]
    assert re.search(r"(?m)^    name: pr-pytest-linux\s*$", job)
    assert "    if: ${{ github.event_name == 'pull_request' }}\n" in job
    assert re.search(r"(?m)^    runs-on: ubuntu-latest\s*$", job)
    assert "windows-latest" not in job
    assert "pr_testauswahl.py" in job


@pytest.mark.parametrize(
    "geaendert",
    [
        ["tests/conftest.py"],
        ["tests/requirements.txt"],
        [".github/workflows/tests.yml"],
        ["tests/hilfen/haupt_repo_attrappe/x.txt"],
    ],
)
def test_globale_aenderung_erzwingt_vollen_lauf(monkeypatch: pytest.MonkeyPatch, geaendert: list[str]) -> None:
    modul = _lade_auswahl()
    monkeypatch.setattr(modul.import_graph, "geaenderte_dateien", lambda *_a: geaendert)
    ziele, grund = modul.ziele(SKILL, "basis")
    assert ziele == ["tests"]
    assert "voller Lauf" in grund


def test_unbestimmbarer_diff_erzwingt_vollen_lauf(monkeypatch: pytest.MonkeyPatch) -> None:
    modul = _lade_auswahl()
    monkeypatch.setattr(modul.import_graph, "geaenderte_dateien", lambda *_a: None)
    assert modul.ziele(SKILL, "basis")[0] == ["tests"]


def test_nicht_python_datei_waehlt_tests_die_sie_nennen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Eine geänderte Nicht-Python-Datei wählt die Tests, die ihren Namen enthalten."""
    modul = _lade_auswahl()
    monkeypatch.setattr(modul.import_graph, "geaenderte_dateien", lambda *_a: ["docs/pr_testauswahl.py.md"])
    ziele, grund = modul.ziele(SKILL, "basis")
    assert "tests/test_pr_pytest_linux_988.py" in ziele
    assert grund.startswith("gezielt")
