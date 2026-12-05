r"""Tests für Windows-Worktree-Basis (keine Selbst-Kollision im Hauptrepo) und entkoppeltes ausrollen.py.

Belegt Live-Funde aus Windows-Probe-Lauf 11C sowie Review-Härtungen H1–H3 und N1–N5:
1. ``config.worktree_basis_vorgabe`` nutzt unter Windows ``C:/dev/wt/<Repo>`` (symmetrisch zu Linux
   ``~/wt/<Repo>``), funktioniert auch unter simuliertem ``win32`` auf Linux (H1), liefert aus
   Hauptrepo und Worktree identische Pfade (H2) und weicht bei Selbst-Kollision aus.
2. ``_worktree_basis_mit_quelle`` fängt sowohl ``worktree_basis == Hauptrepo`` als auch Unterordner
   im Hauptrepo ab, warnt nur einmal (N4) und fällt sauber erst auf ``BAU_WT_DIR``, dann auf die
   Vorgabe zurück (H3).
3. ``_pfad_vergleich`` / ``_ist_gleich_oder_darin`` behandeln ``C:/``, ``\\?\C:\…`` und UNC-Pfade (N1).
4. ``hausmeister._allgemeine_wt_wurzeln`` schützt ``C:/dev/wt`` und ``C:/dev/wt-ausweich`` (N3).
5. ``probe/gemeinsam/skripte/ausrollen.py`` startet den Hintergrund-Server unter Windows außerhalb
   eines aktiven ``sitzungsjob.gebunden(...)``-Jobs, schreibt ``server.log`` und wird sauber abgeräumt.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from to_spawn import config, hausmeister, sitzungsjob

WURZEL = Path(__file__).resolve().parents[1]


def _freier_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# --- 1. Worktree-Basis: nie im Hauptrepo (H1, H2, H3, N1, N3, N4) ----------------


def test_windows_worktree_basis_vorgabe_liegt_unter_c_dev_wt_auch_aus_git_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repo unter C:/dev/<name> bekommt C:/dev/wt/<name> — auch wenn cwd ein fremdes Git-Repo ist (H1)."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("BAU_WT_DIR", raising=False)
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)
    # Simuliere POSIX-cwd in einem Git-Repo (wie in der Linux-CI!)
    monkeypatch.chdir(WURZEL)

    repo = Path("C:/dev/mein-app-repo")
    assert config.worktree_basis_vorgabe(repo) == "C:/dev/wt/mein-app-repo"
    assert config.worktree_pfad(2, repo) == "C:/dev/wt/mein-app-repo/wt-2"

    # Selbst wenn ein Repo direkt in C:/dev/wt/<name> läge, weicht die Vorgabe aus
    repo_in_wt = Path("C:/dev/wt/sonder-repo")
    assert config.worktree_basis_vorgabe(repo_in_wt) == "C:/dev/wt-ausweich/sonder-repo"

    # Linux bleibt symmetrisch ~/wt/<name> und weicht bei Repo in ~/wt/<name> ebenfalls aus
    heim = tmp_path / "heim"
    heim.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    monkeypatch.setattr(sys, "platform", "linux")
    linux_repo = heim / "wt" / "linux-sonder"
    linux_repo.mkdir(parents=True)
    assert config.worktree_basis_vorgabe(linux_repo) == "~/wt-ausweich/linux-sonder"


def test_worktree_aufruf_ergibt_identische_basis_wie_hauptrepo_h2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Aufruf aus verknüpftem Worktree ``wt-7`` und aus Hauptrepo liefern dieselbe Basis (H2)."""
    heim = tmp_path / "heim"
    heim.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    monkeypatch.delenv("BAU_WT_DIR", raising=False)
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)
    monkeypatch.setattr(sys, "platform", "linux")

    # Fall A: Repo liegt selbst in ~/wt/sonder (Ausweichpfad muss auch aus wt-7 identisch sein!)
    haupt = heim / "wt" / "sonder"
    (haupt / ".git" / "worktrees" / "wt-7").mkdir(parents=True)
    wt7 = heim / "wt-ausweich" / "sonder" / "wt-7"
    wt7.mkdir(parents=True)
    (wt7 / ".git").write_text(f"gitdir: {(haupt / '.git' / 'worktrees' / 'wt-7').as_posix()}\n", encoding="utf-8")

    assert config.worktree_basis_vorgabe(haupt) == "~/wt-ausweich/sonder"
    assert config.worktree_basis_vorgabe(wt7) == "~/wt-ausweich/sonder"
    assert config.worktree_pfad(9, haupt) == config.worktree_pfad(9, wt7)

    # Fall B: Eingecheckte Fehlkonfig worktree_basis == Hauptrepo (plattformneutral ~/wt/sonder) wirkt auch aus wt-7!
    (haupt / ".to-spawn").mkdir(exist_ok=True)
    (wt7 / ".to-spawn").mkdir(exist_ok=True)
    konfig = json.dumps({"worktree_basis": "~/wt/sonder"})
    (haupt / ".to-spawn" / "config.json").write_text(konfig, encoding="utf-8")
    (wt7 / ".to-spawn" / "config.json").write_text(konfig, encoding="utf-8")
    assert config.worktree_pfad(9, haupt) == config.worktree_pfad(9, wt7)
    assert config.worktree_pfad(9, wt7).endswith("/wt-ausweich/sonder/wt-9")
    assert not config.worktree_pfad(9, wt7).startswith(haupt.resolve().as_posix() + "/")


def test_explizite_worktree_basis_im_hauptrepo_oder_unterordner_faellt_auf_bau_wt_dir_und_warnt_einmal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Fehlkonfig == Hauptrepo oder Unterordner fällt erst auf BAU_WT_DIR, sonst Vorgabe, warnt einmal (H3, N4)."""
    monkeypatch.setattr(config, "_KOLLISION_GEMELDET", set())
    repo = tmp_path / "ft-inbox"
    (repo / ".git").mkdir(parents=True)
    (repo / ".to-spawn").mkdir(parents=True)
    unterordner = repo / "intern" / "wts"
    (repo / ".to-spawn" / "config.json").write_text(
        json.dumps({"worktree_basis": unterordner.as_posix()}),
        encoding="utf-8",
    )
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)

    # 1) Mit BAU_WT_DIR greift BAU_WT_DIR vor der Plattform-Vorgabe (H3)
    bau_dir = tmp_path / "ext-wts"
    monkeypatch.setenv("BAU_WT_DIR", bau_dir.as_posix())
    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        pfad_mit_env = config.worktree_pfad(5, repo)
        pfad_mit_env_2 = config.worktree_pfad(6, repo)
    assert pfad_mit_env == f"{bau_dir.as_posix()}/wt-5"
    assert pfad_mit_env_2 == f"{bau_dir.as_posix()}/wt-6"
    assert sum(1 for r in caplog.records if "liegt im Hauptrepo" in r.message) == 1

    # 2) Ohne BAU_WT_DIR greift die Plattform-Vorgabe außerhalb des Repos
    monkeypatch.delenv("BAU_WT_DIR", raising=False)
    pfad_ohne_env = config.worktree_pfad(5, repo)
    assert not pfad_ohne_env.startswith(repo.resolve().as_posix() + "/")
    assert pfad_ohne_env.endswith("/ft-inbox/wt-5")


def test_pfad_vergleich_und_ist_gleich_oder_darin_randfaelle_n1() -> None:
    """Laufwerks-Wurzel C:/ (inkl. PosixPath 'C:'), Extended-Length \\\\?\\C:\\… und UNC-Pfade (N1, N2)."""
    assert config._ist_gleich_oder_darin(Path("C:/dev/wt/foo"), Path("C:/")) is True
    assert (
        config._pfad_vergleich(Path("C:")) == "c:/" if os.name != "nt" else config._pfad_vergleich(Path("C:/")) == "c:/"
    )
    assert config._ist_gleich_oder_darin(Path(r"\\?\C:\dev\app\sub"), Path("C:/dev/app")) is True
    assert config._ist_gleich_oder_darin(Path(r"\\?\UNC\server\share\repo\sub"), Path(r"\\server\share\repo")) is True
    assert config._ist_gleich_oder_darin(Path(r"\\server\share\repo\sub"), Path(r"\\server\share\repo")) is True
    assert config._ist_gleich_oder_darin(Path(r"\\server\share\repo2"), Path(r"\\server\share\repo")) is False


def test_hausmeister_schuetzt_c_dev_wt_und_ausweich_als_allgemeine_wurzeln(tmp_path: Path) -> None:
    """``C:/dev/wt``, ``C:/dev/wt-ausweich`` und ``heim/wt-ausweich`` sind geschützte Wurzeln (N3)."""
    wurzeln = hausmeister._allgemeine_wt_wurzeln(tmp_path)
    for pfad in (Path("C:/dev/wt"), Path("C:/dev/wt-ausweich"), tmp_path / "wt-ausweich"):
        schluessel = (
            hausmeister._pfad_schluessel(pfad.resolve()) if os.name == "nt" else hausmeister._pfad_schluessel(pfad)
        )
        assert schluessel in wurzeln


# --- 2. ausrollen.py überlebt Windows-sitzungsjob (KILL_ON_JOB_CLOSE) ------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-Job-Object-Test")
def test_ausrollen_staging_ueberlebt_sitzungsjob_unter_windows(tmp_path: Path) -> None:
    """Staging-Server aus ``ausrollen.py`` überlebt aktiven ``sitzungsjob`` und schreibt ``server.log``."""
    probe = tmp_path / "probe-job"
    shutil.copytree(WURZEL / "probe" / "gemeinsam", probe)
    shutil.copytree(WURZEL / "probe" / "mit-staging", probe, dirs_exist_ok=True)
    port_app = _freier_port()
    port_stg = _freier_port()
    port_live = _freier_port()
    (probe / "ports.json").write_text(
        json.dumps({"app": port_app, "staging": port_stg, "live": port_live}),
        encoding="utf-8",
    )

    ausrollen_skript = probe / "skripte" / "ausrollen.py"
    try:
        proc = subprocess.Popen(
            [sys.executable, str(ausrollen_skript), "staging"],
            cwd=probe,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with sitzungsjob.gebunden(proc) as job:
            assert job.aktiv is True, "Windows-Job-Object muss für echten KILL_ON_JOB_CLOSE-Beweis aktiv sein"
            out, err = proc.communicate(timeout=45)
        assert proc.returncode == 0, f"ausrollen staging fehlgeschlagen: {out}\n{err}"

        # Job ist jetzt GESCHLOSSEN! Staging-Server muss trotzdem weiter HTTP 200 liefern + server.log da!
        with urllib.request.urlopen(f"http://127.0.0.1:{port_stg}/", timeout=5) as resp:
            assert resp.status == 200
            assert "(staging)" in resp.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{port_stg}/version", timeout=5) as resp:
            assert resp.status == 200
        assert (probe / "staging" / "server.log").is_file()
    finally:
        auf = subprocess.run(
            [sys.executable, str(ausrollen_skript), "staging", "--aufraeumen"],
            cwd=probe,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        assert auf.returncode == 0, f"ausrollen --aufraeumen fehlgeschlagen: {auf.stdout}\n{auf.stderr}"
    assert not (probe / "staging").exists()
