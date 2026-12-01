"""Windows-Speicher-Gate (#996): fremde und Steuer-Sessions blockieren keine Spec.

Belegt die Abnahme von #996 (Probe-Lauf 9, Windows-PC):
1. 10 fremde Claude-Prozesse sowie Leitstand-, Aufseher- und Hausmeister-Sessions
   anderer Läufe zählen unter Windows nicht gegen ``max_sessions``.
2. Bau-Sessions einer anderen Spec blockieren die eigene Spec nicht, wenn das
   Manifest der eigenen Spec bekannt ist.
3. Echtes Überschreiten der eigenen Bau-Sessions gegen ``max_sessions`` blockiert
   weiterhin sauber.
4. Zu wenig freier Arbeitsspeicher (``min_frei_mib``) blockiert weiterhin sauber.
5. Linux-Verhalten (#409, #284) bleibt vollständig unverändert.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))

from to_spawn import config, speicher

_KONFIG_PLAIN = {"speicher": {"min_frei_mib": 2048, "max_sessions": 6, "staffel_s": 20}}


def _windows_umgebung(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    prozesse: dict[int, tuple[int, str, int]],
    *,
    frei_mib: int = 16384,
    gesamt_mib: int = 32768,
) -> Path:
    """Richtet eine plattformneutrale Windows-Testumgebung ohne ``/proc``-Test-Türen ein."""
    monkeypatch.setattr(speicher.sys, "platform", "win32")
    monkeypatch.setattr(speicher.ctypes, "windll", object(), raising=False)
    monkeypatch.delenv("TO_SPAWN_SPEICHER_MEMINFO", raising=False)
    monkeypatch.delenv("TO_SPAWN_SPEICHER_PROC", raising=False)
    monkeypatch.delenv("TO_SPAWN_SPEC", raising=False)
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    monkeypatch.delenv("TO_SPAWN_WACHE_SPEC", raising=False)
    monkeypatch.delenv("TMUX", raising=False)
    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("TO_SPAWN_SPEICHER_SESSIONS", str(sessions_dir))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_PLATZ", str(tmp_path / "platz.json"))
    monkeypatch.setattr(speicher, "windows_speicher_mib", lambda: (frei_mib, gesamt_mib))
    monkeypatch.setattr(speicher.prozessbaum, "prozesse", lambda: prozesse)
    return sessions_dir


def _repo_mit_specs(
    tmp_path: Path,
    specs: dict[int, list[int]],
    *,
    max_sessions: int = 6,
    min_frei_mib: int = 2048,
) -> dict[str, object]:
    """Legt ein Test-Repo mit Konfig und Spec-Manifesten an und lädt seine ``Konfig``."""
    repo = tmp_path / "repo"
    konfig_datei = repo / config.KONFIG_PFAD
    konfig_datei.parent.mkdir(parents=True, exist_ok=True)
    konfig_datei.write_text(
        json.dumps({"speicher": {"min_frei_mib": min_frei_mib, "max_sessions": max_sessions, "staffel_s": 20}}),
        encoding="utf-8",
    )
    man_dir = repo / "docs" / "agents" / "manifests"
    man_dir.mkdir(parents=True, exist_ok=True)
    for spec_nr, tickets in specs.items():
        daten = {
            "spec": spec_nr,
            "tickets": {str(t): {"title": f"Ticket {t}"} for t in tickets},
        }
        (man_dir / f"spec-{spec_nr}.json").write_text(json.dumps(daten), encoding="utf-8")
    return config.lade(repo)


def _fremde_und_steuer_prozesse() -> dict[int, tuple[int, str, int]]:
    """10 fremde Claude-Prozesse plus Leitstand, Aufseher und Hausmeister anderer Läufe."""
    prozesse: dict[int, tuple[int, str, int]] = {
        1: (0, r"C:\Windows\explorer.exe", 1),
        10: (1, r"C:\Program Files\PowerShell\7\pwsh.exe", 2),
        11: (1, r"C:\Program Files\Microsoft VS Code\Code.exe", 3),
    }
    # 10 fremde Claude-Prozesse (andere Projekte, Terminals, npm-Hülle, agy)
    for i in range(8):
        pid = 100 + i
        prozesse[pid] = (10, rf'"C:\Tools\claude.exe" --project fremd-{i}', 10 + i)
    # 9. fremde Session über npm-Hülle cmd.exe -> node.exe
    prozesse[108] = (10, r'C:\Windows\System32\cmd.exe /c "C:\Tools\npm\claude.cmd"', 20)
    prozesse[109] = (108, r'C:\Program Files\nodejs\node.exe "C:\Tools\claude-code\cli.js"', 21)
    # 10. fremde Session in VS Code (agy)
    prozesse[110] = (11, r"C:\Tools\agy.exe -i fremdauftrag", 22)

    # Leitstand, Aufseher (wache) und Hausmeister anderer Läufe
    prozesse[200] = (10, r"C:\Python312\python.exe C:\skill\skripte\leitstand.py 1 sitzung", 30)
    prozesse[201] = (200, r"C:\Tools\claude.exe --resume leitstand-1", 31)
    prozesse[210] = (10, r"C:\Python312\python.exe C:\skill\skripte\wache.py 1", 32)
    prozesse[211] = (210, r"C:\Tools\claude.exe --resume wache-1", 33)
    prozesse[220] = (10, r"C:\Python312\python.exe C:\skill\to_spawn.py hausmeister", 34)
    prozesse[221] = (220, r"C:\Tools\claude.exe --resume hausmeister", 35)
    return prozesse


def _bau_session_hinzufuegen(
    prozesse: dict[int, tuple[int, str, int]],
    *,
    bau_pid: int,
    session_pid: int,
    ticket: int,
    start: int = 100,
) -> None:
    """Fügt eine aktive ``bau.py <ticket>`` → ``claude.exe``-Kette zur Prozessliste hinzu."""
    prozesse[bau_pid] = (10, rf"C:\Python312\python.exe C:\skill\skripte\bau.py {ticket} --sofort", start)
    prozesse[session_pid] = (bau_pid, rf"C:\Tools\claude.exe --resume ticket-{ticket}", start + 1)


def test_windows_fremde_und_steuer_sessions_erlauben_spec_mit_drei_tickets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """10 fremde Claude-Prozesse + Leitstand/Aufseher/Hausmeister blockieren eine 3-Ticket-Spec nicht."""
    prozesse = _fremde_und_steuer_prozesse()
    _windows_umgebung(monkeypatch, tmp_path, prozesse)
    konfig = _repo_mit_specs(tmp_path, {2: [201, 202, 203]}, max_sessions=6)

    # Vor dem Start: 0 eigene Bau-Sessions → Start erlaubt
    frei, text = speicher.platz_frei(konfig, sitzung="spec-2")
    assert frei is True, text
    assert "0 Claude-Sessions" in text

    # Auch ohne Manifest (einfaches dict) zählen fremde/Steuer-Sessions nicht
    frei_plain, text_plain = speicher.platz_frei(_KONFIG_PLAIN)
    assert frei_plain is True, text_plain
    assert "0 Claude-Sessions" in text_plain

    # Alle 3 Tickets der Spec starten nacheinander trotz 10 fremder + 3 Steuer-Sessions
    for index, ticket in enumerate((201, 202, 203)):
        frei_t, text_t = speicher.platz_frei(konfig, sitzung="spec-2")
        assert frei_t is True, f"Ticket #{ticket} muss starten dürfen: {text_t}"
        assert f"{index} Claude-Sessions" in text_t
        _bau_session_hinzufuegen(
            prozesse,
            bau_pid=300 + index * 2,
            session_pid=301 + index * 2,
            ticket=ticket,
            start=100 + index * 2,
        )


def test_windows_bau_sessions_anderer_spec_blockieren_eigene_spec_nicht(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6 laufende Bau-Sessions von Spec 1 blockieren Spec 2 nicht."""
    prozesse = _fremde_und_steuer_prozesse()
    for i, ticket in enumerate(range(101, 107)):
        _bau_session_hinzufuegen(
            prozesse,
            bau_pid=400 + i * 2,
            session_pid=401 + i * 2,
            ticket=ticket,
            start=200 + i * 2,
        )
    _windows_umgebung(monkeypatch, tmp_path, prozesse)
    konfig = _repo_mit_specs(
        tmp_path,
        {1: [101, 102, 103, 104, 105, 106], 2: [201, 202, 203]},
        max_sessions=6,
    )

    frei, text = speicher.platz_frei(konfig, sitzung="spec-2")
    assert frei is True, text
    assert "0 Claude-Sessions in spec-2" in text

    # Auch über platz_frei_hier aus einem Ticket der Spec 2
    monkeypatch.setenv("TO_SPAWN_TICKET", "201")
    frei_hier, text_hier = speicher.platz_frei_hier(konfig)
    assert frei_hier is True, text_hier
    assert "0 Claude-Sessions in spec-2" in text_hier


def test_windows_eigene_spec_obergrenze_blockiert_weiterhin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Echtes Überschreiten von ``max_sessions`` durch eigene Bau-Sessions blockiert sauber."""
    prozesse = _fremde_und_steuer_prozesse()
    for i, ticket in enumerate((201, 202, 203)):
        _bau_session_hinzufuegen(
            prozesse,
            bau_pid=500 + i * 2,
            session_pid=501 + i * 2,
            ticket=ticket,
            start=300 + i * 2,
        )
    _windows_umgebung(monkeypatch, tmp_path, prozesse)
    konfig = _repo_mit_specs(tmp_path, {2: [201, 202, 203, 204]}, max_sessions=3)

    frei, text = speicher.platz_frei(konfig, sitzung="spec-2")
    assert frei is False, text
    assert "3 Claude-Sessions in spec-2" in text
    assert "Obergrenze 3" in text

    # Auch ohne Manifest blockieren 3 echte bau.py-Sessions gegen max_sessions=3
    frei_plain, text_plain = speicher.platz_frei(
        {"speicher": {"min_frei_mib": 2048, "max_sessions": 3, "staffel_s": 20}}
    )
    assert frei_plain is False, text_plain
    assert "3 Claude-Sessions" in text_plain
    assert "Obergrenze 3" in text_plain


def test_windows_ram_gate_blockiert_weiterhin_bei_zu_wenig_speicher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trotz 0 eigener Bau-Sessions blockiert echter RAM-Mangel (``min_frei_mib``) weiterhin."""
    prozesse = _fremde_und_steuer_prozesse()
    _windows_umgebung(monkeypatch, tmp_path, prozesse, frei_mib=1024, gesamt_mib=32768)
    konfig = _repo_mit_specs(tmp_path, {2: [201, 202, 203]}, max_sessions=6, min_frei_mib=2048)

    frei, text = speicher.platz_frei(konfig, sitzung="spec-2")
    assert frei is False, text
    assert "Speicher knapp" in text
    assert "1 GB" in text
    assert "Mindestmaß 2 GB" in text


def test_windows_stille_eigene_bau_session_zaehlt_nicht_als_aktiv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eine stille (``status: idle``) eigene Bau-Session belegt keinen aktiven Platz."""
    prozesse = _fremde_und_steuer_prozesse()
    for i, ticket in enumerate((201, 202, 203)):
        _bau_session_hinzufuegen(
            prozesse,
            bau_pid=600 + i * 2,
            session_pid=601 + i * 2,
            ticket=ticket,
            start=400 + i * 2,
        )
    sessions_dir = _windows_umgebung(monkeypatch, tmp_path, prozesse)
    (sessions_dir / "605.json").write_text(json.dumps({"pid": 605, "status": "idle"}), encoding="utf-8")
    konfig = _repo_mit_specs(tmp_path, {2: [201, 202, 203, 204]}, max_sessions=3)

    frei, text = speicher.platz_frei(konfig, sitzung="spec-2")
    assert frei is True, text
    assert "2 Claude-Sessions in spec-2" in text


def test_linux_verhalten_ohne_tmux_sitzung_unveraendert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unter Linux ohne tmux-Sitzung zählt weiterhin die ganze Maschine gegen ``max_sessions`` (#409)."""
    proc = tmp_path / "proc"
    for pid in range(1001, 1007):
        ordner = proc / str(pid)
        ordner.mkdir(parents=True)
        (ordner / "cmdline").write_bytes(b"/usr/local/bin/claude\0")
        (ordner / "environ").write_bytes(b"HOME=/tmp\0")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       16777216 kB\nMemAvailable:   12582912 kB\n", encoding="utf-8")

    monkeypatch.setattr(speicher.sys, "platform", "linux")
    monkeypatch.setattr(speicher, "_laufende_grosse_runde", lambda: None)
    monkeypatch.setenv("TO_SPAWN_SPEICHER_PROC", str(proc))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_MEMINFO", str(meminfo))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_SESSIONS", str(tmp_path / "sessions"))
    monkeypatch.setenv("TO_SPAWN_SPEICHER_PLATZ", str(tmp_path / "platz.json"))
    monkeypatch.delenv("TMUX", raising=False)

    frei, text = speicher.platz_frei_hier(_KONFIG_PLAIN)
    assert frei is False
    assert "schon 6 Claude-Sessions (Obergrenze 6)" in text
