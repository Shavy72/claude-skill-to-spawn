"""Tests für Windows-Worktree-Basis (keine Selbst-Kollision im Hauptrepo) und entkoppeltes ausrollen.py.

Belegt zwei Live-Funde aus Windows-Probe-Lauf 11C:
1. ``config.worktree_basis_vorgabe`` nutzt unter Windows ``C:/dev/wt/<Repo>`` (symmetrisch zu Linux
   ``~/wt/<Repo>``), weicht bei Kollision mit dem Repo selbst aus, und ``_worktree_basis_mit_quelle``
   fängt auch Alt-Fehlkonfigurationen ab, bei denen ``worktree_basis == Hauptrepo`` ist.
2. ``hausmeister._allgemeine_wt_wurzeln`` schützt ``C:/dev/wt`` als allgemeine Wurzel.
3. ``probe/gemeinsam/skripte/ausrollen.py`` startet den Hintergrund-Server unter Windows außerhalb
   eines ``sitzungsjob.gebunden(...)``-Jobs, sodass er Session-Ende und PC-Weckrufe überlebt und
   HTTP 200 liefert, bis ``--aufraeumen`` ihn restlos beendet.
"""

from __future__ import annotations

import json
import os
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


# --- 1. Worktree-Basis: nie im Hauptrepo -----------------------------------------


def test_windows_worktree_basis_vorgabe_liegt_unter_c_dev_wt_und_nie_im_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repo unter C:/dev/<name> bekommt C:/dev/wt/<name>, nie das Hauptrepo selbst."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("BAU_WT_DIR", raising=False)
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)

    repo = Path("C:/dev/mein-app-repo")
    vorgabe = config.worktree_basis_vorgabe(repo)
    assert vorgabe == "C:/dev/wt/mein-app-repo"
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


def test_explizite_worktree_basis_gleich_hauptrepo_weicht_aus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Alt-Fehlkonfig ``worktree_basis == Hauptrepo`` (wie C:/dev/ft-inbox) wird abgefangen."""
    repo = tmp_path / "ft-inbox"
    (repo / ".git").mkdir(parents=True)
    (repo / ".to-spawn").mkdir(parents=True)
    (repo / ".to-spawn" / "config.json").write_text(
        json.dumps({"worktree_basis": repo.as_posix()}),
        encoding="utf-8",
    )
    monkeypatch.delenv("BAU_WT_DIR", raising=False)
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)

    basis = config.worktree_basis(repo)
    assert basis.resolve() != repo.resolve()
    pfad = config.worktree_pfad(5, repo)
    assert not pfad.startswith(repo.resolve().as_posix() + "/wt-5")
    assert pfad.endswith("/ft-inbox/wt-5")


def test_hausmeister_schuetzt_c_dev_wt_als_allgemeine_wurzel() -> None:
    """``C:/dev/wt`` darf beim Entfernen leerer Repo-Basis-Ordner nie gelöscht werden."""
    wurzeln = hausmeister._allgemeine_wt_wurzeln(None)
    ziel = (
        hausmeister._pfad_schluessel(Path("C:/dev/wt").resolve())
        if os.name == "nt"
        else hausmeister._pfad_schluessel(Path("C:/dev/wt"))
    )
    assert ziel in wurzeln


# --- 2. ausrollen.py überlebt Windows-sitzungsjob (KILL_ON_JOB_CLOSE) ------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-Job-Object-Test")
def test_ausrollen_staging_ueberlebt_sitzungsjob_unter_windows(tmp_path: Path) -> None:
    """Staging-Server aus ``ausrollen.py`` überlebt ``sitzungsjob.gebunden(...)`` und wird sauber abgeräumt."""
    import shutil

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
        # Starte ausrollen.py staging INNERHALB eines echten Windows-sitzungsjobs (KILL_ON_JOB_CLOSE)
        proc = subprocess.Popen(
            [sys.executable, str(ausrollen_skript), "staging"],
            cwd=probe,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        with sitzungsjob.gebunden(proc):
            out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, f"ausrollen staging fehlgeschlagen: {out}\n{err}"

        # Job ist jetzt GESCHLOSSEN! Staging-Server muss trotzdem weiter HTTP 200 liefern!
        with urllib.request.urlopen(f"http://127.0.0.1:{port_stg}/", timeout=5) as resp:
            assert resp.status == 200
            assert "(staging)" in resp.read().decode("utf-8")
        with urllib.request.urlopen(f"http://127.0.0.1:{port_stg}/version", timeout=5) as resp:
            assert resp.status == 200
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
