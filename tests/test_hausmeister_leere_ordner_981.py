"""Hausmeister #981: leere Ordner (z. B. ``~/wt/to-spawn-probe-8-*``) ohne git-Worktree-Eintrag
und ohne offene Sitzung/Prozess werden entfernt und im Protokoll dokumentiert.

Schutz-Regeln:
- Nicht-leere Ordner ohne Git bleiben geschützt.
- Leere Ordner mit laufendem Prozess, offener tmux-Spec-Sitzung, aktivem git-Worktree-Eintrag,
  als Symlink, außerhalb des Aufräum-Bereichs, mit geschütztem Hauptrepo-Namen oder bei
  Lesefehler (fail-closed) bleiben stehen.
"""

# ruff: noqa: F811 — ``welt``/``haupt_bekannt`` kommen als Fixtures aus #1368/#196.
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_hausmeister_196 import haupt_bekannt  # noqa: F401
from test_hausmeister_1368 import Welt, welt  # noqa: F401

from to_spawn import hausmeister

TAG = 24 * 3600.0


def _log_zeilen(welt: Welt) -> list[dict[str, object]]:
    if not welt.log.is_file():
        return []
    return [json.loads(z) for z in welt.log.read_text(encoding="utf-8").splitlines() if z.strip()]


def test_leerer_probe_ordner_wird_entfernt_und_protokolliert(welt: Welt) -> None:
    ordner = welt.heim / "wt" / "to-spawn-probe-8-mit"
    ordner.mkdir(parents=True)

    trocken = welt.aufraeumen(ordner, loeschen=False)
    assert trocken.art == "gelöscht" and trocken.trocken and not trocken.fehler, trocken.grund
    assert "leer" in trocken.grund.lower()
    assert ordner.is_dir(), "Probelauf darf nicht löschen"

    echt = welt.aufraeumen(ordner, loeschen=True)
    assert echt.art == "gelöscht" and not echt.trocken and not echt.fehler, echt.grund
    assert "leer" in echt.grund.lower()
    assert not ordner.exists()

    zeilen = _log_zeilen(welt)
    assert len(zeilen) == 2
    assert zeilen[0]["art"] == "würde gelöscht" and zeilen[0]["trocken"] is True
    assert zeilen[1]["art"] == "gelöscht" and zeilen[1]["trocken"] is False
    assert zeilen[1]["fehler"] is False


def test_leere_probe_ordner_im_rundgang_aufraeumen_alles(welt: Welt) -> None:
    mit = welt.heim / "wt" / "to-spawn-probe-8-mit"
    ohne = welt.heim / "wt" / "to-spawn-probe-8-ohne"
    mit.mkdir(parents=True)
    ohne.mkdir(parents=True)

    ergebnisse = {Path(e.ordner).name: e for e in hausmeister.aufraeumen_alles(loeschen=True, jetzt=welt.jetzt)}
    assert ergebnisse["to-spawn-probe-8-mit"].art == "gelöscht"
    assert ergebnisse["to-spawn-probe-8-ohne"].art == "gelöscht"
    assert not mit.exists()
    assert not ohne.exists()


def test_nicht_leerer_ordner_ohne_git_bleibt_geschuetzt(welt: Welt) -> None:
    mit_datei = welt.heim / "wt" / "to-spawn-probe-8-datei"
    mit_datei.mkdir(parents=True)
    (mit_datei / "notiz.txt").write_text("inhalt\n", encoding="utf-8")

    mit_unterordner = welt.heim / "wt" / "to-spawn-probe-8-unter"
    (mit_unterordner / "leer-drin").mkdir(parents=True)

    welt.jetzt += 30 * TAG

    for ordner in (mit_datei, mit_unterordner):
        r = welt.aufraeumen(ordner, loeschen=True)
        assert r.art == "bleibt" and r.fuer_mensch and not r.fehler, r
        assert ordner.is_dir()


def test_leerer_ordner_mit_laufendem_prozess_bleibt_geschuetzt(welt: Welt) -> None:
    ordner = welt.heim / "wt" / "to-spawn-probe-8-aktiv"
    ordner.mkdir(parents=True)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=ordner)
    try:
        r = welt.aufraeumen(ordner, loeschen=True)
        assert r.art == "bleibt" and "Prozess" in r.grund, r.grund
        assert ordner.is_dir()
    finally:
        proc.kill()
        proc.wait()


def test_leerer_ordner_mit_offener_tmux_sitzung_bleibt_geschuetzt(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    ordner = welt.heim / "wt" / "to-spawn-probe-8-mit"
    ordner.mkdir(parents=True)
    echt_run = subprocess.run

    def mit_tmux(cmd: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["tmux", "list-sessions"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="spec-to-spawn-probe-8-mit-1\n", stderr="")
        return echt_run(cmd, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(hausmeister.subprocess, "run", mit_tmux)
    r = welt.aufraeumen(ordner, loeschen=True)
    assert r.art == "bleibt" and not r.fehler and "tmux-Sitzung" in r.grund, r
    assert ordner.is_dir()


def test_leerer_ordner_als_git_worktree_eingetragen_bleibt_geschuetzt(haupt_bekannt: Welt) -> None:
    welt = haupt_bekannt
    wt = welt.worktree(9810)
    # Alle Einträge inklusive ``.git``-Datei entfernen, Eintrag im Hauptrepo bleibt aber bestehen
    for eintrag in list(wt.iterdir()):
        if eintrag.is_dir() and not eintrag.is_symlink():
            shutil.rmtree(eintrag)
        else:
            eintrag.unlink()
    assert list(wt.iterdir()) == []

    r = welt.aufraeumen(wt, loeschen=True)
    assert r.art == "bleibt" and not r.fehler and "git-Worktree" in r.grund, r
    assert wt.is_dir()


def test_leerer_ordner_ausserhalb_bereich_und_geschuetzter_name_bleiben(welt: Welt) -> None:
    draussen = welt.tmp / "draussen-leer"
    draussen.mkdir()
    r_draussen = welt.aufraeumen(draussen, loeschen=True)
    assert r_draussen.art == "bleibt" and "Aufräum-Bereich" in r_draussen.grund
    assert draussen.is_dir()

    geschuetzt_name = hausmeister._geschuetzte_ordner()[0]
    geschuetzt = welt.heim / "wt" / geschuetzt_name
    geschuetzt.mkdir(parents=True)
    r_geschuetzt = welt.aufraeumen(geschuetzt, loeschen=True)
    assert r_geschuetzt.art == "bleibt" and "geschützter Ordner" in r_geschuetzt.grund
    assert geschuetzt.is_dir()


def test_leerer_symlink_bleibt_geschuetzt(welt: Welt) -> None:
    ziel = welt.heim / "wt" / "ziel-leer"
    ziel.mkdir(parents=True)
    link = welt.heim / "wt" / "to-spawn-probe-8-link"
    try:
        link.symlink_to(ziel, target_is_directory=True)
    except OSError as fehler:
        pytest.skip(f"Symlink auf diesem System nicht anlegbar: {fehler}")

    r = welt.aufraeumen(link, loeschen=True)
    assert r.art == "bleibt" and "Symlink" in r.grund, r
    assert link.is_symlink() and ziel.is_dir()


def test_leerer_ordner_unlesbar_fail_closed(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    ordner = welt.heim / "wt" / "to-spawn-probe-8-zu"
    ordner.mkdir(parents=True)
    echt_scandir = os.scandir

    def gesperrt(pfad: os.PathLike[str] | str) -> os.ScandirIterator[str]:
        if hausmeister._pfad_schluessel(Path(pfad)) == hausmeister._pfad_schluessel(ordner):
            raise PermissionError("kein Leserecht")
        return echt_scandir(pfad)

    monkeypatch.setattr(os, "scandir", gesperrt)
    r = welt.aufraeumen(ordner, loeschen=True)
    assert r.art == "bleibt" and r.fehler, r
    assert ordner.is_dir()


def test_hausmeister_fangnetz_uebungs_live_nur_ohne_offene_spec_sitzung(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#981: Hausmeister-Fangnetz führt live.aufraeumen nur im Echtlauf ohne offene spec-*-Sitzung aus."""
    from to_spawn import config

    haupt = welt.tmp / "probe-fangnetz"
    (haupt / ".git").mkdir(parents=True)
    marker = welt.tmp / "fangnetz_live.txt"
    skript = welt.tmp / "fangnetz_live.py"
    skript.write_text(
        f"from pathlib import Path\nPath({marker.as_posix()!r}).write_text('ok', encoding='utf-8')\n",
        encoding="utf-8",
    )
    befehl = f'"{Path(sys.executable).as_posix()}" "{skript.as_posix()}"'
    konfig_datei = haupt / ".to-spawn" / "config.json"
    konfig_datei.parent.mkdir(parents=True, exist_ok=True)
    konfig_datei.write_text(
        json.dumps({"live": {"befehl": "true", "aufraeumen": befehl}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_HAUPTREPOS", str(haupt))
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "linux")

    # Offene Spec-Sitzung für dieses Repo → Fangnetz darf live.aufraeumen NICHT starten.
    kurz = config.repo_kurzname(haupt)
    monkeypatch.setattr(hausmeister, "_tmux_sitzungen", lambda: [f"spec-{kurz}-1"])
    hausmeister.aufraeumen_alles(loeschen=True, jetzt=welt.jetzt)
    assert not marker.exists(), "Bei offener spec-*-Sitzung darf live.aufraeumen nicht laufen"

    # Ohne offene Sitzung, aber Trockenlauf → nichts starten.
    monkeypatch.setattr(hausmeister, "_tmux_sitzungen", list)
    hausmeister.aufraeumen_alles(loeschen=False, jetzt=welt.jetzt)
    assert not marker.exists(), "Im Trockenlauf darf live.aufraeumen nicht laufen"

    # Ohne offene Sitzung, Echtlauf → Fangnetz räumt auf.
    hausmeister.aufraeumen_alles(loeschen=True, jetzt=welt.jetzt)
    assert marker.is_file() and marker.read_text(encoding="utf-8") == "ok"
