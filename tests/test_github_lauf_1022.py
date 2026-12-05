"""Tests für Ort-Wahl GitHub auf Abruf (#1022).

Deckt alle Bausteine ab:
1. ``to_spawn.github_lauf``: Zweigname ``pruef/<sha7>`` (nie ``ticket/*``),
   ``gh workflow run`` + ID-Suche + ``gh run watch``, Rot gibt letzte 80 Zeilen von
   ``gh run view --log-failed`` aus, Gate-Fehler-Exit bei Netz/Login/Kontingent/Frist,
   Aufräumen löscht ``pruef/<sha7>`` immer (auch im Fehlerfall).
2. ``leiter.eigener_befehl``: macht aus dem Gate-Exit von ``github_lauf`` ein
   ``leiter.GATE_FEHLER`` statt ``leiter.ROT``.
3. ``pipeline_vorlage.pruef_dispatch_yaml``: ``workflow_dispatch`` mit ``sha`` und
   ``teile``, Matrix-Teile, Python-Version laut Repo, Hook für apt-Pakete, pip-Cache.
4. Ort-Wahl GitHub-Standard: wählt ``github`` sobald ``github_befehl`` gesetzt ist
   (egal wie viel RAM frei ist); Rückfall auf lokal nur bei Gate-Fehler (mit Hinweis),
   kein lokaler Zweitversuch bei Rot.
5. Einrichtung neuer Python-Repos: legt ``.github/workflows/pruef.yml`` und
   ``ort_wahl.github_befehl`` an; ohne Workflow bleibt alles wie bisher.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from to_spawn import config, einrichten, github_lauf, hausmeister, komplett_lauf, ort_wahl, pruef, skill_stand
from to_spawn.komplett_lauf import Moment
from to_spawn.pruef import leiter, pipeline_vorlage

_SKILL_WURZEL = Path(__file__).resolve().parent.parent


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Test", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def _python_repo(ort: Path, *, mit_remote: bool = True, python_version: str = ">=3.12") -> Path:
    ort.mkdir(parents=True, exist_ok=True)
    _git(ort, "init", "-q", "-b", "main")
    (ort / "pyproject.toml").write_text(
        f'[project]\nname = "probe"\nversion = "0.1.0"\nrequires-python = "{python_version}"\n',
        encoding="utf-8",
    )
    (ort / "app.py").write_text("def wert() -> int:\n    return 1\n", encoding="utf-8")
    (ort / "tests").mkdir()
    (ort / "tests" / "test_app.py").write_text(
        "from app import wert\n\ndef test_ok() -> None:\n    assert wert() == 1\n",
        encoding="utf-8",
    )
    _git(ort, "add", ".")
    _git(ort, "commit", "-qm", "start")
    if mit_remote:
        _git(ort, "remote", "add", "origin", "https://github.com/test-org/probe.git")
    return ort


# --- 1. github_lauf: Zweigname, Ablauf, Rot-Log, Gate-Exit, Aufräumen ---


def test_zweig_name_ist_immer_pruef_sha7_und_nie_ticket() -> None:
    sha = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
    zweig = github_lauf.pruef_zweig(sha)
    assert zweig == "pruef/a1b2c3d"
    assert zweig.startswith("pruef/")
    assert not zweig.startswith("ticket/")


@pytest.mark.parametrize("zweig", ["ticket/1022-welle60", "main", "master", "pruef/kein-hex", "pruef/123"])
def test_hausmeister_pruef_zweig_loeschen_lehnt_fremde_zweige_ab(tmp_path: Path, zweig: str) -> None:
    aufrufe: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        aufrufe.append(list(args))
        return 0, "", ""

    with pytest.raises(ValueError):
        hausmeister.pruef_zweig_loeschen(tmp_path, zweig, git_lauf=git_attrappe)
    assert aufrufe == []


def test_hausmeister_pruef_zweig_loeschen_loescht_gueltigen_pruefzweig(tmp_path: Path) -> None:
    aufrufe: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        aufrufe.append(list(args))
        return 0, "", ""

    code, out, err = hausmeister.pruef_zweig_loeschen(tmp_path, "pruef/a1b2c3d", git_lauf=git_attrappe)
    assert (code, out, err) == (0, "", "")
    assert aufrufe == [["push", "origin", "--delete", "pruef/a1b2c3d"]]


def test_github_lauf_gruen_pusht_wartet_und_loescht_zweig(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo")
    sha = _git(repo, "rev-parse", "HEAD")
    erwarteter_zweig = f"pruef/{sha[:7]}"
    aufrufe: list[tuple[str, list[str]]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        aufrufe.append(("git", list(args)))
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        return 0, "", ""

    gestartet = False

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        nonlocal gestartet
        aufrufe.append(("gh", list(args)))
        if args[:2] == ["workflow", "run"]:
            gestartet = True
            return 0, "", ""
        if args[:2] == ["run", "list"]:
            daten = [{"databaseId": 98765, "headSha": sha, "status": "in_progress"}] if gestartet else []
            return 0, json.dumps(daten), ""
        if args[:2] == ["run", "watch"]:
            return 0, "✓ test\n", ""
        return 0, "", ""

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=2,
        frist_min=5.0,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )

    assert code == 0, ausgabe.getvalue()
    push_aufrufe = [a for tool, a in aufrufe if tool == "git" and a[0] == "push"]
    assert any(erwarteter_zweig in " ".join(a) and "--delete" not in a for a in push_aufrufe)
    assert any("--delete" in a and erwarteter_zweig in a for a in push_aufrufe)
    assert all("ticket/" not in " ".join(a) for _, a in aufrufe)
    wf_run = [a for tool, a in aufrufe if tool == "gh" and a[:2] == ["workflow", "run"]]
    assert len(wf_run) == 1
    assert "--ref" in wf_run[0] and erwarteter_zweig in wf_run[0]
    assert f"sha={sha}" in wf_run[0]
    assert "teile=2" in wf_run[0]


def test_github_lauf_rot_gibt_letzte_80_zeilen_aus_und_loescht_zweig(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo")
    sha = _git(repo, "rev-parse", "HEAD")
    erwarteter_zweig = f"pruef/{sha[:7]}"
    geloescht: list[list[str]] = []
    log_zeilen = "\n".join(f"ZEILE-{i:03d}" for i in range(1, 121)) + "\n"

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        if args[:1] == ["push"] and "--delete" in args:
            geloescht.append(list(args))
        return 0, "", ""

    gestartet = False

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        nonlocal gestartet
        if args[:2] == ["workflow", "run"]:
            gestartet = True
            return 0, "", ""
        if args[:2] == ["run", "list"]:
            daten = [{"databaseId": 555, "headSha": sha, "status": "completed"}] if gestartet else []
            return 0, json.dumps(daten), ""
        if args[:2] == ["run", "watch"]:
            return 1, "", "run failed"
        if args[:2] == ["run", "view"] and "--json" in args:
            return 0, json.dumps({"conclusion": "failure", "status": "completed"}), ""
        if args[:2] == ["run", "view"] and "--log-failed" in args:
            return 0, log_zeilen, ""
        return 0, "", ""

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=1,
        frist_min=5.0,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )

    assert code == 1
    text = ausgabe.getvalue()
    assert "ZEILE-120" in text
    assert "ZEILE-041" in text
    assert "ZEILE-040" not in text
    assert any(erwarteter_zweig in a for a in geloescht)


@pytest.mark.parametrize(
    ("szenario", "gh_fehler_code", "gh_stderr"),
    [
        ("login", 4, "To get started with GitHub CLI, please run: gh auth login"),
        ("kontingent", 1, "HTTP 403: spending limit reached / quota exceeded"),
        ("netz", 1, "error connecting to api.github.com: dial tcp timeout"),
        ("fehlt", 127, "gh not found"),
    ],
)
def test_github_lauf_gate_fehler_gibt_eigene_exit_nummer_und_raeumt_auf(
    tmp_path: Path,
    szenario: str,
    gh_fehler_code: int,
    gh_stderr: str,
) -> None:
    repo = _python_repo(tmp_path / f"repo-{szenario}")
    sha = _git(repo, "rev-parse", "HEAD")
    erwarteter_zweig = f"pruef/{sha[:7]}"
    geloescht: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        if args[:1] == ["push"] and "--delete" in args:
            geloescht.append(list(args))
        return 0, "", ""

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        return gh_fehler_code, "", gh_stderr

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=1,
        frist_min=5.0,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )

    assert code == github_lauf.EXIT_GATE_FEHLER
    assert code not in (0, 1)
    assert any(erwarteter_zweig in a for a in geloescht), f"Zweig nach {szenario} nicht gelöscht"


def test_github_lauf_frist_ueberschritten_gibt_gate_exit_und_raeumt_auf(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo-frist")
    sha = _git(repo, "rev-parse", "HEAD")
    erwarteter_zweig = f"pruef/{sha[:7]}"
    geloescht: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        if args[:1] == ["push"] and "--delete" in args:
            geloescht.append(list(args))
        return 0, "", ""

    gestartet = False

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        nonlocal gestartet
        if args[:2] == ["workflow", "run"]:
            gestartet = True
            return 0, "", ""
        if args[:2] == ["run", "list"]:
            daten = [{"databaseId": 777, "headSha": sha, "status": "in_progress"}] if gestartet else []
            return 0, json.dumps(daten), ""
        if args[:2] == ["run", "watch"]:
            return 124, "", "timeout"
        return 0, "", ""

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=1,
        frist_min=1.0,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )

    assert code == github_lauf.EXIT_GATE_FEHLER
    assert "Frist" in ausgabe.getvalue()
    assert any(erwarteter_zweig in a for a in geloescht)


def test_github_lauf_watch_nutzt_standard_intervall_30s(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo-intervall-default")
    sha = _git(repo, "rev-parse", "HEAD")
    watch_aufrufe: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        return 0, "", ""

    gestartet = False

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        nonlocal gestartet
        if args[:2] == ["workflow", "run"]:
            gestartet = True
            return 0, "", ""
        if args[:2] == ["run", "list"]:
            daten = [{"databaseId": 98765, "headSha": sha, "status": "in_progress"}] if gestartet else []
            return 0, json.dumps(daten), ""
        if args[:2] == ["run", "watch"]:
            watch_aufrufe.append(list(args))
            return 0, "✓ test\n", ""
        return 0, "", ""

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=2,
        frist_min=5.0,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )

    assert code == 0, ausgabe.getvalue()
    assert github_lauf.STANDARD_WATCH_INTERVALL_S == 30
    assert watch_aufrufe == [["run", "watch", "98765", "--interval", "30", "--exit-status"]]


def test_github_lauf_watch_intervall_ueberschreibbar_und_ungueltig_abgewiesen(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo-intervall-custom")
    sha = _git(repo, "rev-parse", "HEAD")
    watch_aufrufe: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        return 0, "", ""

    gestartet = False

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        nonlocal gestartet
        if args[:2] == ["workflow", "run"]:
            gestartet = True
            return 0, "", ""
        if args[:2] == ["run", "list"]:
            daten = [{"databaseId": 321, "headSha": sha, "status": "in_progress"}] if gestartet else []
            return 0, json.dumps(daten), ""
        if args[:2] == ["run", "watch"]:
            watch_aufrufe.append(list(args))
            return 0, "✓ test\n", ""
        return 0, "", ""

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=1,
        frist_min=5.0,
        watch_intervall_s=15,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )
    assert code == 0, ausgabe.getvalue()
    assert watch_aufrufe == [["run", "watch", "321", "--interval", "15", "--exit-status"]]

    parser_args = github_lauf._parser().parse_args(["--intervall", "45"])
    assert parser_args.intervall == 45
    assert github_lauf._parser().parse_args([]).intervall == 30

    aufgerufen: list[str] = []

    def nie_aufrufen(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        aufgerufen.append(" ".join(args))
        return 0, "", ""

    for ungueltig in (0, -5, True):
        err_out = io.StringIO()
        rc = github_lauf.starten(
            repo,
            watch_intervall_s=ungueltig,  # type: ignore[arg-type]
            git_lauf=nie_aufrufen,
            gh_lauf=nie_aufrufen,
            ausgabe=err_out,
        )
        assert rc == github_lauf.EXIT_GATE_FEHLER
        assert "--intervall" in err_out.getvalue()
    assert aufgerufen == []


# --- 2. leiter.eigener_befehl: Gate-Exit → GATE_FEHLER statt ROT ---


def test_leiter_eigener_befehl_deutet_gate_exit_als_gate_fehler(tmp_path: Path) -> None:
    befehl = f"{shlex.quote(sys.executable)} -c 'import sys; print(\"github nicht erreichbar\"); sys.exit({github_lauf.EXIT_GATE_FEHLER})'"
    stufe = leiter.eigener_befehl(tmp_path, befehl, "schnell")
    assert stufe.ergebnis == leiter.GATE_FEHLER
    assert "github nicht erreichbar" in stufe.ausgabe


# --- 3. Workflow-Vorlage pruef.yml in pipeline_vorlage ---


def test_pipeline_vorlage_pruef_dispatch_yaml_erfuellt_vertrag(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "py-repo", python_version=">=3.12")
    yaml_text = pipeline_vorlage.pruef_dispatch_yaml(repo=repo, apt_pakete="ffmpeg")

    assert "workflow_dispatch:" in yaml_text
    assert "sha:" in yaml_text
    assert "teile:" in yaml_text
    assert "matrix:" in yaml_text
    assert "cache: pip" in yaml_text
    assert "3.12" in yaml_text
    assert "ffmpeg" in yaml_text
    assert "apt-get" in yaml_text
    assert pipeline_vorlage.pruefe_pruef_dispatch_text(yaml_text) == []


# --- 4. Ort-Wahl GitHub-Standard + lokaler Rückfall nur bei Gate-Fehler ---


def test_ort_wahl_waehlt_github_sobald_github_befehl_gesetzt_egal_wie_viel_ram(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo-viel-ram")
    viel_ram = ort_wahl.Messpunkt(
        frei_mib=60000,
        gesamt_mib=65536,
        kerne=16,
        last_1m=0.1,
        bau_sessions=0,
        plattform="linux",
    )
    konfig = config._mische(config.DEFAULTS, {"ort_wahl": {"github_befehl": "echo gh-ok"}})
    wahl = ort_wahl.entscheiden(konfig, art="klein", messung=viel_ram, repo=repo)
    assert wahl.ort == ort_wahl.ORT_GITHUB
    assert wahl.fallback_lokal is False


def test_pruef_gate_fehler_auf_github_faellt_lokal_zurueck_mit_hinweis(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = _python_repo(tmp_path / "repo-fallback")
    gh_gate_cmd = f"{shlex.quote(sys.executable)} -c 'import sys; print(\"GitHub offline\"); sys.exit({github_lauf.EXIT_GATE_FEHLER})'"
    (repo / ".to-spawn").mkdir()
    (repo / ".to-spawn" / "config.json").write_text(
        json.dumps({"ort_wahl": {"github_befehl": gh_gate_cmd}}),
        encoding="utf-8",
    )
    _git(repo, "add", ".to-spawn/config.json")
    _git(repo, "commit", "-qm", "konfig")

    with caplog.at_level(logging.WARNING, logger="to_spawn.pruef"):
        urteil = pruef.pruefen(repo, "HEAD~1", "HEAD", art="schnell")

    assert urteil.exit == 0, urteil.zeile
    assert urteil.zeile.get("ort") == ort_wahl.ORT_LOKAL
    assert "Rückfall" in str(urteil.zeile.get("ort_grund", "")) or any(
        "Rückfall" in r.getMessage() for r in caplog.records
    )


def test_pruef_rot_auf_github_macht_keinen_lokalen_zweitversuch(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo-rot")
    lokal_marker = tmp_path / "lokal_darf_nicht.txt"
    lokal_code = f"import pathlib; pathlib.Path({str(lokal_marker)!r}).write_text('falsch', encoding='utf-8')"
    lokal_cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(lokal_code)}"
    gh_rot_cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote('import sys; print("FAILED test_x"); sys.exit(1)')}"
    (repo / ".to-spawn").mkdir()
    (repo / ".to-spawn" / "config.json").write_text(
        json.dumps({"ort_wahl": {"github_befehl": gh_rot_cmd}, "pruefung": {"schnell": lokal_cmd}}),
        encoding="utf-8",
    )
    _git(repo, "add", ".to-spawn/config.json")
    _git(repo, "commit", "-qm", "konfig")

    urteil = pruef.pruefen(repo, "HEAD~1", "HEAD", art="schnell")

    assert urteil.exit == leiter.ROT
    assert urteil.zeile.get("ort") == ort_wahl.ORT_GITHUB
    assert not lokal_marker.exists()


def test_komplett_lauf_gate_fehler_faellt_lokal_zurueck_aber_rot_nicht(tmp_path: Path) -> None:
    repo = _python_repo(tmp_path / "repo-komplett")
    lokal_marker = tmp_path / "komplett_lokal.txt"
    lokal_code = f"import pathlib; pathlib.Path({str(lokal_marker)!r}).write_text('lokal-ok', encoding='utf-8')"
    lokal_cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote(lokal_code)}"
    gh_gate_cmd = (
        f"{shlex.quote(sys.executable)} -c {shlex.quote(f'import sys; sys.exit({github_lauf.EXIT_GATE_FEHLER})')}"
    )
    gh_rot_cmd = f"{shlex.quote(sys.executable)} -c {shlex.quote('import sys; print("FAILED"); sys.exit(1)')}"

    konfig_gate: dict[str, Any] = config._mische(
        config.DEFAULTS,
        {
            "ort_wahl": {"github_befehl_komplett": gh_gate_cmd},
            "pruefung": {"schnell": "true", "komplett": lokal_cmd},
            "staging": {"url": "", "ohne": True},
        },
    )
    erg_gate = komplett_lauf.komplett_einmal(repo, 1022, Moment.VOR_LIVE, konfig_gate)
    assert erg_gate.ok is True
    assert lokal_marker.read_text(encoding="utf-8") == "lokal-ok"
    lokal_marker.unlink()

    konfig_rot: dict[str, Any] = config._mische(
        config.DEFAULTS,
        {
            "ort_wahl": {"github_befehl_komplett": gh_rot_cmd},
            "pruefung": {"schnell": "true", "komplett": lokal_cmd},
            "staging": {"url": "", "ohne": True},
        },
    )
    erg_rot = komplett_lauf.komplett_einmal(repo, 1023, Moment.VOR_LIVE, konfig_rot)
    assert erg_rot.ok is False
    assert not lokal_marker.exists()


# --- 5. Einrichtung neuer Repos ---


def test_einrichten_neues_python_repo_bekommt_workflow_und_github_befehl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _python_repo(tmp_path / "neu-py")
    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))

    ausgabe = io.StringIO()
    code = einrichten.einrichten(repo, ausgabe=ausgabe)
    assert code == 0, ausgabe.getvalue()

    wf = repo / ".github" / "workflows" / "pruef.yml"
    assert wf.is_file()
    assert pipeline_vorlage.pruefe_pruef_dispatch_text(wf.read_text(encoding="utf-8")) == []

    konfig = json.loads((repo / config.KONFIG_PFAD).read_text(encoding="utf-8"))
    assert konfig["ort_wahl"]["github_befehl"] == github_lauf.STANDARD_GITHUB_BEFEHL
    assert einrichten.einrichten(repo, pruefen=True, ausgabe=io.StringIO()) == 0


def test_einrichten_ohne_python_legt_keinen_pruef_workflow_an(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ort = tmp_path / "nur-doku"
    ort.mkdir()
    _git(ort, "init", "-q", "-b", "main")
    _git(ort, "remote", "add", "origin", "https://github.com/test-org/doku.git")
    (ort / "README.md").write_text("hallo\n", encoding="utf-8")
    _git(ort, "add", ".")
    _git(ort, "commit", "-qm", "start")
    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))

    assert einrichten.einrichten(ort, ausgabe=io.StringIO()) == 0
    assert not (ort / ".github" / "workflows" / "pruef.yml").exists()
    konfig = json.loads((ort / config.KONFIG_PFAD).read_text(encoding="utf-8"))
    assert konfig["ort_wahl"]["github_befehl"] == ""


# --- 6. Nachbesserung #1022: PYTHONPATH, _suche_lauf_id, einrichten-Schutz, pruef.yml ---


def test_leiter_eigener_befehl_ergaenzt_skill_pfad_vor_pythonpath(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``leiter.eigener_befehl`` stellt den Skill-Wurzelpfad vor ``PYTHONPATH`` ohne Alt-Einträge zu verlieren."""
    marker = tmp_path / "pypath_erg.txt"
    alt_pfad = str(tmp_path / "fremd_pkg")
    skript = (
        f"import os, pathlib; pathlib.Path({str(marker)!r}).write_text(os.environ.get('PYTHONPATH', ''), "
        "encoding='utf-8')"
    )
    befehl = f"{shlex.quote(sys.executable)} -c {shlex.quote(skript)}"

    monkeypatch.delenv("PYTHONPATH", raising=False)
    stufe_leer = leiter.eigener_befehl(tmp_path, befehl, "schnell")
    assert stufe_leer.ergebnis == leiter.GRUEN, stufe_leer.ausgabe
    eintraege_leer = [t for t in marker.read_text(encoding="utf-8").split(os.pathsep) if t]
    assert eintraege_leer[0] == str(_SKILL_WURZEL)

    monkeypatch.setenv("PYTHONPATH", alt_pfad)
    stufe_alt = leiter.eigener_befehl(tmp_path, befehl, "schnell")
    assert stufe_alt.ergebnis == leiter.GRUEN, stufe_alt.ausgabe
    eintraege_alt = [t for t in marker.read_text(encoding="utf-8").split(os.pathsep) if t]
    assert eintraege_alt[0] == str(_SKILL_WURZEL)
    assert alt_pfad in eintraege_alt


def test_e2e_app_repo_ohne_pythonpath_findet_github_lauf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frisches App-Repo ohne ``PYTHONPATH``: ``to_spawn.py pruefen`` findet ``to_spawn.github_lauf`` (kein ROT)."""
    repo = _python_repo(tmp_path / "fremd-app")
    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))

    assert einrichten.einrichten(repo, ausgabe=io.StringIO()) == 0
    _git(repo, "add", "-f", ".github/workflows/pruef.yml", ".to-spawn/config.json")
    _git(repo, "commit", "-qm", "einrichten")
    (repo / "app.py").write_text(
        "def wert() -> int:\n    return 1\n\n\ndef extra() -> int:\n    return 2\n", encoding="utf-8"
    )
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "kleine aenderung")
    # Offline-sicherer Push-Fehlschlag, damit github_lauf deterministisch mit EXIT_GATE_FEHLER endet (kein Netz).
    _git(repo, "config", f"url.{tmp_path / 'nicht-vorhanden'}.insteadOf", "https://github.com/")

    umgebung = {k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"}
    umgebung["GIT_TERMINAL_PROMPT"] = "0"
    umgebung["TO_SPAWN_GH_STUB"] = str(stub)

    fertig = subprocess.run(
        [sys.executable, str(_SKILL_WURZEL / "to_spawn.py"), "pruefen", "HEAD~1", "HEAD"],
        cwd=repo,
        env=umgebung,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    kombi = f"{fertig.stdout}\n{fertig.stderr}"
    assert "ModuleNotFoundError" not in kombi, kombi
    assert fertig.returncode == 0, kombi
    zeilen = [z for z in fertig.stdout.splitlines() if z.strip().startswith("{")]
    assert zeilen, kombi
    urteil = json.loads(zeilen[-1])
    assert urteil["urteil"] == "grün", urteil
    assert urteil["ort"] == ort_wahl.ORT_LOKAL, urteil
    assert "Rückfall" in str(urteil.get("ort_grund", "")), urteil


def test_github_lauf_ignoriert_alten_lauf_derselben_sha_und_findet_neuen(tmp_path: Path) -> None:
    """Alter ``completed``-Lauf (100) derselben ``headSha`` wird ignoriert; neuer Lauf (200) ab Poll 2 gefunden."""
    repo = _python_repo(tmp_path / "repo-alt-lauf")
    sha = _git(repo, "rev-parse", "HEAD")
    erwarteter_zweig = f"pruef/{sha[:7]}"
    gestartet = False
    polls_nach_start = 0
    watched_ids: list[str] = []
    geloescht: list[list[str]] = []

    def git_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        if args[:2] == ["rev-parse", "HEAD"]:
            return 0, sha + "\n", ""
        if args[:1] == ["push"] and "--delete" in args:
            geloescht.append(list(args))
        return 0, "", ""

    def gh_attrappe(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
        nonlocal gestartet, polls_nach_start
        if args[:2] == ["workflow", "run"]:
            gestartet = True
            return 0, "", ""
        if args[:2] == ["run", "list"]:
            alter = {"databaseId": 100, "headSha": sha, "status": "completed"}
            if not gestartet:
                return 0, json.dumps([alter]), ""
            polls_nach_start += 1
            if polls_nach_start == 1:
                return 0, json.dumps([alter]), ""
            neuer = {"databaseId": 200, "headSha": sha, "status": "in_progress"}
            return 0, json.dumps([neuer, alter]), ""
        if args[:2] == ["run", "watch"]:
            watched_ids.append(args[2])
            return 0, "✓ ok\n", ""
        return 0, "", ""

    ausgabe = io.StringIO()
    code = github_lauf.starten(
        repo,
        workflow="pruef.yml",
        teile=1,
        frist_min=5.0,
        git_lauf=git_attrappe,
        gh_lauf=gh_attrappe,
        schlafen=lambda _: None,
        ausgabe=ausgabe,
    )

    assert code == 0, ausgabe.getvalue()
    assert polls_nach_start >= 2
    assert watched_ids == ["200"], watched_ids
    assert any(erwarteter_zweig in a for a in geloescht)


def test_einrichten_laesst_bestehendes_python_github_repo_und_skill_repo_sauber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bestehende Python-GitHub-Repos (getrackte oder bestehende Konfig) und Skill-Repo bleiben sauber (#1022)."""
    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))
    monkeypatch.setattr(skill_stand, "vergleich", lambda *a, **k: (skill_stand.AKTUELL, "abc123456789 = main"))

    # (a) Bestehendes Python-GitHub-Repo mit getrackter .to-spawn/config.json ohne pruef.yml
    repo_getrackt = _python_repo(tmp_path / "alt-getrackt")
    (repo_getrackt / ".to-spawn").mkdir()
    konfig_alt = json.dumps({"hauptzweig": "main", "ort_wahl": {"github_befehl": ""}}, indent=2) + "\n"
    (repo_getrackt / config.KONFIG_PFAD).write_text(konfig_alt, encoding="utf-8")
    _git(repo_getrackt, "add", ".to-spawn/config.json")
    _git(repo_getrackt, "commit", "-qm", "bestehende konfig")

    aus = io.StringIO()
    assert einrichten.einrichten(repo_getrackt, ausgabe=aus) == 0, aus.getvalue()
    assert not (repo_getrackt / ".github" / "workflows" / "pruef.yml").exists()
    assert (repo_getrackt / config.KONFIG_PFAD).read_text(encoding="utf-8") == konfig_alt
    assert _git(repo_getrackt, "status", "--porcelain") == ""

    aus_pruef = io.StringIO()
    assert einrichten.einrichten(repo_getrackt, pruefen=True, ausgabe=aus_pruef) == 0, aus_pruef.getvalue()
    assert "github_pruef: da_aktuell" in aus_pruef.getvalue()

    # (b) Bereits eingerichtetes Python-GitHub-Repo (ungetrackte Konfig + stand.json) ohne pruef.yml
    repo_eingerichtet = _python_repo(tmp_path / "alt-eingerichtet")
    (repo_eingerichtet / ".to-spawn").mkdir()
    (repo_eingerichtet / config.KONFIG_PFAD).write_text(konfig_alt, encoding="utf-8")
    (repo_eingerichtet / einrichten.STAND_PFAD).write_text(
        json.dumps({"skill_stand": "alt", "bausteine": {"konfig": 1}}),
        encoding="utf-8",
    )

    aus_b = io.StringIO()
    assert einrichten.einrichten(repo_eingerichtet, ausgabe=aus_b) == 0, aus_b.getvalue()
    assert not (repo_eingerichtet / ".github" / "workflows" / "pruef.yml").exists()
    assert (
        json.loads((repo_eingerichtet / config.KONFIG_PFAD).read_text(encoding="utf-8"))["ort_wahl"]["github_befehl"]
        == ""
    )
    assert _git(repo_eingerichtet, "status", "--porcelain") == ""

    aus_b_pruef = io.StringIO()
    assert einrichten.einrichten(repo_eingerichtet, pruefen=True, ausgabe=aus_b_pruef) == 0, aus_b_pruef.getvalue()
    assert "github_pruef: da_aktuell" in aus_b_pruef.getvalue()

    # (c) Skill-Repo-Form: pruef.yml getrackt vorhanden, bestehende ungetrackte Konfig ohne github_befehl
    repo_skill = _python_repo(tmp_path / "skill-form")
    wf = repo_skill / ".github" / "workflows" / "pruef.yml"
    wf.parent.mkdir(parents=True)
    wf.write_text(pipeline_vorlage.pruef_dispatch_yaml(repo=repo_skill), encoding="utf-8")
    _git(repo_skill, "add", ".github/workflows/pruef.yml")
    _git(repo_skill, "commit", "-qm", "pruef workflow")
    (repo_skill / ".to-spawn").mkdir()
    (repo_skill / config.KONFIG_PFAD).write_text(konfig_alt, encoding="utf-8")

    aus_c = io.StringIO()
    assert einrichten.einrichten(repo_skill, ausgabe=aus_c) == 0, aus_c.getvalue()
    assert json.loads((repo_skill / config.KONFIG_PFAD).read_text(encoding="utf-8"))["ort_wahl"]["github_befehl"] == ""
    assert _git(repo_skill, "status", "--porcelain") == ""

    aus_c_pruef = io.StringIO()
    assert einrichten.einrichten(repo_skill, pruefen=True, ausgabe=aus_c_pruef) == 0, aus_c_pruef.getvalue()
    assert "github_pruef: da_aktuell" in aus_c_pruef.getvalue()


def test_repo_pruef_workflow_erfuellt_vertrag_und_ist_gueltiges_yaml() -> None:
    """``.github/workflows/pruef.yml`` liegt im Skill-Repo, erfüllt den Vertrag und ist gültiges YAML (#1022)."""
    wf = _SKILL_WURZEL / ".github" / "workflows" / "pruef.yml"
    assert wf.is_file(), f"{wf} fehlt"
    text = wf.read_text(encoding="utf-8")
    assert pipeline_vorlage.pruefe_pruef_dispatch_text(text) == []
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return
    daten = yaml.safe_load(text)
    assert isinstance(daten, dict)
    on_block = daten.get("on") or daten.get(True)
    assert isinstance(on_block, dict) and "workflow_dispatch" in on_block
    eingaben = on_block["workflow_dispatch"]["inputs"]
    assert "sha" in eingaben and "teile" in eingaben
    assert daten.get("permissions") == {"contents": "read"}
    assert "plan" in daten["jobs"] and "pruef" in daten["jobs"]
