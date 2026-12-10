"""Hausmeister: Cursor-Rotation bei Platznot, gelöschter letzter Kandidat und .deploy_status.jsonl.

Prüft:
1. Bei ``platznot=True`` und blockierten ältesten Kandidaten rotiert der Cursor weiter,
   statt in jedem Lauf dieselben ersten ``max_kandidaten`` Ordner zu prüfen.
2. Wenn der letzte geprüfte Kandidat eines Laufs tatsächlich gelöscht wurde, merkt sich der
   Cursor den letzten verbliebenen Ordner (oder leert den Cursor, falls alle gelöscht wurden),
   damit der nächste Lauf nicht wieder vorne bei den blockierten Ordnern startet.
3. ``.deploy_status.jsonl`` gilt als bekanntes Erzeugnis (:data:`hausmeister.ERZEUGNISSE`).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from to_spawn import hausmeister


def _hausmeister_stubben(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frei: float) -> None:
    log_datei = tmp_path / "state" / "hausmeister.jsonl"
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_LOG", str(log_datei))
    monkeypatch.setattr(hausmeister, "_frei_anteil", lambda: frei)
    monkeypatch.setattr(hausmeister, "_sperre_nehmen", lambda: None)
    monkeypatch.setattr(hausmeister, "_kennzahl_schreiben", lambda *a, **k: None)
    monkeypatch.setattr(hausmeister, "_agy_session_heime_im_takt", lambda **k: None)
    monkeypatch.setattr(hausmeister.temp_ordner, "aufraeumen", lambda **k: None)
    monkeypatch.setattr(hausmeister, "_pt_reste_im_takt", lambda **k: None)
    monkeypatch.setattr(hausmeister, "_uebungs_live_im_takt", lambda **k: None)
    monkeypatch.setattr(hausmeister, "_temp_inodes_im_takt", lambda: None)
    monkeypatch.setattr(hausmeister, "_zweige_im_takt", lambda *a, **k: None)
    monkeypatch.setattr(hausmeister, "_zweig_pruefung_im_takt", lambda *a, **k: None)
    monkeypatch.setattr(hausmeister.uebergabe_sichern, "sichern", lambda **k: None)


def test_platznot_rotiert_ueber_blockierte_kandidaten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bei Platznot dürfen blockierte älteste Ordner die dahinterliegenden Kandidaten nicht verhungern lassen."""
    _hausmeister_stubben(tmp_path, monkeypatch, frei=0.04)
    ordner = [tmp_path / f"wt-{i}" for i in range(5)]
    for o in ordner:
        o.mkdir()

    # wt-0 ist am ältesten, wt-4 am jüngsten
    zeiten = {o: float(1000 + i) for i, o in enumerate(ordner)}
    monkeypatch.setattr(hausmeister, "_kandidaten", lambda: list(reversed(ordner)))
    monkeypatch.setattr(hausmeister, "_schliesszeit", lambda o: zeiten[o])

    besucht: list[list[str]] = []
    aktuell: list[str] = []

    def schein_aufraeumen(o: Path, **_kw: object) -> hausmeister.Ergebnis:
        aktuell.append(o.name)
        return hausmeister.Ergebnis(o, "bleibt", "blockiert", None, trocken=False, fuer_mensch=True)

    monkeypatch.setattr(hausmeister, "_aufraeumen", schein_aufraeumen)

    for _ in range(3):
        aktuell = []
        rund = hausmeister.rundgang(loeschen=True, max_kandidaten=2)
        assert rund.gelaufen
        besucht.append(list(aktuell))

    # Lauf 1 startet bei den ältesten (wt-0, wt-1), danach Rotation durch alle restlichen Kandidaten
    assert besucht[0] == ["wt-0", "wt-1"]
    assert besucht[1] == ["wt-2", "wt-3"]
    assert besucht[2][0] == "wt-4"
    assert {name for lauf in besucht for name in lauf} == {o.name for o in ordner}


def test_cursor_springt_ueber_geloeschten_letzten_kandidaten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wird der letzte Kandidat des Ausschnitts gelöscht, darf der nächste Lauf nicht wieder vorne hängen bleiben."""
    _hausmeister_stubben(tmp_path, monkeypatch, frei=0.04)
    ordner = [tmp_path / f"wt-{i}" for i in range(5)]
    for o in ordner:
        o.mkdir()
    vorhanden = list(ordner)
    zeiten = {o: float(1000 + i) for i, o in enumerate(ordner)}

    monkeypatch.setattr(hausmeister, "_kandidaten", lambda: list(vorhanden))
    monkeypatch.setattr(hausmeister, "_schliesszeit", lambda o: zeiten[o])

    besucht: list[list[str]] = []
    aktuell: list[str] = []

    def schein_aufraeumen(o: Path, **_kw: object) -> hausmeister.Ergebnis:
        aktuell.append(o.name)
        if o.name == "wt-1":
            vorhanden.remove(o)
            return hausmeister.Ergebnis(o, "gelöscht", "fertig", None, trocken=False)
        return hausmeister.Ergebnis(o, "bleibt", "blockiert", None, trocken=False, fuer_mensch=True)

    monkeypatch.setattr(hausmeister, "_aufraeumen", schein_aufraeumen)

    aktuell = []
    assert hausmeister.rundgang(loeschen=True, max_kandidaten=2).gelaufen
    besucht.append(list(aktuell))

    aktuell = []
    assert hausmeister.rundgang(loeschen=True, max_kandidaten=2).gelaufen
    besucht.append(list(aktuell))

    assert besucht[0] == ["wt-0", "wt-1"]
    assert besucht[1] == ["wt-2", "wt-3"]


def test_cursor_wird_geleert_wenn_alle_im_ausschnitt_geloescht(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Werden alle Kandidaten des Ausschnitts gelöscht, startet der nächste Lauf sauber beim neuen Anfang."""
    _hausmeister_stubben(tmp_path, monkeypatch, frei=0.04)
    ordner = [tmp_path / f"wt-{i}" for i in range(4)]
    for o in ordner:
        o.mkdir()
    vorhanden = list(ordner)
    zeiten = {o: float(1000 + i) for i, o in enumerate(ordner)}

    monkeypatch.setattr(hausmeister, "_kandidaten", lambda: list(vorhanden))
    monkeypatch.setattr(hausmeister, "_schliesszeit", lambda o: zeiten[o])

    besucht: list[list[str]] = []
    aktuell: list[str] = []

    def schein_aufraeumen(o: Path, **_kw: object) -> hausmeister.Ergebnis:
        aktuell.append(o.name)
        vorhanden.remove(o)
        return hausmeister.Ergebnis(o, "gelöscht", "fertig", None, trocken=False)

    monkeypatch.setattr(hausmeister, "_aufraeumen", schein_aufraeumen)

    for _ in range(2):
        aktuell = []
        assert hausmeister.rundgang(loeschen=True, max_kandidaten=2).gelaufen
        besucht.append(list(aktuell))

    assert besucht[0] == ["wt-0", "wt-1"]
    assert besucht[1] == ["wt-2", "wt-3"]


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
    }
    erg = subprocess.run(["git", *args], cwd=str(repo), env=env, capture_output=True, text=True, check=False)
    assert erg.returncode == 0, f"git {' '.join(args)} gescheitert: {erg.stderr}"
    return erg.stdout


def test_deploy_status_jsonl_ist_bekanntes_erzeugnis(tmp_path: Path) -> None:
    """Eine ignorierte ``.deploy_status.jsonl`` blockiert das Aufräumen eines Worktrees nicht."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare", "-q", "-b", "main")

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / ".gitignore").write_text("/.deploy_status.jsonl\n", encoding="utf-8")
    (repo / "README.md").write_text("hallo\n", encoding="utf-8")
    _git(repo, "add", ".gitignore", "README.md")
    _git(repo, "commit", "-q", "-m", "basis")
    _git(repo, "push", "-q", "-u", "origin", "main")

    (repo / ".deploy_status.jsonl").write_text('{"phase":"ende"}\n', encoding="utf-8")

    koepfe, zu_sichern, _alle, _vorher = hausmeister._ungesichertes(repo, ist_worktree=True, ticket=1867)
    assert koepfe == []
    assert zu_sichern is False
