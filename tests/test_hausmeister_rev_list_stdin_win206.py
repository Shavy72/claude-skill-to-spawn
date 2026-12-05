"""Regressionstests für ``[WinError 206]`` bei ``rev-list``/``log`` mit 2.500+ Server-SHAs.

Hintergrund: Repos mit > 800–2.000+ Remote-Zweigen überschreiten unter Windows das
``CreateProcess``-Kommandozeilen-Limit (32.767 Zeichen), sobald alle Server-SHAs als
Argumente (``--not *server``) übergeben werden. Der Fix leitet Revisionslisten per
``--stdin`` über ``aufpasser.git_lauf(..., eingabe=...)`` ein, sodass die Befehlszeile
konstant kurz bleibt.
"""

from __future__ import annotations

import errno
import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

from to_spawn import aufpasser, hausmeister

#: 2.500 künstliche 40-Zeichen-SHAs: > 100 KiB > 3× Windows-CLI-Limit (32.767 Zeichen).
_ANZAHL_FAKE_SHAS = 2500
_FAKE_SERVER_SHAS = [f"{i:040x}" for i in range(1, _ANZAHL_FAKE_SHAS + 1)]
assert sum(len(s) + 1 for s in _FAKE_SERVER_SHAS) > 100_000


def _git_setup(cwd: Path, *args: str) -> str:
    lauf = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return lauf.stdout.strip()


def _commit(repo: Path, datei: str, inhalt: str, meldung: str) -> str:
    pfad = repo / datei
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_text(inhalt, encoding="utf-8")
    _git_setup(repo, "add", "-f", datei)
    _git_setup(repo, "commit", "-q", "-m", meldung)
    return _git_setup(repo, "rev-parse", "HEAD")


def _repo_mit_origin(tmp_path: Path) -> tuple[Path, Path, str]:
    """Legt ein Bare-Origin und einen Klon mit initialem Commit ``c1`` an."""
    bare = tmp_path / "origin.git"
    _git_setup(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    klon = tmp_path / "klon"
    _git_setup(tmp_path, "clone", "-q", str(bare), str(klon))
    _git_setup(klon, "config", "user.name", "Test")
    _git_setup(klon, "config", "user.email", "test@example.invalid")
    _git_setup(klon, "config", "core.logAllRefUpdates", "true")
    c1 = _commit(klon, "basis.txt", "basis\n", "basis")
    _git_setup(klon, "push", "-q", "origin", "main")
    return bare, klon, c1


def _ueberwache_popen(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Protokolliert jeden ``git``-Popen-Aufruf in ``aufpasser`` und prüft CLI-Länge."""
    echt_popen = aufpasser.subprocess.Popen
    aufrufe: list[list[str]] = []

    def spion(cmd: list[str], *args: Any, **kw: Any) -> Any:
        argv = [str(teil) for teil in cmd]
        aufrufe.append(argv)
        zeilenlaenge = len(" ".join(argv))
        grenze = 500 if any(sub in argv for sub in ("rev-list", "log")) else 1000
        assert zeilenlaenge < grenze, f"Befehlszeile zu lang ({zeilenlaenge} >= {grenze}): {argv[:8]}"
        return echt_popen(cmd, *args, **kw)

    monkeypatch.setattr(aufpasser.subprocess, "Popen", spion)
    return aufrufe


# --- Helfer: _rev_stdin & _server_koepfe --------------------------------------------------


def test_rev_stdin_dedupliziert_und_filtert_leere() -> None:
    assert hausmeister._rev_stdin([]) == ""
    assert hausmeister._rev_stdin(["", ""], [""]) == ""
    assert hausmeister._rev_stdin(["a", "b", "a", ""], ["x", "", "y", "x"]) == "a\nb\n^x\n^y\n"
    assert hausmeister._rev_stdin((), ["s1", "s2", "s1"]) == "^s1\n^s2\n"


def test_server_koepfe_dedupliziert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        hausmeister,
        "_server_zweige",
        lambda _repo: {
            "refs/heads/main": "a" * 40,
            "refs/heads/alt": "a" * 40,
            "refs/heads/zweig": "b" * 40,
        },
    )
    assert hausmeister._server_koepfe(tmp_path) == ["a" * 40, "b" * 40]


# --- Stresstests mit 2.500+ Server-SHAs (> 100 KiB > 3× Windows-CLI-Limit) ----------------


def test_nur_im_reflog_2500_server_shas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_nur_im_reflog`` mit 2.500+ Server-SHAs: Waise erkannt, Server-Stand frei, fehlendes Objekt fail-closed."""
    _bare, klon, c1 = _repo_mit_origin(tmp_path)
    # Verwaister Commit nur im Reflog
    waise = _commit(klon, "waise.txt", "verloren\n", "waise")
    _git_setup(klon, "reset", "--hard", "-q", c1)

    aufrufe = _ueberwache_popen(monkeypatch)

    # 1) Waise liegt NICHT unter den 2.500+ Server-SHAs → True
    server_ohne_waise = [*_FAKE_SERVER_SHAS, c1]
    assert hausmeister._nur_im_reflog(klon, ist_worktree=False, auf_server=server_ohne_waise) is True

    # 2) Waise steht ganz am Ende der 2.500+ Server-SHAs → False (auf Server gesichert)
    server_mit_waise = [*_FAKE_SERVER_SHAS, c1, waise]
    assert hausmeister._nur_im_reflog(klon, ist_worktree=False, auf_server=server_mit_waise) is False

    # 3) Fehlendes Objekt im Reflog bleibt fail-closed (_Bleibt, fuer_mensch=True)
    head_log = klon / ".git" / "logs" / "HEAD"
    mit_fehlendem = f"{c1} {'f' * 40} Test <test@example.invalid> 1700000000 +0000\tcommit: kaputt\n"
    head_log.write_text(head_log.read_text(encoding="utf-8") + mit_fehlendem, encoding="utf-8")
    with pytest.raises(hausmeister._Bleibt, match="fehlendes Objekt") as exc:
        hausmeister._nur_im_reflog(klon, ist_worktree=False, auf_server=server_mit_waise)
    assert exc.value.fuer_mensch

    # 4) Leerer Reflog → False ohne Fehler
    for logdatei in (klon / ".git" / "logs").rglob("*"):
        if logdatei.is_file():
            logdatei.write_text("", encoding="utf-8")
    assert hausmeister._nur_im_reflog(klon, ist_worktree=False, auf_server=server_mit_waise) is False

    assert any("rev-list" in a and "--stdin" in a for a in aufrufe), aufrufe


def test_ungepushte_koepfe_2500_server_shas_und_sonderfaelle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_ungepushte_koepfe`` mit 2.500+ Server-SHAs: ungepusht, gepusht, unborn HEAD, leerer Server."""
    _bare, klon, c1 = _repo_mit_origin(tmp_path)
    lokal = _commit(klon, "neu.txt", "lokal\n", "lokal")

    aufrufe = _ueberwache_popen(monkeypatch)

    # 1) Ungepushter Commit bei 2.500+ Server-SHAs (> 100 KiB Pipe-Eingabe an ``rev-list -n 1 --stdin``)
    server_alt = [*_FAKE_SERVER_SHAS, c1]
    assert hausmeister._ungepushte_koepfe(klon, ist_worktree=True, auf_server=server_alt) == ["HEAD"]
    ungepusht_klon = hausmeister._ungepushte_koepfe(klon, ist_worktree=False, auf_server=server_alt)
    assert "HEAD" in ungepusht_klon and "refs/heads/main" in ungepusht_klon

    # 2) Gepushter Commit ganz am Ende der 2.500+ Server-SHAs → []
    server_aktuell = [*_FAKE_SERVER_SHAS, c1, lokal]
    assert hausmeister._ungepushte_koepfe(klon, ist_worktree=True, auf_server=server_aktuell) == []
    assert hausmeister._ungepushte_koepfe(klon, ist_worktree=False, auf_server=server_aktuell) == []

    # 3) Leere Server-Liste → lokaler Commit gilt als ungepusht
    assert hausmeister._ungepushte_koepfe(klon, ist_worktree=True, auf_server=[]) == ["HEAD"]

    # 4) Unborn HEAD (frisches Repo ohne Commits) mit 2.500+ Server-SHAs → []
    unborn = tmp_path / "unborn"
    unborn.mkdir()
    _git_setup(unborn, "init", "-q", "-b", "main")
    assert hausmeister._ungepushte_koepfe(unborn, ist_worktree=True, auf_server=server_aktuell) == []
    assert hausmeister._ungepushte_koepfe(unborn, ist_worktree=False, auf_server=server_aktuell) == []

    assert any("rev-list" in a and "-n" in a and "--stdin" in a for a in aufrufe), aufrufe


def test_ungesichertes_und_geheimnis_pfade_2500_server_shas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_ungesichertes`` & ``_geheimnis_pfade`` mit 2.500+ Server-SHAs: Server-.env frei, neues .env gesperrt."""
    _bare, klon, _c1 = _repo_mit_origin(tmp_path)
    # .env liegt bereits in einem gepushten Commit auf dem Server
    c_server_env = _commit(klon, ".env", "ALT=1\n", "server env")
    _git_setup(klon, "push", "-q", "origin", "main")
    # Neuer lokaler Commit ohne Geheimnis
    _commit(klon, "arbeit.txt", "ok\n", "arbeit")

    server_zweige = {f"refs/heads/b-{i}": sha for i, sha in enumerate(_FAKE_SERVER_SHAS)}
    server_zweige["refs/heads/main"] = c_server_env
    server_shas = list(server_zweige.values())

    monkeypatch.setattr(hausmeister, "_server_zweige", lambda _repo: dict(server_zweige))
    aufrufe = _ueberwache_popen(monkeypatch)

    # 1) Server-.env wird ignoriert (auch wenn c_server_env ganz am Ende der 2.500+ SHAs steht)
    assert (
        hausmeister._geheimnis_pfade(
            klon,
            "--ignore-missing",
            "--stdin",
            eingabe=hausmeister._rev_stdin(["HEAD"], server_shas),
        )
        == []
    )
    koepfe, zu_sichern, _alle, _vorher = hausmeister._ungesichertes(klon, ist_worktree=False)
    assert "HEAD" in koepfe and not zu_sichern

    # 2) Neues .env in ungepushtem Commit wird erkannt (direkt + über _ungesichertes)
    _commit(klon, "geheim.env", "TOKEN=xyz\n", "lokales geheimnis")
    assert hausmeister._geheimnis_pfade(
        klon,
        "--ignore-missing",
        "--stdin",
        eingabe=hausmeister._rev_stdin(["HEAD"], server_shas),
    ) == ["geheim.env"]
    # Rückwärtskompatibilität ohne eingabe-Keyword
    assert hausmeister._geheimnis_pfade(klon, "HEAD", "--not", c_server_env) == ["geheim.env"]

    with pytest.raises(hausmeister._Bleibt, match="Geheimnis-Datei geheim.env in ungepushtem Commit") as exc:
        hausmeister._ungesichertes(klon, ist_worktree=False)
    assert exc.value.fuer_mensch

    assert any("log" in a and "--stdin" in a for a in aufrufe), aufrufe


def test_origin_baeume_2500_server_shas_ein_einziger_aufruf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_origin_baeume`` löst echte Tree-SHAs bei 2.500+ Server-SHAs in genau einem ``rev-list --stdin`` auf."""
    _bare, klon, c1 = _repo_mit_origin(tmp_path)
    c2 = _commit(klon, "zwei.txt", "zwei\n", "zwei")
    _git_setup(klon, "push", "-q", "origin", "main")
    t1 = _git_setup(klon, "rev-parse", f"{c1}^{{tree}}")
    t2 = _git_setup(klon, "rev-parse", f"{c2}^{{tree}}")

    monkeypatch.setattr(hausmeister, "_origin_slug", lambda _repo: "beispiel/repo")
    monkeypatch.setattr(hausmeister, "_eigene_repos", lambda: {"beispiel/repo"})
    monkeypatch.setattr(hausmeister, "_server_koepfe", lambda _repo: [*_FAKE_SERVER_SHAS, c1, c2])
    aufrufe = _ueberwache_popen(monkeypatch)

    slug, baeume, server_shas = hausmeister._origin_baeume(klon)

    assert slug == "beispiel/repo"
    assert baeume[t1] == c1
    assert baeume[t2] == c2
    assert len(server_shas) == _ANZAHL_FAKE_SHAS + 2
    rev_list_aufrufe = [a for a in aufrufe if "rev-list" in a]
    assert len(rev_list_aufrufe) == 1, rev_list_aufrufe
    assert "--stdin" in rev_list_aufrufe[0]


# --- aufpasser._git / git_lauf: Pipe-Abbruch & Zeitgrenze ---------------------------------


def test_git_lauf_grosse_eingabe_frueher_abbruch_kein_broken_pipe(tmp_path: Path) -> None:
    """410 KiB Eingabe an ``rev-list --no-walk --stdin`` mit fehlendem erstem Objekt: ``RuntimeError``, kein ``BrokenPipeError``."""
    _git_setup(tmp_path, "init", "-q", "-b", "main")
    riesig = "".join(f"{i:040x}\n" for i in range(1, 10_001))
    assert len(riesig) > 400_000

    with pytest.raises(RuntimeError, match="git rev-list --no-walk --stdin"):
        aufpasser.git_lauf(tmp_path, "rev-list", "--no-walk", "--stdin", eingabe=riesig)


@pytest.mark.parametrize(
    "pipe_fehler",
    [
        BrokenPipeError(errno.EPIPE, "Broken pipe"),
        OSError(errno.EINVAL, "Invalid argument"),
    ],
)
def test_git_lauf_faengt_broken_pipe_und_einval_defensiv_ab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pipe_fehler: OSError
) -> None:
    """Wenn das Kind stdin vorzeitig schließt, sammelt ``_git`` Ausgabe und Rückgabecode sauber ein."""

    class _FakeLauf:
        pid = 12345
        returncode = 0

        def __init__(self) -> None:
            self.stdin: io.StringIO | None = io.StringIO()
            self.aufrufe: list[tuple[str | None, int | None]] = []

        def communicate(self, input: str | None = None, timeout: int | None = None) -> tuple[str, str]:
            self.aufrufe.append((input, timeout))
            if input is not None:
                raise pipe_fehler
            return "abc1234\n", ""

    fake = _FakeLauf()
    monkeypatch.setattr(aufpasser.subprocess, "Popen", lambda *_a, **_kw: fake)

    aus = aufpasser.git_lauf(tmp_path, "rev-list", "-n", "1", "--stdin", eingabe="HEAD\n^" + "1" * 40 + "\n")

    assert aus == "abc1234\n"
    assert fake.stdin is None
    assert len(fake.aufrufe) == 2
    assert fake.aufrufe[0][0] is not None and fake.aufrufe[1][0] is None


def test_git_lauf_zeitgrenze_mit_eingabe_raeumt_prozess_ab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``TimeoutExpired`` mit ``eingabe`` beendet den Prozess sauber und wirft ``RuntimeError``."""

    class _Haengt:
        pid = 54321
        returncode = -9

        def __init__(self) -> None:
            self.stdin: io.StringIO | None = io.StringIO()
            self.gekillt = False

        def communicate(self, input: str | None = None, timeout: int | None = None) -> tuple[str, str]:
            if timeout is not None:
                raise subprocess.TimeoutExpired(["git", "rev-list"], timeout)
            return "", ""

        def kill(self) -> None:
            self.gekillt = True

    haengt = _Haengt()
    gekillte_gruppen: list[tuple[int, int]] = []
    monkeypatch.setattr(aufpasser.subprocess, "Popen", lambda *_a, **_kw: haengt)
    if hasattr(aufpasser.os, "killpg"):
        monkeypatch.setattr(
            aufpasser.os,
            "killpg",
            lambda pgid, sig: (
                gekillte_gruppen.append((pgid, sig)) if sig != 0 else (_ for _ in ()).throw(ProcessLookupError())
            ),
        )

    with pytest.raises(RuntimeError, match="Zeitgrenze"):
        aufpasser.git_lauf(tmp_path, "rev-list", "--stdin", eingabe="HEAD\n", zeitgrenze=1)

    if hasattr(aufpasser.os, "killpg"):
        assert gekillte_gruppen == [(54321, aufpasser.signal.SIGKILL)]
    else:
        assert haengt.gekillt
