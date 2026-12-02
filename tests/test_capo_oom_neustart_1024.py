"""Tests für #1024 — Aufseher startet Ticket nach OOM-Kill (Exit 137 / Windows-Abbruch) selbst neu.

Echt laufen: Git-Repo mit Bare-Origin, CLI ``skripte/capo.py``, Zustandsdatei, Bau-Log,
``fenster_<N>.log`` und das bestehende Speicher-Gate (``TO_SPAWN_SPEICHER_MEMINFO``).
Gestellt sind nur die externen Programme (``gh``, ``tmux``) und das simulierte Prozess-Ende.
Dazu reine Weg-Tests der Entscheidungslogik ganz ohne Attrappen.
"""

from __future__ import annotations

import importlib.util
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_capo_folgerunde_284 import _aufrufe, _starts, _zustand_datei
from test_capo_folgerunde_284 import tmux as _tmux_fixture
from test_waechter_213 import (
    SPEC,
    _capo,
    _gh_setzen,
    _konfig,
    _mails,
    _text,
)
from test_waechter_213 import welt as _welt_fixture

from to_spawn import bau_log, capo

welt = _welt_fixture
tmux = _tmux_fixture

# --- Hilfen ------------------------------------------------------------------


def _speicher_setzen(
    welt: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    *,
    frei_gb: int,
    gesamt_gb: int = 16,
) -> None:
    """Setzt ``TO_SPAWN_SPEICHER_MEMINFO``/``_PROC`` (bestehendes Speicher-Gate, Linux + Windows)."""
    meminfo = welt["tmp"] / f"meminfo_{frei_gb}gb.txt"
    meminfo.write_text(
        f"MemTotal:       {gesamt_gb * 1024 * 1024} kB\nMemAvailable:   {frei_gb * 1024 * 1024} kB\n",
        encoding="utf-8",
    )
    proc_leer = welt["tmp"] / "proc_leer"
    proc_leer.mkdir(exist_ok=True)
    monkeypatch.setenv("TO_SPAWN_SPEICHER_MEMINFO", str(meminfo))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_PROC", str(proc_leer))


def _oom_neustarts(welt: dict[str, Path]) -> dict[str, int]:
    datei = _zustand_datei(welt)
    if not datei.is_file():
        return {}
    return json.loads(datei.read_text(encoding="utf-8")).get("oom_neustarts") or {}


def _bau_modul():
    pfad = Path(__file__).resolve().parent.parent / "skripte" / "bau.py"
    spec = importlib.util.spec_from_file_location("bau_1024_test", pfad)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- 1. Reine Entscheidungslogik ohne Attrappen ------------------------------


@pytest.mark.parametrize(
    ("code", "erwartet"),
    [
        (137, True),
        (-9, True),
        (0xC0000017, True),  # Windows STATUS_NO_MEMORY (unsigned)
        (-1073741801, True),  # Windows STATUS_NO_MEMORY (signed)
        (0xC000012D, True),  # Windows STATUS_COMMITMENT_LIMIT (unsigned)
        (-1073741523, True),  # Windows STATUS_COMMITMENT_LIMIT (signed)
        (0xC000013A, True),  # Windows STATUS_CONTROL_C_EXIT (abgebrochener Prozess)
        (-1073741510, True),
        (0x40010004, True),  # Windows DBG_TERMINATE_PROCESS
        (0, False),
        (1, False),
        (2, False),
        (5, False),
    ],
)
def test_ist_oom_exit_linux_und_windows(code: int, erwartet: bool) -> None:
    """OOM- und Abbruch-Codes werden auf Linux und Windows gleich erkannt; normale Exits nicht."""
    assert capo.ist_oom_exit(code) is erwartet


def test_entscheidungslogik_ohne_attrappen() -> None:
    """Alle Zweige von ``capo.oom_neustart_entscheide`` direkt ohne Attrappen."""
    befund = capo.OomBefund(
        ticket=1633, kennung="oom|1633|2026-12-02T04:32:10+01:00|137", grund="Exit 137", exit_code=137
    )

    # Kein Befund -> keine Aktion
    assert (
        capo.oom_neustart_entscheide(
            befund=None,
            erledigt=set(),
            laeuft="",
            gesperrt_grund="",
            platz_frei=True,
            speicher_grund="",
            schon=0,
            grenze=2,
        ).aktion
        == "keine"
    )
    # Bereits behandelt -> keine Aktion
    assert (
        capo.oom_neustart_entscheide(
            befund=befund,
            erledigt={befund.kennung},
            laeuft="",
            gesperrt_grund="",
            platz_frei=True,
            speicher_grund="",
            schon=1,
            grenze=2,
        ).aktion
        == "keine"
    )
    # Ticket läuft noch -> keine Aktion
    assert (
        capo.oom_neustart_entscheide(
            befund=befund,
            erledigt=set(),
            laeuft="tmux-Fenster »bau 1633«",
            gesperrt_grund="",
            platz_frei=True,
            speicher_grund="",
            schon=0,
            grenze=2,
        ).aktion
        == "keine"
    )
    # Gesperrt (Blocker/Label/Halt) -> keine Aktion
    assert (
        capo.oom_neustart_entscheide(
            befund=befund,
            erledigt=set(),
            laeuft="",
            gesperrt_grund="offene Blocker",
            platz_frei=True,
            speicher_grund="",
            schon=0,
            grenze=2,
        ).aktion
        == "keine"
    )
    # RAM knapp -> warten (kein Neustart)
    warten = capo.oom_neustart_entscheide(
        befund=befund,
        erledigt=set(),
        laeuft="",
        gesperrt_grund="",
        platz_frei=False,
        speicher_grund="Speicher knapp: 0,8 GB frei, Mindestmaß 2 GB",
        schon=0,
        grenze=2,
    )
    assert warten.aktion == "warten"
    assert "Speicher knapp" in warten.grund

    # RAM frei und unter Grenze -> neustart
    neustart = capo.oom_neustart_entscheide(
        befund=befund,
        erledigt=set(),
        laeuft="",
        gesperrt_grund="",
        platz_frei=True,
        speicher_grund="",
        schon=0,
        grenze=2,
    )
    assert neustart.aktion == "neustart"
    assert "1/2" in neustart.grund

    # Grenze erreicht -> grenze (auch wenn RAM knapp ist: Grenze melden statt ewig warten)
    grenze = capo.oom_neustart_entscheide(
        befund=befund,
        erledigt=set(),
        laeuft="",
        gesperrt_grund="",
        platz_frei=False,
        speicher_grund="Speicher knapp",
        schon=2,
        grenze=2,
    )
    assert grenze.aktion == "grenze"
    assert "2/2" in grenze.grund


def test_letzter_oom_befund_log_auswertung(tmp_path: Path) -> None:
    """``letzter_oom_befund`` erkennt Exit 137, OOM-Text und ignoriert überschriebene Altfälle."""
    log_pfad = capo.fenster_log(tmp_path, 1633)
    log_pfad.parent.mkdir(parents=True, exist_ok=True)

    # Nur OOM-Text (systemd-Scope)
    log_pfad.write_text("bau-1633-99-1.scope: killed by the OOM killer\n", encoding="utf-8")
    fund_text = capo.letzter_oom_befund(tmp_path, 1633)
    assert fund_text is not None
    assert fund_text.grund == "OOM-Kill im Log"

    # Exit 137 danach -> ersetzt Text-Fund mit genauem Exit-Code und Zeitstempel
    log_pfad.write_text(
        "bau-1633-99-1.scope: killed by the OOM killer\n2026-12-02T04:32:10+01:00 bau.py #1633 Exit 137\n",
        encoding="utf-8",
    )
    fund_137 = capo.letzter_oom_befund(tmp_path, 1633)
    assert fund_137 is not None
    assert fund_137.exit_code == 137
    assert fund_137.zeit is not None

    # Späterer normaler Exit 1 überschreibt alten OOM-Fund -> None
    log_pfad.write_text(
        "2026-12-02T04:32:10+01:00 bau.py #1633 Exit 137\n2026-12-02T04:40:00+01:00 bau.py #1633 Exit 1\n",
        encoding="utf-8",
    )
    assert capo.letzter_oom_befund(tmp_path, 1633) is None


# --- 2. Weg-Tests über skripte/capo.py (Linux + Windows) ---------------------


def test_rot_exit_137_loest_neustart_aus(
    welt: dict[str, Path],
    tmux: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exit 137 in fenster_<N>.log eines offenen Tickets ohne Fenster löst OOM-Neustart aus."""
    _konfig(welt, waechter={"karenz_minuten": 0})
    _gh_setzen(welt, "901", state="open", closed_at=None)
    _speicher_setzen(welt, monkeypatch, frei_gb=12)

    log_pfad = capo.fenster_log(welt["repo"], 901)
    log_pfad.parent.mkdir(parents=True, exist_ok=True)
    log_pfad.write_text("2026-12-02T04:32:10+01:00 bau.py #901 Exit 137\n", encoding="utf-8")

    ergebnis = _capo(welt)
    assert ergebnis.returncode == 0, _text(ergebnis)
    assert "#901 OOM-Neustart gestartet" in ergebnis.stdout, _text(ergebnis)
    starts = _starts(tmux)
    assert len(starts) == 1, _aufrufe(tmux)
    assert "bau 901" in starts[0]
    assert _oom_neustarts(welt) == {"901": 1}

    # Bau-Log-Eintrag „start“ mit Auslöser oom_neustart vorhanden
    eintraege = bau_log.lese(welt["repo"], 901, hauptbaum=welt["repo"])
    assert any(z.get("typ") == "start" and z.get("ausloeser") == "oom_neustart" for z in eintraege), eintraege

    # Zweiter Tick mit demselben Exit-137-Eintrag: KEIN zweiter Neustart (idempotent)
    zweiter = _capo(welt)
    assert zweiter.returncode == 0, _text(zweiter)
    assert len(_starts(tmux)) == 1, _aufrufe(tmux)


def test_oom_wartet_bei_knappem_ram_und_startet_sobald_frei(
    welt: dict[str, Path],
    tmux: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Speicher-Gate blockiert OOM-Neustart bei knappem RAM; sobald RAM frei ist, startet der Aufseher."""
    _konfig(welt, waechter={"karenz_minuten": 0}, speicher={"min_frei_gb": 4})
    _gh_setzen(welt, "901", state="open", closed_at=None)
    log_pfad = capo.fenster_log(welt["repo"], 901)
    log_pfad.parent.mkdir(parents=True, exist_ok=True)
    log_pfad.write_text("2026-12-02T04:32:10+01:00 bau.py #901 Exit 137\n", encoding="utf-8")

    # Tick 1: nur 1 GB frei (Grenze 4 GB) -> wartet, kein Neustart, Zähler bleibt 0
    _speicher_setzen(welt, monkeypatch, frei_gb=1)
    tick1 = _capo(welt)
    assert tick1.returncode == 0, _text(tick1)
    assert "#901 OOM-Neustart wartet auf Speicher" in tick1.stdout, _text(tick1)
    assert _starts(tmux) == []
    assert _oom_neustarts(welt) == {}

    # Tick 2: 10 GB frei -> derselbe Exit-137-Befund wird jetzt neu gestartet
    _speicher_setzen(welt, monkeypatch, frei_gb=10)
    tick2 = _capo(welt)
    assert tick2.returncode == 0, _text(tick2)
    assert "#901 OOM-Neustart gestartet" in tick2.stdout, _text(tick2)
    assert len(_starts(tmux)) == 1
    assert _oom_neustarts(welt) == {"901": 1}


def test_oom_neustart_grenze_meldet_im_bau_log_und_stoppt(
    welt: dict[str, Path],
    tmux: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nach ``oom_neustarts_max`` Neustarts kein weiterer Start — Meldung im Bau-Log und per Melder."""
    _konfig(welt, waechter={"karenz_minuten": 0, "oom_neustarts_max": 2})
    _gh_setzen(welt, "901", state="open", closed_at=None)
    _speicher_setzen(welt, monkeypatch, frei_gb=12)
    log_pfad = capo.fenster_log(welt["repo"], 901)
    log_pfad.parent.mkdir(parents=True, exist_ok=True)

    # 1. und 2. OOM-Kill -> je ein Neustart
    for idx, zeit in enumerate(("2026-12-02T04:32:10+01:00", "2026-12-02T04:38:10+01:00"), start=1):
        with log_pfad.open("a", encoding="utf-8") as fh:
            fh.write(f"{zeit} bau.py #901 Exit 137\n")
        lauf = _capo(welt)
        assert lauf.returncode == 0, _text(lauf)
        assert f"#901 OOM-Neustart gestartet (tmux-Fenster, {idx}/2, Exit 137)" in lauf.stdout, _text(lauf)
    assert len(_starts(tmux)) == 2
    assert _oom_neustarts(welt) == {"901": 2}

    # 3. OOM-Kill -> Grenze erreicht, KEIN 3. Start, Eintrag hindernis_gemeldet im Bau-Log + Mail
    with log_pfad.open("a", encoding="utf-8") as fh:
        fh.write("2026-12-02T04:45:10+01:00 bau.py #901 Exit 137\n")
    dritter = _capo(welt)
    assert dritter.returncode == 0, _text(dritter)
    assert "#901 OOM-Neustart-Grenze erreicht (2/2, Exit 137)" in dritter.stdout, _text(dritter)
    assert len(_starts(tmux)) == 2
    assert _oom_neustarts(welt) == {"901": 2}

    eintraege = bau_log.lese(welt["repo"], 901, hauptbaum=welt["repo"])
    assert any(z.get("typ") == bau_log.HINDERNIS_GEMELDET for z in eintraege), eintraege
    assert any("OOM-Neustart-Grenze #901" in m.get("betreff", "") for m in _mails(welt)), _mails(welt)


def test_normaler_exit_loest_keinen_oom_neustart_aus(
    welt: dict[str, Path],
    tmux: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exit 1 oder Exit 5 sind kein OOM-Kill und lösen keinen OOM-Neustart aus."""
    _konfig(welt, waechter={"karenz_minuten": 0})
    _gh_setzen(welt, "901", state="open", closed_at=None)
    _speicher_setzen(welt, monkeypatch, frei_gb=12)
    log_pfad = capo.fenster_log(welt["repo"], 901)
    log_pfad.parent.mkdir(parents=True, exist_ok=True)
    log_pfad.write_text("2026-12-02T04:32:10+01:00 bau.py #901 Exit 1\n", encoding="utf-8")

    lauf = _capo(welt)
    assert lauf.returncode == 0, _text(lauf)
    assert "OOM-Neustart" not in lauf.stdout, _text(lauf)
    assert _starts(tmux) == []


def test_windows_oom_exit_code_und_lokaler_neustart_ohne_tmux(
    welt: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows-Exit-Code (STATUS_COMMITMENT_LIMIT) + lokal ohne tmux startet auch bei frischer Worktree-Spur neu."""
    _konfig(welt, waechter={"karenz_minuten": 0})
    _gh_setzen(welt, "901", state="open", closed_at=None)
    _speicher_setzen(welt, monkeypatch, frei_gb=12)

    # Kein tmux verfügbar (wie unter Windows)
    monkeypatch.setenv("TO_SPAWN_TMUX", str(welt["tmp"] / "gibt-es-nicht-tmux"))

    # Worktree mit frischer Datei VOR dem OOM-Abbruch — darf den Neustart nicht blockieren
    wt_901 = welt["wt"] / "wt-901"
    wt_901.mkdir(parents=True, exist_ok=True)
    spur = wt_901 / "arbeit.txt"
    spur.write_text("stand\n", encoding="utf-8")
    vor_abbruch = datetime(2026, 12, 2, 4, 30, 0, tzinfo=UTC).timestamp()
    os.utime(spur, (vor_abbruch, vor_abbruch))

    # Windows-Abbruch (0xC000012D = 3221225773, STATUS_COMMITMENT_LIMIT) NACH der Worktree-Spur
    log_pfad = capo.fenster_log(welt["repo"], 901)
    log_pfad.parent.mkdir(parents=True, exist_ok=True)
    log_pfad.write_text("2026-12-02T04:32:10+00:00 bau.py #901 Exit 3221225773\n", encoding="utf-8")

    gestartet: list[tuple[list[str], bool, str]] = []

    def _merke_start(repo: Path, ticket: int, befehl: list[str], ueber_tmux: bool, auftrag: str = "") -> str:
        gestartet.append((befehl, ueber_tmux, auftrag))
        return ""

    monkeypatch.setattr(capo, "_starte_folge_runde", _merke_start)
    konfig = json.loads((welt["repo"] / ".to-spawn" / "config.json").read_text(encoding="utf-8"))
    erg = capo.tick(
        welt["repo"],
        SPEC,
        "test/wegwerf",
        konfig,
        wt_basis=str(welt["wt"]),
        jetzt=datetime(2026, 12, 2, 4, 33, 0, tzinfo=UTC),
    )
    assert erg.exit_code == 0, erg.zeilen
    assert any("#901 OOM-Neustart gestartet (lokal, 1/2, Exit 3221225773)" in z for z in erg.zeilen), erg.zeilen
    assert len(gestartet) == 1
    befehl, ueber_tmux, auftrag = gestartet[0]
    assert ueber_tmux is False
    assert "901" in befehl and "--sofort" in befehl
    assert "Exit 3221225773" in auftrag
    assert _oom_neustarts(welt) == {"901": 1}


def test_bau_fenster_exit_protokollieren_format_fuer_windows(tmp_path: Path) -> None:
    """``bau.fenster_exit_protokollieren`` schreibt genau das Format, das ``capo.letzter_oom_befund`` liest."""
    bau = _bau_modul()
    bau.fenster_exit_protokollieren(tmp_path, 1633, 0)
    assert not capo.fenster_log(tmp_path, 1633).exists()

    bau.fenster_exit_protokollieren(tmp_path, 1633, 0xC0000017)
    befund = capo.letzter_oom_befund(tmp_path, 1633)
    assert befund is not None
    assert befund.exit_code == 0xC0000017
    assert befund.ticket == 1633
