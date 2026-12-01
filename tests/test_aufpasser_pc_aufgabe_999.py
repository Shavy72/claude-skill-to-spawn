"""#999 (M5): Windows-PC Aufpasser-Aufgabe und Aufseher-Neustart ohne tmux.

Belegt beide Teile von Issue #999 (Linux- und Windows-kompatibel):

1. Windows-Aufpasser-Prüfung ohne tmux (:func:`to_spawn.aufpasser.pc_aufseher_pruefen`):
   - Toter Aufseher bei aktiver Spec mit offenen Tickets → genau ein neuer ``wt``-Tab
     ``wache <S>`` (fensterloser ``wt``-Aufruf mit ``CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP``,
     nie ``DETACHED_PROCESS``, Konsolen-Python statt ``pythonw.exe``, ``--resume`` bei vorhandenem
     Transkript).
   - Laufender Aufseher (Prozessliste oder belegte ``wache-<S>``-Sperre) → kein Doppelstart.
   - Hängender Aufseher (still ≥ ``hang_min``) → alten Prozessbaum sauber beenden und genau einen
     neuen ``wt``-Tab starten; scheitert das Beenden → kein Doppelstart.
   - Geschlossene Spec / ``--ohne-wache`` / Halt / fehlendes ``wt`` → kein Start.
   - Integration in :meth:`to_spawn.aufpasser.Aufpasser._lauf` am Windows-PC ohne tmux.
2. Wiederkehrende Windows-Aufgabenplanung (``schtasks``, Takt ≤ 15 min, idempotent, fensterlos
   über ``pythonw.exe``) verankert in ``aufpasser.py``, ``taktgeber.py`` und ``einrichten.py``;
   Linux-Cron-/tmux-Verhalten bleibt unverändert.
3. Echter Windows-``schtasks``-Lauf (nur unter Windows, mit Wegwerf-Aufgabenname über
   ``schtasks_aufgabe``).
"""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import (
    aufpasser,
    auswahl,
    config,
    einrichten,
    halt,
    pc_fenster,
    prozessbaum,
    sessions_datei,
    sperre,
    startstelle,
    taktgeber,
)
from to_spawn.waechter_lauf import transkript_ordner

WINDOWS = sys.platform == "win32"
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
_FILETIME_ZU_UNIX = 11644473600.0


def _unix_zu_filetime(ts: float) -> int:
    return int((ts + _FILETIME_ZU_UNIX) * 1e7)


def _schtasks_xml(name: str, befehl: str, argumente: str, *, intervall: str = "PT5M", anmelden: bool = False) -> str:
    argumente_esc = argumente.replace("&", "&amp;").replace('"', "&quot;")
    if anmelden:
        trigger = "    <LogonTrigger>\r\n      <Enabled>true</Enabled>\r\n    </LogonTrigger>\r\n"
    else:
        trigger = (
            "    <TimeTrigger>\r\n"
            "      <StartBoundary>2026-12-01T08:00:00</StartBoundary>\r\n"
            "      <Repetition>\r\n"
            f"        <Interval>{intervall}</Interval>\r\n"
            "      </Repetition>\r\n"
            "    </TimeTrigger>\r\n"
        )
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\r\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\r\n'
        f"  <RegistrationInfo>\r\n    <URI>\\{name}</URI>\r\n  </RegistrationInfo>\r\n"
        f"  <Triggers>\r\n{trigger}  </Triggers>\r\n"
        '  <Actions Context="Author">\r\n    <Exec>\r\n'
        f'      <Command>"{befehl}"</Command>\r\n'
        f"      <Arguments>{argumente_esc}</Arguments>\r\n"
        "    </Exec>\r\n  </Actions>\r\n</Task>\r\n"
    )


_ORIG_SUBPROCESS_RUN = subprocess.run


class _SchtasksNaht:
    """Gemocktes ``schtasks`` für Linux + Windows (speichert Aufgaben als XML).

    Reicht fremde Befehle (``git``, ``gh``) an das echte ``subprocess.run`` durch und
    sperrt ``crontab`` ab, damit Tests nie die Host-Crontab anfassen.
    """

    def __init__(self, *, create_fehler: str | None = None) -> None:
        self.aufgaben: dict[str, str] = {}
        self.aufrufe: list[tuple[list[str], dict[str, Any]]] = []
        self.create_fehler = create_fehler

    def __call__(self, args: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        programm = str(args[0]).lower() if args else ""
        if programm == "crontab":
            raise AssertionError(f"crontab darf im Windows-PC-Test nie aufgerufen werden: {args}")
        if programm != "schtasks":
            if not WINDOWS and "creationflags" in kw:
                kw = {k: v for k, v in kw.items() if k != "creationflags"}
            return _ORIG_SUBPROCESS_RUN(args, **kw)
        self.aufrufe.append((list(args), dict(kw)))
        name = args[args.index("/TN") + 1] if "/TN" in args else ""
        if "/Query" in args:
            if name not in self.aufgaben:
                return subprocess.CompletedProcess(
                    args, 1, "", "FEHLER: Das System kann die angegebene Datei nicht finden.\r\n"
                )
            return subprocess.CompletedProcess(args, 0, self.aufgaben[name], "")
        if "/Create" in args:
            if self.create_fehler:
                return subprocess.CompletedProcess(args, 1, "", self.create_fehler)
            if "/XML" in args:
                xml_pfad = Path(args[args.index("/XML") + 1])
                self.aufgaben[name] = xml_pfad.read_bytes().decode("utf-16")
                return subprocess.CompletedProcess(args, 0, f'ERFOLGREICH: "{name}" erstellt.\r\n', "")
            tr = args[args.index("/TR") + 1]
            befehl, _, rest = tr[1:].partition('" ')
            mo = int(args[args.index("/MO") + 1])
            intervall = "PT1H" if mo == 60 else f"PT{mo}M"
            self.aufgaben[name] = _schtasks_xml(name, befehl, rest, intervall=intervall)
            return subprocess.CompletedProcess(args, 0, f'ERFOLGREICH: "{name}" erstellt.\r\n', "")
        return subprocess.CompletedProcess(args, 0, "", "")

    def creates(self) -> list[list[str]]:
        return [a for a, _ in self.aufrufe if "/Create" in a]


class _WtAufnahme:
    """Zeichnet ``wt``-Aufrufe über ``pc_fenster.subprocess.run`` auf."""

    def __init__(self, exit_code: int = 0) -> None:
        self.aufrufe: list[tuple[list[str], dict[str, Any]]] = []
        self.exit_code = exit_code

    def __call__(self, befehl: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        self.aufrufe.append((list(befehl), dict(kw)))
        return subprocess.CompletedProcess(befehl, self.exit_code, "", "" if not self.exit_code else "wt fehler")


def _simuliere_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: True)
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", CREATE_NEW_PROCESS_GROUP, raising=False)
    monkeypatch.setattr(
        prozessbaum,
        "ohne_fenster",
        lambda: {"creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP},
    )


def _wt_attrappe() -> Path:
    attrappe = Path(os.environ["TO_SPAWN_TEST_BIN"]) / "wt"
    attrappe.write_text("", encoding="utf-8")
    return attrappe


def _fake_python_mit_pythonw(tmp_path: Path) -> str:
    py_dir = tmp_path / "py"
    py_dir.mkdir(exist_ok=True)
    py = py_dir / "python.exe"
    pyw = py_dir / "pythonw.exe"
    py.write_text("", encoding="utf-8")
    pyw.write_text("", encoding="utf-8")
    return str(py)


def _git(ort: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=ort,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout


def _probe_repo(tmp_path: Path, name: str = "app") -> Path:
    ort = tmp_path / name
    ort.mkdir()
    _git(ort, "init", "-q", "-b", "main")
    _git(ort, "config", "user.email", "test@example.invalid")
    _git(ort, "config", "user.name", "Test")
    _git(ort, "remote", "add", "origin", "https://github.com/test-org/beispiel-app.git")
    (ort / "README.md").write_text("app\n", encoding="utf-8")
    (ort / ".gitignore").write_text("*.pyc\n", encoding="utf-8")
    _git(ort, "add", ".")
    _git(ort, "commit", "-q", "-m", "start")
    return ort


def _offene_tickets_stub(
    offen: dict[int, dict[str, Any]],
) -> Callable[[int, Path], dict[int, dict[str, Any]]]:
    return lambda _spec, _repo: dict(offen)


# --- 1. PC-Aufpasser ohne tmux: toter/hängender Aufseher → genau ein wt-Tab ---


def test_pc_aufpasser_startet_toten_aufseher_als_wt_tab_ohne_tmux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Toter Aufseher am Windows-PC (nur verwaistes pwsh-Tab ohne wache.py) → genau ein neuer wt-Tab."""
    _simuliere_windows(monkeypatch)
    attrappe = _wt_attrappe()
    wt = _WtAufnahme()
    monkeypatch.setattr(pc_fenster.subprocess, "run", wt)
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))

    repo = _probe_repo(tmp_path)
    heim = tmp_path / "heim"
    heim.mkdir()
    # Aufseher lief zuvor in diesem Repo (wache-1.json + Transkript vorhanden)
    sid = "11111111-2222-3333-4444-555555555555"
    sessions_datei.schreiben(repo, "wache-1", sid, repo, 1)
    tr_pfad = transkript_ordner(repo, heim) / f"{sid}.jsonl"
    tr_pfad.parent.mkdir(parents=True, exist_ok=True)
    tr_pfad.write_text('{"type":"assistant"}\n', encoding="utf-8")

    # Prozessliste: wache.py 1 fehlt (nur noch ein altes pwsh -NoExit ohne Kind)
    prozesse: dict[int, tuple[int, str, int]] = {
        200: (1, f"pwsh.exe -NoExit -Command \"python '{SKILL / 'skripte' / 'wache.py'}' 1\"", 1000),
    }

    ergebnisse = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse=prozesse,
        offene_tickets_fn=_offene_tickets_stub({10: {"number": 10, "state": "open", "labels": []}}),
        heim=heim,
        gh_repo="test-org/beispiel-app",
    )

    assert len(ergebnisse) == 1
    erg = ergebnisse[0]
    assert erg.spec == 1
    assert erg.aktion == "gestartet", erg
    assert erg.resume == sid

    assert len(wt.aufrufe) == 1
    befehl, kw = wt.aufrufe[0]
    assert befehl[0] == str(attrappe)
    assert "--title" in befehl and "wache 1" in befehl
    assert "-d" in befehl and str(repo.resolve()) in befehl
    cmd_text = befehl[befehl.index("-Command") + 1]
    assert ";" not in cmd_text, f"wt trennt Tabs an ';': {cmd_text}"
    assert "wache.py" in cmd_text
    assert f"--resume '{sid}'" in cmd_text
    assert "pythonw.exe" not in cmd_text.lower()
    assert kw.get("cwd") == str(repo.resolve())

    flags = int(kw.get("creationflags") or 0)
    assert flags & CREATE_NO_WINDOW
    assert flags & CREATE_NEW_PROCESS_GROUP
    assert not (flags & DETACHED_PROCESS)


def test_pc_aufpasser_kein_doppelstart_bei_laufendem_aufseher_oder_belegter_sperre(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Läuft wache.py bereits ODER ist die wache-<S>-Sperre belegt → kein zweiter wt-Tab."""
    _simuliere_windows(monkeypatch)
    _wt_attrappe()
    wt = _WtAufnahme()
    monkeypatch.setattr(pc_fenster.subprocess, "run", wt)
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))

    repo = _probe_repo(tmp_path)
    (repo / ".to-spawn").mkdir(exist_ok=True)
    (repo / ".to-spawn" / "wache_7.log").write_text("start\n", encoding="utf-8")
    jetzt = 1_760_000_000.0
    os.utime(repo / ".to-spawn" / "wache_7.log", (jetzt - 60, jetzt - 60))

    # Fall A: wache.py 7 läuft aktiv in der Prozessliste
    prozesse_aktiv: dict[int, tuple[int, str, int]] = {
        300: (1, "pwsh.exe -NoExit -Command \"python 'skripte/wache.py' 7\"", _unix_zu_filetime(jetzt - 120)),
        301: (300, 'C:\\Python312\\python.exe "C:\\skill\\skripte\\wache.py" 7', _unix_zu_filetime(jetzt - 120)),
    }
    erg_a = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse=prozesse_aktiv,
        offene_tickets_fn=_offene_tickets_stub({70: {"number": 70, "state": "open", "labels": []}}),
        jetzt=jetzt,
        gh_repo="test-org/beispiel-app",
    )
    assert len(erg_a) == 1
    assert erg_a[0].aktion == "laeuft", erg_a[0]
    assert wt.aufrufe == []

    # Fall B: Prozessliste leer, aber wache-7-OS-Sperre ist belegt (Aufseher fährt gerade hoch / läuft)
    wache_sperre = startstelle.sperr_datei("wache-7", "test-org/beispiel-app")
    with sperre.halte(wache_sperre) as frei:
        assert frei is True
        erg_b = aufpasser.pc_aufseher_pruefen(
            repo,
            prozesse={},
            offene_tickets_fn=_offene_tickets_stub({70: {"number": 70, "state": "open", "labels": []}}),
            jetzt=jetzt,
            gh_repo="test-org/beispiel-app",
        )
    assert len(erg_b) == 1
    assert erg_b[0].aktion == "laeuft", erg_b[0]
    assert wt.aufrufe == []

    # Fall C: Paralleler Aufpasser-Lauf hält die Neustart-Sperre → übersprungen, kein Doppelstart
    neustart_sperre = wache_sperre.with_suffix(".neustart.lock")
    with sperre.halte(neustart_sperre) as frei:
        assert frei is True
        erg_c = aufpasser.pc_aufseher_pruefen(
            repo,
            prozesse={},
            offene_tickets_fn=_offene_tickets_stub({70: {"number": 70, "state": "open", "labels": []}}),
            jetzt=jetzt,
            gh_repo="test-org/beispiel-app",
        )
    assert len(erg_c) == 1
    assert erg_c[0].aktion == "uebersprungen", erg_c[0]
    assert wt.aufrufe == []


def test_pc_aufpasser_erkennt_haengenden_aufseher_beendet_und_startet_neu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hängender Aufseher (still ≥ hang_min) wird beendet und genau einmal im wt-Tab neu gestartet."""
    _simuliere_windows(monkeypatch)
    _wt_attrappe()
    wt = _WtAufnahme()
    monkeypatch.setattr(pc_fenster.subprocess, "run", wt)
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))

    repo = _probe_repo(tmp_path)
    heim = tmp_path / "heim"
    heim.mkdir()
    jetzt = 1_760_000_000.0
    alt = jetzt - 95 * 60  # 95 min still (> HANG_MIN = 90)

    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    sessions_datei.schreiben(repo, "wache-3", sid, repo, 1)
    tr_pfad = transkript_ordner(repo, heim) / f"{sid}.jsonl"
    tr_pfad.parent.mkdir(parents=True, exist_ok=True)
    tr_pfad.write_text('{"type":"assistant"}\n', encoding="utf-8")
    os.utime(tr_pfad, (alt, alt))
    log_pfad = repo / ".to-spawn" / "wache_3.log"
    log_pfad.write_text("still\n", encoding="utf-8")
    os.utime(log_pfad, (alt, alt))

    prozesse_haengt: dict[int, tuple[int, str, int]] = {
        400: (1, "pwsh.exe -NoExit -Command \"python 'skripte/wache.py' 3\"", _unix_zu_filetime(alt - 600)),
        401: (400, 'C:\\Python312\\python.exe "C:\\skill\\skripte\\wache.py" 3', _unix_zu_filetime(alt - 600)),
        402: (
            401,
            'claude.exe --model opus --session-id "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"',
            _unix_zu_filetime(alt - 590),
        ),
    }
    beendet: list[tuple[int, tuple[int, ...]]] = []

    def fake_beenden(wurzel: int, alle: list[int] | tuple[int, ...]) -> bool:
        beendet.append((wurzel, tuple(alle)))
        return True

    ergs = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse=prozesse_haengt,
        offene_tickets_fn=_offene_tickets_stub({31: {"number": 31, "state": "open", "labels": []}}),
        beenden=fake_beenden,
        hang_min=90,
        jetzt=jetzt,
        heim=heim,
        gh_repo="test-org/beispiel-app",
    )

    assert len(ergs) == 1
    assert ergs[0].aktion == "neugestartet_haengt", ergs[0]
    assert beendet and beendet[0][0] == 400
    assert 401 in beendet[0][1] and 402 in beendet[0][1]
    assert len(wt.aufrufe) == 1

    # Scheitert das Beenden → kein zweiter Start (kein Doppelstart!)
    wt_fehler = _WtAufnahme()
    monkeypatch.setattr(pc_fenster.subprocess, "run", wt_fehler)
    ergs_fail = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse=prozesse_haengt,
        offene_tickets_fn=_offene_tickets_stub({31: {"number": 31, "state": "open", "labels": []}}),
        beenden=lambda _w, _a: False,
        hang_min=90,
        jetzt=jetzt,
        heim=heim,
        gh_repo="test-org/beispiel-app",
    )
    assert len(ergs_fail) == 1
    assert ergs_fail[0].aktion == "fehler", ergs_fail[0]
    assert wt_fehler.aufrufe == []


def test_pc_aufpasser_respektiert_geschlossene_spec_ohne_wache_halt_und_fehlendes_wt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keine offenen Tickets / --ohne-wache / Halt / fehlendes wt → kein Tab-Start."""
    _simuliere_windows(monkeypatch)
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))

    repo = _probe_repo(tmp_path)
    (repo / ".to-spawn").mkdir(exist_ok=True)
    (repo / ".to-spawn" / "wache_5.log").write_text("start\n", encoding="utf-8")

    gestartet: list[tuple[Path, int, str | None]] = []

    # 1) Keine offenen Tickets → übersprungen
    erg_zu = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse={},
        offene_tickets_fn=_offene_tickets_stub({}),
        tab_starten=lambda r, s, res: gestartet.append((r, s, res)),
        gh_repo="test-org/beispiel-app",
    )
    assert erg_zu[0].aktion == "uebersprungen"
    assert gestartet == []

    # 2) Auswahl mit --ohne-wache → übersprungen
    auswahl.speichern(repo, 5, ohne_wache=True)
    erg_ohne = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse={},
        offene_tickets_fn=_offene_tickets_stub({50: {"number": 50, "state": "open", "labels": []}}),
        tab_starten=lambda r, s, res: gestartet.append((r, s, res)),
        gh_repo="test-org/beispiel-app",
    )
    assert erg_ohne[0].aktion == "uebersprungen"
    assert gestartet == []
    auswahl.loeschen(repo, 5)

    # 3) Halt aktiv → übersprungen
    halt.anlegen(repo, "Pause für Test", halt.Bedingung(art="bis", wert="2099-01-01T00:00:00+00:00"), wer="test")
    erg_halt = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse={},
        offene_tickets_fn=_offene_tickets_stub({50: {"number": 50, "state": "open", "labels": []}}),
        tab_starten=lambda r, s, res: gestartet.append((r, s, res)),
        gh_repo="test-org/beispiel-app",
    )
    assert erg_halt[0].aktion == "uebersprungen"
    assert gestartet == []
    halt.aufheben(repo, wer="test")

    # 4) Fehlendes wt → Fehler, kein unsichtbarer Hintergrundstart
    assert pc_fenster.wt_verfuegbar() is False
    erg_kein_wt = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse={},
        offene_tickets_fn=_offene_tickets_stub({50: {"number": 50, "state": "open", "labels": []}}),
        gh_repo="test-org/beispiel-app",
    )
    assert erg_kein_wt[0].aktion == "fehler"
    assert "wt" in erg_kein_wt[0].grund.lower()


def test_aufpasser_lauf_am_pc_ohne_tmux_prueft_und_startet_toten_aufseher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``Aufpasser.lauf()`` am Windows-PC (ohne tmux) startet toten Aufseher aus der Maschinen-Liste."""
    _simuliere_windows(monkeypatch)
    _wt_attrappe()
    wt = _WtAufnahme()
    monkeypatch.setattr(pc_fenster.subprocess, "run", wt)
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))

    repo = _probe_repo(tmp_path)
    config.maschine_eintragen(repo)
    (repo / ".to-spawn").mkdir(exist_ok=True)
    (repo / ".to-spawn" / "wache_9.log").write_text("start\n", encoding="utf-8")

    # Kein tmux, kein Deploy, kein laufender wache.py 9, aber offenes Ticket #91
    monkeypatch.setattr(aufpasser.Aufpasser, "sitzungen", lambda _self: [])
    monkeypatch.setattr(aufpasser.Aufpasser, "_deploy_wache", lambda _self, _repos: [])
    monkeypatch.setattr(aufpasser.Aufpasser, "_hausmeister_lauf", lambda _self: None)
    monkeypatch.setattr(aufpasser.Aufpasser, "_wecker_lauf", lambda _self: None)
    monkeypatch.setattr(aufpasser.Aufpasser, "klone_nachziehen", lambda _self: None)
    monkeypatch.setattr(aufpasser.Aufpasser, "_pc_fertige_aufraeumen", lambda _self: None)
    monkeypatch.setattr(prozessbaum, "prozesse", dict)
    monkeypatch.setattr(
        aufpasser,
        "_pc_offene_tickets",
        lambda spec, _repo, _slug: {91: {"number": 91, "state": "open", "labels": []}} if spec == 9 else {},
    )

    einst = aufpasser.Einstellungen(zustand=tmp_path / "zustand")
    waechter = aufpasser.Aufpasser(einst)
    assert waechter.lauf() == 0
    assert len(wt.aufrufe) == 1
    befehl, _ = wt.aufrufe[0]
    assert "--title" in befehl and "wache 9" in befehl


# --- 2. Windows-Aufgabenplanung (schtasks, idempotent, Takt <= 15 min, fensterlos) ---


def test_aufpasser_windows_aufgabe_einrichten_idempotent_takt_und_fensterlos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``aufpasser.windows_aufgabe_einrichten`` legt schtasks-Aufgabe (≤ 15 min, pythonw, idempotent) an."""
    _simuliere_windows(monkeypatch)
    naht = _SchtasksNaht()
    monkeypatch.setattr(taktgeber.subprocess, "run", naht)
    py = _fake_python_mit_pythonw(tmp_path)

    assert 1 <= aufpasser.WINDOWS_TAKT_MIN <= 15

    text1 = aufpasser.windows_aufgabe_einrichten(python=py)
    assert "eingerichtet" in text1
    assert len(naht.creates()) == 1

    create = naht.creates()[0]
    assert create[create.index("/TN") + 1] == aufpasser.WINDOWS_AUFGABE_NAME
    assert create[create.index("/SC") + 1] == "MINUTE"
    mo = int(create[create.index("/MO") + 1])
    assert 1 <= mo <= 15
    tr = create[create.index("/TR") + 1]
    assert "pythonw.exe" in tr
    assert "aufpasser.py" in tr

    # Jeder schtasks-Aufruf fensterlos mit CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, nie DETACHED_PROCESS
    for _, kw in naht.aufrufe:
        flags = int(kw.get("creationflags") or 0)
        assert flags & CREATE_NO_WINDOW
        assert flags & CREATE_NEW_PROCESS_GROUP
        assert not (flags & DETACHED_PROCESS)
        assert kw.get("timeout") == taktgeber.SCHTASKS_ZEITLIMIT_S

    # Pruefen + zweiter Lauf idempotent
    assert aufpasser.windows_aufgabe_pruefen(python=py) is True
    text2 = aufpasser.windows_aufgabe_einrichten(python=py)
    assert "unverändert" in text2
    assert len(naht.creates()) == 1

    # Takt > 15 min wird abgelehnt (M5 fordert <= 15 min)
    with pytest.raises(ValueError, match="15"):
        aufpasser.windows_aufgabe_einrichten(takt_min=20, python=py)

    # Trockenlauf legt nichts an
    naht_trocken = _SchtasksNaht()
    monkeypatch.setattr(taktgeber.subprocess, "run", naht_trocken)
    text_trocken = aufpasser.windows_aufgabe_einrichten(trocken=True, python=py)
    assert "[trocken]" in text_trocken
    assert naht_trocken.creates() == []


def test_aufpasser_cli_cron_einrichten_und_taktgeber_einrichten_am_pc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Am Windows-PC richten ``aufpasser --cron-einrichten`` und ``taktgeber-einrichten`` die Aufpasser-Aufgabe ein."""
    _simuliere_windows(monkeypatch)
    naht = _SchtasksNaht()
    monkeypatch.setattr(taktgeber.subprocess, "run", naht)
    py = _fake_python_mit_pythonw(tmp_path)
    monkeypatch.setattr(aufpasser, "_windows_python", lambda python=None: python or py)
    monkeypatch.setattr(taktgeber.sys, "executable", py)

    # 1) aufpasser --cron-einrichten am Windows-PC nutzt schtasks statt crontab
    args_auf = argparse.Namespace(
        trocken=False,
        tmux_socket=None,
        zustand=None,
        hang_min=aufpasser.HANG_MIN,
        bau_vorlage=None,
        wache_vorlage=None,
        deploy_muster=None,
        repo=None,
        cron_einrichten=True,
    )
    assert aufpasser.lauf_mit_args(args_auf) == 0
    out_auf = capsys.readouterr().out
    assert "Aufpasser-Aufgabe" in out_auf and "eingerichtet" in out_auf
    assert aufpasser.WINDOWS_AUFGABE_NAME in naht.aufgaben

    # 2) taktgeber-einrichten am Windows-PC erkennt bestehende Aufpasser-Aufgabe idempotent
    repo = _probe_repo(tmp_path)
    args_tg = argparse.Namespace(befehl="taktgeber-einrichten", spec=1, repo_dir=str(repo), trocken=False)
    assert taktgeber.cli_lauf(args_tg) == 0
    out_tg = capsys.readouterr().out
    assert "Aufpasser-Aufgabe" in out_tg and "unverändert" in out_tg
    assert len(naht.creates()) == 3  # 1 Aufpasser + 2 Taktgeber (Anmelden + Takt)


def test_einrichten_verankert_windows_aufpasser_aufgabe_idempotent_und_laesst_linux_unberuehrt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``einrichten.einrichten`` prüft und legt die Windows-Aufpasser-Aufgabe am PC idempotent an."""
    repo = _probe_repo(tmp_path)
    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))

    # A) Linux: kein schtasks-Aufruf, Baustein meldet nicht_pruefbar / da_aktuell
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: False)
    naht_linux = _SchtasksNaht()
    monkeypatch.setattr(taktgeber.subprocess, "run", naht_linux)
    aus_linux = io.StringIO()
    assert einrichten.einrichten(repo, ausgabe=aus_linux) == 0, aus_linux.getvalue()
    assert naht_linux.aufrufe == [], "Auf Linux darf einrichten nie schtasks aufrufen"

    # B) Windows-PC: erst pruefen → Abweichung, dann einrichten → angelegt, dann idempotent
    repo_win = _probe_repo(tmp_path, name="app-win")
    _simuliere_windows(monkeypatch)
    monkeypatch.setenv(einrichten.AUFPASSER_AUFGABE_TEST_ENV, "1")
    naht_win = _SchtasksNaht()
    monkeypatch.setattr(taktgeber.subprocess, "run", naht_win)
    py = _fake_python_mit_pythonw(tmp_path)
    monkeypatch.setattr(aufpasser, "_windows_python", lambda python=None: python or py)

    aus_pruef1 = io.StringIO()
    assert einrichten.einrichten(repo_win, pruefen=True, ausgabe=aus_pruef1) == einrichten.EXIT_ABWEICHUNG
    assert "aufpasser_aufgabe: weicht_ab" in aus_pruef1.getvalue()
    assert naht_win.creates() == []

    aus_einr1 = io.StringIO()
    assert einrichten.einrichten(repo_win, ausgabe=aus_einr1) == 0, aus_einr1.getvalue()
    assert "aufpasser_aufgabe: angelegt" in aus_einr1.getvalue()
    assert len(naht_win.creates()) == 1
    assert aufpasser.WINDOWS_AUFGABE_NAME in naht_win.aufgaben

    # Zweiter Lauf: idempotent, kein weiteres schtasks /Create
    aus_einr2 = io.StringIO()
    assert einrichten.einrichten(repo_win, ausgabe=aus_einr2) == 0, aus_einr2.getvalue()
    assert "aufpasser_aufgabe: da_aktuell" in aus_einr2.getvalue()
    assert len(naht_win.creates()) == 1

    aus_pruef2 = io.StringIO()
    assert einrichten.einrichten(repo_win, pruefen=True, ausgabe=aus_pruef2) == 0, aus_pruef2.getvalue()
    assert "aufpasser_aufgabe: da_aktuell" in aus_pruef2.getvalue()


# --- 3. Echter schtasks-Lauf unter Windows (CI / PC) ---


@pytest.mark.skipif(not WINDOWS, reason="schtasks gibt es nur unter Windows")
def test_echt_windows_aufpasser_aufgabe_idempotent(schtasks_aufgabe: Callable[..., str]) -> None:
    """Legt eine echte Wegwerf-Aufpasser-Aufgabe per ``schtasks`` an und prüft Idempotenz (#999)."""
    import schtasks_test  # liegt in ``tests/hilfen`` (#789)

    name = schtasks_aufgabe("aufpasser-pc")
    text1 = aufpasser.windows_aufgabe_einrichten(name=name)
    assert "eingerichtet" in text1
    assert schtasks_test.existiert(name)
    assert aufpasser.windows_aufgabe_pruefen(name=name) is True

    text2 = aufpasser.windows_aufgabe_einrichten(name=name)
    assert "unverändert" in text2
