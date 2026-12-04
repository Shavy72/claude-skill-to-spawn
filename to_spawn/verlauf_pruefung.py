"""Was hat seit der letzten weitergegebenen Frage kein Mensch geprüft? (#372, #389 Variante E)

Eine Fenster-Frage ist Klasse 2, wenn die Session seit der Stelle, die der Leiter zuletzt
weitergegeben hat, eine Werkzeug-Handlung ausgeführt hat, die nicht auf der Erlaubt-Liste steht
(:func:`erlaubt.unbekannt`, Variante E). Der Text der Frage zählt nie (#1031: Mechanik statt
Wortliste). Quelle ist das Transkript der
Session, nicht der Fenster-Text: wer etwas ins Fenster getippt hat (Mensch, Aufpasser,
Aufseher, Entscheider), spielt keine Rolle — Eingaben sind nie eine Grenze und werden nicht
durchsucht.

Durchsucht werden Einträge ``type=assistant`` ohne ``isApiErrorMessage`` (auch Unter-Agenten:
``isSidechain`` und ``<sessionId>/subagents/*.jsonl`` ab dem Zeitpunkt der Stelle); nie ``user``
(Eingaben, Anstupser, ``tool_result``), nie ``thinking`` und keine reinen Text-Blöcke (ein Satz
ohne Werkzeug-Aufruf ist keine Handlung). Die Erlaubt-Liste lebt allein in :mod:`to_spawn.erlaubt`.
Die Stelle (``<sessionId>:<uuid>``) gehört dem Leiter; unbekannte uuid ⇒ ab Dateianfang. Fremde
sessionId (Ablösung, ``/clear``) ⇒ neue Datei ab Anfang UND Rest der alten Datei ab der Stelle;
fehlt die alte Datei ⇒ Klasse 2. Keine Stelle ⇒ zusätzlich die übrigen Session-Dateien des
Ordners, die kurz vor dem Start oder danach geschrieben wurden (T7d, :func:`_vorgaengerinnen`).
Eine kaputte Zeile mitten im Transkript nach der Stelle ⇒ Klasse 2.

Rückfall, wenn das Transkript nicht lesbar ist (keine Gesprächs-ID, Datei fehlt, keine Zeile
lesbar, letzte Zeile halb geschrieben): Fenster mit Verlauf (``capture-pane -J -S -2000``),
die Zeilen gelten als Befehle für :func:`befugnis.handlung_klasse_2` (Mechanik, kein Wort im
Text), ohne Grenze. Im Zweifel geht die Frage zum Menschen.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from to_spawn import aufpasser, befugnis, erlaubt, waechter_lauf

if TYPE_CHECKING:
    from to_spawn.aufseher_stand import Quellen

log = logging.getLogger("to_spawn.verlauf_pruefung")

#: ``bis`` im Rückfall: keine Stelle im Transkript, der nächste Lauf prüft wieder alles.
RUECKFALL = "fenster"
#: So weit liest der Rückfall zurück (tmux ``history-limit`` steht auf dem Bau-Server höher).
VERLAUF_ZEILEN = 2000
#: Grund, wenn weder Transkript noch Verlauf lesbar sind — fester Klasse-2-Befund.
UNGEPRUEFT = f"{befugnis.HANDLUNG_KOPF} Verlauf nicht lesbar — Live-Bezug ungeprüft"
#: Grund für eine unlesbare Zeile mitten im Transkript (nicht: halbe letzte Zeile = Schreib-Verzug).
KAPUTT = f"{befugnis.HANDLUNG_KOPF} Transkript-Zeile kaputt — Live-Bezug ungeprüft"
#: So lange vor dem Start der Session darf eine Vorgängerin ohne Stelle zuletzt geschrieben haben.
#: ponytail: festes Fenster statt Ticket-Start, Ticket-Start übergeben wenn Fehlalarm stört.
VORGAENGER_FENSTER_S = 3600
#: Platzhalter für eine kaputte Zeile in der Eintrags-Liste (Position zählt, siehe :func:`_lies`).
_KAPUTTE_ZEILE: dict[str, Any] = {"type": "kaputt"}


@dataclass(frozen=True)
class Pruefung:
    """``grund``: erste Klasse-2-Zeile seit der Stelle (``None`` = keine); ``bis``: neue Stelle."""

    grund: str | None
    bis: str


def pruefen(ziel: str, q: Quellen, stelle: str | None) -> Pruefung:
    """Klasse-2-Grund der Session im Fenster ``ziel`` seit ``stelle`` (siehe Modul-Doc)."""
    gefunden = _transkript(ziel, q)
    eintraege = _lies(gefunden[1]) if gefunden else None
    if gefunden is None or not eintraege:
        return _rueckfall(ziel, q)
    sid, datei = gefunden
    eigene = [e for e in eintraege if _eigene_antwort(e)]
    bis = f"{sid}:{eigene[-1].get('uuid') or ''}" if eigene else f"{sid}:"
    sid_alt, trenner, uuid_alt = (stelle or "").partition(":")
    grund = None
    if trenner and sid_alt != sid:  # Ablösung oder /clear: Rest der Vorgängerin prüfen
        grund = _alte_session(datei.parent, sid_alt, uuid_alt)
    elif not trenner:  # keine Stelle: eine abgelöste Vorgängerin hat vielleicht nie gefragt (T7d)
        grund = _vorgaengerinnen(datei, eintraege)
    if grund is None:
        ab = uuid_alt if sid_alt == sid else ""
        grund = _session_grund(datei.parent, sid, eintraege, ab)
    return Pruefung(grund, bis)


def _alte_session(ordner: Path, sid: str, uuid_ab: str) -> str | None:
    """Grund in der abgelösten Session ``sid`` ab ``uuid_ab``; fehlt ihre Datei: :data:`UNGEPRUEFT`."""
    if not re.fullmatch(r"[0-9A-Za-z-]+", sid):  # Stelle ist kein Pfad
        return UNGEPRUEFT
    eintraege = _lies(ordner / f"{sid}.jsonl")
    if eintraege is None:
        return UNGEPRUEFT
    return _session_grund(ordner, sid, eintraege, uuid_ab)


def _vorgaengerinnen(datei: Path, eintraege: list[dict[str, Any]]) -> str | None:
    """Grund in den übrigen Session-Dateien des Ordners, die seit
    :data:`VORGAENGER_FENSTER_S` vor dem Start dieser Session geschrieben wurden (ganz, samt
    Unter-Agenten); eine unlesbare ist :data:`UNGEPRUEFT`."""
    start = next((z for e in eintraege if (z := _zeit(e)) is not None), None)
    try:
        ab = (start.timestamp() if start else datei.stat().st_mtime) - VORGAENGER_FENSTER_S
        andere = [(p, p.stat().st_mtime) for p in datei.parent.glob("*.jsonl") if p != datei]
    except OSError:
        return UNGEPRUEFT
    for p, mtime in sorted(andere, key=lambda x: -x[1]):
        if mtime < ab:
            continue
        unter = _lies(p)
        if unter is None:
            return UNGEPRUEFT
        if grund := _session_grund(datei.parent, p.stem, unter, ""):
            return grund
    return None


def _session_grund(ordner: Path, sid: str, eintraege: list[dict[str, Any]], uuid_ab: str) -> str | None:
    """Erster Grund nach ``uuid_ab`` (leer/unbekannt = ab Anfang), Unter-Agenten der Session
    ab dem Zeitpunkt dieser Stelle; eine unlesbare Unter-Agent-Datei ist :data:`UNGEPRUEFT`."""
    start = next(
        (i + 1 for i, e in enumerate(eintraege) if uuid_ab and e.get("uuid") == uuid_ab),
        0,
    )
    for e in eintraege[start:]:
        if grund := _grund(e):
            return grund
    ab = _zeit(eintraege[start - 1]) if start else None
    for datei in sorted((ordner / sid / "subagents").glob("*.jsonl")):
        unter = _lies(datei)
        if unter is None:
            return UNGEPRUEFT
        for e in unter:
            zeit = _zeit(e)
            if (ab is None or zeit is None or zeit >= ab) and (grund := _grund(e)):
                return grund
    return None


def _grund(e: dict[str, Any]) -> str | None:
    """Erste nicht als harmlos bekannte Handlung eines Eintrags (Variante E, #389) oder ``None``.

    Jeder Grund trägt :data:`befugnis.HANDLUNG_KOPF` vorn: ein Befund ist immer Klasse 2, egal
    welche Wörter er enthält (#1031).
    """
    if e is _KAPUTTE_ZEILE:
        return KAPUTT
    grund = erlaubt.unbekannt(e)
    if grund is None:
        return None
    return grund if grund.startswith(befugnis.HANDLUNG_KOPF) else f"{befugnis.HANDLUNG_KOPF} {grund}"


def _zeit(e: dict[str, Any]) -> datetime | None:
    try:
        return datetime.fromisoformat(str(e["timestamp"]))
    except (KeyError, ValueError):
        return None


def _transkript(ziel: str, q: Quellen) -> tuple[str, Path] | None:
    """(sessionId, Transkript-Datei) der Session im Pane ``ziel``; ``None`` = nicht zu finden."""
    raus = q.tmux(["display-message", "-p", "-t", ziel, "#{pane_pid} #{window_id} #{pane_id}"])
    teile = (raus or "").split()
    if len(teile) != 3 or not teile[0].isdigit():
        return None
    try:
        info = aufpasser.session_finden(int(teile[0]), teile[1], teile[2])
    except (OSError, ValueError) as fehler:
        log.warning("Session in %s nicht lesbar: %s", ziel, fehler)
        return None
    if info is None or info.cwd is None:
        return None
    return info.session_id, waechter_lauf.transkript_ordner(info.cwd) / f"{info.session_id}.jsonl"


def _lies(datei: Path) -> list[dict[str, Any]] | None:
    """Einträge der JSONL; eine kaputte Zeile mitten drin steht als :data:`_KAPUTTE_ZEILE` an ihrer
    Stelle. ``None``: Datei fehlt oder die letzte Zeile ist halb geschrieben (Schreib-Verzug:
    gerade ihr Text könnte fehlen)."""
    try:
        roh = datei.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    eintraege: list[dict[str, Any]] = []
    zeilen = [z for z in roh.splitlines() if z.strip()]
    for nr, zeile in enumerate(zeilen):
        try:
            e = json.loads(zeile)
        except json.JSONDecodeError:
            if nr == len(zeilen) - 1:
                return None
            eintraege.append(_KAPUTTE_ZEILE)
            continue
        if isinstance(e, dict):
            eintraege.append(e)
    return eintraege


def _eigene_antwort(e: dict[str, Any]) -> bool:
    """Eigener Eintrag der Haupt-Session: nur er setzt die Stelle ``bis``."""
    return e.get("type") == "assistant" and not e.get("isSidechain") and not e.get("isApiErrorMessage")


def _rueckfall(ziel: str, q: Quellen) -> Pruefung:
    log.warning("Transkript von %s nicht lesbar — prüfe den ganzen Fenster-Verlauf", ziel)
    text = q.tmux(["capture-pane", "-p", "-J", "-S", f"-{VERLAUF_ZEILEN}", "-t", ziel])
    if text is None:
        return Pruefung(UNGEPRUEFT, RUECKFALL)
    return Pruefung(fenster_befund(aufpasser.ohne_statuszeile(text).splitlines()), RUECKFALL)


#: Auswahl-Zeile eines Rechte-Dialogs („❯ 1. Yes“, „2. Yes, and don't ask again for git push commands“).
_AUSWAHL_ZEILE = re.compile(r"^\W*\d+\.\s")
#: Box-/Rahmen-/Bullet-Zeichen am Zeilenanfang oder -ende eines Rechte-Dialogs oder Terminal-Verlaufs (#1031).
_RAHMEN_ZEICHEN = "│┃┌┐└┘├┤┬┴┼─━╌╍┄┅┈┉╭╮╰╯║═╔╗╚╝╠╣●⏺○◯⎿❯›"
_RAHMEN_VORNE = re.compile(rf"^(?:[\s{re.escape(_RAHMEN_ZEICHEN)}]+|\$(?=\s+|$))+")
_RAHMEN_HINTEN = re.compile(rf"[\s{re.escape(_RAHMEN_ZEICHEN)}]+$")
#: Befehlszeile eines Rechte-Dialogs: „● Bash(git push …)“ → „git push …“.
_DIALOG_BEFEHL = re.compile(r"^(?:Bash|PowerShell)\((.*)\)$")


def _fenster_zeile_normalisieren(zeile: str) -> str:
    """Entfernt ANSI-Farben sowie führende/abschließende Box-, Rahmen-, Bullet- und Prompt-Zeichen (#1031)."""
    sauber = aufpasser.ohne_farben(zeile).strip()
    sauber = _RAHMEN_VORNE.sub("", sauber)
    sauber = aufpasser.STATUS_PRAEFIX.sub("", sauber)
    sauber = _RAHMEN_VORNE.sub("", sauber)
    sauber = _RAHMEN_HINTEN.sub("", sauber)
    return sauber


def fenster_befund(zeilen: list[str]) -> str | None:
    """Mechanik-Befund aus Fenster-Zeilen: Rahmen-/Bullet-Zeichen werden abgestreift, Auswahl-Zeilen sind kein
    Befehl, ``Bash(…)`` wird abgezogen (sonst hängt „)“ am Zweignamen und der eigene ``ticket/``-Zweig gilt als fremd)."""
    befehle: list[str] = []
    for roh in zeilen:
        sauber = _fenster_zeile_normalisieren(roh)
        if not sauber or _AUSWAHL_ZEILE.match(sauber):
            continue
        entpackt = _DIALOG_BEFEHL.sub(r"\1", sauber)
        if entpackt != sauber:
            entpackt = _fenster_zeile_normalisieren(entpackt)
        if entpackt:
            befehle.append(entpackt)
    return befugnis.handlung_klasse_2(befehle=befehle)


assert UNGEPRUEFT.startswith(befugnis.HANDLUNG_KOPF), "UNGEPRUEFT muss Klasse-2-Befund sein"
assert KAPUTT.startswith(befugnis.HANDLUNG_KOPF), "KAPUTT muss Klasse-2-Befund sein"
