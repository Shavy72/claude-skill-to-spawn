"""Spec-Lage: die eine Stelle, die weiß, ob eine Spec gerade eine Maschine braucht (#1060).

:func:`lage` liest GitHub, Manifest und Briefkasten und antwortet mit genau einem Zustand:

- ``arbeit`` — Aufseher oder Bau-Session haben etwas zu tun (auch: nur der Spec-Abschluss fehlt).
- ``mensch`` — jedes offene Ticket wartet nur auf den Menschen.
- ``zu`` — das Spec-Issue ist geschlossen.
- ``unklar`` — etwas war nicht lesbar; Aufrufer tun dann nichts.

Nur lesend, ohne Zustandsdatei: derselbe Stand ergibt immer dieselbe Antwort. Im Zweifel nie
``mensch``. Mensch und Maschinen teilen sich ein GitHub-Konto, getrennt wird nur über die Marken in
:mod:`capo`. Als „Antwort bearbeitet“ zählt nur ein Kommentar von Aufseher oder Bau-Session: die
Deploy-Schlange und der Aufpasser melden sich von allein und würden sonst Antworten verschlucken.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from to_spawn import befugnis, briefkasten, capo, gh, manifest, ticket_zustand

log = logging.getLogger(__name__)

Zustand = Literal["arbeit", "mensch", "zu", "unklar"]

#: Kommentare, die belegen, dass jemand eine Antwort des Menschen gesehen hat.
_BEARBEITER_KOEPFE: tuple[str, ...] = (*capo.AUFSEHER_KOEPFE, capo.SESSION_KOPF)
_MASCHINEN_KOEPFE: tuple[str, ...] = (*capo.EIGENE_KOEPFE, capo.SESSION_KOPF)
#: Zeichen am Anfang einer Deploy-Meldung. „🧪 auf Staging“ hebt eine Ablehnung bewusst nicht auf:
#: der Dienst schreibt es bei jedem Sammelstand, auch wenn der neue Zweig des Tickets abgelehnt ist.
_ABLEHNUNG = ("🚫", "🔴", "🧩", "🧱", "⚠️")
_GRUEN = ("🟢", "🚀")


@dataclass(frozen=True)
class SpecLage:
    """Ergebnis von :func:`lage`; ``grund`` ist ein kurzer Satz fürs Log."""

    zustand: Zustand
    grund: str


class _Unlesbar(Exception):
    """Eine Quelle fehlt oder ist kaputt; :func:`lage` macht daraus ``unklar``."""


def lage(repo: Path, spec: int) -> SpecLage:
    """Zustand der Spec ``spec``; ``repo`` ist der Klon mit Manifest und Briefkasten. Wirft nicht."""
    try:
        return _lage(repo, spec)
    except _Unlesbar as fehler:
        log.warning("Spec #%s: Lage unklar — %s", spec, fehler)
        return SpecLage("unklar", str(fehler))
    except Exception as fehler:  # noqa: BLE001 — Zusage an Aufrufer: unlesbar heißt „nichts tun“, nie Absturz
        log.warning("Spec #%s: Lage unklar — %r", spec, fehler, exc_info=True)
        return SpecLage("unklar", f"unerwarteter Fehler: {fehler!r}")


def _lage(repo: Path, spec: int) -> SpecLage:
    gh_repo = gh.repo_aus_origin(repo)
    if not gh_repo:
        raise _Unlesbar("GitHub-Repo nicht bestimmbar")
    if ticket_zustand.endgueltig_zu(_issue(gh_repo, spec)):
        return SpecLage("zu", f"Spec #{spec} ist geschlossen")
    offen = {n: t for n, t in _tickets(repo, gh_repo, spec).items() if not ticket_zustand.endgueltig_zu(t)}
    if not offen:
        return SpecLage("arbeit", "alle Tickets zu, Spec-Abschluss fehlt")
    checkpoint = ticket_zustand.abnahme_label(repo)
    unlesbar: list[str] = []
    for n, ticket in sorted(offen.items()):
        try:
            grund = _arbeitsgrund(repo, gh_repo, n, ticket, checkpoint)
        except _Unlesbar as fehler:  # ein anderes Ticket kann trotzdem sicher Arbeit haben
            unlesbar.append(str(fehler))
            continue
        if grund:
            return SpecLage("arbeit", f"#{n}: {grund}")
    if unlesbar:
        raise _Unlesbar("; ".join(unlesbar))
    return SpecLage("mensch", "nur der Mensch offen: " + ", ".join(f"#{n}" for n in sorted(offen)))


def _issue(gh_repo: str, n: int) -> dict[str, Any]:
    daten = gh.json_lauf(["api", f"repos/{gh_repo}/issues/{n}"])
    if not isinstance(daten, dict) or "state" not in daten:
        raise _Unlesbar(f"Issue #{n} nicht lesbar")
    return daten


def _tickets(repo: Path, gh_repo: str, spec: int) -> dict[int, dict[str, Any]]:
    """Sub-Issues und Manifest-Tickets; gelbe Folge-Tickets stehen nur im Manifest."""
    kinder = capo.kinder(gh_repo, spec)
    if kinder is None:
        raise _Unlesbar(f"Sub-Issues von #{spec} nicht lesbar")
    try:
        nummern = [int(n) for n in manifest.lade_manifest(repo, spec)["tickets"] if str(n).isdigit()]
    except (OSError, ValueError) as fehler:
        raise _Unlesbar(f"Manifest nicht lesbar: {fehler}") from fehler
    tickets = {int(k["number"]): k for k in kinder}
    return tickets | {n: _issue(gh_repo, n) for n in nummern if n not in tickets}


def _arbeitsgrund(repo: Path, gh_repo: str, n: int, ticket: Mapping[str, Any], checkpoint: str) -> str:
    """Warum dieses offene Ticket eine Maschine braucht; ``""`` = es wartet nur auf den Menschen."""
    fragen = briefkasten.offene([n], hauptbaum=repo)
    if any(not f["id"] for f in fragen):
        raise _Unlesbar(f"Briefkasten von #{n} nicht lesbar")
    if any(f["klasse"] != "2" for f in fragen):
        return "offene Frage an den Aufseher"
    staging = ticket_zustand.fertig_gebaut(ticket)
    if not (fragen or staging or ticket_zustand.ist_abnahme(ticket, checkpoint_label=checkpoint)):
        return "in Bau"
    kommentare = _kommentare(gh_repo, n)
    if any(not _weitergereicht(f["id"], kommentare) for f in fragen):
        return "Frage noch nicht an den Menschen gereicht"
    if staging and _abgelehnt(kommentare):
        return "Zweig nach staging:fertig abgelehnt"
    if _antwort_offen(repo, n, kommentare):
        return "neue Antwort des Menschen"
    return ""


def _kommentare(gh_repo: str, n: int) -> list[tuple[datetime, str]]:
    """(Zeit, Text) aller Kommentare von Repo-Beteiligten, älteste zuerst."""
    roh = capo.issue_kommentare(gh_repo, n)
    if roh is None:
        raise _Unlesbar(f"Kommentare von #{n} nicht lesbar")
    return sorted(((_zeit(k.get("created_at"), n), str(k.get("body") or "").lstrip()) for k in roh), key=lambda k: k[0])


def _zeit(text: Any, n: int) -> datetime:
    zeit = capo._zeit(text)
    if zeit is None:
        raise _Unlesbar(f"Zeitangabe an #{n} nicht lesbar: {text!r}")
    return zeit


def _weitergereicht(frage_id: str, kommentare: list[tuple[datetime, str]]) -> bool:
    """Gleicher Beleg wie im Takt (``waechter_takt._belegte``): Kommentar an den Nutzer mit der Kennung."""
    return any(befugnis.KLASSE_2_KOMMENTAR in text and frage_id in text for _, text in kommentare)


def _abgelehnt(kommentare: list[tuple[datetime, str]]) -> bool:
    """Ist die jüngste wertende Meldung der Deploy-Schlange eine Ablehnung?"""
    wertend = [t for _, t in kommentare if t.startswith(capo.DEPLOY_KOEPFE) and t.startswith(_ABLEHNUNG + _GRUEN)]
    return bool(wertend) and wertend[-1].startswith(_ABLEHNUNG)


def _antwort_offen(repo: Path, n: int, kommentare: list[tuple[datetime, str]]) -> bool:
    """Kam vom Menschen etwas (Kommentar oder Briefkasten-Antwort) nach dem letzten Bearbeiter-Kommentar?"""
    antworten = [zeit for zeit, text in kommentare if not text.startswith(_MASCHINEN_KOEPFE)]
    antworten += [
        _zeit(e["ts"], n) for e in briefkasten.liste([n], hauptbaum=repo) if e["wer"] == briefkasten.NUTZER_VON
    ]
    bearbeitet = [zeit for zeit, text in kommentare if text.startswith(_BEARBEITER_KOEPFE)]
    return bool(antworten) and (not bearbeitet or max(antworten) > max(bearbeitet))
