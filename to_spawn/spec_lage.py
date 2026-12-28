"""Spec-Lage: die eine Stelle, die weiß, ob eine Spec gerade eine Maschine braucht (#1060).

:func:`lage` liest GitHub, Manifest und Briefkasten und antwortet mit genau einem Zustand:

- ``arbeit`` — Aufseher oder Bau-Session haben etwas zu tun (auch: nur der Spec-Abschluss fehlt).
- ``mensch`` — jedes offene Ticket wartet nur auf den Menschen, und er wurde nachweislich gefragt.
- ``zu`` — das Spec-Issue ist geschlossen.
- ``unklar`` — etwas war nicht lesbar; Aufrufer tun dann nichts.

Nur lesend, ohne Zustandsdatei: derselbe Stand ergibt immer dieselbe Antwort. Im Zweifel nie
``mensch``. Mensch und Maschinen teilen sich ein GitHub-Konto, getrennt wird nur über die Marken in
:mod:`capo`. Als „Antwort bearbeitet“ zählt nur ein Kommentar von Aufseher oder Bau-Session: die
Deploy-Schlange und der Aufpasser melden sich von allein und würden sonst Antworten verschlucken.

Eine Frage an einem offenen Ticket oder am Spec-Issue reicht für die ganze Spec. Sie gilt für ein
Ticket, bis dessen eigener Stand sich ändert (``staging:fertig`` neu gesetzt, eigener Zweig grün
auf master). Sammelstände (🧪) nennen auch fremde Specs und entwerten darum keine Frage.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from to_spawn import befugnis, briefkasten, capo, config, gh, manifest, ticket_zustand

log = logging.getLogger(__name__)

Zustand = Literal["arbeit", "mensch", "zu", "unklar"]

#: Kommentare, die belegen, dass jemand eine Antwort des Menschen gesehen hat.
_BEARBEITER_KOEPFE: tuple[str, ...] = (*capo.AUFSEHER_KOEPFE, capo.SESSION_KOPF)
_MASCHINEN_KOEPFE: tuple[str, ...] = (*capo.EIGENE_KOEPFE, capo.SESSION_KOPF)
#: Zeichen am Anfang einer Deploy-Meldung. „🧪 auf Staging“ hebt eine Ablehnung bewusst nicht auf:
#: der Dienst schreibt es bei jedem Sammelstand, auch wenn der neue Zweig des Tickets abgelehnt ist.
_ABLEHNUNG = ("🚫", "🔴", "🧩", "🧱", "⚠️")
_AUF_MASTER = "🟢"
_LIVE = "🚀"
_GRUEN = (_AUF_MASTER, _LIVE)
#: So kündigt der Aufseher laut seinem Auftrag (``skripte/wache.py``, „Checkpoints“) eine Abnahme an.
_TEILABNAHME = tuple(f"{kopf} Teilabnahme bereit" for kopf in capo.AUFSEHER_KOEPFE)

Kommentare = list[tuple[datetime, str]]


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
    return _offene_lage(repo, gh_repo, spec, offen)


def _offene_lage(repo: Path, gh_repo: str, spec: int, offen: dict[int, dict[str, Any]]) -> SpecLage:
    """Lage einer offenen Spec mit offenen Tickets. Sichere Arbeit an einer Stelle schlägt Unlesbares."""
    unlesbar: list[str] = []
    checkpoint = ticket_zustand.abnahme_label(repo)
    blockiert: dict[int, set[int]] = {}
    for n, ticket in sorted(offen.items()):
        try:
            if _fragen(repo, n) or ticket_zustand.fertig_gebaut(ticket) or _menschen_label(ticket):
                continue
            blocker = _offene_blocker(gh_repo, n)
        except _Unlesbar as fehler:
            unlesbar.append(str(fehler))
            continue
        if blocker:
            blockiert[n] = blocker
        elif not ticket_zustand.ist_abnahme(ticket, checkpoint_label=checkpoint):
            return SpecLage("arbeit", f"#{n}: in Bau")
    if fest := _nicht_nur_hinter_wartenden(blockiert, set(offen)):
        return SpecLage("arbeit", f"#{min(fest)}: in Bau (Blocker außerhalb der wartenden Tickets)")

    kommentare: dict[int, Kommentare] = {}
    for n in (spec, *sorted(set(offen) - set(blockiert))):
        try:
            kommentare[n] = _kommentare(gh_repo, n)
        except _Unlesbar as fehler:
            unlesbar.append(str(fehler))
    gefragt = _letzte_frage(repo, kommentare)
    for n, texte in kommentare.items():
        try:
            grund = _reaktionsgrund(repo, n, texte, gefragt)
            if not grund and n in offen:
                grund = _ticketgrund(repo, n, offen[n], texte, gefragt)
        except _Unlesbar as fehler:
            unlesbar.append(str(fehler))
            continue
        if grund:
            return SpecLage("arbeit", f"#{n}: {grund}")
    if unlesbar:  # „nicht gefragt“ wäre nur geraten: die Frage kann an der unlesbaren Stelle stehen
        raise _Unlesbar("; ".join(unlesbar))
    for n in sorted(set(offen) - set(blockiert)):
        if not _wurde_gefragt(repo, gh_repo, n, offen[n], kommentare[n], gefragt):
            return SpecLage("arbeit", f"#{n}: Abnahme noch nicht vorbereitet")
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


def _fragen(repo: Path, n: int) -> list[dict[str, str]]:
    fragen = briefkasten.offene([n], hauptbaum=repo)
    if any(not f["id"] for f in fragen):
        raise _Unlesbar(f"Briefkasten von #{n} nicht lesbar")
    return fragen


def _menschen_label(ticket: Mapping[str, Any]) -> bool:
    return bool(ticket_zustand.label_namen(ticket) & capo._OOM_STOPP_LABELS)


def _offene_blocker(gh_repo: str, n: int) -> set[int]:
    kanten = gh.blocked_by(gh_repo, str(n))
    if kanten is None:
        raise _Unlesbar(f"Blocker von #{n} nicht lesbar")
    return set(gh.offene_blocker(kanten))


def _nicht_nur_hinter_wartenden(blockiert: Mapping[int, set[int]], offen: set[int]) -> set[int]:
    """Blockierte Tickets, deren Kette nicht vollständig bei wartenden Tickets der Spec endet (auch Kreise)."""
    wartend = offen - set(blockiert)
    while neu := {n for n, blocker in blockiert.items() if n not in wartend and blocker <= wartend}:
        wartend |= neu
    return set(blockiert) - wartend


def _reaktionsgrund(repo: Path, n: int, kommentare: Kommentare, gefragt: datetime | None) -> str:
    """Hat der Mensch an diesem Issue (Ticket oder Spec) etwas gesagt, das noch Arbeit auslöst?"""
    if _antwort_offen(repo, n, kommentare):
        return "neue Antwort des Menschen"
    if capo.live_freigabe(config.lade(repo).get("vps") or {}, n):
        return "Live-Freigabe erteilt, Live oder Abschluss fehlt"
    vom_menschen = [k for k in kommentare if not k[1].startswith(_MASCHINEN_KOEPFE)]
    if vom_menschen and capo.ist_abnahme_passt(vom_menschen[-1][1]) and _nach(vom_menschen[-1][0], gefragt):
        return "Abnahme erteilt, Live oder Abschluss fehlt"
    return ""


def _ticketgrund(
    repo: Path, n: int, ticket: Mapping[str, Any], kommentare: Kommentare, gefragt: datetime | None
) -> str:
    """Braucht dieses offene Ticket nach Briefkasten und Deploy-Meldungen eine Maschine?"""
    fragen = _fragen(repo, n)
    if any(f["klasse"] != "2" for f in fragen):
        return "offene Frage an den Aufseher"
    if any(not _weitergereicht(f["id"], kommentare) for f in fragen):
        return "Frage noch nicht an den Menschen gereicht"
    if ticket_zustand.fertig_gebaut(ticket) and _abgelehnt(kommentare, gefragt):
        return "Zweig nach staging:fertig abgelehnt"
    live = _letzte(kommentare, _LIVE)
    if live and _nach(live, gefragt) and _nach(live, _letzte(kommentare, _BEARBEITER_KOEPFE)):
        return "live gemeldet, Abschluss fehlt"
    return ""


def _wurde_gefragt(
    repo: Path, gh_repo: str, n: int, ticket: Mapping[str, Any], kommentare: Kommentare, gefragt: datetime | None
) -> bool:
    """Weiß der Mensch, dass dieses Ticket auf ihn wartet?"""
    if _menschen_label(ticket) or _fragen(repo, n):
        return True
    if gefragt is None or not ticket_zustand.fertig_gebaut(ticket):
        return gefragt is not None
    gruen = _letzte(kommentare, _AUF_MASTER)
    return gefragt > _staging_seit(gh_repo, n) and _nach(gefragt, gruen)


def _letzte_frage(repo: Path, kommentare: Mapping[int, Kommentare]) -> datetime | None:
    """Jüngste Frage des Aufsehers in der Spec; ``None``, wenn keine da oder „braucht den Nutzer“ beantwortet ist.

    Eine Antwort auf „braucht den Nutzer“ gibt den Ball zurück an die Maschinen. „Teilabnahme bereit“
    gilt trotz Rückfragen weiter, denn die Abnahme steht dann noch aus.
    """
    fragen = [
        (zeit, n, text.startswith(befugnis.KLASSE_2_KOMMENTAR))
        for n, texte in kommentare.items()
        for zeit, text in texte
        if text.startswith((*_TEILABNAHME, befugnis.KLASSE_2_KOMMENTAR))
    ]
    if not fragen:
        return None
    zeit, n, einmalig = max(fragen)
    if einmalig and any(antwort > zeit for antwort in _antworten(repo, n, kommentare[n])):
        return None
    return zeit


def _letzte(kommentare: Kommentare, koepfe: str | tuple[str, ...]) -> datetime | None:
    return max((zeit for zeit, text in kommentare if text.startswith(koepfe)), default=None)


def _nach(zeit: datetime, andere: datetime | None) -> bool:
    return andere is None or zeit > andere


def _staging_seit(gh_repo: str, n: int) -> datetime:
    """Wann bekam #n zuletzt ``staging:fertig``?"""
    seiten = gh.json_lauf(["api", f"repos/{gh_repo}/issues/{n}/events?per_page=100", "--paginate", "--slurp"])
    zeiten = [
        _zeit(e.get("created_at"), n)
        for seite in (seiten if isinstance(seiten, list) else [])
        for e in seite
        if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == ticket_zustand.STAGING_FERTIG_LABEL
    ]
    if not zeiten:
        raise _Unlesbar(f"Zeitpunkt von {ticket_zustand.STAGING_FERTIG_LABEL} an #{n} nicht lesbar")
    return max(zeiten)


def _kommentare(gh_repo: str, n: int) -> Kommentare:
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


def _weitergereicht(frage_id: str, kommentare: Kommentare) -> bool:
    """Gleicher Beleg wie im Takt (``waechter_takt._belegte``): Kommentar an den Nutzer mit der Kennung."""
    return any(befugnis.KLASSE_2_KOMMENTAR in text and frage_id in text for _, text in kommentare)


def _abgelehnt(kommentare: Kommentare, gefragt: datetime | None) -> bool:
    """Ist die jüngste wertende Deploy-Meldung eine Ablehnung, die der Aufseher bei seiner Frage noch nicht kannte?

    Rot vom Deploy-Dienst betrifft den Sammelstand, nicht dieses Ticket, und zählt deshalb nicht.
    """
    wertend = [
        k
        for k in kommentare
        if k[1].startswith(capo.DEPLOY_KOEPFE)
        and k[1].startswith(_ABLEHNUNG + _GRUEN)
        and not k[1].startswith("🔴 Deploy-Dienst")
    ]
    return bool(wertend) and wertend[-1][1].startswith(_ABLEHNUNG) and _nach(wertend[-1][0], gefragt)


def _antworten(repo: Path, n: int, kommentare: Kommentare) -> list[datetime]:
    """Zeiten aller Äußerungen des Menschen an #n (Kommentar oder Briefkasten-Antwort)."""
    return [zeit for zeit, text in kommentare if not text.startswith(_MASCHINEN_KOEPFE)] + [
        _zeit(e["ts"], n) for e in briefkasten.liste([n], hauptbaum=repo) if e["wer"] == briefkasten.NUTZER_VON
    ]


def _antwort_offen(repo: Path, n: int, kommentare: Kommentare) -> bool:
    """Kam vom Menschen etwas nach dem letzten Kommentar von Aufseher oder Bau-Session?"""
    antworten = _antworten(repo, n, kommentare)
    return bool(antworten) and _nach(max(antworten), _letzte(kommentare, _BEARBEITER_KOEPFE))
