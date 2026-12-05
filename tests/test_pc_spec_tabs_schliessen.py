"""Tests für ``pc_fenster.spec_tabs_schliessen`` und Einbindung in ``cli_befehle._spec_schliessen``.

Prüft das Windows-Gegenstück zu ``tmux_aufruf.spec_session_schliessen`` (L6, M6):
- Schließt ``wache <S>``- und ``leitstand <S>``-Tabs desselben Repos (sofort von außen,
  verzögert bei Aufruf aus dem eigenen ``wache <S>``-Tab mit Startzeit-Prüfung).
- Multi-Repo-fail-closed: fremde Repos, unbekannte Repos, andere Specs, geteilte Shells
  und Prompt-Injection-Prozesse bleiben unangetastet.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from to_spawn import befund, cli_befehle, config, gh, hausmeister, pc_fenster, starter, tmux_aufruf


def _probe_prozesse(repo_a: Path, repo_b: Path) -> dict[int, tuple[int, str, int]]:
    """Realistische Windows-Prozessliste mit wache 1 + leitstand 1 in repo_a sowie Stör-Prozessen."""
    ra = str(repo_a)
    rb = str(repo_b)
    return {
        # Eigenes Repo: wache 1 (pwsh → venv-launcher → echtes python → claude → spec-schliessen)
        100: (
            1,
            f"pwsh.exe -NoExit -Command \"Set-Item Env:TO_SPAWN_REPO '{ra}' && python 'skripte\\wache.py' 1 --repo '{ra}'\"",
            10000,
        ),
        101: (100, f'"{ra}\\.venv\\Scripts\\python.exe" C:\\skill\\skripte\\wache.py 1 --repo "{ra}"', 10010),
        102: (101, f'"{ra}\\.venv\\Scripts\\python.exe" C:\\skill\\skripte\\wache.py 1 --repo "{ra}"', 10020),
        103: (102, "claude.exe --model opus", 10030),
        104: (103, "python.exe to_spawn.py spec-schliessen 1", 10040),
        # Eigenes Repo: leitstand 1 (pwsh → python → claude)
        200: (
            1,
            f"pwsh.exe -NoExit -Command \"Set-Item Env:TO_SPAWN_REPO '{ra}' && python 'skripte\\leitstand.py' 1 sitzung\"",
            20000,
        ),
        201: (200, "C:\\Python313\\python.exe C:\\skill\\skripte\\leitstand.py 1 sitzung", 20010),
        202: (201, "claude.exe --model sonnet", 20020),
        # Eigenes Repo, ANDERE Spec #2 (darf NICHT geschlossen werden!)
        300: (
            1,
            f"pwsh.exe -NoExit -Command \"Set-Item Env:TO_SPAWN_REPO '{ra}' && python 'skripte\\wache.py' 2 --repo '{ra}'\"",
            30000,
        ),
        301: (300, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 2 --repo "{ra}"', 30010),
        # FREMDES Repo, gleiche Spec #1 (darf NICHT geschlossen werden!)
        400: (
            1,
            f"pwsh.exe -NoExit -Command \"Set-Item Env:TO_SPAWN_REPO '{rb}' && python 'skripte\\wache.py' 1 --repo '{rb}'\"",
            40000,
        ),
        401: (400, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1 --repo "{rb}"', 40010),
        410: (
            1,
            f"pwsh.exe -NoExit -Command \"Set-Item Env:TO_SPAWN_REPO '{rb}' && python 'skripte\\leitstand.py' 1 sitzung\"",
            41000,
        ),
        411: (410, "C:\\Python313\\python.exe C:\\skill\\skripte\\leitstand.py 1 sitzung", 41010),
        # Unbekanntes Repo (fail-closed: darf NICHT geschlossen werden!)
        500: (1, "C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1", 50000),
        # Fremdprozesse mit Prompt-Injection / --help (dürfen NICHT geschlossen werden!)
        600: (1, f'ssh.exe bau-server "python scripts/wache.py 1 --repo {ra}"', 60000),
        601: (1, f'claude.exe "prüfe leitstand.py 1 --repo {ra}"', 60100),
        602: (1, f'C:\\Python313\\python.exe -c "print(\'wache.py 1\')" --repo "{ra}"', 60200),
        603: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1 --help --repo "{ra}"', 60300),
    }


def test_spec_tabs_schliessen_von_aussen_beendet_nur_eigene_spec_wache_und_leitstand(tmp_path: Path) -> None:
    """Von außen aufgerufen werden genau wache 1 + leitstand 1 von repo_a sofort beendet."""
    repo_a = (tmp_path / "repo-a").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    repo_a.mkdir()
    repo_b.mkdir()
    prozesse = _probe_prozesse(repo_a, repo_b)

    sofort: list[int] = []
    verzoegert: list[tuple[tuple[tuple[int, int], ...], int]] = []

    def _beende(pid: int) -> bool:
        sofort.append(pid)
        return True

    def _verzoegert(ziele: Sequence[tuple[int, int]], sek: int) -> bool:
        verzoegert.append((tuple(ziele), sek))
        return True

    erg = pc_fenster.spec_tabs_schliessen(
        repo_a,
        1,
        prozesse=prozesse,
        eigene={9999},  # Aufruf von außen
        beenden=_beende,
        verzoegert_beenden=_verzoegert,
    )

    assert sorted(sofort) == [100, 200]
    assert verzoegert == []
    assert sorted(erg) == [100, 200]


def test_spec_tabs_schliessen_aus_wache_schliesst_leitstand_sofort_und_wache_verzoegert(tmp_path: Path) -> None:
    """Aus wache 1 heraus: leitstand 1 sofort, eigener wache-1-Tab verzögert mit Startzeit."""
    repo_a = (tmp_path / "repo-a").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    repo_a.mkdir()
    repo_b.mkdir()
    prozesse = _probe_prozesse(repo_a, repo_b)

    sofort: list[int] = []
    verzoegert: list[tuple[tuple[tuple[int, int], ...], int]] = []

    def _beende(pid: int) -> bool:
        sofort.append(pid)
        return True

    def _verzoegert(ziele: Sequence[tuple[int, int]], sek: int) -> bool:
        verzoegert.append((tuple(ziele), sek))
        return True

    erg = pc_fenster.spec_tabs_schliessen(
        repo_a,
        1,
        prozesse=prozesse,
        eigene={104, 103, 102, 101, 100},  # spec-schliessen läuft unter wache 1
        beenden=_beende,
        verzoegert_beenden=_verzoegert,
        verzoegerung_s=7,
    )

    assert sofort == [200]
    assert verzoegert == [(((100, 10000),), 7)]
    assert sorted(erg) == [100, 200]


def test_spec_tabs_schliessen_schuetzt_geteilte_shell_mit_fremdem_nebenkind(tmp_path: Path) -> None:
    """Hat der Eltern-pwsh noch ein fremdes Neben-Kind, wird nur wache.py gekillt, nicht der Tab."""
    repo = (tmp_path / "repo-geteilt").resolve()
    repo.mkdir()
    r = str(repo)
    prozesse: dict[int, tuple[int, str, int]] = {
        700: (
            1,
            f"pwsh.exe -NoExit -Command \"Set-Item Env:TO_SPAWN_REPO '{r}' && python 'skripte\\wache.py' 5 --repo '{r}'\"",
            70000,
        ),
        701: (700, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 5 --repo "{r}"', 70010),
        702: (700, "notepad.exe wichtig.txt", 70020),  # fremdes Neben-Kind!
    }
    sofort: list[int] = []

    def _beende(pid: int) -> bool:
        sofort.append(pid)
        return True

    pc_fenster.spec_tabs_schliessen(
        repo,
        5,
        prozesse=prozesse,
        eigene={9999},
        beenden=_beende,
        verzoegert_beenden=lambda *_a: True,
    )
    assert sofort == [701]


def test_cli_spec_schliessen_ruft_pc_fenster_nur_unter_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``cli_befehle._spec_schliessen`` ruft ``pc_fenster.spec_tabs_schliessen`` genau unter Windows."""
    repo = tmp_path / "app"
    repo.mkdir()
    monkeypatch.setattr(config, "repo_wurzel", lambda _r=None: repo)
    monkeypatch.setattr(gh, "repo_aus_origin", lambda _r: "org/app")
    monkeypatch.setattr(config, "lade", lambda _r: {})
    monkeypatch.setattr(config, "braucht_live_vor_schliessen", lambda _k: False)
    monkeypatch.setattr(
        befund,
        "spec_schliessen",
        lambda _r, _g, _s: SimpleNamespace(ok=True, zeilen=("Spec #1 geschlossen",)),
    )
    monkeypatch.setattr(hausmeister, "spec_aufraeumen", lambda *_a, **_k: hausmeister.SpecAufraeumErgebnis())
    monkeypatch.setattr(tmux_aufruf, "spec_session_schliessen", lambda *_a, **_k: ())

    pc_aufrufe: list[tuple[Path, int]] = []

    def _merke_tabs(r: Path, s: int | str) -> tuple[int, ...]:
        pc_aufrufe.append((r, int(s)))
        return ()

    monkeypatch.setattr(pc_fenster, "spec_tabs_schliessen", _merke_tabs)

    args = argparse.Namespace(spec=1, ohne_live=False)

    # Linux → nicht aufgerufen
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: False)
    assert cli_befehle._spec_schliessen(args) == 0
    assert pc_aufrufe == []

    # Windows → aufgerufen
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: True)
    assert cli_befehle._spec_schliessen(args) == 0
    assert pc_aufrufe == [(repo, 1)]

    # Fehler in spec_tabs_schliessen darf spec-schliessen nicht scheitern lassen
    monkeypatch.setattr(
        pc_fenster,
        "spec_tabs_schliessen",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("boom")),
    )
    assert cli_befehle._spec_schliessen(args) == 0


def test_verzoegert_beenden_windows_geht_durch_start_tuer() -> None:
    """Unter Test sperrt die Start-Tür jeden versehentlichen echten PowerShell-Start."""
    with pytest.raises(starter.StartGesperrt):
        pc_fenster._verzoegert_beenden_windows([(12345, 0)], verzoegerung_s=1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-Live-Test für Win32_Process.Create")
def test_verzoegert_beenden_windows_prueft_startzeit_gegen_pid_recycling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Falsche Startzeit schützt fremden Prozess; passende Startzeit beendet Ziel verzögert."""
    monkeypatch.setattr(starter, "unter_test", lambda: False)
    opfer_bleibt = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(25)"])
    opfer_weg = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(25)"])
    try:
        time.sleep(0.5)
        liste = pc_fenster.prozessbaum.prozesse()
        echt_ft = int(liste[opfer_weg.pid][2])
        falsch_ft = int(liste[opfer_bleibt.pid][2]) - 600_000_000  # 60 s daneben → fremde Startzeit!

        ok = pc_fenster._verzoegert_beenden_windows(
            [(opfer_bleibt.pid, falsch_ft), (opfer_weg.pid, echt_ft)],
            verzoegerung_s=1,
        )
        assert ok is True
        # Warten bis verzögerter Helfer gefeuert hat (max. 12 s)
        frist = time.monotonic() + 12.0
        while time.monotonic() < frist and opfer_weg.poll() is None:
            time.sleep(0.3)
        assert opfer_weg.poll() is not None, "Ziel mit passender Startzeit wurde nicht beendet"
        assert opfer_bleibt.poll() is None, "Prozess mit falscher Startzeit darf nicht beendet werden"
    finally:
        for p in (opfer_bleibt, opfer_weg):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
