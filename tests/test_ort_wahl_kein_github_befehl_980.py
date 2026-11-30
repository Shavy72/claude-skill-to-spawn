"""Ort-Wahl (#980): Fehlt ``ort_wahl.github_befehl``, kein sofortiger Gate-Fehler trotz ``.github/workflows``.

Belegt den Befund aus Abnahme M1 / Probe 8:
- Bei hoher Last oder laufenden Bau-Sessions und vorhandenem ``.github/workflows``-Ordner, aber ohne
  konfigurierten ``ort_wahl.github_befehl`` (bzw. ``_schnell`` / ``_komplett``), wählt die Ort-Wahl
  ``lokal`` statt ``github`` — weder ``pruef.pruefen`` noch ``komplett_lauf`` enden als ``gate-fehler``.
- Ist ``ort_wahl.github_befehl`` passend zur Lauf-Art konfiguriert, bleibt ``github`` aktiv.
- Gilt für Linux und Windows gleich.
"""

from __future__ import annotations

import json
import logging
import shlex
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import config, komplett_lauf, ort_wahl, prozessbaum, pruef
from to_spawn.pruefplan import Moment


def _git(ordner: Path, *args: str) -> str:
    erg = subprocess.run(
        ["git", "-c", "user.name=Bau", "-c", "user.email=bau@example.invalid", *args],
        cwd=ordner,
        check=True,
        capture_output=True,
        text=True,
        **prozessbaum.fensterlos(),
    )
    return erg.stdout.strip()


def _repo_mit_workflow(ordner: Path) -> Path:
    """Minimales Python-Repo mit ``.github/workflows/ci.yml``, aber ohne ``ort_wahl.github_befehl``."""
    ordner.mkdir(parents=True, exist_ok=True)
    (ordner / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    (ordner / "rechnen.py").write_text("def mal(a: int, b: int) -> int:\n    return a * b\n", encoding="utf-8")
    (ordner / "tests").mkdir()
    (ordner / "tests" / "test_rechnen.py").write_text(
        textwrap.dedent("""\
            import pathlib, sys
            sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
            from rechnen import mal

            def test_mal() -> None:
                assert mal(3, 4) == 12
        """),
        encoding="utf-8",
    )
    wf = ordner / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "name: CI\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n",
        encoding="utf-8",
    )
    _git(ordner, "init", "-q")
    _git(ordner, "add", "-A")
    _git(ordner, "commit", "-qm", "basis")
    _git(ordner, "tag", "base")
    return ordner


def _meminfo(pfad: Path, *, gesamt_mib: int, frei_mib: int) -> Path:
    pfad.write_text(
        f"MemTotal:        {gesamt_mib * 1024} kB\nMemAvailable:    {frei_mib * 1024} kB\n",
        encoding="utf-8",
    )
    return pfad


def test_hohe_last_mit_workflow_ohne_github_befehl_faellt_lokal_zurueck(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Hohe Last + ``.github/workflows`` + kein ``github_befehl`` → ``lokal`` mit Diagnose statt ``github``."""
    repo = _repo_mit_workflow(tmp_path / "repo-hohe-last")
    punkt = ort_wahl.Messpunkt(
        frei_mib=32768,
        gesamt_mib=65536,
        kerne=4,
        last_1m=9.5,
        bau_sessions=0,
        plattform="linux",
    )
    with caplog.at_level(logging.INFO, logger="to_spawn.ort_wahl"):
        wahl = ort_wahl.entscheiden(config.DEFAULTS, art="klein", messung=punkt, repo=repo)

    assert wahl.ort == ort_wahl.ORT_LOKAL
    assert wahl.fallback_lokal is True
    assert wahl.empfohlen == ort_wahl.ORT_GITHUB
    assert "github_befehl" in wahl.grund
    assert any("github_befehl" in r.getMessage() for r in caplog.records)


def test_pruef_bei_hoher_last_mit_workflow_ohne_github_befehl_kein_gate_fehler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``pruef.pruefen`` läuft bei hoher Last + Workflow ohne ``github_befehl`` lokal grün statt ``gate-fehler``."""
    repo = _repo_mit_workflow(tmp_path / "pruef-last")
    mem = _meminfo(tmp_path / "meminfo", gesamt_mib=32768, frei_mib=24576)
    loadavg = tmp_path / "loadavg"
    loadavg.write_text("12.50 10.00 8.00 4/300 99\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_SPEICHER_MEMINFO", str(mem))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_LOADAVG", str(loadavg))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_KERNE", "4")

    urteil = pruef.pruefen(repo, "base", "HEAD", art="schnell")

    assert urteil.exit == 0, urteil.zeile
    assert urteil.zeile.get("ort") == ort_wahl.ORT_LOKAL
    assert "github_befehl" in str(urteil.zeile.get("ort_grund", ""))


def test_komplett_lauf_bei_bau_sessions_mit_workflow_ohne_github_befehl_kein_gate_fehler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``komplett_lauf`` läuft bei laufenden Bau-Sessions + Workflow ohne ``github_befehl`` lokal statt ``gate-fehler``."""
    repo = _repo_mit_workflow(tmp_path / "komplett-sessions")
    punkt_sessions = ort_wahl.Messpunkt(
        frei_mib=32768,
        gesamt_mib=65536,
        kerne=8,
        last_1m=0.5,
        bau_sessions=3,
        plattform="linux",
    )
    monkeypatch.setattr(ort_wahl, "messen_system", lambda plattform=None: punkt_sessions)

    marker = tmp_path / "lokal_komplett.txt"
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('lokal-ok', encoding='utf-8')"
    lokal_cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    konfig = config._mische(
        config.DEFAULTS,
        {"pruefung": {"schnell": "true", "komplett": lokal_cmd}, "staging": {"url": "", "ohne": True}},
    )

    erg = komplett_lauf.komplett_einmal(repo, 980, Moment.VOR_LIVE, konfig)

    assert erg.ok is True, erg.grund
    assert erg.gelaufen is True
    assert marker.read_text(encoding="utf-8") == "lokal-ok"


@pytest.mark.parametrize(
    ("art", "ort_wahl_konfig"),
    [
        ("klein", {"github_befehl_komplett": "echo nur-komplett"}),
        ("gross", {"github_befehl_schnell": "echo nur-schnell"}),
    ],
)
def test_unpassender_art_spezifischer_github_befehl_faellt_lokal_zurueck(
    tmp_path: Path,
    art: str,
    ort_wahl_konfig: dict[str, str],
) -> None:
    """Ist nur der Befehl der anderen Lauf-Art gesetzt, gilt für diese Art kein GitHub-Lauf → ``lokal``."""
    repo = _repo_mit_workflow(tmp_path / f"repo-{art}")
    konfig = config._mische(config.DEFAULTS, {"ort_wahl": ort_wahl_konfig})
    punkt = ort_wahl.Messpunkt(
        frei_mib=32768,
        gesamt_mib=65536,
        kerne=4,
        last_1m=8.0,
        bau_sessions=2,
        plattform="linux",
    )

    wahl = ort_wahl.entscheiden(konfig, art=art, messung=punkt, repo=repo)

    assert wahl.ort == ort_wahl.ORT_LOKAL
    assert wahl.fallback_lokal is True
    assert wahl.empfohlen == ort_wahl.ORT_GITHUB


@pytest.mark.parametrize("plattform", ["linux", "win32"])
def test_mit_github_befehl_bleibt_github_aktiv_auf_linux_und_windows(
    tmp_path: Path,
    plattform: str,
) -> None:
    """Gegenprobe: mit konfiguriertem ``github_befehl`` bleibt ``github`` auf Linux und Windows aktiv."""
    repo = _repo_mit_workflow(tmp_path / f"repo-{plattform}")
    punkt_knapp = ort_wahl.Messpunkt(
        frei_mib=4096,
        gesamt_mib=15360,
        kerne=4,
        plattform=plattform,
    )

    ohne = ort_wahl.entscheiden(config.DEFAULTS, art="klein", messung=punkt_knapp, repo=repo, plattform=plattform)
    assert ohne.ort == ort_wahl.ORT_LOKAL
    assert ohne.fallback_lokal is True

    konfig_mit = config._mische(config.DEFAULTS, {"ort_wahl": {"github_befehl": "echo gh-lauf"}})
    mit = ort_wahl.entscheiden(konfig_mit, art="klein", messung=punkt_knapp, repo=repo, plattform=plattform)
    assert mit.ort == ort_wahl.ORT_GITHUB
    assert mit.fallback_lokal is False


def test_pruef_mit_konfiguriertem_github_befehl_fuehrt_diesen_bei_hoher_last_aus(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gegenprobe End-to-End: bei hoher Last + gesetztem ``github_befehl`` läuft der GitHub-Befehl."""
    repo = _repo_mit_workflow(tmp_path / "pruef-mit-gh")
    mem = _meminfo(tmp_path / "meminfo", gesamt_mib=32768, frei_mib=24576)
    loadavg = tmp_path / "loadavg"
    loadavg.write_text("12.50 10.00 8.00 4/300 99\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_SPEICHER_MEMINFO", str(mem))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_LOADAVG", str(loadavg))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_KERNE", "4")

    marker = tmp_path / "gh_lief.txt"
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('github-ok', encoding='utf-8')"
    gh_cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
    (repo / ".to-spawn").mkdir()
    (repo / ".to-spawn" / "config.json").write_text(
        json.dumps({"ort_wahl": {"github_befehl": gh_cmd}}),
        encoding="utf-8",
    )
    _git(repo, "add", ".to-spawn/config.json")
    _git(repo, "commit", "-qm", "konfig")

    urteil = pruef.pruefen(repo, "base", "HEAD", art="schnell")

    assert urteil.exit == 0, urteil.zeile
    assert urteil.zeile.get("ort") == ort_wahl.ORT_GITHUB
    assert marker.read_text(encoding="utf-8") == "github-ok"
