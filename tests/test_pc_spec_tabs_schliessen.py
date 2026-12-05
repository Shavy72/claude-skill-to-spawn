"""Tests für ``pc_fenster.spec_tabs_schliessen`` sowie Einbindung in ``cli_befehle`` und ``capo``.

Prüft das Windows-Gegenstück zu ``tmux_aufruf.spec_session_schliessen`` (L6, M6):
- Schließt ``wache <S>``- und ``leitstand <S> sitzung``-Tabs desselben Repos (sofort von außen,
  verzögert bei Aufruf aus dem eigenen ``wache <S>``-Tab mit strikter FILETIME-Startzeit-Prüfung).
- Multi-Repo-fail-closed: fremde Repos, unbekannte Repos, andere Specs, geteilte Shells,
  Nicht-Tab-Unterbefehle und Prompt-Injection-Prozesse bleiben unangetastet.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest

from to_spawn import befund, capo, cli_befehle, config, gh, hausmeister, pc_fenster, prozessbaum, starter, tmux_aufruf


def _merker(ziel: list[int]) -> Callable[[int], bool]:
    def _fn(pid: int) -> bool:
        ziel.append(pid)
        return True

    return _fn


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
        # Eigenes Repo: leitstand 1 sitzung (pwsh → python → claude)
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
        # Fremdprozesse mit Prompt-Injection / Nicht-Tab-Aufrufen (dürfen NICHT geschlossen werden!)
        600: (1, f'ssh.exe bau-server "python scripts/wache.py 1 --repo {ra}"', 60000),
        601: (1, f'claude.exe "prüfe leitstand.py 1 sitzung --repo {ra}"', 60100),
        602: (1, f'C:\\Python313\\python.exe -c "print(\'wache.py 1\')" --repo "{ra}"', 60200),
        603: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1 --help --repo "{ra}"', 60300),
        604: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1 --dry-run --repo "{ra}"', 60400),
        605: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1 --print-prompt --repo "{ra}"', 60500),
        606: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1 --abloesen h.md --repo "{ra}"', 60600),
        607: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\leitstand.py 1 vorbereiten --repo "{ra}"', 60700),
        608: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\leitstand.py 1 sitzung --probe --repo "{ra}"', 60800),
        609: (1, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 1-alt --repo "{ra}"', 60900),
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
    """Hat der Eltern-pwsh noch ein fremdes Neben-Kind (auch mit 'conhost.exe' im Argument), bleibt der Tab heil."""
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
        702: (700, "notepad.exe conhost.exe.log", 70020),  # fremdes Neben-Kind mit irreführendem Argument!
        703: (700, r"\??\C:\WINDOWS\system32\conhost.exe 0x4", 70030),  # echtes Konsolen-Beiwerk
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

    # Auch cmd.exe /k darf als Shell-Wrapper nicht direkt beendet werden, wenn ein fremdes Neben-Kind läuft (R2 H1)
    prozesse_cmd: dict[int, tuple[int, str, int]] = {
        710: (1, f'cmd.exe /k python C:\\skill\\skripte\\wache.py 5 --repo "{r}"', 71000),
        711: (710, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py 5 --repo "{r}"', 71010),
        712: (710, "notepad.exe wichtig.txt", 71020),
    }
    sofort_cmd: list[int] = []
    pc_fenster.spec_tabs_schliessen(
        repo,
        5,
        prozesse=prozesse_cmd,
        eigene={9999},
        beenden=_merker(sofort_cmd),
        verzoegert_beenden=lambda *_a: True,
    )
    assert sofort_cmd == [711]


def test_spec_tabs_schliessen_token_parser_repo_vor_spec_und_ohne_slash(tmp_path: Path) -> None:
    """Option ``--repo`` vor ``<S>``, pfadloser Aufruf und böswilliger ``--repo``-Wert werden exakt geparst (H2)."""
    repo_a = (tmp_path / "repo-a").resolve()
    repo_falle = (tmp_path / "wache.py 1").resolve()
    repo_a.mkdir()
    repo_falle.mkdir()
    ra = str(repo_a)
    rf = str(repo_falle)
    prozesse: dict[int, tuple[int, str, int]] = {
        # --repo vor Spec #3 + pfadloses wache.py
        800: (
            1,
            f"pwsh.exe -NoExit -Command \"python wache.py --repo '{ra}' 3\"",
            80000,
        ),
        801: (800, f'C:\\Python313\\python.exe wache.py --repo "{ra}" 3', 80010),
        # Böswilliger --repo-Pfad enthält "wache.py 1", echte Spec ist aber #2 → darf Spec #1 NICHT treffen!
        810: (
            1,
            f"pwsh.exe -NoExit -Command \"python 'C:\\skill\\skripte\\wache.py' --repo '{rf}' 2\"",
            81000,
        ),
        811: (810, f'C:\\Python313\\python.exe C:\\skill\\skripte\\wache.py --repo "{rf}" 2', 81010),
    }

    sofort_3: list[int] = []
    pc_fenster.spec_tabs_schliessen(
        repo_a,
        3,
        prozesse=prozesse,
        eigene={9999},
        beenden=_merker(sofort_3),
        verzoegert_beenden=lambda *_a: True,
    )
    assert sofort_3 == [800]

    sofort_1: list[int] = []
    pc_fenster.spec_tabs_schliessen(
        repo_falle,
        1,
        prozesse=prozesse,
        eigene={9999},
        beenden=_merker(sofort_1),
        verzoegert_beenden=lambda *_a: True,
    )
    assert sofort_1 == []

    sofort_2: list[int] = []
    pc_fenster.spec_tabs_schliessen(
        repo_falle,
        2,
        prozesse=prozesse,
        eigene={9999},
        beenden=_merker(sofort_2),
        verzoegert_beenden=lambda *_a: True,
    )
    assert sofort_2 == [810]


def test_spec_tabs_schliessen_windows_pfade_auch_unter_linux_und_pid_recycling() -> None:
    """Windows-Pfadschreibweisen inkl. ``\\\\?\\`` und PID-Recycling in der Vorfahren-Kette greifen sauber (H3, H4)."""
    prozesse: dict[int, tuple[int, str, int]] = {
        # Später gestarteter Prozess (Start 50000) übernahm alte Eltern-PID 900 eines früheren Prozesses 901 (Start 10000)
        900: (1, r'C:\Python313\python.exe C:\skill\skripte\wache.py 4 --repo "C:\dev\Mein Repo"', 50000),
        901: (900, r'C:\Python313\python.exe C:\skill\skripte\wache.py 4 --repo "C:\dev\Mein Repo"', 10000),
    }
    sofort: list[int] = []
    erg = pc_fenster.spec_tabs_schliessen(
        Path(r"\\?\C:\DEV\MEIN REPO"),
        4,
        prozesse=prozesse,
        eigene={9999},
        beenden=_merker(sofort),
        verzoegert_beenden=lambda *_a: True,
    )
    # 901 darf wegen eltern_start (50000) > kind_start (10000) NICHT als Kind von 900 verworfen werden!
    assert sorted(sofort) == [900, 901]
    assert sorted(erg) == [900, 901]


def test_spec_tabs_schliessen_teilfehler_meldet_nur_erfolgreiche(tmp_path: Path) -> None:
    """Scheitert ``beenden`` oder ``verzoegert_beenden``, fehlen fehlgeschlagene PIDs im Rückgabewert."""
    repo = (tmp_path / "repo-teil").resolve()
    repo.mkdir()
    prozesse = _probe_prozesse(repo, tmp_path / "anderes")
    erg = pc_fenster.spec_tabs_schliessen(
        repo,
        1,
        prozesse=prozesse,
        eigene={104, 103, 102, 101, 100},
        beenden=lambda _pid: False,
        verzoegert_beenden=lambda *_a: False,
    )
    assert erg == ()


def test_cli_spec_schliessen_und_capo_rufen_pc_fenster_nur_unter_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sowohl ``cli_befehle._spec_schliessen`` als auch ``capo._spec_fenster_wegraeumen`` schließen PC-Tabs (H5, N3)."""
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

    # Linux → weder CLI noch capo ruft PC-Tabs
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: False)
    assert cli_befehle._spec_schliessen(args) == 0
    capo._spec_fenster_wegraeumen(repo, 1)
    assert pc_aufrufe == []

    # Windows → beide Pfade rufen PC-Tabs (capo auch dann, wenn tmux auf PC fehlschlägt)
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: True)
    assert cli_befehle._spec_schliessen(args) == 0
    monkeypatch.setattr(
        tmux_aufruf,
        "spec_session_schliessen",
        lambda *_a, **_k: (_ for _ in ()).throw(tmux_aufruf.TmuxFehler("kill-session", "kein tmux")),
    )
    capo._spec_fenster_wegraeumen(repo, 1)
    assert pc_aufrufe == [(repo, 1), (repo, 1)]

    # OSError in spec_tabs_schliessen darf weder CLI noch capo abbrechen
    monkeypatch.setattr(
        pc_fenster,
        "spec_tabs_schliessen",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("boom")),
    )
    monkeypatch.setattr(tmux_aufruf, "spec_session_schliessen", lambda *_a, **_k: ())
    assert cli_befehle._spec_schliessen(args) == 0
    capo._spec_fenster_wegraeumen(repo, 1)

    # StartGesperrt muss durchschlagen (Start-Tür-Vertrag, N3)
    monkeypatch.setattr(
        pc_fenster,
        "spec_tabs_schliessen",
        lambda *_a, **_k: (_ for _ in ()).throw(starter.StartGesperrt("gesperrt")),
    )
    with pytest.raises(starter.StartGesperrt):
        cli_befehle._spec_schliessen(args)
    with pytest.raises(starter.StartGesperrt):
        capo._spec_fenster_wegraeumen(repo, 1)


def test_verzoegert_beenden_windows_fail_closed_und_start_tuer() -> None:
    """Ohne gültige Startzeit (ft <= 0) fail-closed False; mit Startzeit greift die Start-Tür unter Test."""
    assert pc_fenster._verzoegert_beenden_windows([(12345, 0)], verzoegerung_s=1) is False
    with pytest.raises(starter.StartGesperrt):
        pc_fenster._verzoegert_beenden_windows([(12345, 134409260466932485)], verzoegerung_s=1)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-Live-Test für Win32_Process.Create")
def test_verzoegert_beenden_windows_prueft_startzeit_ein_ziel_und_mehrere(monkeypatch: pytest.MonkeyPatch) -> None:
    """1-Ziel-Normalfall (kein PowerShell-Array-Unrolling, H1) und PID-Recycling-Schutz live prüfen."""
    monkeypatch.setattr(starter, "unter_test", lambda: False)
    opfer_bleibt = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        **prozessbaum.ohne_fenster(),
    )
    opfer_weg = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        **prozessbaum.ohne_fenster(),
    )
    try:
        time.sleep(0.5)
        liste = pc_fenster.prozessbaum.prozesse()
        echt_ft = int(liste[opfer_weg.pid][2])
        falsch_ft = int(liste[opfer_bleibt.pid][2]) - 600_000_000  # 60 s daneben → fremde Startzeit!

        # 1) Einzel-Ziel mit falscher FILETIME → darf NICHT beendet werden (H1!)
        assert pc_fenster._verzoegert_beenden_windows([(opfer_bleibt.pid, falsch_ft)], verzoegerung_s=1) is True
        # 2) Einzel-Ziel mit passender FILETIME → MUSS verzögert beendet werden (H1!)
        assert pc_fenster._verzoegert_beenden_windows([(opfer_weg.pid, echt_ft)], verzoegerung_s=1) is True

        frist = time.monotonic() + 12.0
        while time.monotonic() < frist and opfer_weg.poll() is None:
            time.sleep(0.3)
        assert opfer_weg.poll() is not None, "Einzel-Ziel mit passender Startzeit wurde nicht beendet"
        time.sleep(1.5)
        assert opfer_bleibt.poll() is None, "Einzel-Ziel mit falscher Startzeit darf nicht beendet werden"
    finally:
        for p in (opfer_bleibt, opfer_weg):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)
