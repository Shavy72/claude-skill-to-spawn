"""#998: Windows-PC Briefkasten-Wecker ohne tmux — weckt den Aufseher in Sekunden bis ≤ 2 min.

Prüft den PC-Wecker-Ersatz ohne ``TMUX_PANE`` (Windows-Modus über ``pc_fenster.am_pc``):
* Neuer Kommentar ``passt`` am Abnahme-Issue weckt den Aufseher über ``wache.main`` +
  ``waechter_lauf.fahre`` per ``--resume``, ohne tmux-Aufruf und deutlich unter 2 min;
* Neue Briefkasten-Frage, Nutzer-Antwort und geschlossenes Ticket wecken je genau einmal;
* Eine gerade arbeitende Aufseher-Session (``tool_use``) wird nicht unterbrochen, sondern erst
  geweckt, sobald sie ruhig ist;
* Linux-Verhalten ohne ``TMUX_PANE`` bleibt unverändert (kein Faden);
* Der Wecker-Faden beendet beim Verlassen sauber.

Plattformneutral (läuft unter Linux und Windows ohne Bash-Skripte und ohne echtes ``tmux``/``gh``).
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from to_spawn import briefkasten, briefkasten_wecker, gh, pc_fenster, waechter_lauf

SPEC = 9980
TICKET = 9981
CHECKPOINT_ISSUE = {"labels": [{"name": "checkpoint:human"}]}


def _manifest_anlegen(haupt: Path, spec: int = SPEC, tickets: list[int] | None = None) -> None:
    nummern = tickets if tickets is not None else [TICKET]
    datei = haupt / "docs" / "agents" / "manifests" / f"spec-{spec}.json"
    datei.parent.mkdir(parents=True, exist_ok=True)
    datei.write_text(
        json.dumps({"spec": spec, "tickets": {str(t): {"titel": f"Ticket {t}"} for t in nummern}}),
        encoding="utf-8",
    )


def _lade_wache_modul(name: str) -> Any:
    quelle = Path(__file__).resolve().parent.parent / "skripte" / "wache.py"
    modul_spec = importlib.util.spec_from_file_location(name, quelle)
    assert modul_spec is not None and modul_spec.loader is not None
    modul = importlib.util.module_from_spec(modul_spec)
    modul_spec.loader.exec_module(modul)
    return modul


def _assistent_zeile(text: str = "Warte im Takt.", *, tool_use: bool = False) -> str:
    bloecke: list[dict[str, Any]] = [{"type": "text", "text": text}]
    if tool_use:
        bloecke.append({"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "echo ok"}})
    return json.dumps({"type": "assistant", "message": {"role": "assistant", "content": bloecke}}) + "\n"


def _altes_mtime(datei: Path, vor_s: float = 30.0) -> None:
    zeit = time.time() - vor_s
    os.utime(datei, (zeit, zeit))


def _tmux_verboten(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    aufrufe: list[Any] = []

    def _nie(*args: Any, **kwargs: Any) -> Any:
        aufrufe.append((args, kwargs))
        raise AssertionError(f"tmux darf im PC-Modus nicht gerufen werden: {args}")

    monkeypatch.setattr("to_spawn.tmux_aufruf.aufrufen", _nie)
    return aufrufe


def test_pc_kommentar_passt_weckt_aufseher_sofort_ohne_tmux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Weg-Test über ``wache.main`` + ``waechter_lauf.fahre`` im Windows-Modus ohne ``TMUX_PANE``:

    Kommentar ``passt`` am Abnahme-Issue weckt den schlafenden Aufseher binnen Sekunden per
    ``--resume`` mit dem Weck-Text — kein tmux-Aufruf, sauberer Faden-Abschluss.
    """
    haupt = tmp_path / "haupt"
    _manifest_anlegen(haupt)
    heim = tmp_path / "heim"
    heim.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: True)
    monkeypatch.setattr(briefkasten_wecker, "PC_TAKT_S", 0.05, raising=False)
    monkeypatch.setattr(briefkasten_wecker, "TAKT_S", 0.05)
    tmux_aufrufe = _tmux_verboten(monkeypatch)

    kommentare: list[dict[str, Any]] = [
        {"id": 1, "body": "Aufseher: Teilabnahme bereit", "author_association": "OWNER"}
    ]

    def fake_json_lauf(args: list[str], *_a: Any, **_k: Any) -> Any:
        if len(args) > 1 and args[1].endswith(f"/issues/{TICKET}"):
            return CHECKPOINT_ISSUE
        if len(args) > 1 and "/comments" in args[1]:
            return [list(kommentare)]
        return None

    monkeypatch.setattr(gh, "json_lauf", fake_json_lauf)
    monkeypatch.setattr(gh, "lauf", lambda *_a, **_k: (1, ""))

    wache = _lade_wache_modul("wache_pc_wecker_998")
    gestartete_cmds: list[list[str]] = []
    erster_start_bereit = threading.Event()
    zweiter_start_gesehen = threading.Event()

    class _FakeProc:
        def __init__(self, *, direkt_enden: bool) -> None:
            self.pid = 0
            self._ende = threading.Event()
            if direkt_enden:
                self._ende.set()

        def poll(self) -> int | None:
            return 0 if self._ende.is_set() else None

        def wait(self, timeout: float | None = None) -> int:
            if self._ende.wait(timeout=timeout):
                return 0
            raise subprocess.TimeoutExpired(cmd=["claude"], timeout=timeout or 0.0)

        def terminate(self) -> None:
            self._ende.set()

        def kill(self) -> None:
            self._ende.set()

    def _fake_starte(cmd: list[str], cwd: Path) -> Any:
        gestartete_cmds.append(list(cmd))
        if "--session-id" in cmd:
            sid = cmd[cmd.index("--session-id") + 1]
            datei = waechter_lauf.transkript_ordner(cwd) / f"{sid}.jsonl"
            datei.parent.mkdir(parents=True, exist_ok=True)
            datei.write_text(_assistent_zeile("Warte auf Abnahme."), encoding="utf-8")
            _altes_mtime(datei, vor_s=30.0)
            erster_start_bereit.set()
            return _FakeProc(direkt_enden=False)
        zweiter_start_gesehen.set()
        return _FakeProc(direkt_enden=True)

    monkeypatch.setattr(waechter_lauf, "_starte", _fake_starte)
    monkeypatch.setattr(waechter_lauf, "TAKT_S", 0.05)
    monkeypatch.setattr(waechter_lauf, "AUFSICHT_JOIN_MIN_S", 1.0)
    monkeypatch.setattr(waechter_lauf.sitzungsjob, "gebunden", lambda _p: contextlib.nullcontext())

    def _kommentar_einwerfen() -> None:
        if erster_start_bereit.wait(timeout=5.0):
            time.sleep(0.15)  # erster Wecker-Takt setzt Ausgangsstand
            kommentare.append({"id": 2, "body": "passt", "author_association": "OWNER"})

    geber = threading.Thread(target=_kommentar_einwerfen, daemon=True)
    geber.start()

    @contextlib.contextmanager
    def ohne_blick(*_a: Any, **_k: Any):
        yield None

    monkeypatch.setattr(wache.handoff_blick, "laeuft", ohne_blick)
    monkeypatch.setattr(wache, "REPO_ORDNER", haupt)
    monkeypatch.setattr(wache, "repo_slug_oder_abbruch", lambda: "o/r")
    monkeypatch.setattr(wache, "start_ordner", lambda: tmp_path)
    monkeypatch.setattr(wache, "auf_speicher_warten", lambda *a, **k: 0)
    monkeypatch.setattr(wache, "_nachstarter_starten", lambda *a, **k: None)
    monkeypatch.setattr(wache.config, "sicherstellen", lambda *a, **k: None)
    monkeypatch.setattr(wache.config, "lade", lambda *a, **k: {})
    monkeypatch.setattr(wache.startklar, "gate", lambda *a, **k: 0)
    monkeypatch.setattr(wache.context_mode, "pruefen", lambda **k: tmp_path)
    monkeypatch.setattr(wache.context_mode, "server_eintrag", lambda *a, **k: {})
    monkeypatch.setattr(wache.sitzung_filter, "aufseher_skill_auswahl", lambda *a, **k: ([], {}))
    monkeypatch.setattr(wache.sitzung_filter, "aufseher_mcp_auswahl", lambda *a, **k: ({}, False))
    monkeypatch.setattr(wache.vertrauen, "still_sicherstellen", lambda *a, **k: None)
    monkeypatch.setattr(wache.nest, "git_hooks_einrichten", lambda *a, **k: None)
    monkeypatch.setattr(wache.terminal_maus, "maus_ruhig", lambda *a, **k: None)
    monkeypatch.setattr(wache.starter, "finde", lambda *a, **k: "claude-attrappe")
    monkeypatch.setattr(wache, "wache_sperre_betreten", lambda *a, **k: (True, "", 0, contextlib.nullcontext()))
    monkeypatch.setattr(wache.tempfile, "mkdtemp", lambda **k: str(tmp_path / "lauf"))
    (tmp_path / "lauf").mkdir()
    monkeypatch.setenv("TO_SPAWN_AUFSICHT_TAKT", "0.05")
    for name in ("CLAUDE_CODE_FORCE_SESSION_PERSISTENCE", "BAU_UMZUG_DATEI", "TO_SPAWN_WACHE_SPEC", wache.ABLOESE_ENV):
        monkeypatch.setenv(name, "")
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)
    monkeypatch.setattr(sys, "argv", ["wache.py", str(SPEC)])

    start = time.monotonic()
    ergebnis_box: list[int] = []

    def _lauf() -> None:
        ergebnis_box.append(wache.main())

    haupt_faden = threading.Thread(target=_lauf, daemon=True)
    haupt_faden.start()
    assert zweiter_start_gesehen.wait(timeout=5.0), "PC-Wecker hat den Aufseher nicht geweckt"
    haupt_faden.join(timeout=5.0)
    dauer_s = time.monotonic() - start
    geber.join(timeout=2.0)

    assert ergebnis_box == [0]
    assert dauer_s < 10.0, f"PC-Wecker zu langsam: {dauer_s:.2f} s"
    assert len(gestartete_cmds) == 2, gestartete_cmds
    resume_cmd = gestartete_cmds[1]
    assert "--resume" in resume_cmd, resume_cmd
    assert f"Abnahme-Issue #{TICKET}" in resume_cmd[-1]
    assert "passt" in resume_cmd[-1]
    assert tmux_aufrufe == []
    assert not any(f.name == f"briefkasten-wecker-{SPEC}" for f in threading.enumerate())


def test_pc_neuer_briefkasten_eintrag_weckt_aufseher_ohne_tmux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ohne ``TMUX_PANE`` im Windows-Modus weckt eine neue Briefkasten-Frage genau einmal."""
    haupt = tmp_path / "haupt"
    _manifest_anlegen(haupt)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: True)
    monkeypatch.setattr(gh, "lauf", lambda *_a, **_k: (1, ""))
    monkeypatch.setattr(gh, "json_lauf", lambda *_a, **_k: None)
    tmux_aufrufe = _tmux_verboten(monkeypatch)

    geweckt: list[str] = []
    signal = threading.Event()

    def aufseher_wecken(text: str) -> bool:
        geweckt.append(text)
        signal.set()
        return True

    with briefkasten_wecker.laeuft(
        SPEC,
        haupt,
        takt_s=0.05,
        gh_repo="o/r",
        aufseher_wecken=aufseher_wecken,
    ) as w:
        assert w is not None
        frage_id = briefkasten.einwerfen(TICKET, "Weg A oder B?", "A", None, ["Lastenheft"], hauptbaum=haupt)
        assert signal.wait(timeout=3.0), "Neue Briefkasten-Frage hat den PC-Wecker nicht ausgelöst"
        time.sleep(0.15)  # weitere Takte dürfen nicht doppelt wecken

    assert len(geweckt) == 1, geweckt
    assert frage_id in geweckt[0] and f"#{TICKET}" in geweckt[0]
    assert tmux_aufrufe == []
    assert not any(f.name == f"briefkasten-wecker-{SPEC}" for f in threading.enumerate())


def test_pc_nutzer_antwort_und_ticket_zu_wecken_aufseher_ohne_tmux(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nutzer-Antwort im Briefkasten und geschlossenes Ticket wecken den Aufseher am PC;
    eigene Aufseher-Antwort weckt nicht sich selbst, und tmux wird nie gerufen."""
    haupt = tmp_path / "haupt"
    _manifest_anlegen(haupt)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    monkeypatch.setenv("TO_SPAWN_WAECHTER_ORDNER", str(tmp_path / "waechter"))
    tmux_aufrufe = _tmux_verboten(monkeypatch)

    state = {"status": "OPEN"}

    def fake_gh_lauf(args: list[str], *_a: Any, **_k: Any) -> tuple[int, str]:
        if args[:2] != ["api", "graphql"]:
            return 1, ""
        return 0, json.dumps(
            {
                "data": {
                    "repository": {
                        f"t{TICKET}": {"state": state["status"], "comments": {"nodes": []}},
                    }
                }
            }
        )

    monkeypatch.setattr(gh, "lauf", fake_gh_lauf)
    monkeypatch.setattr(gh, "json_lauf", lambda *_a, **_k: None)

    geweckt: list[str] = []
    frage_nutzer = briefkasten.einwerfen(TICKET, "Live freigeben?", "ja", 2, ["Abnahme"], hauptbaum=haupt)
    frage_aufseher = briefkasten.einwerfen(TICKET, "Farbe A oder B?", "A", 3, ["Doku"], hauptbaum=haupt)

    w = briefkasten_wecker.Wecker(
        SPEC, haupt, "", gh_repo="o/r", aufseher_wecken=lambda t: (geweckt.append(t), True)[1]
    )
    w.einmal()  # Ausgangsstand
    assert geweckt == []

    # Antwort des Nutzers (Klasse 2) → weckt den Aufseher am PC genau einmal und hebt die Sperre auf
    briefkasten.nutzer_antworten(TICKET, frage_nutzer, "ja", ["Freigabe"], "live ok", hauptbaum=haupt)
    w.einmal()
    w.einmal()
    assert len(geweckt) == 1 and frage_nutzer in geweckt[0]

    # Eigene Antwort des Aufsehers → darf den Aufseher nicht selbst wecken
    briefkasten.antworten(TICKET, frage_aufseher, "A", ["Doku"], "passt", hauptbaum=haupt)
    w.einmal()
    assert len(geweckt) == 1

    # Ticket geschlossen → weckt den Aufseher am PC genau einmal
    state["status"] = "CLOSED"
    w.einmal()
    w.einmal()
    assert len(geweckt) == 2 and f"#{TICKET}" in geweckt[1] and "geschlossen" in geweckt[1]
    assert tmux_aufrufe == []


def test_pc_wecker_unterbricht_arbeitende_session_nicht(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Läuft gerade ein Tool-Aufruf (``tool_use`` im Transkript), wartet ``waechter_lauf.fahre``
    mit dem PC-Weckruf, bis die Session ruhig ist."""
    repo = tmp_path / "repo"
    repo.mkdir()
    heim = tmp_path / "heim"
    heim.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))

    signal = briefkasten_wecker.WeckSignal()
    cmds: list[list[str]] = []
    transkript_box: list[Path] = []
    erster_laeuft = threading.Event()
    resumed = threading.Event()

    class _FakeProc:
        def __init__(self, *, direkt_enden: bool) -> None:
            self.pid = 0
            self._ende = threading.Event()
            if direkt_enden:
                self._ende.set()

        def poll(self) -> int | None:
            return 0 if self._ende.is_set() else None

        def wait(self, timeout: float | None = None) -> int:
            if self._ende.wait(timeout=timeout):
                return 0
            raise subprocess.TimeoutExpired(cmd=["claude"], timeout=timeout or 0.0)

        def terminate(self) -> None:
            self._ende.set()

        def kill(self) -> None:
            self._ende.set()

    def _fake_starte(cmd: list[str], cwd: Path) -> Any:
        cmds.append(list(cmd))
        if "--session-id" in cmd:
            sid = cmd[cmd.index("--session-id") + 1]
            datei = waechter_lauf.transkript_ordner(cwd) / f"{sid}.jsonl"
            datei.parent.mkdir(parents=True, exist_ok=True)
            datei.write_text(_assistent_zeile("Arbeite…", tool_use=True), encoding="utf-8")
            _altes_mtime(datei, vor_s=30.0)
            transkript_box.append(datei)
            erster_laeuft.set()
            return _FakeProc(direkt_enden=False)
        resumed.set()
        return _FakeProc(direkt_enden=True)

    monkeypatch.setattr(waechter_lauf, "_starte", _fake_starte)
    monkeypatch.setattr(waechter_lauf, "AUFSICHT_JOIN_MIN_S", 1.0)
    monkeypatch.setattr(waechter_lauf.sitzungsjob, "gebunden", lambda _p: contextlib.nullcontext())

    rc_box: list[int] = []
    faden = threading.Thread(
        target=lambda: rc_box.append(
            waechter_lauf.fahre(
                claude="claude",
                spec=SPEC,
                prompt="start",
                modell="m",
                ausweich="",
                remote_control=False,
                repo=repo,
                cwd=repo,
                takt=0.05,
                weck_signal=signal,
            )
        ),
        daemon=True,
    )
    faden.start()
    assert erster_laeuft.wait(timeout=3.0)

    # Weckruf kommt während tool_use → darf Session NICHT unterbrechen
    signal.wecken("Abnahme-Issue #9981: passt")
    time.sleep(0.25)
    assert not resumed.is_set(), "Arbeitende Session darf nicht durch PC-Weckruf unterbrochen werden"
    assert signal.ausstehend(), "Weck-Signal muss bis zur Ruhe erhalten bleiben"

    # Jetzt wird die Session ruhig (Assistent-Antwort ohne tool_use) → sofortiger Resume
    datei = transkript_box[0]
    with datei.open("a", encoding="utf-8") as fh:
        fh.write(_assistent_zeile("Fertig, warte im Takt.", tool_use=False))
    _altes_mtime(datei, vor_s=30.0)

    assert resumed.wait(timeout=3.0), "Ruhige Session wurde nicht per --resume geweckt"
    faden.join(timeout=3.0)
    assert rc_box == [0]
    assert len(cmds) == 2 and "--resume" in cmds[1]
    assert "Abnahme-Issue #9981: passt" in cmds[1][-1]


def test_linux_ohne_tmux_bleibt_aus_und_pc_takt_unter_zwei_minuten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux-Verhalten ohne ``TMUX_PANE`` bleibt unverändert (kein Faden); PC-Takt ≤ 60 s (< 2 min)."""
    haupt = tmp_path / "haupt"
    _manifest_anlegen(haupt)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: False)
    _tmux_verboten(monkeypatch)

    with briefkasten_wecker.laeuft(SPEC, haupt, aufseher_wecken=lambda _t: True) as w:
        assert w is None

    assert 0 < briefkasten_wecker.PC_TAKT_S <= 60.0
