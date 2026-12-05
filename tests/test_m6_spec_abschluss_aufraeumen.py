"""Regressionstests für die M6-/M7-Abschluss-Fixes (Probe 10A & 10B).

Prüft alle vier live bewiesenen Bugs aus Probe 10A (mit-staging) und 10B (ohne-staging):
1. M6-A & M7: Aufseher-Prompt ruft bei „SPEC FERTIG“ nach Abschluss-Kommentar (vor ``stop: true``)
   zwingend ``to_spawn.py spec-schliessen <S>`` auf und stellt am Spec-Ende keine Rückfragen;
   ``spec-schliessen`` räumt sauber auf und schließt die eigene tmux-Sitzung verzögert (Exit 0).
2. M6-B: ``staging.aufraeumen`` läuft in ``hausmeister.spec_aufraeumen()`` VOR der Worktree-Löschung
   (fail-open), sodass ein im Worktree laufender Staging-Prozess vorher beendet wird.
3. M6-C: Vollständig leerer Repo-Worktree-Unterordner (z. B. ``~/wt/<repo>``) wird nach der
   Worktree-Löschung sauber entfernt; allgemeine Wurzeln, Home, Repo und Symlinks bleiben geschützt.
4. M6-D: Gemergte ``ticket/<S>-*``-Zweige der Spec selbst (z. B. ``ticket/<S>-uebergabe``,
   ``ticket/<S>-abschluss-*``, verschachtelt ``ticket/<S>/*``) werden lokal + remote mitentfernt;
   ungemergte Zweige bleiben geschützt.
"""

# ruff: noqa: F811 — Fixture ``welt`` kommt aus test_waechter_213.
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from test_spec_ende_aufraeumen_951 import _git, _ticket_worktree_mit_merge
from test_waechter_213 import SPEC, _konfig, welt  # noqa: F401

from to_spawn import (
    befund,
    capo,
    cli_befehle,
    cli_parser,
    config,
    gh,
    hausmeister,
    startstelle,
    tmux_aufruf,
    waechter_takt,
    werkzeug,
)

SKILL = Path(__file__).resolve().parent.parent


def _lade_wache() -> ModuleType:
    spec = importlib.util.spec_from_file_location("wache_m6_test", SKILL / "skripte" / "wache.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


# --- 1. M6-A & M7: Aufseher-Prompt, _spec_schliessen & sicheres tmux-Schließen ---


def test_wache_prompt_enthaelt_spec_schliessen_vor_stop_und_keine_rueckfrage() -> None:
    wache = _lade_wache()
    text = wache.prompt_bauen(7, "test/wegwerf", 1800, {})
    abschnitt = text[text.index("## Abschluss") :]

    kommentar_pos = abschnitt.index("Abschlussbericht als Kommentar auf #7")
    assert "to_spawn.py spec-schliessen 7" in abschnitt, abschnitt
    schliessen_pos = abschnitt.index("to_spawn.py spec-schliessen 7")
    stop_pos = abschnitt.index("stop: true")
    assert kommentar_pos < schliessen_pos < stop_pos, abschnitt

    # M7: 0 Rückfragen am Spec-Ende
    assert "Rückfrage" in abschnitt and "nie" in abschnitt, abschnitt
    assert "knapp melden" in abschnitt, abschnitt


def test_waechter_takt_prompt_enthaelt_spec_schliessen_und_keine_rueckfrage() -> None:
    text = waechter_takt.baue_prompt(7, SKILL, ["- #7 SPEC FERTIG"], None)
    assert "to_spawn.py spec-schliessen 7" in text, text
    assert "Rückfrage" in text and "knapp melden" in text, text


def test_tmux_spec_session_schliessen_eigene_sitzung_verzoegert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Läuft ``spec-schliessen`` in der eigenen tmux-Sitzung, schließt es verzögert via ``run-shell -b``."""
    repo = tmp_path / "probe-mit"
    repo.mkdir()
    eigen = tmux_aufruf.sitzung_name(repo, 7)
    aufrufe: list[tuple[str, ...]] = []

    def ersatz(*args: str, **_kwargs: object) -> str:
        aufrufe.append(args)
        if args[:2] == ("display-message", "-p"):
            return f"{eigen}\n"
        if args[0] == "list-panes":
            ziel = args[args.index("-t") + 1]
            if ziel == f"={eigen}":
                return f"{repo}\n"
            raise tmux_aufruf.TmuxFehler("list-panes", "can't find session")
        return ""

    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,0")
    monkeypatch.setenv("TMUX_PANE", "%42")
    monkeypatch.setattr(tmux_aufruf, "aufrufen", ersatz)

    tmux_aufruf.spec_session_schliessen(repo, 7)

    assert ("display-message", "-p", "-t", "%42", "#{session_name}") in aufrufe
    run_shell = [a for a in aufrufe if a[0] == "run-shell"]
    assert len(run_shell) == 1, aufrufe
    assert run_shell[0][1] == "-b"
    assert "sleep " in run_shell[0][2] and "kill-session" in run_shell[0][2] and f"={eigen}" in run_shell[0][2]
    assert all(a[0] != "kill-session" for a in aufrufe), "Eigene Sitzung darf nicht synchron mitten im Befehl sterben"


def test_tmux_spec_session_schliessen_andere_sitzung_sofort_und_fallback_bei_run_shell_fehler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "probe-mit"
    repo.mkdir()
    eigen = tmux_aufruf.sitzung_name(repo, 7)

    # Fall A: TMUX gesetzt, aber andere Sitzung ("leit") -> synchrones kill-session.
    aufrufe_a: list[tuple[str, ...]] = []

    def ersatz_andere(*args: str, **_kwargs: object) -> str:
        aufrufe_a.append(args)
        if args[:2] == ("display-message", "-p"):
            return "leit\n"
        if args[0] == "list-panes":
            if args[args.index("-t") + 1] == f"={eigen}":
                return f"{repo}\n"
            raise tmux_aufruf.TmuxFehler("list-panes", "can't find session")
        return ""

    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,0")
    monkeypatch.setattr(tmux_aufruf, "aufrufen", ersatz_andere)
    tmux_aufruf.spec_session_schliessen(repo, 7)
    assert ("kill-session", "-t", f"={eigen}") in aufrufe_a

    # Fall B: eigene Sitzung, aber run-shell schlägt fehl -> Rückfall auf synchrones kill-session.
    aufrufe_b: list[tuple[str, ...]] = []

    def ersatz_fallback(*args: str, **_kwargs: object) -> str:
        aufrufe_b.append(args)
        if args[:2] == ("display-message", "-p"):
            return f"{eigen}\n"
        if args[0] == "list-panes":
            if args[args.index("-t") + 1] == f"={eigen}":
                return f"{repo}\n"
            raise tmux_aufruf.TmuxFehler("list-panes", "can't find session")
        if args[0] == "run-shell":
            raise tmux_aufruf.TmuxFehler("run-shell", "nicht unterstützt")
        return ""

    monkeypatch.setattr(tmux_aufruf, "aufrufen", ersatz_fallback)
    tmux_aufruf.spec_session_schliessen(repo, 7)
    assert ("kill-session", "-t", f"={eigen}") in aufrufe_b


def test_cli_spec_schliessen_raeumt_auf_und_schliesst_fenster_getrennt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    schritte: list[str] = []

    monkeypatch.setenv("TO_SPAWN_REPO", str(repo))
    monkeypatch.setattr(gh, "repo_aus_origin", lambda _r: "test/wegwerf")
    monkeypatch.setattr(
        befund,
        "spec_schliessen",
        lambda _r, _g, s: schritte.append(f"close:{s}") or befund.Ergebnis(ok=True, zeilen=[f"Spec #{s} geschlossen"]),
    )
    monkeypatch.setattr(
        hausmeister,
        "spec_aufraeumen",
        lambda _r, s, loeschen=True: (
            schritte.append(f"cleanup:{s}:{loeschen}")
            or hausmeister.SpecAufraeumErgebnis(staging_aufgeraeumt=True, staging_aufraeumen_befehl="stop")
        ),
    )
    monkeypatch.setattr(
        tmux_aufruf,
        "spec_session_schliessen",
        lambda _r, s: schritte.append(f"tmux:{s}"),
    )

    code = cli_befehle._spec_schliessen(argparse.Namespace(spec=7))
    ausgabe = capsys.readouterr().out
    assert code == 0
    assert schritte == ["close:7", "cleanup:7:True", "tmux:7"]
    assert "Spec #7 geschlossen" in ausgabe
    assert "Spec-Aufräumen #7:" in ausgabe

    # Auch wenn spec_aufraeumen unerwartet scheitert, wird das tmux-Fenster trotzdem geschlossen.
    schritte.clear()
    monkeypatch.setattr(hausmeister, "spec_aufraeumen", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    code2 = cli_befehle._spec_schliessen(argparse.Namespace(spec=7))
    assert code2 == 0
    assert schritte == ["close:7", "tmux:7"]


# --- 2. M6-B: staging.aufraeumen vor Worktree-Löschung ---


def test_config_staging_aufraeumen_lesen_und_staging_ohne(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    assert config.staging_aufraeumen(config.lade(repo)) == ""

    konfig_datei = repo / ".to-spawn" / "config.json"
    konfig_datei.parent.mkdir(parents=True, exist_ok=True)
    konfig_datei.write_text(
        json.dumps(
            {
                "staging": {
                    "url": "http://127.0.0.1:18642/",
                    "aufraeumen": "python skripte/ausrollen.py staging --aufraeumen",
                }
            }
        ),
        encoding="utf-8",
    )
    assert config.staging_aufraeumen(config.lade(repo)) == "python skripte/ausrollen.py staging --aufraeumen"

    konfig_datei.write_text(
        json.dumps({"staging": {"ohne": True, "aufraeumen": "python skripte/ausrollen.py staging --aufraeumen"}}),
        encoding="utf-8",
    )
    assert config.staging_aufraeumen(config.lade(repo)) == ""


def test_spec_aufraeumen_beendet_staging_prozess_im_worktree_vor_loeschung(welt: dict[str, Path]) -> None:
    """Echter Prozess mit ``cwd = wt-4/staging`` blockiert sonst die Worktree-Löschung — ``staging.aufraeumen`` räumt vorher auf."""
    repo = welt["repo"]
    wt_basis = welt["wt"] / repo.name
    wt_basis.mkdir(parents=True, exist_ok=True)
    wt4 = _ticket_worktree_mit_merge(repo, wt_basis, 4, "ticket/4-staging")

    # Staging-Ordner im Worktree (gitignored wie in probe/gemeinsam/.gitignore) + echter Prozess darin.
    (repo / ".git" / "info" / "exclude").write_text(
        "/staging/\n.to-spawn/*\n!.to-spawn/config.json\n", encoding="utf-8"
    )
    staging_ordner = wt4 / "staging"
    staging_ordner.mkdir()
    pid_datei = staging_ordner / "server.pid"

    stop_skript = welt["tmp"] / "stop_staging.py"
    stop_skript.write_text(
        "import os, shutil, signal, time\n"
        "from pathlib import Path\n"
        f"ordner = Path({str(staging_ordner)!r})\n"
        f"pid_datei = Path({str(pid_datei)!r})\n"
        "assert ordner.parent.is_dir(), 'Worktree muss vor staging.aufraeumen noch da sein'\n"
        "if pid_datei.is_file():\n"
        "    pid = int(pid_datei.read_text(encoding='utf-8').strip())\n"
        "    try:\n"
        "        os.kill(pid, signal.SIGTERM)\n"
        "    except OSError:\n"
        "        pass\n"
        "    time.sleep(0.3)\n"
        "shutil.rmtree(ordner, ignore_errors=True)\n",
        encoding="utf-8",
    )
    befehl = f'"{Path(sys.executable).as_posix()}" "{stop_skript.as_posix()}"'
    _konfig(
        welt,
        staging={"url": "http://127.0.0.1:18642/", "ohne": False, "aufraeumen": befehl},
    )

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=staging_ordner)
    pid_datei.write_text(str(proc.pid), encoding="utf-8")
    try:
        trocken = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=False)
        assert trocken.staging_aufgeraeumt is False
        assert trocken.staging_aufraeumen_befehl == befehl
        assert trocken.fehler == ()
        assert proc.poll() is None, "Trockenlauf darf Staging-Prozess nicht beenden"
        assert wt4.is_dir()

        echt = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
        assert echt.staging_aufgeraeumt is True
        assert echt.staging_aufraeumen_befehl == befehl
        assert echt.fehler == (), echt.fehler
        proc.wait(timeout=5)
        assert proc.poll() is not None, "staging.aufraeumen muss den Prozess im Worktree beenden"
        assert not wt4.exists(), "Worktree wt-4 muss nach Staging-Stopp restlos weg sein"
        assert not wt_basis.exists(), "Leerer Repo-Worktree-Ordner muss danach ebenfalls weg sein"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_spec_aufraeumen_staging_fehler_ist_fail_open(welt: dict[str, Path]) -> None:
    """Scheitert ``staging.aufraeumen``, bricht ``spec_aufraeumen`` nicht ab und räumt den Rest trotzdem auf."""
    repo = welt["repo"]
    wt_basis = welt["wt"] / repo.name
    wt_basis.mkdir(parents=True, exist_ok=True)
    wt = _ticket_worktree_mit_merge(repo, wt_basis, 5, "ticket/5-sauber")

    kaputt = f'"{Path(sys.executable).as_posix()}" -c "import sys; print(\'staging kaputt\'); sys.exit(1)"'
    _konfig(welt, staging={"url": "http://127.0.0.1:18642/", "ohne": False, "aufraeumen": kaputt})

    erg = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    assert erg.staging_aufgeraeumt is False
    assert erg.staging_aufraeumen_befehl == kaputt
    assert any("staging.aufraeumen" in f and "Exit 1" in f for f in erg.fehler), erg.fehler
    assert not wt.exists(), "Trotz staging.aufraeumen-Fehler müssen saubere Worktrees entfernt werden"


def test_probe_mit_staging_config_hat_staging_aufraeumen() -> None:
    mit = json.loads((SKILL / "probe" / "mit-staging" / ".to-spawn" / "config.json").read_text(encoding="utf-8"))
    assert mit["staging"]["aufraeumen"] == "python skripte/ausrollen.py staging --aufraeumen"
    ohne = json.loads((SKILL / "probe" / "ohne-staging" / ".to-spawn" / "config.json").read_text(encoding="utf-8"))
    assert ohne["staging"]["ohne"] is True
    assert not ohne["staging"].get("aufraeumen")


# --- 3. M6-C: Leerer Repo-Worktree-Ordner ~/wt/<repo> wird sicher entfernt ---


def test_spec_aufraeumen_entfernt_leeren_repo_worktree_ordner(welt: dict[str, Path]) -> None:
    repo = welt["repo"]
    wt_wurzel = welt["wt"]
    wt_basis = wt_wurzel / repo.name
    wt_basis.mkdir(parents=True, exist_ok=True)
    _konfig(welt, worktree_basis=wt_basis.as_posix())
    wt2 = _ticket_worktree_mit_merge(repo, wt_basis, 2, "ticket/2-eins")
    wt3 = _ticket_worktree_mit_merge(repo, wt_basis, 3, "ticket/3-zwei")

    erg = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    assert not wt2.exists() and not wt3.exists()
    assert not wt_basis.exists(), f"Leerer Repo-Worktree-Ordner blieb stehen: {wt_basis}"
    assert wt_wurzel.is_dir(), "Allgemeine wt-Wurzel darf nie entfernt werden"
    assert wt_basis.resolve() in {p.resolve() for p in erg.basis_ordner_entfernt}


def test_spec_aufraeumen_schuetzt_nicht_leeren_basis_ordner_symlink_und_allgemeine_wurzeln(
    welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = welt["repo"]
    heim = welt["tmp"] / "heim"
    (heim / "wt").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))

    # (a) Nicht-leerer Repo-Worktree-Ordner bleibt.
    nicht_leer = heim / "wt" / repo.name
    nicht_leer.mkdir()
    (nicht_leer / "notiz.txt").write_text("bleibt\n", encoding="utf-8")
    _konfig(welt, worktree_basis=nicht_leer.as_posix())
    erg_a = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    assert nicht_leer.is_dir() and erg_a.basis_ordner_entfernt == ()

    # (b) Allgemeine wt-Wurzel ~/wt bleibt, auch wenn leer.
    _konfig(welt, worktree_basis=(heim / "wt").as_posix())
    (nicht_leer / "notiz.txt").unlink()
    nicht_leer.rmdir()
    assert list((heim / "wt").iterdir()) == []
    erg_b = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    assert (heim / "wt").is_dir() and erg_b.basis_ordner_entfernt == ()

    # (c) Symlink als worktree_basis bleibt unberührt (weder Symlink noch Ziel gelöscht).
    ziel_leer = welt["tmp"] / "echt-leer"
    ziel_leer.mkdir()
    link = heim / "wt" / "link-repo"
    try:
        link.symlink_to(ziel_leer, target_is_directory=True)
    except OSError as fehler:
        pytest.skip(f"Symlink nicht anlegbar: {fehler}")
    _konfig(welt, worktree_basis=link.as_posix())
    erg_c = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    assert link.is_symlink() and ziel_leer.is_dir() and erg_c.basis_ordner_entfernt == ()


# --- 4. M6-D: Gemergte ticket/<S>-* (uebergabe / abschluss / verschachtelt) ---


def test_spec_aufraeumen_loescht_gemergte_spec_uebergabe_und_abschluss_zweige_und_schuetzt_ungemergte(
    welt: dict[str, Path],
) -> None:
    repo = welt["repo"]
    s = int(SPEC)

    # 1. Gemergter Remote-only Zweig ticket/<S>-uebergabe (wie `to_spawn.py einreichen <S>`).
    _git(repo, "checkout", "-q", "-b", f"tmp-uebergabe-{s}")
    (repo / "docs" / "handoff_spec.md").parent.mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "handoff_spec.md").write_text("Übergabe\n", encoding="utf-8")
    _git(repo, "add", "docs/handoff_spec.md")
    _git(repo, "commit", "-q", "-m", f"docs: Übergabe (#{s})")
    sha_uebergabe = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "-q", "origin", f"{sha_uebergabe}:refs/heads/ticket/{s}-uebergabe")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", f"tmp-uebergabe-{s}", "-m", f"merge ticket/{s}-uebergabe")
    _git(repo, "branch", "-D", f"tmp-uebergabe-{s}")
    _git(repo, "push", "-q", "origin", "HEAD")

    # 2. Gemergter lokaler + remote Zweig ticket/<S>-abschluss-2026.
    _git(repo, "checkout", "-q", "-b", f"ticket/{s}-abschluss-2026")
    (repo / "docs" / "abschluss_spec.md").write_text("Abschluss\n", encoding="utf-8")
    _git(repo, "add", "docs/abschluss_spec.md")
    _git(repo, "commit", "-q", "-m", f"docs: Abschluss (#{s})")
    _git(repo, "push", "-q", "origin", f"ticket/{s}-abschluss-2026")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", f"ticket/{s}-abschluss-2026", "-m", f"merge ticket/{s}-abschluss-2026")
    _git(repo, "push", "-q", "origin", "HEAD")

    # 3. Gemergter verschachtelter Zweig ticket/<S>/abschluss.
    _git(repo, "checkout", "-q", "-b", f"ticket/{s}/abschluss")
    (repo / "docs" / "abschluss_tief.md").write_text("Tief\n", encoding="utf-8")
    _git(repo, "add", "docs/abschluss_tief.md")
    _git(repo, "commit", "-q", "-m", f"docs: Tief (#{s})")
    _git(repo, "push", "-q", "origin", f"ticket/{s}/abschluss")
    _git(repo, "checkout", "-q", "-")
    _git(repo, "merge", "-q", "--no-ff", f"ticket/{s}/abschluss", "-m", f"merge ticket/{s}/abschluss")
    _git(repo, "push", "-q", "origin", "HEAD")

    # 4. Ungemergter Zweig ticket/<S>-uebergabe-offen (muss geschützt bleiben!).
    _git(repo, "checkout", "-q", "-b", f"ticket/{s}-uebergabe-offen")
    (repo / "docs" / "offen.md").write_text("Noch offen\n", encoding="utf-8")
    _git(repo, "add", "docs/offen.md")
    _git(repo, "commit", "-q", "-m", f"wip: offen (#{s})")
    _git(repo, "push", "-q", "origin", f"ticket/{s}-uebergabe-offen")
    _git(repo, "checkout", "-q", "-")

    erg = hausmeister.spec_aufraeumen(repo, s, loeschen=True)

    lokale = set(_git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/ticket/").splitlines())
    remote = _git(repo, "ls-remote", "--heads", "origin", "refs/heads/ticket/*")

    assert f"ticket/{s}-uebergabe" in erg.remote_zweige_geloescht
    assert f"ticket/{s}-abschluss-2026" in erg.lokale_zweige_geloescht
    assert f"ticket/{s}-abschluss-2026" in erg.remote_zweige_geloescht
    assert f"ticket/{s}/abschluss" in erg.lokale_zweige_geloescht
    assert f"ticket/{s}/abschluss" in erg.remote_zweige_geloescht

    assert f"ticket/{s}-abschluss-2026" not in lokale
    assert f"ticket/{s}/abschluss" not in lokale
    assert f"ticket/{s}-uebergabe\n" not in remote + "\n"
    assert not any(z.endswith(f"refs/heads/ticket/{s}-uebergabe") for z in remote.splitlines())
    assert not any(z.endswith(f"refs/heads/ticket/{s}-abschluss-2026") for z in remote.splitlines())
    assert not any(z.endswith(f"refs/heads/ticket/{s}/abschluss") for z in remote.splitlines())

    # Ungemergter Zweig bleibt lokal und remote geschützt.
    assert f"ticket/{s}-uebergabe-offen" in lokale
    assert any(z.endswith(f"refs/heads/ticket/{s}-uebergabe-offen") for z in remote.splitlines())


# --- 5. Review-Härtung H1–H5 & Detail-Fixes (PR #1045) ---


def test_h1_prompts_binden_spec_schliessen_an_live_nicht_abnahme() -> None:
    wache = _lade_wache()
    wache_text = wache.prompt_bauen(7, "test/wegwerf", 1800, {})
    abschnitt = wache_text[wache_text.index("## Abschluss") :]
    assert "NUR nach erfolgtem Live-Schritt" in abschnitt, abschnitt
    assert "--stand abnahme" in abschnitt and "niemals" in abschnitt, abschnitt

    takt_text = waechter_takt.baue_prompt(7, SKILL, ["- #7 SPEC FERTIG"], None)
    assert "NUR nach erfolgtem Live-Schritt" in takt_text, takt_text
    assert "--stand abnahme" in takt_text and "niemals" in takt_text, takt_text


def test_h1_cli_spec_schliessen_blockt_vor_live_und_erlaubt_mit_ohne_live_oder_nach_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".to-spawn").mkdir()
    konfig_datei = repo / ".to-spawn" / "config.json"
    monkeypatch.setenv("TO_SPAWN_REPO", str(repo))
    monkeypatch.setenv("TO_SPAWN_WAECHTER_ORDNER", str(tmp_path / "waechter"))
    monkeypatch.setattr(gh, "repo_aus_origin", lambda _r: "test/wegwerf")

    schritte: list[str] = []
    monkeypatch.setattr(
        befund,
        "spec_schliessen",
        lambda _r, _g, s: schritte.append(f"close:{s}") or befund.Ergebnis(ok=True, zeilen=[f"Spec #{s} geschlossen"]),
    )
    monkeypatch.setattr(
        hausmeister,
        "spec_aufraeumen",
        lambda _r, s, loeschen=True: schritte.append(f"cleanup:{s}") or hausmeister.SpecAufraeumErgebnis(),
    )
    monkeypatch.setattr(tmux_aufruf, "spec_session_schliessen", lambda _r, s: schritte.append(f"tmux:{s}"))

    ap = cli_parser.baue_parser()

    # Fall A: Staging konfiguriert, Live noch NICHT gelaufen -> Exit 1, nichts geschlossen/aufgeräumt.
    konfig_datei.write_text(json.dumps({"staging": {"url": "http://127.0.0.1:8001/"}}), encoding="utf-8")
    code_block = cli_befehle._spec_schliessen(ap.parse_args(["spec-schliessen", "7"]))
    err_block = capsys.readouterr().err
    assert code_block == 1
    assert "WEIGERUNG" in err_block and "Live-Schritt" in err_block
    assert schritte == []

    # Fall B: staging.ohne=true, aber live.befehl gesetzt -> ebenfalls vor Live blockiert.
    konfig_datei.write_text(
        json.dumps({"staging": {"ohne": True}, "live": {"befehl": "python deploy.py"}}),
        encoding="utf-8",
    )
    code_live_block = cli_befehle._spec_schliessen(ap.parse_args(["spec-schliessen", "7"]))
    err_live = capsys.readouterr().err
    assert code_live_block == 1 and "Live-Schritt" in err_live and schritte == []

    # Fall C: ausdrückliche Ausnahme --ohne-live -> erlaubt.
    code_ausnahme = cli_befehle._spec_schliessen(ap.parse_args(["spec-schliessen", "7", "--ohne-live"]))
    capsys.readouterr()
    assert code_ausnahme == 0
    assert schritte == ["close:7", "cleanup:7", "tmux:7"]

    # Fall D: nach Live-Merker -> ohne --ohne-live erlaubt.
    schritte.clear()
    assert capo.live_merken(repo, 7, "test/wegwerf")
    code_nach_live = cli_befehle._spec_schliessen(ap.parse_args(["spec-schliessen", "7"]))
    capsys.readouterr()
    assert code_nach_live == 0
    assert schritte == ["close:7", "cleanup:7", "tmux:7"]

    # Fall E: ohne Staging und ohne live.befehl (bzw. live.ohne=true) -> ohne Live-Merker erlaubt.
    schritte.clear()
    konfig_datei.write_text(
        json.dumps({"staging": {"ohne": True}, "live": {"befehl": "python deploy.py", "ohne": True}}),
        encoding="utf-8",
    )
    code_ohne = cli_befehle._spec_schliessen(ap.parse_args(["spec-schliessen", "9"]))
    capsys.readouterr()
    assert code_ohne == 0
    assert schritte == ["close:9", "cleanup:9", "tmux:9"]


def test_h2_hat_offene_spec_sitzung_windows_fail_closed_und_linux_to_spawn_tmux_und_sperren(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "probe-h2"
    (repo / ".git").mkdir(parents=True)
    kurz = config.repo_kurzname(repo)

    # Windows: immer fail-closed (True), verlässt sich nie auf tmux.
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "win32")
    monkeypatch.setattr(hausmeister, "_tmux_sitzungen", lambda: (_ for _ in ()).throw(AssertionError("kein tmux")))
    assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is True

    # Linux: nutzt TO_SPAWN_TMUX (über capo._tmux_befehl).
    monkeypatch.undo()
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "linux")
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "start-sperren"))

    stub_status = tmp_path / "tmux_stub_status.txt"
    stub_py = tmp_path / "tmux_stub_h2.py"
    stub_py.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        f"daten = Path({str(stub_status)!r}).read_text(encoding='utf-8')\n"
        "if daten == 'NO_SERVER':\n"
        "    print('no server running on /tmp/tmux', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "print(daten, end='')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TO_SPAWN_TMUX", json.dumps([sys.executable, str(stub_py)]))

    # (a) Aktive Spec-Sitzung über TO_SPAWN_TMUX -> True.
    stub_status.write_text(f"spec-{kurz}-42\n", encoding="utf-8")
    assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is True

    # (b) Kein tmux-Server, keine Sperren -> False.
    stub_status.write_text("NO_SERVER", encoding="utf-8")
    assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is False

    # (c) Ungehaltenes altes Sperrfile -> False; aktiv gehaltene Leitstand-Sperre -> True.
    sperre_datei = repo / ".to-spawn" / "leitstand" / "sitzung-7.sperre"
    sperre_datei.parent.mkdir(parents=True)
    sperre_datei.write_text("", encoding="utf-8")
    assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is False

    halter_fertig = tmp_path / "sperre_aktiv.txt"
    halter_stopp = tmp_path / "sperre_stopp.txt"
    halter = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys, time; from pathlib import Path; "
                f"sys.path.insert(0, {str(SKILL)!r}); from to_spawn import sperre; "
                f"p = Path({str(sperre_datei)!r}); ready = Path({str(halter_fertig)!r}); "
                f"stop = Path({str(halter_stopp)!r});\n"
                "with sperre.halte(p, warten=2.0) as ok:\n"
                "    assert ok\n"
                "    ready.write_text('ok', encoding='utf-8')\n"
                "    while not stop.exists():\n"
                "        time.sleep(0.05)\n"
            ),
        ]
    )
    try:
        for _ in range(100):
            if halter_fertig.is_file():
                break
            import time

            time.sleep(0.05)
        assert halter_fertig.is_file()
        assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is True
    finally:
        halter_stopp.write_text("1", encoding="utf-8")
        halter.wait(timeout=10)

    assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is False

    # (d) Aktiv gehaltene wache-*-Start-Sperre -> True.
    wache_sperre = startstelle.sperr_datei("wache-7", gh.repo_aus_origin(repo) or "")
    wache_sperre.parent.mkdir(parents=True, exist_ok=True)
    wache_fertig = tmp_path / "wache_aktiv.txt"
    wache_stopp = tmp_path / "wache_stopp.txt"
    wache_halter = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import sys, time; from pathlib import Path; "
                f"sys.path.insert(0, {str(SKILL)!r}); from to_spawn import sperre; "
                f"p = Path({str(wache_sperre)!r}); ready = Path({str(wache_fertig)!r}); "
                f"stop = Path({str(wache_stopp)!r});\n"
                "with sperre.halte(p, warten=2.0) as ok:\n"
                "    assert ok\n"
                "    ready.write_text('ok', encoding='utf-8')\n"
                "    while not stop.exists():\n"
                "        time.sleep(0.05)\n"
            ),
        ]
    )
    try:
        for _ in range(100):
            if wache_fertig.is_file():
                break
            import time

            time.sleep(0.05)
        assert wache_fertig.is_file()
        assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is True
    finally:
        wache_stopp.write_text("1", encoding="utf-8")
        wache_halter.wait(timeout=10)

    # (e) tmux fehlt (FileNotFoundError) unter Linux -> fail-closed (True).
    monkeypatch.setenv("TO_SPAWN_TMUX", str(tmp_path / "gibts-nicht-tmux"))
    assert hausmeister._hat_offene_spec_sitzung_fuer_repo(repo) is True


def test_h3_spec_aufraeumen_cross_spec_schutz_und_praefix_kollision_1_vs_10(welt: dict[str, Path]) -> None:
    """Manifest für Spec #1 (Ticket #2) räumt nur #1/#2 auf; #10 (Präfix-Kollision!) bleibt lokal + remote + WT stehen."""
    repo = welt["repo"]
    wt_basis = welt["wt"] / repo.name
    wt_basis.mkdir(parents=True, exist_ok=True)

    manifest_datei = repo / "docs" / "agents" / "manifests" / "spec-1.json"
    manifest_datei.parent.mkdir(parents=True, exist_ok=True)
    manifest_datei.write_text(
        json.dumps({"spec": 1, "tickets": {"2": {"title": "Eigenes Ticket"}}}, ensure_ascii=False),
        encoding="utf-8",
    )
    _git(repo, "add", "docs/agents/manifests/spec-1.json")
    _git(repo, "commit", "-q", "-m", "docs: Manifest spec-1")
    _git(repo, "push", "-q", "origin", "HEAD")

    wt_eigen = _ticket_worktree_mit_merge(repo, wt_basis, 2, "ticket/2-eigen")
    wt_fremd = _ticket_worktree_mit_merge(repo, wt_basis, 10, "ticket/10-fremd")

    for zweig, datei in (("ticket/1-uebergabe", "docs/u1.md"), ("ticket/10-uebergabe", "docs/u10.md")):
        _git(repo, "checkout", "-q", "-b", zweig)
        (repo / datei).write_text(zweig + "\n", encoding="utf-8")
        _git(repo, "add", datei)
        _git(repo, "commit", "-q", "-m", f"docs: {zweig}")
        _git(repo, "push", "-q", "origin", zweig)
        _git(repo, "checkout", "-q", "-")
        _git(repo, "merge", "-q", "--no-ff", zweig, "-m", f"merge {zweig}")
        _git(repo, "push", "-q", "origin", "HEAD")

    erg = hausmeister.spec_aufraeumen(repo, 1, loeschen=True)

    assert not wt_eigen.exists()
    assert wt_fremd.is_dir(), "Fremder Worktree wt-10 einer anderen Spec darf nicht gelöscht werden"

    lokale = set(_git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/ticket/").splitlines())
    remote = _git(repo, "ls-remote", "--heads", "origin", "refs/heads/ticket/*")

    assert "ticket/2-eigen" in erg.lokale_zweige_geloescht and "ticket/2-eigen" in erg.remote_zweige_geloescht
    assert "ticket/1-uebergabe" in erg.lokale_zweige_geloescht and "ticket/1-uebergabe" in erg.remote_zweige_geloescht
    assert "ticket/10-fremd" in lokale and any(z.endswith("refs/heads/ticket/10-fremd") for z in remote.splitlines())
    assert "ticket/10-uebergabe" in lokale and any(
        z.endswith("refs/heads/ticket/10-uebergabe") for z in remote.splitlines()
    )


def test_h3_spec_aufraeumen_ausgecheckt_schuetzt_remote_und_force_with_lease_greift(
    welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = welt["repo"]
    wt_basis = welt["wt"] / repo.name
    wt_basis.mkdir(parents=True, exist_ok=True)

    # 1. Ausgecheckter Zweig im schmutzigen Worktree bleibt auch remote geschützt.
    wt_schmutzig = _ticket_worktree_mit_merge(repo, wt_basis, 21, "ticket/21-ausgecheckt")
    (wt_schmutzig / "wip.txt").write_text("offen\n", encoding="utf-8")

    # 2. Gemergter Zweig für --force-with-lease-Prüfung (normal + Race-Simulation).
    _ticket_worktree_mit_merge(repo, wt_basis, 22, "ticket/22-lease-ok")
    _ticket_worktree_mit_merge(repo, wt_basis, 23, "ticket/23-lease-race")

    echt_git = hausmeister._git_spec_aufraeumen
    push_aufrufe: list[tuple[str, ...]] = []
    race_ausgeloest = False

    def ueberwacht(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        nonlocal race_ausgeloest
        if args[:1] == ("push",):
            push_aufrufe.append(args)
            if not race_ausgeloest and any("ticket/23-lease-race" in a for a in args):
                # Simuliere parallelen Push eines neuen Commits auf origin/ticket/23-lease-race genau vor dem Delete!
                race_ausgeloest = True
                klon2 = welt["tmp"] / "klon2"
                _git(welt["tmp"], "clone", "-q", str(welt["tmp"] / "fern.git"), str(klon2))
                _git(klon2, "config", "user.email", "race@example.invalid")
                _git(klon2, "config", "user.name", "Race")
                _git(klon2, "checkout", "-q", "ticket/23-lease-race")
                (klon2 / "neu_nach_pruefung.txt").write_text("wichtig\n", encoding="utf-8")
                _git(klon2, "add", "neu_nach_pruefung.txt")
                _git(klon2, "commit", "-q", "-m", "feat: neuer Commit im Race")
                _git(klon2, "push", "-q", "origin", "ticket/23-lease-race")
        return echt_git(cwd, *args)

    monkeypatch.setattr(hausmeister, "_git_spec_aufraeumen", ueberwacht)

    erg = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    remote = _git(repo, "ls-remote", "--heads", "origin", "refs/heads/ticket/*")

    # Ausgecheckter Zweig wurde remote NICHT gelöscht.
    assert any(z.endswith("refs/heads/ticket/21-ausgecheckt") for z in remote.splitlines())
    assert "ticket/21-ausgecheckt" not in erg.remote_zweige_geloescht

    # Normaler Zweig wurde mit --force-with-lease=refs/heads/...:<sha> :refs/heads/... gelöscht.
    ok_pushes = [a for a in push_aufrufe if any("ticket/22-lease-ok" in t for t in a)]
    assert len(ok_pushes) == 1
    assert ok_pushes[0][0] == "push"
    assert ok_pushes[0][1].startswith("--force-with-lease=refs/heads/ticket/22-lease-ok:")
    assert ok_pushes[0][2:] == ("origin", ":refs/heads/ticket/22-lease-ok")
    assert "ticket/22-lease-ok" in erg.remote_zweige_geloescht
    assert not any(z.endswith("refs/heads/ticket/22-lease-ok") for z in remote.splitlines())

    # Race-Zweig wurde durch --force-with-lease gerettet (neuer Commit auf origin überlebt!).
    assert "ticket/23-lease-race" not in erg.remote_zweige_geloescht
    assert any(z.endswith("refs/heads/ticket/23-lease-race") for z in remote.splitlines())
    assert any("ticket/23-lease-race" in f for f in erg.fehler), erg.fehler


def test_h4_tmux_socket_mismatch_session_id_fallback_custom_socket_und_o2_kein_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repo = tmp_path / "probe-h4"
    repo.mkdir()
    eigen = tmux_aufruf.sitzung_name(repo, 7)

    # 1. Socket-Mismatch (-L oder -S abweichend von $TMUX) -> _aktuelle_sitzung() liefert None ohne tmux-Aufruf.
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,5")
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.setattr(
        tmux_aufruf, "aufrufen", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("darf nicht aufrufen"))
    )

    monkeypatch.setenv("TO_SPAWN_TMUX", json.dumps(["tmux", "-L", "fremder-server"]))
    assert tmux_aufruf._aktuelle_sitzung() is None

    monkeypatch.setenv("TO_SPAWN_TMUX", json.dumps(["tmux", "-S", "/tmp/tmux-1000/anderer-socket"]))
    assert tmux_aufruf._aktuelle_sitzung() is None

    # 2. Fehlendes TMUX_PANE -> nutzt $5 aus $TMUX (teile[2]) als -t-Ziel; Custom-Socket landet als -S in run-shell -b.
    monkeypatch.delenv("TO_SPAWN_TMUX", raising=False)
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/custom-sock,123,5")
    aufrufe: list[tuple[str, ...]] = []

    def ersatz(*args: str, **_kwargs: object) -> str:
        aufrufe.append(args)
        if args[:2] == ("display-message", "-p"):
            return f"{eigen}\n"
        if args[0] == "list-panes":
            if args[args.index("-t") + 1] == f"={eigen}":
                return f"{repo}\n"
            raise tmux_aufruf.TmuxFehler("list-panes", "can't find session")
        return ""

    monkeypatch.setattr(tmux_aufruf, "aufrufen", ersatz)
    tmux_aufruf.spec_session_schliessen(repo, 7)

    assert ("display-message", "-p", "-t", "$5", "#{session_name}") in aufrufe
    run_shell = [a for a in aufrufe if a[0] == "run-shell"]
    assert len(run_shell) == 1
    assert "-S /tmp/tmux-1000/custom-sock" in run_shell[0][2], run_shell[0][2]

    # 3. O2: „nicht aufrufbar“ (z. B. Windows ohne tmux) erzeugt kein WARNING-Rauschen.
    def kein_tmux(*_args: str, **_kwargs: object) -> str:
        raise tmux_aufruf.TmuxFehler("list-panes", "nicht aufrufbar ([WinError 2] Datei nicht gefunden)")

    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(tmux_aufruf, "aufrufen", kein_tmux)
    with caplog.at_level(logging.WARNING, logger="to_spawn.tmux_aufruf"):
        tmux_aufruf.spec_session_schliessen(repo, 7)
    assert caplog.records == [], [r.getMessage() for r in caplog.records]


def test_h5_leere_repo_wt_ordner_schuetzt_ntfs_junction_und_windows_case_und_o3_o4(
    welt: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = welt["repo"]
    heim = welt["tmp"] / "heim-h5"
    (heim / "wt").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))

    # H5-a: NTFS-Junction bleibt unberührt, auch wenn leer.
    junction_ordner = heim / "wt" / repo.name
    junction_ordner.mkdir()
    _konfig(welt, worktree_basis=junction_ordner.as_posix())
    echt_junction = werkzeug._ist_junction
    monkeypatch.setattr(
        werkzeug,
        "_ist_junction",
        lambda p: True if Path(p).resolve() == junction_ordner.resolve() else echt_junction(p),
    )
    erg_j = hausmeister.spec_aufraeumen(repo, int(SPEC), loeschen=True)
    assert junction_ordner.is_dir() and erg_j.basis_ordner_entfernt == ()

    # H5-b: Unter Windows case-insensitiver Vergleich von eltern.name gegen repo_namen.
    monkeypatch.setattr(werkzeug, "_ist_junction", echt_junction)
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "win32")
    gross_ordner = welt["tmp"] / "wt-gross" / repo.name.upper()
    gross_ordner.mkdir(parents=True)
    entfernt = hausmeister._leere_repo_wt_ordner_entfernen(repo, [gross_ordner / "wt-99"])
    assert not gross_ordner.exists()
    assert gross_ordner in entfernt

    # O3: worktree_pfad nutzt dieselbe Basis-Logik wie worktree_basis.
    assert Path(config.worktree_pfad(7, repo)).parent == config.worktree_basis(repo)

    # O4: spec_aufraeumen_zeile meldet im Trockenlauf nie „fehlgeschlagen“.
    trocken_erg = hausmeister.SpecAufraeumErgebnis(
        staging_aufraeumen_befehl="stop-staging",
        live_aufraeumen_befehl="stop-live",
        trocken=True,
    )
    zeile = hausmeister.spec_aufraeumen_zeile(7, trocken_erg)
    assert "fehlgeschlagen" not in zeile, zeile
    assert "Übungs-Staging geplant [trocken]" in zeile
    assert "Übungs-Live geplant [trocken]" in zeile
