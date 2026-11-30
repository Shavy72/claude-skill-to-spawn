"""#979: Stufe 1 (Import-Graph) übergibt ab Schwelle an den vollen pytest-Lauf (Linux + Windows).

Prüft:
- Auswahl über Schwelle (Standard und explizit konfiguriert): ``stufe1_lauf`` endet grün (Exit 0)
  mit Vermerk ``übergeben`` in Ergebnis, Log und ``GITHUB_STEP_SUMMARY``, ohne pytest auszuführen.
- Auswahl auf oder unter Schwelle: reguläre Stufe-1-Ausführung bleibt unverändert.
- Schwelle deaktivierbar (``uebergabe_schwelle=None`` oder ``1.0``) und ungültige Schwelle meldet
  ``GATE_FEHLER`` (Exit 2).
- CLI ``stufe1 --uebergabe-schwelle ...`` und ``--json`` funktionieren auch unter cp1252-Pipe.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import prozessbaum
from to_spawn.pruef import leiter, pipeline_vorlage


def _git(ordner: Path, *args: str) -> str:
    erg = subprocess.run(
        ["git", "-c", "user.name=probe", "-c", "user.email=probe@example.invalid", *args],
        cwd=ordner,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **prozessbaum.fensterlos(),
    )
    return erg.stdout.strip()


def _schreibe(ordner: Path, rel: str, inhalt: str) -> Path:
    ziel = ordner / rel
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_text(inhalt, encoding="utf-8")
    return ziel


def _cli(*args: str, cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    umg = {**os.environ, "PYTHONPATH": str(SKILL)}
    if extra_env:
        umg.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "to_spawn.pruef.pipeline_vorlage", *args],
        cwd=cwd,
        env=umg,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **prozessbaum.fensterlos(),
    )


def _probe_repo(ordner: Path, spur_datei: Path) -> Path:
    """Git-Repo mit 4 Testdateien: 3 hängen an ``kern/zentral.py``, 1 an ``rand/einzeln.py``."""
    spur_code = (
        "import pathlib\n"
        "def spur(name: str) -> None:\n"
        f"    with pathlib.Path({str(spur_datei)!r}).open('a', encoding='utf-8') as f:\n"
        "        f.write(name + '\\n')\n"
    )
    dateien = {
        ".gitignore": "__pycache__/\n.pytest_cache/\n",
        "pytest.ini": "[pytest]\ntestpaths = tests\npythonpath = .\n",
        "kern/__init__.py": "",
        "kern/zentral.py": "def wert() -> int:\n    return 1\n",
        "rand/__init__.py": "",
        "rand/einzeln.py": "def wert() -> int:\n    return 2\n",
        "tests/spur_hilfe.py": spur_code,
        "tests/test_z1.py": textwrap.dedent("""\
            from kern.zentral import wert
            from spur_hilfe import spur


            def test_z1() -> None:
                spur("test_z1")
                assert wert() == 1
            """),
        "tests/test_z2.py": textwrap.dedent("""\
            from kern.zentral import wert
            from spur_hilfe import spur


            def test_z2() -> None:
                spur("test_z2")
                assert wert() == 1
            """),
        "tests/test_z3.py": textwrap.dedent("""\
            from kern.zentral import wert
            from spur_hilfe import spur


            def test_z3() -> None:
                spur("test_z3")
                assert wert() == 1
            """),
        "tests/test_rand.py": textwrap.dedent("""\
            from rand.einzeln import wert
            from spur_hilfe import spur


            def test_rand() -> None:
                spur("test_rand")
                assert wert() == 2
            """),
    }
    ordner.mkdir(parents=True, exist_ok=True)
    for rel, inhalt in dateien.items():
        _schreibe(ordner, rel, inhalt)
    _git(ordner, "init", "-q")
    _git(ordner, "add", "-A")
    _git(ordner, "commit", "-qm", "basis")
    _git(ordner, "tag", "base")
    return ordner


def test_stufe1_uebergibt_ueber_schwelle_gruen_ohne_pytest_lauf(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Änderung am zentralen Modul wählt 3/4 (75 % > 70 %): Stufe 1 übergibt grün ohne pytest."""
    spur = tmp_path / "spur_ueber.txt"
    repo = _probe_repo(tmp_path / "repo_ueber", spur)
    _schreibe(repo, "kern/zentral.py", "def wert() -> int:\n    return 1  # geändert\n")
    _git(repo, "commit", "-qam", "zentrales Modul geändert")

    summary = tmp_path / "summary.md"
    with caplog.at_level(logging.INFO, logger="to_spawn.pruef.pipeline_vorlage"):
        erg = pipeline_vorlage.stufe1_lauf(
            repo,
            basis="base",
            ziel="HEAD",
            summary_pfad=summary,
        )

    assert erg.ok is True
    assert erg.exit_code == leiter.GRUEN
    assert erg.uebergeben is True
    assert erg.alle_tests_anzahl == 4
    assert len(erg.ausgewaehlt) == 3
    assert erg.befehl == ()
    assert erg.lauf_dauer_s == 0.0
    assert "übergeben" in erg.grund.lower()
    assert not spur.exists(), "pytest darf bei Übergabe nicht ausgeführt werden"

    # Log und GITHUB_STEP_SUMMARY melden klar 'übergeben'.
    assert any("übergeben" in rec.getMessage().lower() for rec in caplog.records)
    summary_text = summary.read_text(encoding="utf-8")
    assert "übergeben" in summary_text.lower()
    assert "3/4" in summary_text


def test_stufe1_unter_schwelle_fuehrt_pytest_regulaer_aus(tmp_path: Path) -> None:
    """Änderung am Rand-Modul wählt 1/4 (25 % <= 70 %): reguläre Stufe-1-Ausführung unverändert."""
    spur = tmp_path / "spur_unter.txt"
    repo = _probe_repo(tmp_path / "repo_unter", spur)
    _schreibe(repo, "rand/einzeln.py", "def wert() -> int:\n    return 2  # geändert\n")
    _git(repo, "commit", "-qam", "Rand-Modul geändert")

    summary = tmp_path / "summary_unter.md"
    erg = pipeline_vorlage.stufe1_lauf(
        repo,
        basis="base",
        ziel="HEAD",
        summary_pfad=summary,
    )

    assert erg.ok is True, erg.ausgabe
    assert erg.exit_code == leiter.GRUEN
    assert erg.uebergeben is False
    assert erg.alle_tests_anzahl == 4
    assert erg.ausgewaehlt == ("tests/test_rand.py",)
    assert erg.befehl
    assert spur.read_text(encoding="utf-8").splitlines() == ["test_rand"]
    assert "übergeben" not in summary.read_text(encoding="utf-8").lower()


def test_stufe1_schwelle_konfigurierbar_und_abschaltbar(tmp_path: Path) -> None:
    """Explizite Schwelle steuert Übergabe exakt (strikt >) und None/1.0 schalten sie ab."""
    spur = tmp_path / "spur_konfig.txt"
    repo = _probe_repo(tmp_path / "repo_konfig", spur)
    _schreibe(repo, "kern/zentral.py", "def wert() -> int:\n    return 1  # geändert\n")
    _git(repo, "commit", "-qam", "zentrales Modul geändert")

    # 3/4 = 0.75: bei Schwelle 0.75 (nicht strikt darüber) läuft pytest regulär.
    erg_grenze = pipeline_vorlage.stufe1_lauf(
        repo,
        basis="base",
        ziel="HEAD",
        uebergabe_schwelle=0.75,
    )
    assert erg_grenze.ok is True, erg_grenze.ausgabe
    assert erg_grenze.uebergeben is False
    assert set(spur.read_text(encoding="utf-8").splitlines()) == {"test_z1", "test_z2", "test_z3"}

    # Schwelle 0.50: 0.75 > 0.50 -> Übergabe ohne weiteren pytest-Lauf.
    spur.unlink()
    erg_ueber = pipeline_vorlage.stufe1_lauf(
        repo,
        basis="base",
        ziel="HEAD",
        uebergabe_schwelle=0.50,
    )
    assert erg_ueber.ok is True
    assert erg_ueber.uebergeben is True
    assert not spur.exists()

    # Schwelle None schaltet Übergabe ab.
    erg_aus = pipeline_vorlage.stufe1_lauf(
        repo,
        basis="base",
        ziel="HEAD",
        uebergabe_schwelle=None,
    )
    assert erg_aus.ok is True, erg_aus.ausgabe
    assert erg_aus.uebergeben is False
    assert set(spur.read_text(encoding="utf-8").splitlines()) == {"test_z1", "test_z2", "test_z3"}


@pytest.mark.parametrize("ungueltig", [0.0, -0.1, 1.5, float("nan")])
def test_stufe1_ungueltige_schwelle_meldet_gate_fehler(tmp_path: Path, ungueltig: float) -> None:
    spur = tmp_path / "spur_ungueltig.txt"
    repo = _probe_repo(tmp_path / "repo_ungueltig", spur)
    erg = pipeline_vorlage.stufe1_lauf(
        repo,
        basis="base",
        ziel="HEAD",
        uebergabe_schwelle=ungueltig,
    )
    assert erg.ok is False
    assert erg.exit_code == leiter.GATE_FEHLER
    assert not spur.exists()


def test_stufe1_cli_uebergabe_schwelle_und_json_unter_cp1252(tmp_path: Path) -> None:
    spur = tmp_path / "spur_cli.txt"
    repo = _probe_repo(tmp_path / "repo_cli", spur)
    _schreibe(repo, "kern/zentral.py", "def wert() -> int:\n    return 1  # geändert\n")
    _git(repo, "commit", "-qam", "zentrales Modul geändert")

    summary = tmp_path / "cli_summary.md"
    lauf = _cli(
        "stufe1",
        "--repo",
        str(repo),
        "--basis",
        "base",
        "--ziel",
        "HEAD",
        "--uebergabe-schwelle",
        "0.5",
        "--summary-pfad",
        str(summary),
        "--json",
        cwd=repo,
        extra_env={"PYTHONIOENCODING": "cp1252"},
    )
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    daten = json.loads(lauf.stdout)
    assert daten["ok"] is True
    assert daten["uebergeben"] is True
    assert daten["alle_tests_anzahl"] == 4
    assert daten["befehl"] == []
    assert "übergeben" in daten["grund"].lower()
    assert not spur.exists()
    assert "übergeben" in summary.read_text(encoding="utf-8").lower()
