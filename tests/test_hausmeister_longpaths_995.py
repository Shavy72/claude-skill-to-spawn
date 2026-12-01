"""Hausmeister #995: Windows-Langpfade (> 260 Zeichen, ``WinError 206``) beim Aufräumen.

Prüft:
- Extended-Length-Pfad-Hilfsfunktionen (:func:`hausmeister_windows.langpfad_text`,
  :func:`hausmeister_windows.langpfad`) für Laufwerks-, UNC-, bereits präfigierte und POSIX-Pfade.
- Langpfad-sicheres rekursives Löschen (:func:`hausmeister.rmtree_sicher`) auch bei
  Pfaden > 260 Zeichen und Schreibschutz.
- ``git -c core.longpaths=true`` bei Windows-Git-Aufrufen im Hausmeister sowie sauberer
  Rückfall (``rmtree_sicher`` + ``git worktree prune``), wenn ``git worktree remove`` unter
  Windows an langen Pfaden (``WinError 206``) scheitert — in :func:`hausmeister.aufraeumen`
  und :func:`hausmeister.spec_aufraeumen`.
- Linux-Verhalten bleibt unverändert.
"""

# ruff: noqa: F811 — ``welt`` und ``win`` kommen als Fixtures aus #1368/#1373.
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path, PureWindowsPath

import pytest
from test_hausmeister_1368 import Welt, git, welt  # noqa: F401
from test_hausmeister_1373_windows import win  # noqa: F401

from to_spawn import aufpasser, hausmeister, hausmeister_windows


def _langen_unterpfad_anlegen(basis: Path, *, schreibschutz: bool = False) -> Path:
    """Erzeugt verschachtelte Ordner + Datei unter ``basis`` mit Gesamtpfad > 280 Zeichen."""
    aktuell = basis / "node_modules"
    segment = "sehr_langes_paket_segment_995_xxxxxxxx"
    while len(str(aktuell)) < 275:
        aktuell = aktuell / segment
    datei = aktuell / "tiefe_datei_995.txt"
    ziel_ordner = hausmeister_windows.langpfad(aktuell)
    ziel_datei = hausmeister_windows.langpfad(datei)
    os.makedirs(ziel_ordner, exist_ok=True)
    with open(ziel_datei, "w", encoding="utf-8") as fh:
        fh.write("langpfad-inhalt\n")
    if schreibschutz:
        os.chmod(ziel_datei, stat.S_IREAD)
    assert len(str(datei)) > 260, f"Pfad muss > 260 Zeichen sein, ist {len(str(datei))}"
    return datei


# --- Unit-Tests: Extended-Length-Pfade ------------------------------------------


@pytest.mark.parametrize(
    ("eingabe", "erwartet"),
    [
        (r"C:\dev\wt-19\a\b", r"\\?\C:\dev\wt-19\a\b"),
        ("C:/dev/wt-19/a/../b", r"\\?\C:\dev\wt-19\b"),
        (r"\\server\freigabe\wt-19\datei.txt", r"\\?\UNC\server\freigabe\wt-19\datei.txt"),
        ("//server/freigabe/wt-19/datei.txt", r"\\?\UNC\server\freigabe\wt-19\datei.txt"),
        (r"\\?\C:\dev\wt-19", r"\\?\C:\dev\wt-19"),
        (r"\\?\UNC\server\freigabe\wt-19", r"\\?\UNC\server\freigabe\wt-19"),
        (r"\\.\pipe\test", r"\\.\pipe\test"),
        ("/tmp/wt-19/a/b", "/tmp/wt-19/a/b"),
    ],
)
def test_langpfad_text_wandelt_windows_und_unc_pfade(eingabe: str, erwartet: str) -> None:
    assert hausmeister_windows.langpfad_text(eingabe) == erwartet


def test_langpfad_respektiert_plattform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hausmeister_windows.os, "name", "posix")
    assert hausmeister_windows.langpfad(r"C:\dev\wt-19") == r"C:\dev\wt-19"

    monkeypatch.setattr(hausmeister_windows.os, "name", "nt")
    assert hausmeister_windows.langpfad(r"C:\dev\wt-19") == r"\\?\C:\dev\wt-19"


def test_langpfad_text_laesst_posix_pfad_auch_unter_windows_unveraendert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unter Windows (Python 3.13: ``ntpath.isabs('/tmp/...')`` ist ``False``) darf ein
    POSIX-Pfad wie ``/tmp/wt-19/a/b`` nicht über ``os.path.abspath`` umgeschrieben werden (#995)."""
    monkeypatch.setattr(hausmeister_windows.os, "name", "nt")
    monkeypatch.setattr(
        hausmeister_windows.os.path,
        "abspath",
        lambda p: r"C:\tmp\wt-19\a\b" if p == r"\tmp\wt-19\a\b" else p,
    )
    assert hausmeister_windows.langpfad_text("/tmp/wt-19/a/b") == "/tmp/wt-19/a/b"
    assert (
        hausmeister_windows.langpfad_text("//server/freigabe/wt-19/datei.txt")
        == r"\\?\UNC\server\freigabe\wt-19\datei.txt"
    )


def test_pfad_schluessel_ignoriert_extended_length_praefix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_pfad_schluessel`` liefert mit und ohne ``\\\\?\\``/``\\\\?\\UNC\\`` denselben
    Vergleichs-Schlüssel (#995, #981)."""

    class _RohPfad:
        def __init__(self, text: str) -> None:
            self._text = text

        def resolve(self) -> _RohPfad:
            return self

        def __str__(self) -> str:
            return self._text

    assert hausmeister._pfad_schluessel(Path(hausmeister_windows.langpfad(tmp_path))) == hausmeister._pfad_schluessel(
        tmp_path
    )

    monkeypatch.setattr(os.path, "normcase", lambda s: s.replace("/", "\\").lower())
    assert hausmeister._pfad_schluessel(_RohPfad(r"\\?\C:\Dev\WT-995")) == hausmeister._pfad_schluessel(  # type: ignore[arg-type]
        _RohPfad(r"C:\dev\wt-995")
    )
    assert hausmeister._pfad_schluessel(
        _RohPfad(r"\\?\UNC\Server\Freigabe\WT-995")  # type: ignore[arg-type]
    ) == hausmeister._pfad_schluessel(_RohPfad(r"\\server\freigabe\wt-995"))  # type: ignore[arg-type]


def test_umbenennen_probe_nutzt_langpfad_unter_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    gesehen: list[tuple[str | Path, str | Path]] = []
    monkeypatch.setattr(hausmeister_windows.os, "name", "nt")
    monkeypatch.setattr(hausmeister_windows.os.path, "lexists", lambda _p: False)
    monkeypatch.setattr(hausmeister_windows, "_umbenennen", lambda alt, neu: gesehen.append((alt, neu)))

    hausmeister_windows.umbenennen_probe(PureWindowsPath(r"C:\dev\wt-995"))  # type: ignore[arg-type]
    assert len(gesehen) == 2
    assert gesehen[0] == (r"\\?\C:\dev\wt-995", r"\\?\C:\dev\wt-995.hausmeister-probe")
    assert gesehen[1] == (r"\\?\C:\dev\wt-995.hausmeister-probe", r"\\?\C:\dev\wt-995")


# --- Langpfad-sicheres rmtree ---------------------------------------------------


def test_rmtree_sicher_entfernt_verschachtelten_ordner_ueber_260_zeichen(tmp_path: Path) -> None:
    wurzel = tmp_path / "wt-lang-995"
    wurzel.mkdir()
    _langen_unterpfad_anlegen(wurzel, schreibschutz=True)

    hausmeister.rmtree_sicher(wurzel)
    assert not wurzel.exists()


# --- Hausmeister.aufraeumen unter Windows mit > 260 Zeichen ---------------------


def test_win_aufraeumen_uebergibt_core_longpaths_und_entfernt_langen_worktree(
    win: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = win.worktree(995)
    _langen_unterpfad_anlegen(wt, schreibschutz=True)
    # node_modules ist bekanntes Erzeugnis (ignoriert ⇒ sauber entfernbar).
    (wt / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    git(wt, "add", ".gitignore")
    git(wt, "commit", "-q", "-m", "gitignore")
    git(wt, "push", "-q", "origin", "HEAD")
    win.ticket(995, "CLOSED", 48)

    aufrufe: list[tuple[str, ...]] = []
    echt_git = aufpasser.git_lauf

    def spion(cwd: Path, *args: str, **kw: object) -> str:
        aufrufe.append(args)
        return echt_git(cwd, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(aufpasser, "git_lauf", spion)

    r = win.aufraeumen(wt, loeschen=True)
    assert r.art == "gelöscht" and not r.fehler, r.grund
    assert not wt.exists()
    remove_aufrufe = [a for a in aufrufe if "worktree" in a and "remove" in a]
    assert remove_aufrufe, f"kein worktree-remove-Aufruf gefunden: {aufrufe}"
    assert remove_aufrufe[0][:2] == ("-c", "core.longpaths=true")


def test_win_aufraeumen_rueckfall_bei_winerror_206_in_worktree_remove(
    win: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    wt = win.worktree(996)
    _langen_unterpfad_anlegen(wt, schreibschutz=True)
    (wt / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    git(wt, "add", ".gitignore")
    git(wt, "commit", "-q", "-m", "gitignore")
    git(wt, "push", "-q", "origin", "HEAD")
    win.ticket(996, "CLOSED", 48)

    echt_git = aufpasser.git_lauf
    remove_gesehen = False
    prune_gesehen = False

    def simuliere_206(cwd: Path, *args: str, **kw: object) -> str:
        nonlocal remove_gesehen, prune_gesehen
        if "worktree" in args and "remove" in args:
            remove_gesehen = True
            raise RuntimeError("git worktree remove: error: unable to unlink: Filename too long (WinError 206)")
        if "worktree" in args and "prune" in args:
            prune_gesehen = True
        return echt_git(cwd, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(aufpasser, "git_lauf", simuliere_206)

    r = win.aufraeumen(wt, loeschen=True)
    assert r.art == "gelöscht" and not r.fehler, r.grund
    assert remove_gesehen and prune_gesehen
    assert not wt.exists()
    wt_liste = git(win.haupt, "worktree", "list", "--porcelain")
    assert wt.name not in wt_liste


# --- Hausmeister.spec_aufraeumen unter Windows mit > 260 Zeichen ----------------


def _spec_repo_mit_langem_worktree(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "haupt"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    (repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    (repo / "README.md").write_text("basis\n", encoding="utf-8")
    git(repo, "add", ".gitignore", "README.md")
    git(repo, "commit", "-q", "-m", "init")

    wt = tmp_path / "wt-995"
    git(repo, "worktree", "add", "-q", "-b", "ticket/995-lang", str(wt), "main")
    _langen_unterpfad_anlegen(wt, schreibschutz=True)
    return repo, wt


def test_win_spec_aufraeumen_entfernt_langen_worktree_und_nutzt_core_longpaths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, wt = _spec_repo_mit_langem_worktree(tmp_path)
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "win32")

    befehle: list[list[str]] = []
    echt_run = subprocess.run

    def spion(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and cmd[:1] == ["git"]:
            befehle.append(list(cmd))
        return echt_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hausmeister.subprocess, "run", spion)

    erg = hausmeister.spec_aufraeumen(repo, 995, loeschen=True)
    assert erg.fehler == (), erg.fehler
    assert len(erg.worktrees_entfernt) == 1
    assert not wt.exists()
    remove_cmds = [c for c in befehle if "worktree" in c and "remove" in c]
    assert remove_cmds, befehle
    assert "-c" in remove_cmds[0] and "core.longpaths=true" in remove_cmds[0]


def test_win_spec_aufraeumen_rueckfall_bei_winerror_206(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, wt = _spec_repo_mit_langem_worktree(tmp_path)
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "win32")

    echt_run = subprocess.run

    def simuliere_206(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and cmd[:1] == ["git"] and "worktree" in cmd and "remove" in cmd:
            return subprocess.CompletedProcess(
                cmd, 128, stdout="", stderr="error: unable to unlink: Filename too long (WinError 206)"
            )
        return echt_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hausmeister.subprocess, "run", simuliere_206)

    erg = hausmeister.spec_aufraeumen(repo, 995, loeschen=True)
    assert erg.fehler == (), erg.fehler
    assert len(erg.worktrees_entfernt) == 1
    assert not wt.exists()
    wt_liste = git(repo, "worktree", "list", "--porcelain")
    assert wt.name not in wt_liste


# --- Linux-Verhalten unverändert ------------------------------------------------


def test_linux_worktree_remove_ohne_core_longpaths_und_ohne_stilles_schlucken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, wt = _spec_repo_mit_langem_worktree(tmp_path)
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "linux")

    gesehen: list[list[str]] = []
    echt_run = subprocess.run

    def simuliere_fehler(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and cmd[:1] == ["git"] and "worktree" in cmd and "remove" in cmd:
            gesehen.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 128, stdout="", stderr="simulierter linux-fehler")
        return echt_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hausmeister.subprocess, "run", simuliere_fehler)

    try:
        erg = hausmeister.spec_aufraeumen(repo, 995, loeschen=True)
        assert gesehen, "worktree remove wurde nicht aufgerufen"
        assert "core.longpaths=true" not in gesehen[0]
        assert erg.fehler, "Unter Linux darf ein gescheitertes worktree remove nicht still geschluckt werden"
        assert wt.is_dir()
    finally:
        if wt.exists():
            hausmeister.rmtree_sicher(wt)
