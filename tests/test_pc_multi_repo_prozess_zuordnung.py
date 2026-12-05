"""Windows-Multi-Repo-Prozesszuordnung (PC-Aufpasser, prozessbaum, pc_fenster, capo, spawn, spawn_local.ps1).

Belegt den Fix für den Live-Vorfall vom 2026-12-05 (zwei Repos auf demselben PC mit gleicher
Spec-/Ticket-Nummer):
- ``prozessbaum.prozess_repo`` + ``gehoert_zu_repo`` (Stufe 1 ``--repo``, Stufe 2 Repo-Skript,
  Stufe 3 Vorfahren-``TO_SPAWN_REPO``/``--repo``, Stufe 4 CWD/Worktree-Fallback, Windows-Case & ``\\\\?\\``).
- ``aufpasser.pc_wache_pids``, ``_pc_wache_teilbaum``, ``pc_aktive_specs``, ``pc_aufseher_pruefen``,
  ``pc_fertige_aufraeumen`` (inkl. ``repo=None`` über ``pc_kandidaten_repos``) und repo-getrennte
  ``START_MAX``-Budgets.
- ``pc_fenster.lauf_aus`` / ``abloesen`` und ``capo._oom_laeuft_noch`` mit Repo-Filter.
- ``wache.py --repo`` und ``bau.py --repo`` (höchste Priorität vor ``TO_SPAWN_REPO`` und ``cwd``).
- ``pc_wache_wt_befehl``, ``spawn.wt_tab_befehl`` und ``spawn_local.ps1`` (``--repo``-Übergabe
  und repo-bezogene Doppelstart-Prüfung).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from to_spawn import aufpasser, capo, config, pc_fenster, prozessbaum, respawn, spawn

SKILL = Path(__file__).resolve().parent.parent

_FT_EPOCH = 11644473600.0
_T0 = 1_796_000_000.0
PWSH = shutil.which("pwsh")
PY = shutil.which("python") or shutil.which("python3")


def _ft(unix: float) -> int:
    return int((unix + _FT_EPOCH) * 1e7)


def _lade_skript(name: str, pfad: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, pfad)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _git(ort: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=ort,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        **prozessbaum.fensterlos(),
    ).stdout


def _probe_repo(tmp_path: Path, name: str, slug: str) -> Path:
    ort = tmp_path / name
    ort.mkdir(parents=True, exist_ok=True)
    _git(ort, "init", "-q", "-b", "main")
    _git(ort, "config", "user.email", "test@example.invalid")
    _git(ort, "config", "user.name", "Test")
    _git(ort, "remote", "add", "origin", f"https://github.com/{slug}.git")
    (ort / "README.md").write_text(f"{name}\n", encoding="utf-8")
    _git(ort, "add", ".")
    _git(ort, "commit", "-q", "-m", "start")
    return ort


# --- 1. Live-Vorfall 2026-12-05: Alt-Prozesskette über Vorfahren-TO_SPAWN_REPO ---


def test_live_vorfall_pc_wache_pids_trennt_ft_inbox_und_probe_repo() -> None:
    """Exakter Live-Fall (2026-12-05 03:03): ``pwsh`` mit ``Set-Item Env:TO_SPAWN_REPO 'C:\\dev\\ft-inbox'``
    → venv-``python`` (5760) → Basis-``python`` (36652) gehört nur zu ``ft-inbox``, nie zum Probe-Repo."""
    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 300)),
        200: (
            100,
            r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command '
            r'"Set-Item Env:TO_SPAWN_REPO '
            r"'C:\dev\ft-inbox' && "
            r"python 'C:\skill\skripte\wache.py' 1 "
            r'&& & { if ($LASTEXITCODE -eq 0) { exit 0 } }"',
            _ft(_T0 - 200),
        ),
        5760: (200, r'C:\dev\ft-inbox\.venv\Scripts\python.exe "C:\skill\skripte\wache.py" 1', _ft(_T0 - 190)),
        36652: (5760, r'C:\Python313\python.exe "C:\skill\skripte\wache.py" 1', _ft(_T0 - 189)),
    }

    assert aufpasser.pc_wache_pids(prozesse, 1, repo=Path("C:/dev/ft-inbox")) == (5760, 36652)
    assert aufpasser.pc_wache_pids(prozesse, 1, repo=Path("C:/dev/to-spawn-probe-10-win")) == ()
    # Ohne repo-Filter bleibt das Verhalten vollständig abwärtskompatibel.
    assert aufpasser.pc_wache_pids(prozesse, 1) == (5760, 36652)


def test_pc_wache_pids_mit_explizitem_repo_leerzeichen_und_windows_gross_klein() -> None:
    """Explizites ``--repo`` mit Leerzeichen, Windows-Case-Insensitivity und ``\\\\?\\``-Vorsatz."""
    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 200)),
        200: (
            100,
            r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command '
            r'''"python 'C:\skill\skripte\wache.py' 1 --repo 'C:\dev\Mein Repo'"''',
            _ft(_T0 - 100),
        ),
        300: (
            200,
            r'"C:\Program Files\Python313\python.exe" "C:\skill\skripte\wache.py" 1 --repo "c:\DEV\Mein Repo"',
            _ft(_T0 - 95),
        ),
        301: (
            300,
            r'C:\Python313\python.exe "C:\skill\skripte\wache.py" 1 --repo="C:/dev/Mein Repo/"',
            _ft(_T0 - 94),
        ),
    }

    assert aufpasser.pc_wache_pids(prozesse, 1, repo=Path("C:/dev/Mein Repo")) == (300, 301)
    assert aufpasser.pc_wache_pids(prozesse, 1, repo=Path(r"\\?\C:\DEV\MEIN REPO")) == (300, 301)
    assert aufpasser.pc_wache_pids(prozesse, 1, repo=Path("C:/dev/Anderes Repo")) == ()


# --- 2. prozess_repo & gehoert_zu_repo (alle 4 Stufen + Zyklen + Worktree) ---


def test_prozess_repo_stufen_prioritaet_zyklen_und_sequenz_eingabe(tmp_path: Path) -> None:
    """Prüft Stufen 1–4, Priorität, ``--auftrag``-Schutz, Zyklen/Recycling und Dict-Liste."""
    # Stufe 1 schlägt Stufe 2 & 3; ``--repo`` im ``--auftrag``-Text darf nie greifen.
    prozesse_dict: dict[int, tuple[int, str, int]] = {
        10: (
            1,
            r'''pwsh.exe -NoExit -Command "Set-Item Env:TO_SPAWN_REPO 'C:\dev\repo-env' && python 'C:\dev\repo-skript\scripts\bau.py' 5 --repo 'C:\dev\repo-flag'"''',
            _ft(_T0 - 100),
        ),
        11: (
            10,
            r'C:\Python313\python.exe "C:\dev\repo-skript\scripts\bau.py" 5 --auftrag "prüfe --repo C:\dev\falsch" --repo "C:\dev\repo-flag"',
            _ft(_T0 - 90),
        ),
        12: (
            10,
            r'C:\Python313\python.exe "C:\dev\repo-skript\scripts\bau.py" 5 --auftrag "prüfe --repo C:\dev\falsch"',
            _ft(_T0 - 80),
        ),
        # Relatives ./scripts/bau.py darf NICHT gegen das Test-CWD aufgelöst werden.
        13: (1, r"C:\Python313\python.exe ./scripts/bau.py 5", _ft(_T0 - 70)),
        # Zyklus in ppid (20 <-> 21): darf nicht hängen bleiben.
        20: (21, r'C:\Python313\python.exe "C:\skill\skripte\bau.py" 5', _ft(_T0 - 60)),
        21: (20, r"pwsh.exe -NoExit", _ft(_T0 - 60)),
        # Recycelte Eltern-PID (Eltern jünger als Kind): Vorfahre wird abgebrochen.
        30: (1, r'''pwsh.exe -NoExit -Command "Set-Item Env:TO_SPAWN_REPO 'C:\dev\fremd'"''', _ft(_T0 - 10)),
        31: (30, r'C:\Python313\python.exe "C:\skill\skripte\wache.py" 1', _ft(_T0 - 50)),
    }

    assert prozessbaum.gehoert_zu_repo(prozessbaum.prozess_repo(11, prozesse_dict), Path("C:/dev/repo-flag"))
    assert prozessbaum.gehoert_zu_repo(prozessbaum.prozess_repo(12, prozesse_dict), Path("C:/dev/repo-skript"))
    assert prozessbaum.prozess_repo(13, prozesse_dict) is None
    assert prozessbaum.prozess_repo(20, prozesse_dict) is None
    assert prozessbaum.prozess_repo(31, prozesse_dict) is None

    # Eingabe als Sequence[Mapping[str, Any]] (öffentliche Signatur) + Stufe-4 cwd_lesen + echter Worktree.
    haupt = _probe_repo(tmp_path, "haupt-repo", "test-org/haupt-repo")
    wt = tmp_path / "wt-42"
    _git(haupt, "worktree", "add", "-q", "-b", "ticket/42", str(wt))
    anderes = _probe_repo(tmp_path, "anderes-repo", "test-org/anderes-repo")

    seq = [{"pid": 900, "ppid": 1, "cmd": r'python "C:\skill\skripte\bau.py" 42', "start": _ft(_T0)}]
    ermittelt = prozessbaum.prozess_repo(900, seq, cwd_lesen=lambda _pid: wt)
    assert ermittelt is not None
    assert prozessbaum.gehoert_zu_repo(ermittelt, haupt) is True
    assert prozessbaum.gehoert_zu_repo(ermittelt, anderes) is False
    assert prozessbaum.gehoert_zu_repo(None, haupt) is False


# --- 3. ticket_bau_prozesse, pc_fertige_aufraeumen, pc_aktive_specs, START_MAX ---


def test_ticket_bau_prozesse_und_pc_fertige_aufraeumen_schonen_fremdes_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``bau.py 2`` in Repo A (geschlossen) wird beendet; ``bau.py 2`` in Repo B (offen) bleibt unangetastet."""
    repo_a = _probe_repo(tmp_path, "repo-a", "test-org/repo-a")
    repo_b = _probe_repo(tmp_path, "repo-b", "test-org/repo-b")

    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 100)),
        # Repo A: Ticket #2
        200: (
            100,
            f'''"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -NoExit -Command "Set-Item Env:TO_SPAWN_REPO '{repo_a}' && python 'C:\\skill\\skripte\\bau.py' 2 --repo '{repo_a}'"''',
            _ft(_T0 - 90),
        ),
        201: (200, f'C:\\Python313\\python.exe "C:\\skill\\skripte\\bau.py" 2 --repo "{repo_a}"', _ft(_T0 - 85)),
        202: (201, r'"C:\Tools\claude.exe" --model opus', _ft(_T0 - 80)),
        # Repo B: ebenfalls Ticket #2!
        300: (
            100,
            f'''"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -NoExit -Command "Set-Item Env:TO_SPAWN_REPO '{repo_b}' && python 'C:\\skill\\skripte\\bau.py' 2 --repo '{repo_b}'"''',
            _ft(_T0 - 70),
        ),
        301: (300, f'C:\\Python313\\python.exe "C:\\skill\\skripte\\bau.py" 2 --repo "{repo_b}"', _ft(_T0 - 65)),
        302: (301, r'"C:\Tools\claude.exe" --model opus', _ft(_T0 - 60)),
    }

    gruppen_b = prozessbaum.ticket_bau_prozesse(prozesse, repo=repo_b)
    assert list(gruppen_b) == [2]
    assert gruppen_b[2].wurzeln == (300,)
    assert gruppen_b[2].bau_pids == (301,)
    assert 200 not in gruppen_b[2].alle_pids and 201 not in gruppen_b[2].alle_pids

    # Gezieltes Aufräumen für Repo A beendet NUR (200, 201, 202), nie Repo B (300, 301, 302).
    beendet_a: list[tuple[int, tuple[int, ...]]] = []
    erg_a = aufpasser.pc_fertige_aufraeumen(
        repo_a,
        prozesse=prozesse,
        stand_lesen=lambda _t: {"state": "CLOSED", "labels": []},
        beenden=lambda w, alle: (beendet_a.append((w, tuple(alle))), True)[1],
        aktiv_pruefen=lambda _g: False,
        ruhe_s=0.0,
    )
    assert len(erg_a) == 1 and erg_a[0].ticket == 2
    assert beendet_a == [(200, (200, 201, 202))]

    # PC-Aufpasser-Task mit repo=None iteriert über pc_kandidaten_repos(None) und prüft jedes Repo getrennt.
    config.maschine_eintragen(repo_a)
    config.maschine_eintragen(repo_b)
    monkeypatch.setattr(
        aufpasser.ticket_zustand,
        "lesen",
        lambda ticket, ziel=None: (
            {"state": "CLOSED", "labels": []}
            if ziel is not None and prozessbaum.gehoert_zu_repo(ziel, repo_a)
            else {"state": "OPEN", "labels": []}
        ),
    )
    beendet_alle: list[tuple[int, tuple[int, ...]]] = []
    erg_alle = aufpasser.pc_fertige_aufraeumen(
        None,
        prozesse=prozesse,
        beenden=lambda w, alle: (beendet_alle.append((w, tuple(alle))), True)[1],
        aktiv_pruefen=lambda _g: False,
        ruhe_s=0.0,
    )
    assert len(erg_alle) == 1
    assert beendet_alle == [(200, (200, 201, 202))]


def test_pc_aktive_specs_ignoriert_ticket_aus_fremdem_repo(tmp_path: Path) -> None:
    """Ein laufendes ``bau.py 2`` in Repo A aktiviert NICHT Spec #1 von Repo B."""
    repo_a = _probe_repo(tmp_path, "repo-a", "test-org/repo-a")
    repo_b = _probe_repo(tmp_path, "repo-b", "test-org/repo-b")
    man_b = repo_b / "docs" / "agents" / "manifests"
    man_b.mkdir(parents=True)
    (man_b / "spec-1.json").write_text(
        json.dumps({"spec": 1, "tickets": {"2": {"title": "Ticket 2 in Repo B"}}}),
        encoding="utf-8",
    )

    prozesse: dict[int, tuple[int, str, int]] = {
        200: (100, f'C:\\Python313\\python.exe "C:\\skill\\skripte\\bau.py" 2 --repo "{repo_a}"', _ft(_T0)),
    }
    assert aufpasser.pc_aktive_specs(repo_b, prozesse=prozesse) == []

    # Gehört der Prozess zu Repo B, wird Spec #1 korrekt erkannt.
    prozesse_b: dict[int, tuple[int, str, int]] = {
        201: (100, f'C:\\Python313\\python.exe "C:\\skill\\skripte\\bau.py" 2 --repo "{repo_b}"', _ft(_T0)),
    }
    assert aufpasser.pc_aktive_specs(repo_b, prozesse=prozesse_b) == [1]


def test_pc_aufseher_neustart_budget_je_repo_getrennt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spec #1 in Repo A und Spec #1 in Repo B teilen sich im PC-Aufpasser kein ``START_MAX``-Budget."""
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))
    repo_a = _probe_repo(tmp_path, "repo-a", "test-org/repo-a")
    repo_b = _probe_repo(tmp_path, "repo-b", "test-org/repo-b")
    for r in (repo_a, repo_b):
        (r / ".to-spawn").mkdir(exist_ok=True)
        (r / ".to-spawn" / "wache_1.log").write_text("start\n", encoding="utf-8")
        config.maschine_eintragen(r)

    gestartet: list[tuple[Path, int]] = []
    monkeypatch.setattr(prozessbaum, "prozesse", dict)
    monkeypatch.setattr(
        aufpasser,
        "_pc_offene_tickets",
        lambda _spec, _repo, _slug: {10: {"number": 10, "state": "open", "labels": []}},
    )
    monkeypatch.setattr(
        aufpasser,
        "pc_wache_tab_starten",
        lambda ziel, spec, resume=None: gestartet.append((ziel.resolve(), int(spec))),
    )
    monkeypatch.setattr(pc_fenster, "wt_verfuegbar", lambda: True)

    waechter = aufpasser.Aufpasser(aufpasser.Einstellungen(zustand=tmp_path / "zustand"))
    # Budget für Repo A Spec #1 vollständig ausschöpfen.
    schluessel_a = f"{prozessbaum._pfad_schluessel(repo_a)}::wache-1"
    waechter.stand.starts[schluessel_a] = [waechter.jetzt - 60] * aufpasser.START_MAX

    waechter._pc_aufseher_pruefen()

    assert gestartet == [(repo_b.resolve(), 1)]


# --- 4. pc_fenster & capo._oom_laeuft_noch mit Repo-Filter -------------------


def test_pc_fenster_lauf_aus_und_capo_oom_trennen_repos() -> None:
    """``pc_fenster.lauf_aus`` und ``capo._oom_laeuft_noch`` ignorieren ``bau.py 2`` eines anderen Repos."""
    repo_a = Path("C:/dev/ft-inbox")
    repo_b = Path("C:/dev/to-spawn-probe-10-win")
    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 60)),
        200: (
            100,
            r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command '
            r'''"Set-Item Env:TO_SPAWN_REPO 'C:\dev\ft-inbox' && python 'C:\skill\skripte\bau.py' 2 --repo 'C:\dev\ft-inbox'"''',
            _ft(_T0 - 50),
        ),
        300: (200, r'C:\Python313\python.exe "C:\skill\skripte\bau.py" 2 --repo "C:\dev\ft-inbox"', _ft(_T0 - 40)),
        400: (300, r'"C:\Tools\claude.exe" --model opus', _ft(_T0 - 30)),
    }

    lauf_a = pc_fenster.lauf_aus(prozesse, 2, repo=repo_a)
    assert lauf_a.tab_pid == 200 and lauf_a.bau_pid == 300 and lauf_a.session_pid == 400

    lauf_b = pc_fenster.lauf_aus(prozesse, 2, repo=repo_b)
    assert lauf_b == pc_fenster.Lauf(None, None, None, None, False)


def test_capo_oom_laeuft_noch_filtert_nach_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """``capo._oom_laeuft_noch`` wertet ein laufendes ``bau.py 2`` aus Repo A nicht als Lauf in Repo B."""
    repo_a = Path("C:/dev/ft-inbox")
    repo_b = Path("C:/dev/to-spawn-probe-10-win")
    prozesse: dict[int, tuple[int, str, int]] = {
        300: (1, r'C:\Python313\python.exe "C:\skill\skripte\bau.py" 2 --repo "C:\dev\ft-inbox"', _ft(_T0)),
    }
    monkeypatch.setattr(prozessbaum, "prozesse", lambda: prozesse)
    befund = capo.OomBefund(ticket=2, kennung="k1", grund="oom", zeit=datetime.now(UTC))

    assert capo._oom_laeuft_noch(2, None, None, datetime.now(UTC), befund, repo=repo_a) == "Prozess »bau 2«"
    assert capo._oom_laeuft_noch(2, None, None, datetime.now(UTC), befund, repo=repo_b) == ""


def test_pc_fenster_abloesen_reicht_repo_an_lauf_weiter(tmp_path: Path) -> None:
    """``pc_fenster.abloesen`` reicht ``a.repo`` an ``PcWerkzeug.lauf(..., repo=...)`` durch."""
    gesehen_repo: list[Path | None] = []

    class _RepoWerkzeug(pc_fenster.PcWerkzeug):
        def alte_session(self, repo: Path, spec: int, ticket: int) -> pc_fenster.Alte:
            return pc_fenster.Alte(None, None)

        def lauf(self, ticket: int, *, repo: Path | None = None) -> pc_fenster.Lauf:
            gesehen_repo.append(repo)
            return pc_fenster.Lauf(None, None, None, None, False)

    erg = pc_fenster.abloesen(respawn.Auftrag(repo=tmp_path, spec=1, ticket=2, dry_run=True), _RepoWerkzeug())
    assert erg.exit == respawn.EXIT_DUPLIKAT
    assert gesehen_repo == [tmp_path]


# --- 5. wache.py --repo, bau.py --repo & Starter-Befehle ---------------------


def test_wache_und_bau_akzeptieren_repo_vor_to_spawn_repo_und_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--repo <pfad>`` in ``wache.py`` und ``bau.py`` schlägt ``TO_SPAWN_REPO`` und ``cwd``."""
    repo_a = _probe_repo(tmp_path, "repo-a", "test-org/repo-a")
    repo_b = _probe_repo(tmp_path, "repo-b", "test-org/repo-b")
    man_b = repo_b / "docs" / "agents" / "manifests"
    man_b.mkdir(parents=True)
    (man_b / "spec-1.json").write_text(
        json.dumps({"spec": 1, "feature": "Multi-Repo-Probe", "tickets": {"2": {"title": "Ticket Zwei B"}}}),
        encoding="utf-8",
    )

    monkeypatch.chdir(repo_a)
    monkeypatch.setenv("TO_SPAWN_REPO", str(repo_a))

    wache = _lade_skript("_test_wache_repo_arg", SKILL / "skripte" / "wache.py")
    monkeypatch.setattr(sys, "argv", ["wache.py", "1", "--repo", str(repo_b), "--print-prompt"])
    assert wache.main() == 0
    wache_out = capsys.readouterr().out
    assert "test-org/repo-b" in wache_out
    assert "test-org/repo-a" not in wache_out
    assert wache.REPO_ORDNER == repo_b.resolve()

    bau = _lade_skript("_test_bau_repo_arg", SKILL / "skripte" / "bau.py")
    monkeypatch.setattr(sys, "argv", ["bau.py", "2", "--repo", str(repo_b), "--print-prompt"])
    assert bau.main() == 0
    bau_out = capsys.readouterr().out
    assert "test-org/repo-b" in bau_out
    assert "Ticket Zwei B" in bau_out
    assert bau.REPO == repo_b.resolve()
    assert bau.MANIFEST_DIR == man_b.resolve()


def test_starter_befehle_uebergeben_explizites_repo_mit_leerzeichen_und_apostroph(tmp_path: Path) -> None:
    """``pc_wache_wt_befehl`` und ``spawn.wt_tab_befehl`` übergeben ``--repo '<repo>'`` ohne ``;``."""
    repo = tmp_path / "O'Brien Repo"
    repo.mkdir()
    erwartet_q = str(repo).replace("'", "''")

    wache_cmd = aufpasser.pc_wache_wt_befehl(repo, 1)
    wache_innen = wache_cmd[wache_cmd.index("-Command") + 1]
    assert ";" not in wache_innen
    assert f"1 --repo '{erwartet_q}'" in wache_innen
    assert f"Set-Item Env:TO_SPAWN_REPO '{erwartet_q}'" in wache_innen

    bau_cmd = spawn.wt_tab_befehl(repo, 2, "")
    bau_innen = bau_cmd[bau_cmd.index("-Command") + 1]
    assert ";" not in bau_innen
    assert f"2 --sofort --repo '{erwartet_q}'" in bau_innen
    assert f"Set-Item Env:TO_SPAWN_REPO '{erwartet_q}'" in bau_innen

    # Runde-Trip durch prozessbaum._repo_aus_kommandozeile stellt den exakten Pfad wieder her.
    assert prozessbaum._repo_aus_kommandozeile(f'pwsh.exe -NoExit -Command "{wache_innen}"') == repo
    assert prozessbaum._repo_aus_kommandozeile(f'pwsh.exe -NoExit -Command "{bau_innen}"') == repo


@pytest.mark.skipif(sys.platform != "win32" or PWSH is None or PY is None, reason="Windows + pwsh + python nötig")
def test_spawn_local_ps1_multi_repo_doppelstart_und_repo_arg(tmp_path: Path) -> None:
    """Live-Windows-Test für ``spawn_local.ps1``:
    Ein real laufender ``wache.py 9510 --repo <repo_a>`` + ``bau.py 9511 --repo <repo_a>``
    verhindert den Doppelstart in ``repo_a``, blockiert aber NICHT ``repo_b``."""
    spec_nr = 9510
    ticket_nr = 9511
    skill = tmp_path / "skill"
    (skill / "skripte").mkdir(parents=True)
    shutil.copy(SKILL / "spawn_local.ps1", skill / "spawn_local.ps1")
    for dateiname in ("wache.py", "bau.py"):
        (skill / "skripte" / dateiname).write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    (skill / "skripte" / "leitstand.py").write_text("import sys\nsys.exit(5)\n", encoding="utf-8")
    (skill / "to_spawn.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "class config:\n"
        "    @staticmethod\n"
        "    def lade(repo): return repo\n"
        "    @staticmethod\n"
        "    def pfad(repo, name): return Path(repo) / 'docs' / 'agents' / 'manifests'\n"
        "if __name__ == '__main__':\n"
        f"    if sys.argv[1] == 'zu-bauen': print({ticket_nr})\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )

    repo_a = tmp_path / "repo a"
    repo_b = tmp_path / "repo b"
    for r in (repo_a, repo_b):
        man = r / "docs" / "agents" / "manifests"
        man.mkdir(parents=True)
        (man / f"spec-{spec_nr}.json").write_text(
            json.dumps({"spec": spec_nr, "tickets": {str(ticket_nr): {"title": "T"}}}),
            encoding="utf-8",
        )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "wt.cmd").write_text("@echo off\r\n", encoding="utf-8")
    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"

    p_wache = subprocess.Popen(
        [PY, str(skill / "skripte" / "wache.py"), str(spec_nr), "--repo", str(repo_a)],
        cwd=repo_a,
        **prozessbaum.ohne_fenster(),
    )
    p_bau = subprocess.Popen(
        [PY, str(skill / "skripte" / "bau.py"), str(ticket_nr), "--repo", str(repo_a)],
        cwd=repo_a,
        **prozessbaum.ohne_fenster(),
    )
    try:
        time.sleep(0.3)

        def _dry(ziel: Path) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [
                    str(PWSH),
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(skill / "spawn_local.ps1"),
                    "-Spec",
                    str(spec_nr),
                    "-DryRun",
                ],
                cwd=ziel,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
                **prozessbaum.ohne_fenster(),
            )

        lauf_a = _dry(repo_a)
        assert lauf_a.returncode == 0, lauf_a.stdout + lauf_a.stderr
        assert "Nichts zu starten." in lauf_a.stdout, lauf_a.stdout

        lauf_b = _dry(repo_b)
        assert lauf_b.returncode == 0, lauf_b.stdout + lauf_b.stderr
        wt_zeilen = [z.strip() for z in lauf_b.stdout.splitlines() if z.strip().startswith("wt ")]
        assert len(wt_zeilen) == 1, lauf_b.stdout + lauf_b.stderr
        befehle = re.findall(r'-Command "([^"]+)"', wt_zeilen[0])
        assert len(befehle) == 2, wt_zeilen[0]  # wache 9510 + bau 9511 starten in repo_b!
        assert f"wache.py' {spec_nr} --repo '{repo_b}'" in befehle[0], befehle[0]
        assert f"bau.py' {ticket_nr} --repo '{repo_b}'" in befehle[1], befehle[1]
    finally:
        for p in (p_wache, p_bau):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
