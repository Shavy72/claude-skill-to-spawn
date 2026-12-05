"""#1019: Plattfremde ``worktree_basis`` ignorieren, einmal warnen und je Plattform konfigurierbar machen.

Befund FLOWBASE-144: Eine am Windows-PC eingecheckte ``.to-spawn/config.json`` mit
``"worktree_basis": "C:/dev/FLOWBASE"`` wurde auf dem Linux-Server unverändert übernommen.
``bau.py`` setzte ``TO_SPAWN_LOG_REPO=C:/dev/FLOWBASE/wt-146``, und das Fenster meldete
endlos „existiert nicht — Laufdatei im Hauptbaum“.

Diese Tests belegen beide Richtungen (Windows-Pfad unter Linux/macOS, POSIX-Pfad unter
Windows), die einmalige Warnung ohne Dauerschleife, den Weg bis ``bau.bau_log_umgebung``
sowie optionale plattformgetrennte Schlüssel (Objekt oder ``worktree_basis_<plattform>``).
"""

from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from skripte import bau
from to_spawn import config, einrichten

TICKET = "146"


def _repo(tmp_path: Path, name: str = "FLOWBASE", konfig: dict[str, object] | None = None) -> Path:
    repo = tmp_path / name
    (repo / ".git").mkdir(parents=True)
    if konfig is not None:
        (repo / ".to-spawn").mkdir(parents=True, exist_ok=True)
        (repo / ".to-spawn" / "config.json").write_text(json.dumps(konfig), encoding="utf-8")
    return repo


@pytest.fixture(autouse=True)
def _saubere_umgebung(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    heim = tmp_path / "heim"
    heim.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    monkeypatch.delenv("BAU_WT_DIR", raising=False)
    monkeypatch.delenv("TO_SPAWN_REPO", raising=False)
    if hasattr(config, "_PLATTFREMD_GEMELDET"):
        monkeypatch.setattr(config, "_PLATTFREMD_GEMELDET", set())


# --- 1. Weg-Tests: plattfremder Pfad unter Linux und Windows ------------------


@pytest.mark.parametrize(
    "fremd_pfad",
    [
        "C:/dev/FLOWBASE",
        r"C:\dev\FLOWBASE",
        "d:/wt/projekt",
        r"\\server\freigabe\wt",
    ],
)
def test_windows_pfad_unter_linux_ignoriert_und_plattform_standard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fremd_pfad: str,
) -> None:
    repo = _repo(tmp_path, "FLOWBASE", {"worktree_basis": fremd_pfad})
    monkeypatch.setattr(sys, "platform", "linux")

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        pfad1 = config.worktree_pfad(TICKET, repo)
        pfad2 = config.worktree_pfad(TICKET, repo)
        pfad3 = config.worktree_pfad("147", repo)

    erwartet = (tmp_path / "heim" / "wt" / "FLOWBASE" / f"wt-{TICKET}").as_posix()
    assert pfad1 == erwartet
    assert pfad2 == erwartet
    assert pfad3 == (tmp_path / "heim" / "wt" / "FLOWBASE" / "wt-147").as_posix()
    # Unter Windows liegt tmp_path selbst unter C:/… — daher gegen die fremden Zielpfade prüfen.
    assert (
        "C:/dev/" not in pfad1
        and "d:/wt/" not in pfad1
        and "freigabe" not in pfad1
        and fremd_pfad.replace("\\", "/") not in pfad1
    )

    # Genau eine Warnung beim Start — keine Dauerschleife bei wiederholten Aufrufen.
    warnungen = [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()]
    assert len(warnungen) == 1, [r.getMessage() for r in warnungen]
    assert repr(fremd_pfad) in warnungen[0].getMessage()


@pytest.mark.parametrize(
    "fremd_pfad",
    [
        "/home/nutzer/wt/FLOWBASE",
        "/tmp/wt/FLOWBASE",
        "/var/bau/wt",
        "/Users/nutzer/wt/FLOWBASE",
    ],
)
def test_posix_pfad_unter_windows_ignoriert_und_plattform_standard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fremd_pfad: str,
) -> None:
    repo = _repo(tmp_path, "FLOWBASE", {"worktree_basis": fremd_pfad})
    monkeypatch.setattr(sys, "platform", "win32")

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        pfad1 = config.worktree_pfad(TICKET, repo)
        pfad2 = config.worktree_pfad(TICKET, repo)

    assert pfad1 == f"C:/dev/wt/FLOWBASE/wt-{TICKET}"
    assert pfad2 == pfad1

    warnungen = [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()]
    assert len(warnungen) == 1, [r.getMessage() for r in warnungen]
    assert repr(fremd_pfad) in warnungen[0].getMessage()


def test_bau_log_umgebung_unter_linux_mit_windows_worktree_basis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Weg-Test wie im Befund FLOWBASE-144: ``bau.bau_log_umgebung`` setzt ``TO_SPAWN_LOG_REPO``
    auf den Linux-Standard statt ``C:/dev/FLOWBASE/wt-146`` und warnt nur einmal."""
    repo = _repo(tmp_path, "FLOWBASE", {"worktree_basis": "C:/dev/FLOWBASE"})
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(bau, "REPO", repo)

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        umg1 = bau.bau_log_umgebung(TICKET, runde=1, start=1000.0, effort="medium")
        umg2 = bau.bau_log_umgebung(TICKET, runde=2, start=2000.0, effort="medium")

    erwartet = str(tmp_path / "heim" / "wt" / "FLOWBASE" / f"wt-{TICKET}")
    assert umg1["TO_SPAWN_LOG_REPO"] == erwartet
    assert umg2["TO_SPAWN_LOG_REPO"] == erwartet
    warnungen = [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()]
    assert len(warnungen) == 1


def test_bau_wt_dir_greift_wenn_worktree_basis_plattfremd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wird eine plattfremde ``worktree_basis`` ignoriert, gilt wie ohne Feld ``BAU_WT_DIR``."""
    repo = _repo(tmp_path, "FLOWBASE", {"worktree_basis": "C:/dev/FLOWBASE"})
    wt_dir = tmp_path / "eigene-wts"
    monkeypatch.setenv("BAU_WT_DIR", str(wt_dir))
    monkeypatch.setattr(sys, "platform", "linux")

    assert config.worktree_pfad(TICKET, repo) == (wt_dir / f"wt-{TICKET}").as_posix()


# --- 2. Gültige eigene und plattformneutrale Pfade bleiben erhalten -----------


def test_eigene_und_tilde_pfade_ohne_warnung_auf_beiden_plattformen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo_win = _repo(tmp_path, "win-repo", {"worktree_basis": "C:/dev/FLOWBASE"})
    repo_lin = _repo(tmp_path, "lin-repo", {"worktree_basis": "/home/nutzer/wt/FLOWBASE"})
    repo_tilde = _repo(tmp_path, "tilde-repo", {"worktree_basis": "~/wt/FLOWBASE"})

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        monkeypatch.setattr(sys, "platform", "win32")
        assert config.worktree_pfad(TICKET, repo_win) == f"C:/dev/FLOWBASE/wt-{TICKET}"
        assert (
            config.worktree_pfad(TICKET, repo_tilde)
            == (tmp_path / "heim" / "wt" / "FLOWBASE" / f"wt-{TICKET}").as_posix()
        )

        monkeypatch.setattr(sys, "platform", "linux")
        assert config.worktree_pfad(TICKET, repo_lin) == f"/home/nutzer/wt/FLOWBASE/wt-{TICKET}"
        assert (
            config.worktree_pfad(TICKET, repo_tilde)
            == (tmp_path / "heim" / "wt" / "FLOWBASE" / f"wt-{TICKET}").as_posix()
        )

    warnungen = [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()]
    assert warnungen == []


# --- 3. Optionale getrennte Schlüssel je Plattform ----------------------------


def test_worktree_basis_als_objekt_je_plattform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = _repo(
        tmp_path,
        "FLOWBASE",
        {
            "worktree_basis": {
                "win32": "C:/dev/FLOWBASE",
                "linux": "/srv/wt/FLOWBASE",
            }
        },
    )

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        monkeypatch.setattr(sys, "platform", "win32")
        assert config.worktree_pfad(TICKET, repo) == f"C:/dev/FLOWBASE/wt-{TICKET}"

        monkeypatch.setattr(sys, "platform", "linux")
        assert config.worktree_pfad(TICKET, repo) == f"/srv/wt/FLOWBASE/wt-{TICKET}"

        monkeypatch.setattr(sys, "platform", "darwin")
        assert config.worktree_pfad(TICKET, repo) == (tmp_path / "heim" / "wt" / "FLOWBASE" / f"wt-{TICKET}").as_posix()

    assert [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()] == []


def test_worktree_basis_getrennte_schluessel_je_plattform(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = _repo(
        tmp_path,
        "FLOWBASE",
        {
            "worktree_basis": "C:/dev/FLOWBASE",
            "worktree_basis_linux": "/srv/wt/FLOWBASE",
            "worktree_basis_darwin": "~/wt/mac-flowbase",
        },
    )

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        monkeypatch.setattr(sys, "platform", "win32")
        assert config.worktree_pfad(TICKET, repo) == f"C:/dev/FLOWBASE/wt-{TICKET}"

        monkeypatch.setattr(sys, "platform", "linux")
        assert config.worktree_pfad(TICKET, repo) == f"/srv/wt/FLOWBASE/wt-{TICKET}"

        monkeypatch.setattr(sys, "platform", "darwin")
        assert (
            config.worktree_pfad(TICKET, repo)
            == (tmp_path / "heim" / "wt" / "mac-flowbase" / f"wt-{TICKET}").as_posix()
        )

    # Linux nutzt worktree_basis_linux und warnt nicht über das Windows-Fallback.
    assert [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()] == []


def test_worktree_basis_windows_alias_schluessel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(
        tmp_path,
        "FLOWBASE",
        {
            "worktree_basis_windows": "D:/work/FLOWBASE",
            "worktree_basis_linux": "/srv/wt/FLOWBASE",
        },
    )
    monkeypatch.setattr(sys, "platform", "win32")
    assert config.worktree_pfad(TICKET, repo) == f"D:/work/FLOWBASE/wt-{TICKET}"


def test_plattfremder_wert_in_plattform_schluessel_wird_ebenfalls_ignoriert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = _repo(tmp_path, "FLOWBASE", {"worktree_basis": {"linux": "C:/dev/FALSCH"}})
    monkeypatch.setattr(sys, "platform", "linux")

    with caplog.at_level(logging.WARNING, logger="to_spawn.config"):
        pfad = config.worktree_pfad(TICKET, repo)

    assert pfad == (tmp_path / "heim" / "wt" / "FLOWBASE" / f"wt-{TICKET}").as_posix()
    warnungen = [r for r in caplog.records if r.levelno == logging.WARNING and "worktree_basis" in r.getMessage()]
    assert len(warnungen) == 1


# --- 4. Maschinen-Liste und Einrichter übernehmen keinen plattfremden Pfad ----


def test_maschine_eintragen_ignoriert_plattfremde_worktree_basis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "FLOWBASE"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "remote", "add", "origin", "https://github.com/org/flowbase.git"], check=True
    )
    (repo / ".to-spawn").mkdir()
    (repo / ".to-spawn" / "config.json").write_text(json.dumps({"worktree_basis": "C:/dev/FLOWBASE"}), encoding="utf-8")

    maschine_datei = tmp_path / "maschine.json"
    monkeypatch.setenv("TO_SPAWN_MASCHINE", str(maschine_datei))
    monkeypatch.setattr(sys, "platform", "linux")

    eintrag = config.maschine_eintragen(repo)
    assert eintrag["worktree_basis"] == ""


def test_einrichten_prueft_objekt_worktree_basis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(
        tmp_path,
        "FLOWBASE",
        {"worktree_basis": {"win32": "C:/dev/FLOWBASE", "linux": "~/wt/FLOWBASE"}},
    )
    monkeypatch.setattr(sys, "platform", "linux")
    ort = einrichten.Ort(wurzel=repo, ausgabe=io.StringIO())
    status, text = einrichten._pruefe_worktree_basis(ort)
    assert status == einrichten.DA
    assert text == "~/wt/FLOWBASE"
