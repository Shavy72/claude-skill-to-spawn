"""Klasse 2 an der Handlung statt an Wörtern (#1031).

Harmlose Fragen mit früheren Klasse-2-Wörtern (Preis, Log, Löschen von Testdaten …) bleiben
Klasse 3: der Aufseher beantwortet sie, die Session liest die Antwort. Klasse 2 entsteht nur über
eine erklärte Handlung (``handlung``) oder ``klasse=2``; eine offene Klasse-2-Frage sperrt nur sich
selbst, nicht die übrigen Fragen desselben Tickets.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))

from to_spawn import briefkasten  # noqa: E402

TICKET = 1031

HARMLOSE_FRAGEN = (
    "master rot durch Depot/Serie/Preis-Tests, wer fixt?",
    "Speicher-Deckel gerissen, Log safe-deploy-pytest…, safe_deploy_vps.sh — Ort-Wahl GitHub?",
    "Darf ich die Testdaten löschen?",
)


def _einwerfen(monkeypatch: pytest.MonkeyPatch, hauptbaum: Path, frage: str, **kw: object) -> str:
    monkeypatch.setenv("TO_SPAWN_TICKET", str(TICKET))
    try:
        return briefkasten.einwerfen(TICKET, frage, "Vorschlag: weiterbauen", None, [], hauptbaum=hauptbaum, **kw)
    finally:
        monkeypatch.delenv("TO_SPAWN_TICKET")


def _klasse(hauptbaum: Path, frage_id: str) -> str:
    return next(o["klasse"] for o in briefkasten.offene([TICKET], hauptbaum=hauptbaum) if o["id"] == frage_id)


@pytest.mark.parametrize("frage", HARMLOSE_FRAGEN)
def test_harmlose_frage_bleibt_klasse_3(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, frage: str) -> None:
    fid = _einwerfen(monkeypatch, tmp_path, frage)
    assert _klasse(tmp_path, fid) == "3"
    briefkasten.antworten(TICKET, fid, "ja", ["Lastenheft L8"], "Klasse 3", hauptbaum=tmp_path)
    antwort = briefkasten.lesen(TICKET, fid, hauptbaum=tmp_path)
    assert isinstance(antwort, briefkasten.Antwort) and antwort.wahl == "ja"


def test_klasse_2_sperrt_nur_sich_selbst(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    live = _einwerfen(monkeypatch, tmp_path, "Spec auf Live schalten?", handlung="live")
    harmlos = _einwerfen(monkeypatch, tmp_path, HARMLOSE_FRAGEN[0])
    assert _klasse(tmp_path, live) == "2"
    assert _klasse(tmp_path, harmlos) == "3"

    briefkasten.antworten(TICKET, harmlos, "Leiter fixt", ["Bau-Log"], "Klasse 3", hauptbaum=tmp_path)
    antwort = briefkasten.lesen(TICKET, harmlos, hauptbaum=tmp_path)
    assert isinstance(antwort, briefkasten.Antwort) and antwort.wahl == "Leiter fixt"

    assert briefkasten.lesen(TICKET, live, hauptbaum=tmp_path) == briefkasten.NUTZER
    with pytest.raises(briefkasten.Verweigert):
        briefkasten.antworten(TICKET, live, "ja", ["Beleg"], "Grund", hauptbaum=tmp_path)
    assert briefkasten.ist_live_frage(next(o for o in _fragen(tmp_path) if o["id"] == live))


def test_unbekannte_handlung_wird_abgelehnt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _einwerfen(monkeypatch, tmp_path, "Frage", handlung="deploy")


def _fragen(hauptbaum: Path) -> list[dict[str, object]]:
    import json

    return json.loads((hauptbaum / briefkasten.datei_relativ(TICKET)).read_text(encoding="utf-8"))["fragen"]
