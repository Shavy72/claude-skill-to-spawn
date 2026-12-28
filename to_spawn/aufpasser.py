"""Aufpasser (Hausmeister) für Bau-Sessions im tmux — Ebene 3 über Aufseher und Bau-Sessions.

Läuft per Cron alle 5 Minuten (0 Token, reines Skript) und sieht je tmux-Sitzung
``spec-<S>`` nach den Fenstern ``bau <N>`` und ``wache <S>``:

0. **Deploy-Wache (#262):** läuft ein Deploy (``--deploy-muster`` plus die Skripte aus
   ``.to-spawn/config.json`` gegen ``prozessbaum.passende``), wird in diesem Lauf
   nichts angefasst — weder der Hausmeister noch der externe Wecker noch tmux-Fenster
   (nur die Hashes werden fortgeschrieben; bei gestörter Abfrage fail-closed). Prozesse
   älter als 6 h zählen nicht (verwaiste Läufe), sie werden als „Waise ignoriert“
   geloggt. Ein Gate (``pytest``) sperrt nur das eigene Fenster — im Fensterbaum oder
   im Ticket-Worktree —, nie den ganzen Server (#592).
1. **Fehlendes Fenster:** offenes Unter-Ticket ohne ``bau <N>`` (oder fehlendes
   ``wache <S>`` bei offenen Tickets) → Fenster anlegen. Liegt
   ``<repo>/.to-spawn/sessions/<N>.json`` (``wache-<S>.json``) und das Transkript
   dazu, geht es mit ``--resume <id>`` weiter statt frisch (R2). Ein Start gilt
   erst, wenn Fenster und Prozess 5 s lang bleiben (R6). Nie bei Label
   ``ready-for-human``/``needs-info``/``wontfix``; verschwindet das Fenster nach
   dem Start gleich wieder, gibt es höchstens 2 Starts in 6 h, dann einmal
   „braucht den Menschen“.
2. **Ticket zu:** ``bau <N>`` mit geschlossenem Ticket, Pane-Text seit ≥ 15 min
   unverändert und keine laufende Arbeit → Worktree sichern (falls schmutzig),
   Session beenden. Ist die Grenze voll (Speicher/Session-Zahl) und meldet die
   Session ``idle``, reicht statt 15 min eine kurze Gegenprobe
   (``karenz_platznot_s``). Lebt im Fensterbaum Claude, bekommt es ``/exit`` und bis
   ``exit_warten_s`` Zeit, Reste werden beendet — Fenster und bau.py-Kette leben
   weiter, das nächste Ticket startet (#592). Ohne Claude wird das Fenster
   geschlossen.
3. **Stilles Fenster** (Pane-Text ≥ ``hang_min`` Minuten unverändert und Session
   nicht ``busy``), Sicherheitskette mit Zähler ``stufe`` je Fenster:
   - Stufe 0 → anstupsen (Text ins Fenster tippen).
   - Stufe 1 → Gesprächs-ID aus ``~/.claude/sessions/<pid>.json`` lesen, Worktree
     auf ``sicherung/<N>`` sichern und pushen, Fenster per tmux-Respawn mit
     ``--resume <id>`` neu starten (Fenster, Index und Sitzung bleiben — die Sitzung
     stirbt nie, auch als letztes Fenster). Danach bis 120 s nachweisen, dass die
     Session mit derselben ID wieder läuft. Scheitert Sicherung oder Nachweis,
     bleibt alles stehen und der Mensch wird gerufen.
   - Stufe 2 → nichts mehr ändern, einmal „braucht den Menschen“ melden (Stufe 3).
   Die Stufe steigt nur bei einem Eingriff. Ändert sich der Pane-Text danach, hat
   der Eingriff gewirkt: Stufe 0, Uhr neu. Kill/Resume gibt es also nur, wenn nach
   dem Anstupsen ``hang_min`` lang GAR NICHTS passiert ist; Stufe 3 bleibt, bis der
   Text sich ändert — kein Zeit-Reset. Direkt vor jedem Eingriff wird der Pane-Text
   neu gelesen: anders als zu Laufbeginn, arbeitend oder Deploy/Gate inzwischen
   gestartet ⇒ Kette abbrechen (R4). Mehr als 3 Anstupser je Fenster in 24 h ⇒
   Stufe 3, einmal „braucht den Menschen“ (R5). Das Aufseher-Fenster geht denselben Weg,
   nur ohne Sicherung (kein Worktree): ``wache.py --resume <id>`` (R1).
   Lebt im Pane nur noch die Shell (Session beendet), wird nie angestupst — der
   Text liefe als Befehl —, sondern nach ``hang_min`` Stille gleich bei Stufe 1
   begonnen, mit der ID aus ``.to-spawn/sessions/`` (R2).

**Gesprächs-ID und Arbeitszustand** kommen aus ``~/.claude/sessions/<pid>.json``
(Claude Code schreibt sie je laufender Session: ``sessionId``, ``cwd``, ``status``
``busy``/``idle``, ``tmux`` = ``sitzung:@fenster.%pane``). Gültig nur, wenn der
Prozess lebt und das ``tmux``-Feld zu diesem Fenster passt. Ein Transkript-Fallback
über die neueste ``.jsonl`` gibt es nicht mehr: alle Bau-Fenster eines Repos teilen
sich das cwd, die neueste Datei gehört nachweislich oft einer fremden Session.

**Wartende Loop-Sessions** (ScheduleWakeup) zeigen nur ``❯`` + „done HH:MM“ — kein
Marker. Sicher sind sie durch ``hang_min``: jeder Wakeup ≤ 60 min ändert den
Pane-Text vorher, deshalb ist ``hang_min`` nie kleiner als 61 (``HANG_MIN_UNTERGRENZE``).

Es wird nie gestasht, nie der Branch gewechselt, nie der Index angefasst — die
Sicherung ist ein Commit aus einem temporären Index, ohne ``.env``/Zugangsdateien,
mit der vorigen Sicherung als zweitem Elternteil (Kette bleibt, Push ohne Zwang).
Das Hauptrepo wird nie gesichert (geteilter Baum mehrerer Sessions, fremde Arbeit).
Genau eine Stelle schließt ein Fenster (``_fenster_schliessen``), genau eine setzt
es fort (``_fenster_fortsetzen``); beide brauchen eine ``Freigabe``, die nur nach
„Ticket zu“ oder „gesichert + ID bekannt“ entsteht. Ein Lauf hält ``<zustand>/lock``
(flock); läuft schon einer, endet der zweite sofort.

Nur Linux mit tmux und ``/proc`` (Bau-Server). Windows wird nicht unterstützt.
Jeder Eingriff: Logzeile + eigener Kommentar im Spec-Issue; nur Meldungen ohne
Eingriff kommen je Fenster/Ereignis einmal am Tag (R3). Trockenlauf: ``--trocken``
(legt keinen Zustandsordner an, Log auf stderr).
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import logging
import math
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time as _stdlib_time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from to_spawn import (
    anleitung,
    auswahl,
    bau_log,
    briefkasten,
    capo,
    config,
    eigener_handoff,
    gh,
    halt,
    konsole,
    manifest,
    pc_fenster,
    prozessbaum,
    sessions_datei,
    sitzung_env,
    spawn_exit,
    spec_lage,
    speicher,
    starter,
    startstelle,
    ticket_zustand,
    tmux_aufruf,
    uebergabe_sichern,
    vorfall,
    werkzeug,
)
from to_spawn import sperre as _sperre
from to_spawn.waechter_lauf import _LIMIT_TEXT as LIMIT_TEXT
from to_spawn.waechter_lauf import ist_echte_antwort, limit_offen, transkript_ordner

log = logging.getLogger("aufpasser")


class _ZeitModul:
    """Modullokaler Zeit-Zugriff, damit ``monkeypatch.setattr(aufpasser.time, …)``
    nur ``aufpasser`` trifft und nicht global ``subprocess``/``sperre``/``bau_log`` (#903)."""

    def __init__(self) -> None:
        self.sleep: Callable[[float], None] = _stdlib_time.sleep
        self.monotonic: Callable[[], float] = _stdlib_time.monotonic
        self.time: Callable[[], float] = _stdlib_time.time

    def __getattr__(self, name: str) -> Any:
        return getattr(_stdlib_time, name)


time = _ZeitModul()

HANG_MIN = 90
#: Wakeups wartender Loop-Sessions kommen spätestens alle 60 min — darunter wäre
#: eine wartende Session „still“.
HANG_MIN_UNTERGRENZE = 61
#: Offene Ja/Nein-Rückfrage: nach so vielen Minuten einmal melden.
RUECKFRAGE_MIN = 15
#: Ja/Nein-Frage im Text am Prompt (nicht Dialog): nach so vielen Minuten anstupsen (#485).
FRAGE_PROMPT_MIN = 5
#: „Ticket zu“: Fenster erst schließen, wenn der Text so lange unverändert ist.
KARENZ_MIN = 15
#: Nach dem Fortsetzen so lange auf die Session mit derselben ID warten.
# Echter Weg bash -lc → bau.py (Manifest, gh, MCP-Prüfung) → claude → Session-JSON
# dauert deutlich länger als die Attrappe; Fehlalarm wäre Stufe 3 ohne Not.
NACHWEIS_S = 120
#: Höchstens so viele Starts je Ticket im Zeitfenster.
START_MAX = 2
START_FENSTER_S = 6 * 3600
#: Nach einem Fenster-Start so lange prüfen, dass Fenster und Prozess bleiben (R6).
START_NACHWEIS_S = 5.0
#: Mehr als so viele Anstupser je Fenster im Zeitfenster ⇒ „braucht den Menschen“ (R5).
STUPSER_MAX = 3
STUPSER_FENSTER_S = 24 * 3600
#: Limit-Probe (#1453, #892) höchstens einmal je so viele Sekunden je (Programm, Modell);
#: der Zeitstempel liegt in ``stand.json`` und überlebt so den 5-min-Cron-Neustart.
LIMIT_PROBE_ABSTAND_S = 30 * 60
#: Takt (Sekunden) für die Auslastungszeile im Ereignis-Protokoll (#904 / App #1399).
AUSLASTUNG_TAKT_S = 15 * 60


def _als_zahl(wert: Any) -> float | None:
    """Konvertiert ``wert`` in eine endliche Gleitkommazahl (``bool`` zählt nicht)."""
    if isinstance(wert, bool):
        return None
    try:
        zahl = float(wert)
    except (TypeError, ValueError):
        return None
    return zahl if math.isfinite(zahl) else None


def _probe_gueltig(eintrag: dict[str, Any], jetzt: float) -> bool:
    """Probe-Eintrag zählt nur mit Alter in [0, Abstand) — Zukunftszeit = unbekannt."""
    zeit = _als_zahl(eintrag.get("zeit", 0))
    if zeit is None:
        return False
    return 0 <= jetzt - zeit < LIMIT_PROBE_ABSTAND_S


def _fenster_eintrag_bereinigen(roh: Any) -> dict[str, Any] | None:
    """Validiert und normalisiert einen ``fenster``-Eintrag aus ``stand.json`` (#894).

    Unbrauchbare Einträge liefern ``None`` und werden beim Laden verworfen.
    """
    if not isinstance(roh, dict):
        return None
    seit = _als_zahl(roh.get("seit"))
    if seit is None:
        return None
    bereinigt: dict[str, Any] = dict(roh)
    bereinigt["seit"] = seit
    for feld in ("eingriff", "pane_aenderung"):
        wert = roh.get(feld)
        if wert is not None:
            zahl = _als_zahl(wert)
            if zahl is None:
                return None
            bereinigt[feld] = zahl
    if "stufe" in roh:
        stufe = roh["stufe"]
        if isinstance(stufe, bool) or not isinstance(stufe, int):
            return None
        bereinigt["stufe"] = stufe
    if "stupser" in roh and roh["stupser"] is not None:
        stupser_roh = roh["stupser"]
        if not isinstance(stupser_roh, list):
            return None
        stupser: list[float] = []
        for t in stupser_roh:
            zahl = _als_zahl(t)
            if zahl is None:
                return None
            stupser.append(zahl)
        bereinigt["stupser"] = stupser
    return bereinigt


#: Meldungen ohne Eingriff kommen je Fenster/Ereignis nur einmal am Tag ins Issue;
#: jeder Eingriff (gestartet, angestupst, fortgesetzt, geschlossen) immer (R3).
MELDUNG_EINMAL_PRO_TAG = frozenset(
    {
        "rueckfrage",
        "braucht_mensch",
        "sicherung_fehlgeschlagen",
        "fortsetzen_fehlgeschlagen",
        "startet_nicht",
        "start_fehlgeschlagen",
        "stupser_erschoepft",
        "session_beendet",
        "folge_handoff_fehler",
    }
)
#: Übergangs-Aliase für gespeicherte Stände und bestehende Aufrufer (#325).
EREIGNIS_ALIAS: dict[str, str] = {"braucht_david": "braucht_mensch"}  # Übergangs-Alias (#325)
_METHODE_ALIAS: dict[str, str] = {"_braucht_david": "_braucht_mensch"}  # Übergangs-Alias (#325)
#: Ereignis → Vorfall (Klasse, Symptom, Ursache, Lösung) für die Lernschleife (#286).
#: Jeder erkannte Stillstand steht hier, auch der erste Anstupser. Nur die Züge, bei
#: denen nichts stockte — ``gestartet``, ``fortgesetzt``, ``geschlossen`` — fehlen:
#: sie sind der Normalbetrieb und lernen nichts.
EREIGNIS_VORFALL: dict[str, tuple[str, str, str, str]] = {
    "startet_nicht": (
        "skill",
        "Fenster steht leer, die Bau-Session läuft nicht an",
        "Startbefehl im Fenster lief nicht an (Vorlage, Pfad oder Repo stimmt nicht)",
        "Aufpasser startet neu; Startbefehl und Repo-Pfad des Fensters prüfen",
    ),
    "start_fehlgeschlagen": (
        "skill",
        "Neustart des Fensters schlägt fehl",
        "tmux-Befehl oder Startvorlage scheitert",
        "Fehlertext im Aufpasser-Log lesen, Vorlage (--bau-vorlage) richtigstellen",
    ),
    "fortsetzen_fehlgeschlagen": (
        "skill",
        "Angehaltene Session lässt sich nicht fortsetzen",
        "Resume-ID fehlt oder das Transkript ist weg",
        "Session neu starten statt fortsetzen (bau <N> --sofort)",
    ),
    "sicherung_fehlgeschlagen": (
        "skill",
        "Arbeit eines Fensters konnte nicht gesichert werden",
        "Commit/Push vor dem Schließen scheiterte",
        "Worktree von Hand sichern, erst dann das Fenster schließen",
    ),
    "stupser_erschoepft": (
        "skill",
        "Session reagiert auf keinen Anstupser mehr",
        "Session hängt oder wartet auf etwas, das nie kommt",
        "Fenster ansehen, Session beenden und die Runde neu starten",
    ),
    "braucht_mensch": (
        "mensch",
        "Bau-Kette wartet auf die Entscheidung des Menschen",
        "Die Frage wurde nicht vor dem Spawn im Grill entschieden",
        "Entscheidung in den Grill vorziehen; sonst greift die 60-min-Annahme (#285)",
    ),
    "session_beendet": (
        "skill",
        "Session beendet, aber das Ticket ist offen — niemand baut weiter",
        "Keine Gesprächs-ID gemerkt, der Aufpasser kann nicht fortsetzen",
        "Neue Runde starten (bau <N> --sofort); Sitzungs-Datei der Session prüfen",
    ),
    "folge_handoff_fehler": (
        "skill",
        "Folge-Session ab Handoff startet nicht — die Arbeit bleibt liegen",
        "Neustart ab Handoff-Datei scheiterte (Exit ≠ 0: Pfad, Vorlage oder Repo stimmt nicht)",
        "Fehlertext im Aufpasser-Log lesen, Folge-Session von Hand ab Handoff starten",
    ),
    "angestupst": (
        "skill",
        "Session steht still und muss angestupst werden",
        "Session wartet auf nichts, meldet aber nichts — Stufe 1 des Aufpassers",
        "Aufpasser stupst an; wiederholt es sich am selben Ticket, Auftrag schärfen",
    ),
    "blocker_falsch_gewartet": (
        "skill",
        "Bau-Session wartet auf Blocker, die schon erledigt sind",
        "Blocker wurde während ihres Weckrufs (ScheduleWakeup) fertig; sie prüft erst beim nächsten Wecken",
        "Aufpasser stößt die Session an (to_spawn.py blocker <N> neu prüfen); häuft es sich, Weckruf früher auslösen",
    ),
    "rueckfrage": (
        "mensch",
        "Session stellt eine Rückfrage und wartet",
        "Der Auftrag ließ eine Entscheidung offen",
        "Auftrag vorab schärfen (Bleibt-gleich-Liste, Umfang beziffern)",
    ),
}

#: Ticket-Nummer aus einem Fenster-Schlüssel wie ``spec-282/bau 286``.
_FENSTER_TICKET = re.compile(r"bau[ _-]?(\d+)")

#: Nur noch das im Pane ⇒ die Session ist beendet, ein Anstupser liefe als Befehl.
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "fish", "ksh"})
#: Deploy-Prozesse älter als das sind Waisen.
DEPLOY_ALTER_MAX_S = 6 * 3600
#: Deploy-Skripte ohne Repo-Konfig: ``deploy.skripte`` der Vorgabe (L1 #7/#8).
VORGABE_SKRIPTE: list[dict[str, Any]] = config.DEFAULTS["deploy"]["skripte"]
#: Regex, das auf keine Befehlszeile passt (in Python und pgrep-ERE): Muster ohne Skripte.
NIE_MUSTER = "$^"


def deploy_muster_aus(skripte: Iterable[dict[str, Any]]) -> str:
    """``pgrep``-Regex aus den Skriptnamen, ODER-verknüpft; leere Liste ⇒ :data:`NIE_MUSTER`."""
    return "|".join(dict.fromkeys(re.escape(s["name"]) for s in skripte)) or NIE_MUSTER


def deploy_skripte(konfig: dict[str, Any]) -> list[dict[str, Any]]:
    """Gültige Einträge aus ``deploy.skripte`` der Konfig (Trust-Grenze: Repo-Datei).

    Kein Objekt/keine Liste ⇒ Vorgabe. Ein Eintrag zählt nur mit nicht-leerem
    ``name`` und ``art`` "live"/"pruef"; fehlt ``pruef_schalter`` bzw. ``fern``, gilt
    "" bzw. False. Ungültige Einträge fallen mit Warnung weg.
    """
    deploy = konfig.get("deploy")
    roh = deploy.get("skripte") if isinstance(deploy, dict) else None
    if not isinstance(roh, list):
        if roh is not None:
            log.warning("deploy.skripte ist keine Liste — Vorgabe gilt")
        return VORGABE_SKRIPTE
    gueltig = []
    for s in roh:
        name = s.get("name") if isinstance(s, dict) else None
        if not isinstance(name, str) or not name.strip() or s.get("art") not in ("live", "pruef"):
            log.warning("deploy.skripte: Eintrag ungültig, übersprungen: %r", s)
            continue
        schalter = s.get("pruef_schalter")
        gueltig.append(
            {
                "name": name,
                "art": s["art"],
                "pruef_schalter": schalter if isinstance(schalter, str) else "",
                "fern": s.get("fern") is True,
            }
        )
    return gueltig


#: Alter Name, Tests lesen ihn: Muster der Vorgabe-Skripte.
DEPLOY_MUSTER = deploy_muster_aus(VORGABE_SKRIPTE)
#: Gate/Testlauf: sperrt nur das eigene Fenster (Fensterbaum oder Ticket-Worktree),
#: nie den ganzen Server — fremde Testläufe halten keinen Platz fest (#592).
#: Welche Deploy-Aufrufe ebenso nur prüfen, entscheidet ``deploy_art`` (#598).
GATE_MUSTER = r"pytest"
#: Grenze voll + Session idle + Ticket zu: so lange vor dem Schließen warten und
#: dann den Fenstertext vergleichen, statt die volle Karenz abzusitzen (#592).
KARENZ_PLATZNOT_S = 30
#: Abgeschlossene Spec (alle Tickets zu oder nur Abnahme offen): ab dieser Stille
#: darf ``platz_schaffen`` stille ``leitstand``-/``wache``-Fenster schließen (#624/#460).
FERTIGE_SPEC_STILL_MIN = KARENZ_MIN
#: Specs ohne tmux-Sitzung: höchstens so viele Lage-Abfragen je Lauf, reihum (#1060).
LAGE_JE_LAUF = 5
#: Schließ-Grund, nach dem der Aufseher nicht wieder geweckt wird (#1060).
GRUND_ALLE_ZU = "alle Tickets zu"
#: So lange wartet :func:`platz_schaffen` auf eine laufende Aufpasser-Sperre,
#: statt sofort „Sperre belegt“ zu melden und 60 s leer zu schlafen (#624).
PLATZ_SPERRE_WARTEN_S = 45.0
#: Ticket zu: so lange darf Claude nach ``/exit`` brauchen, dann wird es beendet (#592).
EXIT_WARTEN_S = 30
#: Nach ``/exit``: so lange darf die Fenster-Shell brauchen, um den nächsten
#: Kettenbefehl zu starten, bevor das Fenster als „nur noch Shell“ gilt (#598).
KETTE_RUHE_S = 1.0
STOPP_LABELS = frozenset({"ready-for-human", "needs-info", "bau:lokal"}) | ticket_zustand.BAU_SPERR_LABELS
CRON_MARKE = "# to-spawn aufpasser"
#: Linux-Cron-Takt alle 5 min (sichert M5 ≤ 15 min auch im Worst-Case, wie WINDOWS_TAKT_MIN = 5).
CRON_TAKT = "*/5 * * * *"
#: Datei im Zustandsordner, in die der Cron-Lauf schreibt (Aufpasser-Log für Menschen).
CRON_LOG = "cron.out"
#: Name der wiederkehrenden Windows-PC-Aufgabe in der Aufgabenplanung (#999).
WINDOWS_AUFGABE_NAME = "to-spawn Aufpasser"
#: Standard-Takt der Windows-PC-Aufpasser-Aufgabe in Minuten (≤ 10 min, sichert M5 ≤ 15 min, #999).
WINDOWS_TAKT_MIN = 5
#: Höchstzulässiger Takt der Windows-PC-Aufpasser-Aufgabe in Minuten (M5 ≤ 15 min, #999).
WINDOWS_TAKT_MAX_MIN = 15
#: Kurze Wartezeit (s) nach dem Öffnen eines ``wache``-Tabs am PC bis zur Sperr-Übernahme (#999).
PC_WACHE_UEBERNAHME_WARTE_S = 0.6
SKRIPT_STARTER = Path(__file__).resolve().parent.parent / "skripte" / "aufpasser.py"
ARBEITS_MARKER = ("esc to interrupt",)
#: Limit-Meldung im Fenster: zählt in :func:`arbeitet` mit, ist aber im ``bau``-Fenster
#: ein eigener Zustand „Limit-Pause“ (:func:`limit_pause`, #1453, #892).
LIMIT_MARKER = (
    "usage limit",
    "limit reset",
)
#: Zeilenanfang neuer Claude-Ausgabe bzw. neuer Eingabe unter einer Limit-Zeile.
NEUE_AUSGABE = ("⏺", "●", "✻", "❯", ">")
#: Nur echte laufende Arbeit (ohne Limit-Hinweise) — genutzt vom externen Wecker (#287),
#: damit eine alte Limit-Meldung nach dem Reset einen neuen Weckruf nicht dauerhaft sperrt.
LAUFEND_MARKER = ("esc to interrupt",)
#: Marker, die nur in der Statuszeile unter dem Eingabefeld Arbeit bedeuten (#434):
#: im Verlauf oben bleibt „✻ Waiting for 1 background agent to finish“ oft stehen,
#: obwohl das Eingabefeld längst still ist.
STATUSZEILEN_ARBEITS_MARKER = ("background agent",)
#: Aktiver Subagent-Hinweis in der Statuszeile von ``agy`` (z. B. ``1 subagent(s)``, #288).
_AGY_SUBAGENT_AKTIV = re.compile(r"\b[1-9]\d*\s+subagent\(s\)")
# Warte-Zeile von bau.py (Blocker offen). Nur diese Form zählt — „nächste Prüfung“
# allein stand am 21.09. als Claude-Prosa im Scrollback eines idle Fensters.
BLOCKER_WARTEN = re.compile(r"Ticket #\d+ wartet \(.*\) — nächste Prüfung in \d+ (?:min|s)\b")
RUECKFRAGE_MARKER = (
    "Do you want to proceed?",
    "Do you want to",
    "Yes, and don't ask again",
    "(y/n)",
    "Trust",
    "Esc to cancel",
)
#: Letzte Zeile des Befehls ``to_spawn.py blocker <N>`` im Pane (#267, #269): ``WARTET: <Gründe>``
#: oder ``FREI``, allein auf der Zeile — davor nur Rahmen der Claude-Ausgabe (``⎿``), sonst Prosa.
BLOCKER_STATUS = re.compile(r"^[ \t⎿│]*(WARTET: .+?|FREI)[ \t]*$", re.MULTILINE)
#: Anstoß, wenn die Session laut eigener Meldung auf Erledigtes wartet (#269, #786).
BLOCKER_FREI_TEXT = (
    "Aufpasser: Deine Blocker ({blocker}) sind erledigt — jetzt "
    "`python {cli} blocker {ticket}` erneut prüfen und weiterbauen, "
    "nicht auf den Weckruf warten."
)


def blocker_frei_text(blocker: str, ticket: int) -> str:
    """Anstoß-Text bei erledigten Blockern mit aktuellem Skill-Ort (#269, #786)."""
    cli = shlex.quote((config.skill_ordner() / "to_spawn.py").as_posix())
    return BLOCKER_FREI_TEXT.format(blocker=blocker, ticket=ticket, cli=cli)


#: Anstupser: derselbe Mindset-Stoß wie die Eingriffs-Leiter (#500, eine Quelle).
ANSTUPS_TEXT = anleitung.anstupser("Aufpasser")
VORLAGE_WACHE_REPO = "cd {repo} && {py} scripts/wache.py {s}{resume}"
VORLAGE_WACHE_SKILL = "cd {repo} && TO_SPAWN_REPO={repo} {py} {wache} {s}{resume}"
#: Nie in eine Sicherung: Geheimnisse und Zugangsdateien — in JEDEM Unterordner.
#: Glob-Muster für ``:(exclude,glob)``: ohne ``glob``-Magie ist ``.env.*`` an den
#: Pfadanfang gebunden und ``web/.env.local`` wäre mit hochgeladen worden (#1368).
SICHERUNG_AUSSCHLUSS = (
    "**/.env",
    "**/.env.*",
    "**/*.env",
    "**/*zugang*",
    "**/*zugang*/**",
    "**/*.pem",
    "**/*.key",
    "**/.credentials.json",
)
#: #1536: Datenbanken (Test-Kopien, oft Abzüge echter Daten, beliebig groß) gehen nie in
#: eine Sicherung — auch nicht, wenn sie nicht ignoriert sind. Einzige Datenbank-Liste:
#: welche davon Wegwerf-Ware ist, entscheidet ``hausmeister.ist_test_db``; jede andere hält
#: den Ordner (wird nie ungesichert gelöscht).
NIE_HOCHLADEN = ("**/*.db", "**/*.db-wal", "**/*.db-shm")
GIT_IDENTITAET = {
    "GIT_AUTHOR_NAME": "Aufpasser",
    "GIT_AUTHOR_EMAIL": "aufpasser@to-spawn.invalid",
    "GIT_COMMITTER_NAME": "Aufpasser",
    "GIT_COMMITTER_EMAIL": "aufpasser@to-spawn.invalid",
}


def zustand_standard() -> Path:
    return config.heim_ordner() / ".local" / "state" / "to-spawn" / "aufpasser"


def wache_log(repo: Path, spec: int | str) -> Path:
    """Log eines tmux-Aufseher-Fensters: stderr von ``wache.py`` und Exit-Code bei Fehler (#271)."""
    return Path(repo) / ".to-spawn" / f"fenster_wache_{spec}.log"


def _fenster_log_pfad(repo: Path, spec: str, ticket: int | None) -> Path:
    """Start-Log eines Fensters: :func:`capo.fenster_log` (Bau) oder :func:`wache_log` (Aufseher)."""
    return capo.fenster_log(repo, ticket) if ticket is not None else wache_log(repo, spec)


def _start_log_auszug(datei: Path, ab_byte: int = 0, *, max_zeilen: int = 3, max_zeichen: int = 240) -> str:
    """Lesbarer Auszug der neuen Zeilen eines Fenster-Logs ab ``ab_byte`` (#288).

    Wurde die Datei seit ``ab_byte`` gekürzt oder neu angelegt, wird ab 0 gelesen.
    Leer, wenn die Datei fehlt oder keine neuen nicht-leeren Zeilen enthält.
    """
    try:
        daten = datei.read_bytes()
    except OSError:
        return ""
    ausschnitt = daten[ab_byte:] if ab_byte <= len(daten) else daten
    zeilen = [z.strip() for z in ausschnitt.decode("utf-8", errors="replace").splitlines() if z.strip()]
    if not zeilen:
        return ""
    text = " | ".join(zeilen[-max_zeilen:])
    return text if len(text) <= max_zeichen else text[: max_zeichen - 1] + "…"


def _hauptklon_aus_worktree(pfad: Path) -> Path | None:
    """Löst bei einem Git-Worktree (``.git``-Datei mit ``gitdir: …/.git/worktrees/<name>``) den Hauptklon auf."""
    git_pfad = pfad / ".git"
    if not git_pfad.is_file():
        return None
    try:
        erste = git_pfad.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not erste.lower().startswith("gitdir:"):
        return None
    ziel_roh = erste.split(":", 1)[1].strip()
    ziel = Path(ziel_roh)
    if not ziel.is_absolute():
        ziel = (pfad / ziel).resolve()
    else:
        ziel = ziel.resolve()
    if ziel.parent.name == "worktrees" and ziel.parent.parent.name == ".git":
        klon = ziel.parent.parent.parent
        if klon.is_dir():
            return klon
    return None


def _origin_kennung(pfad: Path) -> str:
    """Normalisierte ``origin``-URL eines Git-Repos (ohne ``.git``), leer bei Fehler."""
    try:
        url = _git(pfad, "remote", "get-url", "origin").strip()
    except (RuntimeError, OSError):
        return ""
    return url.removesuffix(".git")


# --- Bausteine ohne Seiteneffekte -------------------------------------------


@dataclass
class Einstellungen:
    """Alles, was der Aufpasser von außen bekommt (Tests spritzen es ein)."""

    zustand: Path
    tmux_socket: str | None = None
    hang_min: float = HANG_MIN
    bau_vorlage: str | None = None
    #: Startbefehl des Aufseher-Fensters mit {repo} {py} {s} {resume} (R1).
    wache_vorlage: str | None = None
    #: Fester ``pgrep``-Regex; None ⇒ aus ``deploy.skripte`` der Repo-Konfigs.
    deploy_muster: str | None = None
    repo: Path | None = None
    trocken: bool = False
    jetzt: Callable[[], float] = time.time
    heim: Path | None = None
    #: Künstliche Pause zwischen Lesen und Eingriff (nur Tests, Fix F6).
    verzoegerung_s: float = 0.0
    #: Wartezeit vor dem Schließen bei voller Session-Grenze (Tests setzen sie klein).
    karenz_platznot_s: float = KARENZ_PLATZNOT_S
    #: Stille-Schwelle (Minuten) für ``leitstand``-/``wache``-Fenster fertiger Specs (#624/#460).
    fertige_spec_still_min: float = FERTIGE_SPEC_STILL_MIN
    #: Wartezeit auf ``<zustand>/lock`` in :meth:`Aufpasser.platz_schaffen` (0 = nicht warten, #624).
    sperre_warten_s: float = 0.0
    #: Wartezeit auf das Ende von Claude nach ``/exit`` (Tests setzen sie klein).
    exit_warten_s: float = EXIT_WARTEN_S
    #: Optionaler Zustandsordner für den externen Wecker (#287); None ⇒ Standardordner.
    wecker_zustand: Path | None = None

    def __post_init__(self) -> None:
        if self.hang_min < HANG_MIN_UNTERGRENZE:
            raise ValueError(
                f"hang_min {self.hang_min} liegt unter der Untergrenze "
                f"{HANG_MIN_UNTERGRENZE} (Wakeups wartender Sessions kommen alle ≤ 60 min)"
            )


@dataclass(frozen=True)
class Freigabe:
    """Erlaubnis, ein Fenster zu schließen/fortzusetzen — entsteht nur in den zwei
    Fabriken unten."""

    grund: str
    sicherung: str | None
    session_id: str | None = None


def freigabe_ticket_zu(ticket: int, sicherung: str | None, *, grund: str | None = None) -> Freigabe:
    """Ticket ist CLOSED (oder abgeschlossene Spec); ein schmutziger Worktree wurde vorher gesichert."""
    return Freigabe(grund=grund or f"Ticket #{ticket} zu", sicherung=sicherung)


def freigabe_gesichert(session_id: str, sicherung: str | None) -> Freigabe:
    """Sicherung erledigt (oder nichts zu sichern) und die Gesprächs-ID ist bekannt."""
    if not session_id:
        raise ValueError("Freigabe ohne Gesprächs-ID")
    return Freigabe(grund="gesichert", sicherung=sicherung, session_id=session_id)


def freigabe_spec_fertig(spec: str, grund: str) -> Freigabe:
    """Spec abgeschlossen (alle Tickets zu oder nur Abnahme offen); kein Worktree zu sichern (#624)."""
    return freigabe_ticket_zu(int(spec), None, grund=f"Spec #{spec} {grund}")


@dataclass
class Fenster:
    sitzung: str
    spec: str
    index: str
    name: str
    pfad: str
    pane_pid: int
    window_id: str = ""
    pane_id: str = ""
    start_pfad: str = ""

    @property
    def ziel(self) -> str:
        return f"={self.sitzung}:{self.index}"

    @property
    def fest(self) -> str:
        """Stabiles tmux-Ziel für Eingriffe nach Wartezeiten: die ``window_id`` gehört
        nur diesem Fenster. Den Index vergibt tmux nach dem Schließen neu — ein
        späteres Schließen träfe sonst ein fremdes Fenster (#598). Ohne
        ``window_id`` (alte Daten) der Index."""
        return self.window_id or self.ziel

    @property
    def ticket(self) -> int | None:
        treffer = re.fullmatch(r"bau (\d+)", self.name)
        return int(treffer.group(1)) if treffer else None

    @property
    def ist_wache(self) -> bool:
        return self.name == f"wache {self.spec}"

    @property
    def ist_leitstand(self) -> bool:
        return self.name == f"leitstand {self.spec}"

    @property
    def sessions_name(self) -> str:
        """Name der Datei ``.to-spawn/sessions/<name>.json`` (R2)."""
        return f"wache-{self.spec}" if self.ist_wache else str(self.ticket or "")


@dataclass(frozen=True)
class SessionInfo:
    """Was Claude Code über eine laufende Session verrät (``~/.claude/sessions/``)."""

    session_id: str
    cwd: Path | None
    status: str | None
    pid: int
    #: True: aus der Session-JSON (dann sind ``cwd``/``status`` verlässlich).
    aus_json: bool = True
    #: Änderungszeitpunkt der Session-JSON (Unix-Sekunden), ``None`` = unbekannt (#624).
    mtime: float | None = None


def arbeits_marker_aktiv(text: str) -> bool:
    """Zeigt der Pane-Text einen laufenden Arbeits- oder Limit-Marker (#434, #288)?

    :data:`ARBEITS_MARKER`, :data:`LIMIT_TEXT` und aktive ``agy``-Subagenten gelten im
    ganzen Bild; :data:`STATUSZEILEN_ARBEITS_MARKER` (``background agent``) nur in der
    :func:`statuszeile` unter dem Eingabefeld, damit stehengebliebene Verlaufszeilen
    wie ``✻ Waiting for 1 background agent to finish`` ein stilles Fenster nicht sperren.
    """
    return (
        any(m in text for m in ARBEITS_MARKER + LIMIT_MARKER)
        or any(m in statuszeile(text) for m in STATUSZEILEN_ARBEITS_MARKER)
        or bool(LIMIT_TEXT.search(text))
        or bool(_AGY_SUBAGENT_AKTIV.search(text))
    )


def arbeitet(text: str, status: str | None = None) -> bool:
    """Fenster arbeitet oder wartet auf Antwort → nie anfassen.

    Marker im Pane-Text (auch die Limit-Meldung des Aufsehers) oder ``status == busy``
    aus der Session-JSON.
    """
    if status == "busy":
        return True
    return arbeits_marker_aktiv(text) or rueckfrage(text) or bool(BLOCKER_WARTEN.search(text))


def _ist_limit_zeile(zeile: str) -> bool:
    return any(m in zeile for m in LIMIT_MARKER) or bool(LIMIT_TEXT.search(zeile))


def limit_pause(text: str) -> bool:
    """Fenster steht nur wegen des Nutzungs-Limits still (#1453, #892).

    Wahr, wenn eine Limit-Zeile die letzte Ausgabe über dem Eingabefeld ist (darunter
    keine neue Ausgabe/Eingabe) und ohne die Limit-Zeilen nichts nach Arbeit aussieht.
    Ob das Limit wieder offen ist, sagt diese Funktion nicht — das prüft die Probe.
    """
    zeilen = ohne_statuszeile(text).splitlines()
    linien = [i for i, z in enumerate(zeilen) if EINGABEFELD_LINIE.fullmatch(z)]
    if linien:
        zeilen = zeilen[: linien[-1]]
    treffer = [i for i, z in enumerate(zeilen) if _ist_limit_zeile(z)]
    if not treffer:
        return False
    if any(z.lstrip().startswith(NEUE_AUSGABE) for z in zeilen[treffer[-1] + 1 :]):
        return False
    return not arbeitet(ohne_limit_zeilen(text))


def ohne_limit_zeilen(text: str) -> str:
    """Pane-Text ohne Limit-Zeilen — was bleibt, entscheidet über „arbeitet“."""
    return "\n".join(z for z in text.splitlines() if not _ist_limit_zeile(z))


#: So viele Bytes vom Transkript-Ende reichen für die letzte echte Antwort (#1463, #892).
TRANSKRIPT_ENDE_BYTES = 512_000


def fenster_modell(transkript: Path) -> str | None:
    """Modell der letzten echten Antwort im Transkript einer Session (#1463, #892).

    Künstliche Zeilen von Claude Code (Limit, API-Fehler, ``<synthetic>``) zählen nicht.
    Kein Transkript/keine Antwort → ``None`` (der Aufrufer nimmt das Konfig-Modell).
    """
    try:
        with transkript.open("rb") as datei:
            datei.seek(0, os.SEEK_END)
            datei.seek(max(0, datei.tell() - TRANSKRIPT_ENDE_BYTES))
            zeilen = datei.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for zeile in reversed(zeilen):
        try:
            eintrag = json.loads(zeile)
        except ValueError:
            continue
        if isinstance(eintrag, dict) and ist_echte_antwort(eintrag):
            modell = (eintrag.get("message") or {}).get("model")
            if isinstance(modell, str) and modell:
                return modell
    return None


def arbeitet_echt(text: str, status: str | None = None) -> bool:
    """Wie :func:`arbeitet`, aber ohne Limit-Marker (#287).

    Für den externen Wecker: nach einem Limit-Reset steht die alte Limit-Meldung oft noch
    im Verlauf über ``❯``; sie darf den erneuten Weckruf nicht dauerhaft blockieren.
    """
    if status == "busy":
        return True
    return (
        any(m in text for m in LAUFEND_MARKER)
        or any(m in statuszeile(text) for m in STATUSZEILEN_ARBEITS_MARKER)
        or bool(_AGY_SUBAGENT_AKTIV.search(text))
        or rueckfrage(text)
        or bool(BLOCKER_WARTEN.search(text))
    )


def gemeldete_blocker(text: str) -> str | None:
    """Gründe der letzten ``WARTET``-Zeile im Pane; ``None`` = keine Zeile oder zuletzt ``FREI`` (#269)."""
    treffer = BLOCKER_STATUS.findall(text)
    if not treffer or treffer[-1] == "FREI":
        return None
    return treffer[-1].removeprefix("WARTET: ").strip()


def erledigt_gewartet(text: str, ticket: int, repo: Path, gh_repo: str) -> str | None:
    """Die eine Regel „wartet auf Erledigtes“ (#269, #596): Blocker-Nummern (``#5, #6``) oder ``None``.

    Die Session wartet laut letzter ``WARTET``-Zeile im Pane, ``gh.blocker_gruende`` sieht aber
    alles erledigt. GitHub wird nur gefragt, wenn das Pane wirklich ``WARTET`` meldet (Rate-Limit);
    scheitert die Abfrage, ``None`` (fail-closed). Fragen: Aufpasser (Takt) und Briefkasten-Wecker (60 s).
    """
    gemeldet = gemeldete_blocker(text)
    if gemeldet is None or not gh_repo:
        return None
    deps = gh.blocked_by(gh_repo, str(ticket), cwd=repo)
    if deps is None or gh.blocker_gruende(repo, deps) != []:
        return None
    return ", ".join(f"#{n}" for n in re.findall(r"#(\d+)", gemeldet)) or gemeldet


def notiere_vorfall(repo: Path, ticket: str, ereignis: str, beispiel: str) -> None:
    """Vorfall-Zeile ``ereignis`` (:data:`EREIGNIS_VORFALL`) ins Bau-Log von ``ticket`` (#286).

    Ziel wie :meth:`Aufpasser.log_ordner`; dieselbe Zeile steht höchstens einmal drin
    (:func:`vorfall.schreibe`). Ein Fehler beim Schreiben kippt den Aufrufer nie.
    """
    ereignis = EREIGNIS_ALIAS.get(ereignis, ereignis)
    worte = EREIGNIS_VORFALL.get(ereignis)
    if worte is None:
        return
    klasse, symptom, ursache, loesung = worte
    try:
        vorfall.schreibe(
            Aufpasser.log_ordner(repo, ticket),
            ticket,
            klasse=klasse,
            symptom=symptom,
            ursache=ursache,
            loesung=loesung,
            beispiel=beispiel,
            regel=ereignis,
            quelle="aufpasser",
        )
    except (OSError, ValueError) as fehler:
        log.warning("Vorfall zu %s nicht notiert: %s", ereignis, fehler)


def notiere_blocker_falsch(repo: Path, ticket: int, blocker: str, datum: str) -> None:
    """Vorfall ``blocker_falsch_gewartet`` — die eine Stelle für Aufpasser und Wecker (#596)."""
    notiere_vorfall(repo, str(ticket), "blocker_falsch_gewartet", f"#{ticket} wartete auf {blocker} {datum}")


def rueckfrage(text: str) -> bool:
    sauber = _ohne_fluechtiges_rauschen(text)
    return any(m in sauber for m in RUECKFRAGE_MARKER)


# Ein Fehl-Treffer ist harmlos: er löst nur Stufe 0 aus (ein Anstupser, begrenzt durch STUPSER_MAX).
FRAGE_JA_NEIN = re.compile(
    r"\bja\s*/\s*nein\b|\byes\s*/\s*no\b|\bja oder nein\b|\byes or no\b"
    r"|[(\[]\s*(?:j/n|y/n)\s*[)\]]",
    re.IGNORECASE,
)
#: Frage mit nachgestelltem „Vorschlag: …“ (ein- oder zweizeilig, #286 Anomalie 8).
FRAGE_VORSCHLAG = re.compile(r"\?\s*Vorschlag:", re.IGNORECASE)


def frage_am_prompt(text: str) -> bool:
    """Steht in den letzten Zeilen über dem Eingabefeld eine Ja/Nein-Frage (#485, #286)?

    Eine Bau-Session fragt nie (sie nimmt den Vorschlag); bleibt sie an so einer
    Frage stehen, wartet sie sonst bis ``hang_min`` auf den ersten Anstupser.
    """
    zeilen = _zeilen_am_prompt(text)
    if any(briefkasten.JA_BEFEHL in z for z in zeilen[-3:]):
        return False  # Live-Ja-Aufforderung (#531): Session wartet zu Recht auf den Menschen
    return (
        any(FRAGE_JA_NEIN.search(z) for z in zeilen[-3:])
        or (bool(zeilen) and zeilen[-1].rstrip().endswith("?"))
        or bool(FRAGE_VORSCHLAG.search("\n".join(zeilen[-3:])))
    )


#: „Wartet auf Nachfolger“ (#381): Session hält das Ticket für übergeben, obwohl keiner kommt.
NACHFOLGER_WARTEN = re.compile(
    r"\bwarte\w*\b[^.\n]{0,60}?\bauf\b[^.\n]{0,40}?"
    r"(?:\b(?:neue|nächste)\w*\s+Session|Folge-?\s?session|Nachfolger)",
    re.IGNORECASE,
)


def wartet_auf_nachfolger(text: str) -> bool:
    """Sagt die Session am Prompt, sie warte auf eine neue Session/einen Nachfolger (#381)?

    Nur der Wortlaut; ob eine echte Ablösung aussteht, weiß allein
    :func:`eigener_handoff.aktuell` (siehe :meth:`Aufpasser.wartet_umsonst`).
    """
    return any(NACHFOLGER_WARTEN.search(z) for z in _zeilen_am_prompt(text)[-3:])


def wartet_umsonst(text: str, ticket: int | None, repo: Path) -> bool:
    """Die eine Regel „wartet umsonst auf Nachfolger“ (#381, #613): Wortlaut ohne eigenen Handoff.

    Liegt ein gültiger eigener Handoff (fällig oder nicht), ist die Ablösung echt und
    :meth:`Aufpasser.folge_ab_handoff` startet den Nachfolger — dann kein Anstoß.
    Fragen: Aufpasser (Takt, kurze Schwelle) und Briefkasten-Wecker (60 s).
    """
    if ticket is None or not wartet_auf_nachfolger(text):
        return False
    return eigener_handoff.aktuell(repo, ticket) is None


def steht_umsonst(text: str, ticket: int | None, repo: Path) -> bool:
    """Die eine Regel „steht umsonst am Prompt“ (#381, #485, #613): früher Anstoß statt ``hang_min``.

    Umsonst steht, wer auf einen Nachfolger wartet, der nicht kommt (:func:`wartet_umsonst`),
    oder wer mit einer Frage endet (:func:`frage_am_prompt`) — eine Bau-Session fragt nie.
    Hat das Ticket eine offene Frage im Briefkasten, wartet die Session zu Recht auf die
    Antwort (Briefkasten nicht lesbar ⇒ ebenso). Fragen: Aufpasser (Takt, kurze Schwelle) und
    Briefkasten-Wecker (60 s).
    """
    if wartet_umsonst(text, ticket, repo):
        return True
    if not frage_am_prompt(text):
        return gemergt_und_offen(text, ticket, repo)
    if ticket is None:
        return True
    try:
        return not briefkasten.offene([ticket], hauptbaum=repo)
    except (OSError, ValueError, RuntimeError) as fehler:
        log.warning("#%s: Briefkasten nicht lesbar (%s) — Frage am Prompt gilt als gewollt", ticket, fehler)
        return False


def gemergt_und_offen(text: str, ticket: int | None, repo: Path) -> bool:
    """Still am Prompt, Commit ``(#N)`` liegt auf ``origin/<Hauptzweig>``, Ticket noch offen (#459).

    Die Session hat ihre Arbeit abgegeben und schließt nicht ab — kein Mensch muss etwas tun.
    Nie anstoßen bei Live-Ja-Aufforderung, Abnahme-Ticket (``checkpoint:human``), offener
    Briefkasten-Frage; Ticket-Stand unlesbar ⇒ fail-closed. Billige Prüfungen (Bildschirm, Briefkasten-Datei) vor der
    git-Suche, GitHub zuletzt.
    """
    if ticket is None or arbeitet(text):
        return False
    if any(briefkasten.JA_BEFEHL in z for z in _zeilen_am_prompt(text)[-3:]):
        return False
    try:
        if briefkasten.offene([ticket], hauptbaum=repo):
            return False
    except (OSError, ValueError, RuntimeError) as fehler:
        log.warning("#%s: Briefkasten nicht lesbar (%s) — kein Anstoß", ticket, fehler)
        return False
    betreffe = gh.commit_betreffe(repo, ticket, f"origin/{gh.hauptzweig(repo)}")
    if not any(capo.betreff_hat_nummer(b, ticket) for b in betreffe or ()):
        return False
    daten = ticket_zustand.lesen(ticket, repo)  # GitHub zuletzt
    if daten is None or ticket_zustand.stufe(daten) != "offen":
        return False
    return manifest.checkpoint_label(config.lade(repo)) not in ticket_zustand.label_namen(daten)


def _zeilen_am_prompt(text: str) -> list[str]:
    """Nicht-leere Text-Zeilen über dem Eingabefeld (ohne Rahmen, ``❯``, Rauschen und Statuszeile)."""
    zeilen = [z for z in ohne_statuszeile(text).splitlines() if z.strip()]
    return [z for z in zeilen if not z.lstrip().startswith("❯") and not ist_pane_rauschen(z)]


#: Rahmenlinie des Claude-Code-Eingabefelds: Zeile nur aus ``─`` (mind. 20).
EINGABEFELD_LINIE = re.compile(r"\s*─{20,}\s*")
#: Abgesetzte Claude-Code-Fußzeile nach einer Antwort (z. B. ``✻ Crunched for 6s · done 7:25 PM``
#: oder ``✻ Baked for 40s``) — reines Abschluss-Rauschen, kein Antwort-Inhalt (#372).
_CLAUDE_FUSSZEILE = re.compile(
    r"^[✻✶✳✢✽]\s+(?:"
    r".+\s+for\s+(?:<\s*)?\d+\s*[hms](?:\s+\d+\s*[hms])*(?:\s*[·•][^\n?]*)?"
    r"|.+?\s[·•]\s*done\b[^\n?]*"
    r")$"
)
#: Eingeblendete Claude-Code-Feedback-Umfrage über dem Eingabefeld — Rauschen, keine Frage der
#: Bau-Session (#372, #624).
_CLAUDE_UMFRAGE = re.compile(
    r"^(?:"
    r"(?:[●✻✶✳✢✽│]\s+)?How is Claude doing this session\?(?:\s*\(optional\))?(?:\s*│)?"
    r"|(?:│\s+)?1:\s*Bad\b.*\b2:\s*Fine\b.*\b3:\s*Good\b.*\b0:\s*Dismiss\b.*"
    r")$",
    re.IGNORECASE,
)
#: Eingeblendeter Kontext-Hinweis direkt über dem Eingabefeld (``new task? /clear to save … tokens``) —
#: flüchtiges UI-Rauschen ohne Antwort-Inhalt (#624).
_CLAUDE_CLEAR_HINWEIS = re.compile(r"^new task\?\s+/clear\s+to\s+save\s+\S+\s+tokens$", re.IGNORECASE)
#: Eingeblendeter Remote-Control-Hinweis über dem Eingabefeld samt Sitzungs-URL — flüchtiges
#: Claude-Code-UI-Rauschen ohne Antwort-Inhalt (#624).
_CLAUDE_REMOTE_CONTROL = re.compile(r"^/remote-control\s+is\s+active(?:\s*[·•].*)?$", re.IGNORECASE)
_CLAUDE_REMOTE_URL = re.compile(r"^https://claude\.ai/code/session_[A-Za-z0-9_-]+$", re.IGNORECASE)
#: Eingeblendete Claude-Code-Tipps (``⎿ Tip: …`` / ``Tip: …``) — flüchtiges UI-Rauschen (#624).
_CLAUDE_TIP_ZEILE = re.compile(r"^(?:⎿\s+)?Tip:\s+.+$", re.IGNORECASE)
#: Flüchtige Claude-Code-Update-Hinweise — kein Antwort-Inhalt (#624).
_CLAUDE_UPDATE_HINWEIS = re.compile(
    r"^(?:Checking for updates(?:\.\.\.|…)|Update available!\s+Run:|Auto-update failed\b).*$",
    re.IGNORECASE,
)
#: Klartext-Rückfall für den gedimmten Claude-Code-Eingabe-Platzhalter (``❯ Try "…"``), falls
#: ``pane_hash`` ein Bild ohne ANSI-Farben (``capture-pane -p``) bekommt (#624).
_CLAUDE_EINGABE_PLATZHALTER = re.compile(r'^❯\s+Try\s+["“][^"”]+["”]$')
#: Führende blinkende Status- und Spinner-Zeichen aus Claude-Code- bzw. Terminal-Ausgaben, die
#: bei demselben unberührten Bild zwischen zwei Aufnahmen wechseln können (#372, #624).
#: Einzige Quelle für Aufpasser und Aufseher-Stand.
STATUS_PRAEFIX = re.compile(r"^(?:[●⏺○◯◐◓◑◒◔◕◌✻✶✳✢✽✦✧∗·⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏⣾⣽⣻⢿⡿⣟⣯⣷](?:\s+|$))+")
#: Unsichtbare flüchtige Zeichen (Zero-Width-Space/Joiner, BOM), die den Hash nicht ändern dürfen (#624).
_NULLBREITE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


def _fluechtige_zeichen_bereinigen(zeile: str) -> str:
    """Entfernt flüchtige unsichtbare Zeichen (CR, NBSP, Nullbreite) und nachlaufenden Leerraum (#624)."""
    return _NULLBREITE.sub("", zeile.replace("\r", "").replace("\xa0", " ")).rstrip()


def _ist_fluechtiges_ui_rauschen(zeile: str) -> bool:
    """Flüchtige Claude-Code-UI-Einblendungen über dem Eingabefeld (#624):
    Feedback-Umfrage (:data:`_CLAUDE_UMFRAGE`), ``/clear``-Hinweis (:data:`_CLAUDE_CLEAR_HINWEIS`),
    ``/remote-control``-Banner, ``Tip:``-Hinweise und Update-Meldungen.
    Ihr Erscheinen oder Verschwinden ist weder Aktivität noch eine Rückfrage."""
    sauber = _fluechtige_zeichen_bereinigen(ohne_farben(zeile)).strip()
    if not sauber:
        return False
    ohne_status = STATUS_PRAEFIX.sub("", sauber).strip()
    return bool(
        _CLAUDE_UMFRAGE.fullmatch(sauber)
        or (ohne_status and _CLAUDE_UMFRAGE.fullmatch(ohne_status))
        or _CLAUDE_CLEAR_HINWEIS.fullmatch(sauber)
        or _CLAUDE_REMOTE_CONTROL.fullmatch(sauber)
        or _CLAUDE_REMOTE_URL.fullmatch(sauber)
        or _CLAUDE_TIP_ZEILE.fullmatch(sauber)
        or _CLAUDE_UPDATE_HINWEIS.fullmatch(sauber)
    )


def _ohne_fluechtiges_rauschen(text: str) -> str:
    """Text ohne :func:`_ist_fluechtiges_ui_rauschen` (inkl. umgebrochener ``Tip:``-Folgezeilen)
    samt umgebender Leerzeilen (#624)."""
    zeilen = text.splitlines()
    if not any(_ist_fluechtiges_ui_rauschen(z) for z in zeilen):
        return text
    raus: list[str] = []
    entfernt = False
    tip_einzug: int | None = None
    for z in zeilen:
        sauber = _fluechtige_zeichen_bereinigen(ohne_farben(z))
        kern = sauber.lstrip()
        if tip_einzug is not None:
            einzug = len(sauber) - len(kern)
            if (
                kern
                and einzug > tip_einzug
                and not EINGABEFELD_LINIE.fullmatch(kern)
                and not kern.startswith(("❯", "⎿"))
                and not STATUS_PRAEFIX.match(kern)
                and not _ist_fluechtiges_ui_rauschen(z)
            ):
                entfernt = True
                continue
            tip_einzug = None
        if _ist_fluechtiges_ui_rauschen(z):
            entfernt = True
            if _CLAUDE_TIP_ZEILE.fullmatch(kern):
                tip_einzug = len(sauber) - len(kern)
            continue
        if entfernt:
            entfernt = False
            while raus and not raus[-1].strip():
                raus.pop()
            if not z.strip():
                continue
        raus.append(z)
    if entfernt:
        while raus and not raus[-1].strip():
            raus.pop()
    return "\n".join(raus)


def ist_pane_rauschen(zeile: str) -> bool:
    """Ist ``zeile`` reines Claude-Code-UI-Rauschen ohne Antwort-Inhalt (#372, #624)?

    Einzige Stelle für Aufpasser und Aufseher-Stand: erkennt waagerechte Trennlinien
    (:data:`EINGABEFELD_LINIE`), abgesetzte Dauer-/Abschluss-Fußzeilen
    (``✻ Crunched for 6s · done 7:25 PM``, ``✻ Baked for 40s``), die Feedback-Umfrage
    (``How is Claude doing this session?`` samt Auswahlzeile ``1: Bad … 0: Dismiss``),
    den ``/clear``-Hinweis, ``/remote-control``-Banner und ``Tip:``-Hinweise.
    """
    sauber = _fluechtige_zeichen_bereinigen(ohne_farben(zeile)).strip()
    if not sauber:
        return False
    return bool(
        EINGABEFELD_LINIE.fullmatch(sauber)
        or _CLAUDE_FUSSZEILE.fullmatch(sauber)
        or _ist_fluechtiges_ui_rauschen(sauber)
    )


def ohne_statuszeile(text: str) -> str:
    """Bildschirm-Text ohne die Statuszeile unter dem Eingabefeld (#429, E18).

    Claude Code zeigt unten ein Eingabefeld zwischen zwei Rahmenlinien
    (``────`` / ``❯ …`` / ``────``) und darunter die Statuszeile (Sitzungsdauer,
    Reset-Uhr, Kontext-Stand). Sie ändert sich von allein und ist keine Arbeit.
    Geschnitten wird nur, wenn genau dieses Eingabefeld zu sehen ist; sonst
    (Shell, Dialog mit nur einer Linie, fremdes Programm) bleibt der Text ganz.
    """
    zeilen = text.splitlines()
    feld = _eingabefeld([ohne_farben(z) for z in zeilen])
    return text if feld is None else "\n".join(zeilen[: feld[1]])


def statuszeile(text: str) -> str:
    """Statuszeile unter dem Claude-Eingabefeld (#434); ohne Eingabefeld der ganze Text.

    Gegenstück zu :func:`ohne_statuszeile`: ist das Claude-Eingabefeld zwischen zwei
    Rahmenlinien sichtbar, gehört alles unter der unteren Rahmenlinie zur Statuszeile.
    """
    zeilen = text.splitlines()
    feld = _eingabefeld([ohne_farben(z) for z in zeilen])
    return text if feld is None else "\n".join(zeilen[feld[1] + 1 :])


def _eingabefeld(zeilen: list[str]) -> tuple[int, int] | None:
    """Zeilen-Index der oberen und unteren Rahmenlinie des Claude-Eingabefelds (``❯`` dazwischen)."""
    linien = [i for i, z in enumerate(zeilen) if EINGABEFELD_LINIE.fullmatch(z)]
    if len(linien) < 2:
        return None
    oben, unten = linien[-2], linien[-1]
    if not any(z.lstrip().startswith("❯") for z in zeilen[oben + 1 : unten]):
        return None
    return oben, unten


#: Steuerfolgen im Bild aus ``capture-pane -e``: CSI-Folgen (SGR-Farben, Cursor) mit Parametern
#: in Gruppe 1 und Endzeichen in Gruppe 2, dazu OSC-Folgen (z. B. OSC 8 Links), die mit BEL
#: oder ``ESC \`` enden — bei OSC sind beide Gruppen ``None``.
_STEUERFOLGE = re.compile(r"\x1b\[([0-9;:?]*)([@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def ohne_farben(text: str) -> str:
    """Bild aus ``capture-pane -e`` ohne Steuerfolgen — so, wie ``capture-pane`` ohne ``-e`` es liefert."""
    return _STEUERFOLGE.sub("", text)


def _ohne_gedimmtes(zeile: str) -> str:
    """Zeile ohne gedimmten Text (SGR 2) und ohne Steuerfolgen.

    Claude Code zeigt Platzhalter und Prompt-Vorschläge gedimmt; getippter Text ist es nie.
    Ein einzelner inverser Cursor-Buchstabe (SGR 7 ohne SGR 2) direkt vor einem gedimmten
    Platzhalter hinter ``❯`` gehört ebenfalls zum Platzhalter (#435).
    ``38;2;r;g;b``/``48;5;n`` sind Farbwerte, ihre Zahlen zählen nicht als „gedimmt“ oder
    „invers“. Parameter werden nur an ``;`` geteilt; Unterparameter hinter ``:`` (``4:2``,
    ``38:2::r:g:b``) gehören zu ihrem Code und zählen nie als eigener Wert.
    """
    stuecke: list[tuple[str, bool, bool]] = []
    gedimmt = False
    invers = False
    pos = 0

    def _anhaengen(text: str) -> None:
        if not text:
            return
        if stuecke and stuecke[-1][1] == gedimmt and stuecke[-1][2] == invers:
            stuecke[-1] = (stuecke[-1][0] + text, gedimmt, invers)
        else:
            stuecke.append((text, gedimmt, invers))

    for treffer in _STEUERFOLGE.finditer(zeile):
        _anhaengen(zeile[pos : treffer.start()])
        pos = treffer.end()
        if treffer.group(2) != "m":
            continue
        werte = treffer.group(1).split(";")
        i = 0
        while i < len(werte):
            wert, _, unterwerte = werte[i].partition(":")
            if unterwerte:
                pass  # Code mit eigenen Unterparametern (4:2, 38:2:…): nie Dim/Invers, nichts überspringen
            elif wert in ("", "0"):
                gedimmt = False
                invers = False
            elif wert == "22":
                gedimmt = False
            elif wert == "2":
                gedimmt = True
            elif wert == "7":
                invers = True
            elif wert == "27":
                invers = False
            elif wert in ("38", "48", "58") and i + 1 < len(werte):
                i += 4 if werte[i + 1] == "2" else 2  # Farbmodus + Werte überspringen
            i += 1
    _anhaengen(zeile[pos:])

    raus: list[str] = []
    for i, (text, ist_gedimmt, ist_invers) in enumerate(stuecke):
        if ist_gedimmt:
            continue
        # Inverser Cursor-Buchstabe (SGR 7 ohne SGR 2) direkt vor einem gedimmten Platzhalter (#435).
        vor = "".join(raus).lstrip()
        if (
            ist_invers
            and len(text) == 1
            and i + 1 < len(stuecke)
            and stuecke[i + 1][1]
            and stuecke[i + 1][0].strip()
            and not any(s[1] for s in stuecke[:i])
            and vor.startswith("❯")
            and not vor[1:].strip()
        ):
            continue
        raus.append(text)
    return "".join(raus)


def eingabe_leer(text: str) -> bool:
    """Das Bild zeigt das Claude-Eingabefeld, und hinter ``❯`` steht nichts (#414).

    ``text`` darf Farbcodes tragen (``capture-pane -e``): gedimmter Text hinter ``❯`` ist ein
    Platzhalter oder Prompt-Vorschlag von Claude Code und zählt als leer. Normal gezeigter Text
    (halber Text eines Menschen, auch gemischt mit gedimmtem) zählt als belegt; ohne Farbcodes
    ist jeder Text belegt. Kein Eingabefeld (Shell, Dialog, fremdes Programm) zählt nie als leer.
    """
    zeilen = text.splitlines()
    feld = _eingabefeld([ohne_farben(z) for z in zeilen])
    if feld is None:
        return False
    inhalt = "".join(_ohne_gedimmtes(z) for z in zeilen[feld[0] + 1 : feld[1]]).strip()
    return inhalt.removeprefix("❯").strip() == ""


#: Format-Version von :func:`pane_hash` (#624). Bei neuer Normalisierung hochzählen, damit
#: bestehende ``stand.json``-Einträge mit älterem Hash-Format sauber migrieren, ohne ``seit``
#: oder ``pane_aenderung`` als vermeintliche Aktivität zurückzusetzen.
PANE_HASH_VERSION = 2
#: Format eines 40-stelligen SHA-1-Hex-Digests (unversionierter Alt-Hash v1 und Digest-Anteil ab v2, #624).
_SHA1_HEX = re.compile(r"^[0-9a-f]{40}$")


def _pane_hash_version(wert: object) -> int:
    """Format-Version eines gespeicherten ``pane_hash``-Werts (#624):
    ``v<N>:<sha1>`` ⇒ ``N``, unversionierter 40-stelliger SHA-1-Alt-Hash ⇒ ``1``,
    alles andere (leer, Platzhalter wie ``"alt"``) ⇒ ``0`` (kein Formatwechsel)."""
    if not isinstance(wert, str) or not wert:
        return 0
    if wert.startswith("v"):
        praefix, trenner, rest = wert[1:].partition(":")
        if trenner and praefix.isdigit() and _SHA1_HEX.fullmatch(rest):
            return int(praefix)
        return 0
    return 1 if _SHA1_HEX.fullmatch(wert) else 0


def _zeile_fuer_hash(zeile: str) -> str:
    """Einzelne Inhaltszeile für :func:`pane_hash` ohne blinkende Status-/Spinner-Präfixe (#624)."""
    sauber = _fluechtige_zeichen_bereinigen(zeile)
    if not sauber:
        return ""
    einzug = len(sauber) - len(sauber.lstrip())
    kern = STATUS_PRAEFIX.sub("", sauber[einzug:])
    return f"{sauber[:einzug]}{kern}".rstrip() if kern else ""


def _pane_hash_text(text: str) -> str:
    """Kanonischer Pane-Inhalt für :func:`pane_hash` (#429, #624):
    ohne Statuszeile, Steuerfolgen, gedimmte Eingabe-Platzhalter, flüchtige UI-Einblendungen
    (Umfrage, ``/clear``-Hinweis, ``/remote-control``, ``Tip:``, Update-Hinweise) sowie blinkende
    Status-/Spinner-Zeichen und nachlaufenden Leerraum."""
    zeilen = text.splitlines()
    feld = _eingabefeld([ohne_farben(z) for z in zeilen])
    if feld is not None:
        oben, unten = feld
        eingabe: list[str] = []
        for z in zeilen[oben + 1 : unten]:
            sauber = _fluechtige_zeichen_bereinigen(_ohne_gedimmtes(z))
            if _CLAUDE_EINGABE_PLATZHALTER.fullmatch(sauber.lstrip()):
                sauber = "❯"
            eingabe.append(sauber)
        kopf = _ohne_fluechtiges_rauschen("\n".join(ohne_farben(z) for z in zeilen[:oben]))
        kopf_zeilen = [_zeile_fuer_hash(z) for z in kopf.splitlines()]
        while kopf_zeilen and not kopf_zeilen[-1]:
            kopf_zeilen.pop()
        rahmen = _fluechtige_zeichen_bereinigen(ohne_farben(zeilen[oben]))
        return "\n".join([*kopf_zeilen, rahmen, *eingabe])
    sauber = _ohne_fluechtiges_rauschen(ohne_farben(text))
    raus = [_zeile_fuer_hash(z) for z in sauber.splitlines()]
    while raus and not raus[-1]:
        raus.pop()
    return "\n".join(raus)


def pane_hash(text: str) -> str:
    """Versionierter Hash für „arbeitet oder still“: Statuszeile (#429), flüchtiges UI-Rauschen
    und flüchtige Zeichen (#624) zählen nicht mit."""
    digest = hashlib.sha1(_pane_hash_text(text).encode("utf-8", "replace")).hexdigest()
    return f"v{PANE_HASH_VERSION}:{digest}"


#: Programmname aus ``argv[0]`` bzw. einem Befehlswort, plattformfest
#: (:func:`prozessbaum.programm_name`: unter Windows ``ssh.exe``/``SSH.EXE`` mit Pfad = ``ssh``).
#: Alle Namensvergleiche im Aufpasser gehen hierüber: ``session_id_aus_argv`` und
#: ``session_finden`` (``claude``), ``deploy_art`` (``ssh`` der Live-Tür, ``pytest``),
#: ``kette_folge`` und ``session_beendet`` (:data:`SHELLS`). Linux unverändert.
_programm = prozessbaum.programm_name


def session_id_aus_argv(argv: list[str]) -> str | None:
    """``--session-id <id>``, ``--resume <id>`` oder ``--conversation <id>`` aus ``claude``/``agy``."""
    if not any(werkzeug.ist_session_programm(a) for a in argv):
        return None
    for i, a in enumerate(argv):
        if a in ("--session-id", "--resume", "--conversation") and i + 1 < len(argv):
            return argv[i + 1]
        for flag in ("--session-id=", "--resume=", "--conversation="):
            if a.startswith(flag):
                return a[len(flag) :]
    return None


def _argv(pid: int) -> list[str]:
    """Argumente eines Prozesses (Linux ``/proc``, Windows zerlegte Kommandozeile), unlesbar = ``[]``."""
    return prozessbaum.argv(pid)


def _prozess_cwd(pid: int) -> Path | None:
    """Arbeitsordner eines Prozesses aus ``/proc/<pid>/cwd``, ``None`` = unbekannt."""
    try:
        return Path(os.readlink(f"/proc/{pid}/cwd"))
    except OSError:
        return None


def _boot_kennung() -> str:
    """Kennung des laufenden Systemstarts (Linux); ``""`` = unbekannt, gilt nie als Neustart."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def aufseher_aus_argv(argv: Sequence[str]) -> str | None:
    """Spec-Nummer eines echten Aufseher-Prozesses ``python … wache.py <S>``; sonst ``None`` (#1060).

    Shells, Prompt-Texte, Probeläufe und Aufrufe mit abweichendem ``--repo`` zählen nicht.
    """
    if not argv or not Path(argv[0]).name.startswith("python"):
        return None
    if _WACHE_NICHT_LAUF_RE.search(" ".join(argv)) or any(a.split("=")[0] == "--repo" for a in argv):
        return None
    for stelle, teil in enumerate(argv[1:4], start=1):
        if Path(teil).name == "wache.py":
            ziel = argv[stelle + 1] if stelle + 1 < len(argv) else ""
            return ziel if ziel.isascii() and ziel.isdigit() else None
    return None


def prozess_argv_text(pid: int) -> str:
    """Argumente eines Prozesses als Text (für Prüfungen)."""
    return " ".join(_argv(pid))


# Prozessbaum und „lebt“ kommen aus dem gemeinsamen Modul (auch respawn nutzt es).
prozess_baum = prozessbaum.baum
_prozess_lebt = prozessbaum.lebt

#: Stufen zum Beenden eines Prozessbaums: SIGHUP, SIGTERM, SIGKILL mit je 5 s Frist.
#: SIGHUP/SIGKILL gibt es unter Windows nicht — dort bleibt nur SIGTERM, sonst bricht
#: schon der Import (Muster wie ``respawn._ABGEFANGENE_SIGNALE``).
BEENDEN_STUFEN = tuple(
    (getattr(signal, name), 5.0) for name in ("SIGHUP", "SIGTERM", "SIGKILL") if hasattr(signal, name)
)

#: Ausgang von ``_fenster_schliessen``: Fenster zu, Claude per ``/exit`` beendet,
#: Claude nach ``/exit`` zwangsbeendet, Claude lebt trotz allem noch.
Schliessart = Literal["fenster", "exit", "zwang", "offen"]


DeployArt = Literal["live", "pruef"]


def deploy_art(argv: list[str], skripte: Sequence[dict[str, Any]] | None = None) -> DeployArt | None:
    """Einzige Stelle, die einen Prozess als Deploy einstuft (#598).

    Die Skripte kommen aus ``deploy.skripte`` (:func:`deploy_skripte`, None ⇒ Vorgabe);
    die Beispiele unten sind die DuoPlus-Vorgabe. Erster Treffer in Listenreihenfolge zählt.

    ``live`` — echter Deploy, sperrt serverweit: ``safe_deploy_vps.sh`` ohne
    ``--nur-gate`` (auch ``--rebuild-runner``, ``--to``), ``staging_deploy.sh``,
    die Live-Tür der Deploy-Schlange (``ssh … server_tuer.sh``).
    ``pruef`` — Gate/Prüflauf, sperrt nur das eigene Fenster: ``pytest``,
    ``safe_deploy_vps.sh --nur-gate``, ``deploy_schlange.py`` selbst (der Dienst
    deployt nur über die Kinder oben, die einzeln zählen).
    ``None`` — nichts davon. Skriptnamen zählen nur in ``argv[:3]``: der Prompt
    einer Claude-Session nennt sie als Text.
    """
    if not argv:
        return None
    liste = VORGABE_SKRIPTE if skripte is None else skripte
    if _programm(argv[0]) == "ssh":
        for s in liste:
            if s["fern"] and s["name"] in argv[-1]:
                return s["art"]
        return None
    kopf = " ".join(argv[:3])
    for s in liste:
        if s["fern"] or s["name"] not in kopf:
            continue
        if s["pruef_schalter"] and s["pruef_schalter"] in " ".join(argv).split():
            return "pruef"
        return s["art"]
    # pytest zählt nur als Programmname (``pytest``, ``python -m pytest``), nie als
    # Pfadteil — sonst wäre jeder Prozess unter ``/tmp/pytest-of-<nutzer>/`` ein Gate (#1411).
    # Tokens trennen auch an Shell-Zeichen/Anführung (``cd x && pytest;``, ``"pytest"``), der
    # Programmname ist der letzte Teil nach ``/`` oder ``\`` (Windows-Pfad), ``-mpytest`` zählt mit.
    for teil in re.split(r"[\s;&|()'\"]+", kopf):
        name = re.split(r"[/\\]", teil.removeprefix("-m"))[-1]
        # ``_programm``: unter Windows auch ``PYTEST.EXE``/``pytest.cmd``; ``.exe`` ab bleibt
        # für Windows-Namen in Linux-Befehlszeilen (so schon vor #251).
        if re.fullmatch(GATE_MUSTER, _programm(name).removesuffix(".exe")):
            return "pruef"
    return None


def _pids_beenden(pids: list[int], wer: str) -> bool:
    """``pids`` stufenweise beenden (``BEENDEN_STUFEN``) — Kinder zuerst übergeben.

    ``wer`` steht in der Logzeile, wenn Prozesse eine Stufe überleben.
    Ergebnis: True, wenn am Ende keiner mehr lebt.
    """
    return prozessbaum.beenden(
        pids,
        BEENDEN_STUFEN,
        takt_s=0.1,
        eskalation=lambda sig, lebende: log.warning("%s: %d Prozesse überlebt, Signal %d", wer, len(lebende), sig),
    )


#: ``bau <N>`` bzw. ``… bau.py <N>`` in der Kommandozeile einer Ketten-Shell.
_BAU_AUFRUF = re.compile(r"\bbau(?:\.py)?\s+(\d+)\b")


def _baum_lesen(pane_pid: int) -> list[int]:
    """Fensterbaum; nicht lesbar (``/proc`` weg) ⇒ leer — Aufrufer fallen zurück."""
    try:
        return prozess_baum(pane_pid) if pane_pid else []
    except OSError as fehler:
        log.warning("Prozessbaum %s nicht lesbar: %s", pane_pid, fehler)
        return []


def bau_lauf_im_baum(pane_pid: int) -> tuple[int, int] | None:
    """(PID, Ticket) des bau.py, das gerade im Fensterbaum läuft (``… bau.py <N> …``).

    In einer Fenster-Kette (``bau N; bau M``) heißt das Fenster nach N weiter
    „bau N“, obwohl bau.py schon M bearbeitet. ``None`` = kein bau.py im Baum.
    """
    for pid in _baum_lesen(pane_pid):
        argv = _argv(pid)
        for i, teil in enumerate(argv[:-1]):
            if teil.endswith("bau.py") and argv[i + 1].isdigit():
                return pid, int(argv[i + 1])
    return None


def echtes_ticket(f: Fenster) -> int | None:
    """Ticket, das in diesem Fenster wirklich läuft (#598).

    Läuft bau.py im Fensterbaum, zählt dessen Ticket (Fenster-Kette); sonst — oder
    wenn die Prozessliste nicht lesbar ist — der Fenstername „bau <N>“.
    """
    lauf = bau_lauf_im_baum(f.pane_pid)
    return lauf[1] if lauf else f.ticket


def kette_folge(pane_pid: int, ticket: int) -> list[int]:
    """Tickets, die die Fenster-Kette nach ``ticket`` noch startet.

    Gelesen aus den Kommandozeilen der Shells im Fensterbaum (``bash -lc '…; bau N;
    bau M'``); Claude (Prompt-Text) zählt nie. Steht ``ticket`` nicht darin, gelten
    alle anderen als Folge — lieber einmal zu vorsichtig als ein Doppel-Start.
    ponytail: von Hand getippte Ketten stehen in keiner Kommandozeile; Upgrade:
    Kette beim Start als Datei je Fenster ablegen.
    """
    funde: list[int] = []
    for pid in _baum_lesen(pane_pid):
        argv = _argv(pid)
        if argv and _programm(argv[0]).lstrip("-") in SHELLS:
            funde.extend(int(n) for n in _BAU_AUFRUF.findall(" ".join(argv)))
    funde = list(dict.fromkeys(funde))
    if ticket in funde:
        return funde[funde.index(ticket) + 1 :]
    return funde


def session_beendet(pane_pid: int) -> bool:
    """Im Pane lebt nur noch eine Shell (oder gar nichts): die Session ist zu Ende.

    Ein Anstupser würde dort als Shell-Befehl laufen und als „Erfolg“ zählen —
    deshalb wird so ein Fenster nie angestupst, sondern gleich fortgesetzt (R2).
    ``cat``/``sleep`` und alles andere gelten nicht als beendet.
    """
    if not pane_pid:
        return True
    baum = prozess_baum(pane_pid)
    lebend = [pid for pid in baum if _prozess_lebt(pid)]
    if not lebend:
        return True
    for pid in lebend:
        argv = _argv(pid)
        if not argv:
            continue
        if _programm(argv[0]).lstrip("-") not in SHELLS:
            return False
    return True


def session_laeuft_schon(sid: str, heim: Path | None = None) -> int | None:
    """PID eines lebenden Claude-Prozesses, der laut ``~/.claude/sessions/*.json``
    dieses Gespräch schon führt — sonst None. Schutz vor zwei ``--resume`` auf
    dasselbe Transkript (anderes Fenster, andere tmux-Sitzung, ohne tmux)."""
    ordner = (heim or Path.home()) / ".claude" / "sessions"
    try:
        dateien = sorted(ordner.glob("*.json"))
    except OSError:
        return None
    for datei in dateien:
        try:
            roh = json.loads(datei.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(roh, dict) or roh.get("sessionId") != sid:
            continue
        try:
            pid = int(roh.get("pid") or datei.stem)
        except ValueError:
            continue
        if _prozess_lebt(pid):
            return pid
    return None


def _session_json_lesen(pid: int, window_id: str, pane_id: str, heim: Path | None = None) -> SessionInfo | None:
    """``<heim>/.claude/sessions/<pid>.json`` lesen — nur gültig, wenn der Prozess lebt
    und das ``tmux``-Feld (``sitzung:@fenster.%pane``) zu diesem Pane passt oder fehlt.
    PID- und ``procStart``-Abgleich: :func:`speicher.session_json_lesen` (eine Quelle, #460)."""
    datei = (heim or Path.home()) / ".claude" / "sessions" / f"{pid}.json"
    roh = speicher.session_json_lesen(pid, datei.parent, Path("/proc"))  # echte Prozesse, nie die Test-Tür
    if roh is None or not _prozess_lebt(pid):
        return None
    sid = roh.get("sessionId")
    if not isinstance(sid, str) or not sid:
        return None
    tmux_feld = roh.get("tmux")
    if isinstance(tmux_feld, str) and tmux_feld and not tmux_feld.endswith(f"{window_id}.{pane_id}"):
        log.info(
            "Session-JSON %s gehört zu %s, nicht zu %s.%s — ignoriert",
            datei.name,
            tmux_feld,
            window_id,
            pane_id,
        )
        return None
    cwd = roh.get("cwd")
    status = roh.get("status")
    try:
        mtime: float | None = datei.stat().st_mtime
    except OSError:
        mtime = None
    return SessionInfo(
        session_id=sid,
        cwd=Path(cwd) if isinstance(cwd, str) and cwd else None,
        status=status if isinstance(status, str) else None,
        pid=pid,
        aus_json=True,
        mtime=mtime,
    )


def session_finden(pane_pid: int, window_id: str, pane_id: str, heim: Path | None = None) -> SessionInfo | None:
    """Gesprächs-ID und Zustand des Claude-Prozesses unter ``pane_pid``.

    Reihenfolge: ``--session-id``/``--resume`` aus argv (muss zur Session-JSON
    passen, falls es eine gibt) → Session-JSON → None. Kein Transkript-Fallback.
    """
    for pid in prozess_baum(pane_pid):
        argv = _argv(pid)
        if not any(werkzeug.ist_session_programm(a) for a in argv):
            continue
        argv_sid = session_id_aus_argv(argv)
        info = _session_json_lesen(pid, window_id, pane_id, heim)
        if info is not None:
            if argv_sid and argv_sid != info.session_id:
                log.warning(
                    "PID %s: argv nennt %s…, Session-JSON %s… — Widerspruch, keine ID",
                    pid,
                    argv_sid[:8],
                    info.session_id[:8],
                )
                return None
            return info
        if argv_sid:
            try:
                cwd: Path | None = Path(os.readlink(f"/proc/{pid}/cwd"))
            except OSError:
                cwd = None
            return SessionInfo(argv_sid, cwd, None, pid, aus_json=False)
    return None


def _warte_gruppe_weg(pgid: int, frist_s: float = 2.0) -> None:
    """Wartet kurz, bis nach ``SIGKILL`` auch Enkel in der Prozessgruppe abgeräumt sind.

    ``lauf.communicate()`` wartet nur auf das direkte Kind (``git``); Remote-Helfer in
    derselben Prozessgruppe können unter Last wenige Millisekunden im Kernel nachlaufen,
    bis ``init`` sie abräumt (#951).
    """
    if not hasattr(os, "killpg"):
        return
    ende = _stdlib_time.monotonic() + frist_s
    while True:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return
        if _stdlib_time.monotonic() >= ende:
            return
        _stdlib_time.sleep(0.01)


def _git(
    cwd: Path,
    *args: str,
    env: dict[str, str] | None = None,
    zeitgrenze: int = 300,
    eingabe: str | None = None,
) -> str:
    # Eigene Prozessgruppe: nach der Zeitgrenze stirbt die ganze Gruppe, auch
    # Remote-Helfer (ssh, remote-ext), nicht nur git selbst (#1497, B5).
    try:
        lauf = subprocess.Popen(
            ["git", *args],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE if eingabe is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
            **prozessbaum.fensterlos(),
        )
    except FileNotFoundError as fehler:
        raise RuntimeError(f"git {' '.join(args[:3])}: {fehler}") from None
    try:
        if eingabe is None:
            stdout, stderr = lauf.communicate(timeout=zeitgrenze)
        else:
            try:
                stdout, stderr = lauf.communicate(input=eingabe, timeout=zeitgrenze)
            except (BrokenPipeError, OSError) as fehler:
                if not isinstance(fehler, BrokenPipeError) and fehler.errno not in (errno.EPIPE, errno.EINVAL):
                    raise
                # Kind hat stdin vor Ende der Eingabe geschlossen (z. B. ``rev-list -n 1 --stdin``):
                # Pipe schließen und verbleibende Ausgabe samt Rückgabecode einsammeln.
                if lauf.stdin is not None:
                    try:
                        lauf.stdin.close()
                    except OSError:
                        pass
                    lauf.stdin = None
                stdout, stderr = lauf.communicate(timeout=zeitgrenze)
    except subprocess.TimeoutExpired:
        hat_killpg = hasattr(os, "killpg")
        try:
            if hat_killpg:
                os.killpg(lauf.pid, signal.SIGKILL)
            else:
                lauf.kill()
        except ProcessLookupError:
            pass
        lauf.communicate()
        if hat_killpg:
            _warte_gruppe_weg(lauf.pid)
        raise RuntimeError(f"git {' '.join(args[:3])}: Zeitgrenze {zeitgrenze} s") from None
    if lauf.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])}: {stderr.strip()[:300]}")
    return stdout


#: Öffentlicher Name für andere Module (Hausmeister #1368); ``_git`` bleibt.
git_lauf = _git


def worktree_schmutzig(worktree: Path, unversioniert: bool = True) -> bool:
    """Gibt es Änderungen? ``unversioniert=False`` zählt nur versionierte Dateien.

    ``--no-optional-locks``: der Blick selbst nimmt nie ``index.lock`` (sonst stört
    schon das Prüfen einen gleichzeitigen git-Befehl der Session).
    """
    # ``status.showUntrackedFiles=no`` darf neue Dateien nicht verstecken (#1368).
    modus = "--untracked-files=normal" if unversioniert else "--untracked-files=no"
    return bool(_git(worktree, "--no-optional-locks", "status", "--porcelain", modus).strip())


#: Marker offener git-Vorgänge im (Worktree-)git-Ordner.
_OFFENE_VORGAENGE = (
    ("MERGE_HEAD", "Merge offen"),
    ("rebase-merge", "Rebase offen"),
    ("rebase-apply", "Rebase offen"),
    ("CHERRY_PICK_HEAD", "Cherry-pick offen"),
    ("REVERT_HEAD", "Revert offen"),
)


def nachziehen_verboten(
    wurzel: Path, haupt: str, fenster_texte: Callable[[], Iterable[str]] | None = None
) -> str | None:
    """Warum der Klon nicht vorgespult werden darf — ``None`` heißt: darf (#897, #1497).

    Einzige Stelle für diese Regel. Darf nur, wenn alles zutrifft: kein Fenster in
    diesem Ordner arbeitet (:func:`arbeitet` auf den frisch gelesenen Texten aus
    ``fenster_texte`` — sonst tauscht der Code unter laufendem pytest/Skript),
    keine ``index.lock``, kein offener Merge/Rebase/Cherry-pick/Revert, ausgecheckt
    ist der Hauptzweig, keine uncommitteten Änderungen an versionierten Dateien.
    Liest nur (nimmt selbst keine Sperre).
    """
    if fenster_texte is not None and any(arbeitet(t) for t in fenster_texte()):
        return "Fenster arbeitet"
    git_ordner = Path(_git(wurzel, "rev-parse", "--absolute-git-dir").strip())
    if (git_ordner / "index.lock").exists():
        return "index.lock vorhanden"
    for marke, grund in _OFFENE_VORGAENGE:
        if (git_ordner / marke).exists():
            return grund
    try:
        zweig = _git(wurzel, "symbolic-ref", "-q", "--short", "HEAD").strip()
    except RuntimeError:
        return "abgehängter HEAD"
    if zweig != haupt:
        return f"Zweig {zweig}, nicht {haupt}"
    if worktree_schmutzig(wurzel, unversioniert=False):
        return "uncommittete Änderungen"
    return None


def _nachziehen_einstellung(wurzel: Path, haupt: str) -> dict[str, Any] | None:
    """``nachziehen`` aus ``origin/<haupt>:.to-spawn/config.json`` (lokaler Ref)."""
    try:
        roh = _git(wurzel, "show", f"origin/{haupt}:.to-spawn/config.json")
        einstellung = json.loads(roh).get("nachziehen")
    except (RuntimeError, json.JSONDecodeError, AttributeError):
        return None
    return einstellung if isinstance(einstellung, dict) else None


def klon_nachziehen(ordner: Path, fenster_texte: Callable[[], Iterable[str]] | None = None) -> str:
    """Klon einer laufenden Session auf ``origin/<Hauptzweig>`` vorspulen (#897, #1497).

    Ohne diesen Schritt zieht nur der Spawn einen Klon nach; Hooks und Skripte, die
    aus dem Arbeitsordner laufen, veralten dann still. Eingeschaltet je Repo über
    ``nachziehen`` in ``.to-spawn/config.json`` — gelesen aus ``origin/<Hauptzweig>``,
    nie aus dem (evtl. alten) Arbeitsordner. Angefasst wird nur, was
    :func:`nachziehen_verboten` erlaubt, und nur per ``--ff-only``; erst danach
    läuft ``fetch`` (60 s). Danach läuft ``nachziehen.danach`` (argv-Liste, muss
    idempotent sein, z. B. ein Hook-Installer) — auch bei ``aktuell``, damit ein
    schon aktueller Klon seine Hooks bekommt. Rückgabe: ``aus`` · ``nachgezogen`` ·
    ``aktuell`` · ``übersprungen: <Grund>``. Loggt nur ``nachgezogen``; Gründe
    meldet der Aufrufer (nur bei Wechsel). ``fenster_texte`` liefert die
    Bildschirme der Panes in diesem Ordner (siehe :func:`nachziehen_verboten`).
    """
    try:
        wurzel = Path(_git(ordner, "rev-parse", "--show-toplevel").strip())
        haupt = gh.hauptzweig(wurzel)
    except RuntimeError:
        return "aus"
    if _nachziehen_einstellung(wurzel, haupt) is None:
        return "aus"
    try:
        grund = nachziehen_verboten(wurzel, haupt, fenster_texte)
        if grund:
            return f"übersprungen: {grund}"
        try:
            # Ohne FETCH_HEAD: ein eigenes ``fetch … && merge FETCH_HEAD`` der
            # Session bekommt sonst unseren Hauptzweig untergeschoben (B4).
            _git(
                wurzel,
                "fetch",
                "-q",
                "--no-write-fetch-head",
                "origin",
                haupt,
                zeitgrenze=60,
            )
        except RuntimeError as fehler:
            log.warning("%s: fetch gescheitert: %s", wurzel, fehler)
            return "übersprungen: fetch gescheitert"
        einstellung = _nachziehen_einstellung(wurzel, haupt)
        if einstellung is None:
            return "aus"
        # Die Session kann während des fetch etwas begonnen haben.
        grund = nachziehen_verboten(wurzel, haupt, fenster_texte)
        if grund:
            return f"übersprungen: {grund}"
        vorher = _git(wurzel, "rev-parse", "HEAD").strip()
        _git(wurzel, "merge", "-q", "--ff-only", f"origin/{haupt}")
        ergebnis = "aktuell" if _git(wurzel, "rev-parse", "HEAD").strip() == vorher else "nachgezogen"
    except RuntimeError as fehler:
        return f"übersprungen: {fehler}"
    danach = einstellung.get("danach")
    if isinstance(danach, list) and danach and all(isinstance(t, str) for t in danach):
        try:
            lauf = subprocess.run(
                danach,
                cwd=str(wurzel),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
                **prozessbaum.fensterlos(),
            )
            if lauf.returncode != 0:
                log.warning(
                    "%s: nachziehen.danach Exit %s: %s",
                    wurzel,
                    lauf.returncode,
                    lauf.stderr.strip()[:300],
                )
        except (OSError, subprocess.TimeoutExpired) as fehler:
            log.warning("%s: nachziehen.danach scheiterte: %s", wurzel, fehler)
    if ergebnis == "nachgezogen":
        log.info("%s: auf origin/%s vorgespult", wurzel, haupt)
    return ergebnis


def worktree_finden(repo: Path, ticket: int, cwd: Path | None = None) -> Path | None:
    """Worktree eines Tickets aus ``git worktree list`` — Basename ``wt-<N>``, sonst
    ``cwd`` der Session, falls es ein registrierter Worktree ist.

    Das Hauptrepo zählt nie: es ist der geteilte Baum aller Sessions, dort liegt
    fremde Arbeit, die niemand als „Sicherung #N“ wegpushen darf. Kein Treffer ⇒
    None („nichts zu sichern“), ohne Umweg über Umgebungsvariablen.
    """
    haupt = Path(_git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    kandidaten: list[Path] = []
    for zeile in _git(repo, "worktree", "list", "--porcelain").splitlines():
        if zeile.startswith("worktree "):
            pfad = Path(zeile[len("worktree ") :]).resolve()
            if pfad != haupt:
                kandidaten.append(pfad)
    for pfad in kandidaten:
        if pfad.name == f"wt-{ticket}":
            return pfad
    if cwd is not None:
        try:
            ziel = cwd.resolve()
        except OSError:
            return None
        if ziel in kandidaten:
            return ziel
    return None


def _ref_lesen(worktree: Path, ref: str) -> str | None:
    try:
        return _git(worktree, "rev-parse", "--verify", "-q", ref).strip() or None
    except RuntimeError:
        return None


def sichern(
    worktree: Path,
    ticket: int,
    jetzt: float | None = None,
    zusatz_koepfe: Sequence[str] = (),
    kopf: str | None = None,
) -> str | None:
    """Arbeitsstand als Commit auf ``sicherung/<N>`` sichern und pushen.

    Kein stash, kein Branch-Wechsel, kein Index-Zugriff: temporärer ``GIT_INDEX_FILE``
    ab ``HEAD`` → ``add -A`` ohne Geheimnisse (``SICHERUNG_AUSSCHLUSS``) →
    ``write-tree`` → ``commit-tree`` mit Eltern ``HEAD`` und (falls vorhanden) der
    vorigen ``sicherung/<N>`` → ``push`` → ``update-ref`` (kein ``+``, die Kette ist
    fast-forward). Rückgabe = Commit-SHA; sauberer Baum → None. Fehler ⇒ RuntimeError.

    ``zusatz_koepfe`` (Refs/SHAs, z. B. lokale Zweige mit Commits auf keinem Remote):
    werden zusätzliche Eltern, damit der Push sie mitnimmt — dann gibt es auch bei
    sauberem Baum einen Commit (Baum = ``HEAD``). Leer ⇒ Verhalten wie zuvor (#1368).

    ``kopf`` (Zweig ohne Arbeitsordner, Hausmeister #1439): sichert diesen Stand statt
    ``HEAD`` + Arbeitsdateien — Baum = Baum von ``kopf``, keine Datei aus dem Ordner
    (im Hauptrepo läge dort fremde Arbeit); geht auch im Bare-Repo. Immer ein Commit.
    """
    if kopf is None and not zusatz_koepfe and not worktree_schmutzig(worktree):
        return None
    handle, index = tempfile.mkstemp(prefix="aufpasser-index-")
    os.close(handle)
    os.unlink(index)
    env = {**os.environ, **GIT_IDENTITAET, "GIT_INDEX_FILE": index}
    ref = f"refs/heads/sicherung/{ticket}"
    try:
        if kopf is None:
            kopf = _git(worktree, "rev-parse", "HEAD").strip()
            _git(worktree, "read-tree", kopf, env=env)
            ausschluss = [f":(exclude,glob){m}" for m in (*SICHERUNG_AUSSCHLUSS, *NIE_HOCHLADEN)]
            _git(worktree, "add", "-A", "--", ".", *ausschluss, env=env)
            baum = _git(worktree, "write-tree", env=env).strip()
        else:
            kopf = _git(worktree, "rev-parse", "--verify", f"{kopf}^{{commit}}").strip()
            baum = _git(worktree, "rev-parse", f"{kopf}^{{tree}}").strip()
        eltern = ["-p", kopf]
        vorige = _ref_lesen(worktree, ref)
        gesehen = {kopf}
        for weiterer in [vorige or "", *zusatz_koepfe]:
            sha = _git(worktree, "rev-parse", "--verify", f"{weiterer}^{{commit}}").strip() if weiterer else ""
            if sha and sha not in gesehen:
                gesehen.add(sha)
                eltern += ["-p", sha]
        zeit = datetime.fromtimestamp(jetzt or time.time(), tz=UTC).astimezone()
        commit = _git(
            worktree,
            "commit-tree",
            baum,
            *eltern,
            "-m",
            f"Aufpasser: Sicherung #{ticket} {zeit.isoformat(timespec='seconds')} [skip ci]",
            env=env,
        ).strip()
    finally:
        Path(index).unlink(missing_ok=True)
    # #215: dieselbe Sperre wie beim Zweig-Upload und beim Hausmeister — nie vor dem Push
    # eine Übergabe oder ein Entscheidungs-Log (auch in anderer Großschreibung) hochladen.
    ausschluss_refs = (
        ("--remotes=origin", "--glob=refs/haupt/*", "--glob=refs/sicherung/*", "--glob=refs/zweige/*")
        if kopf is not None
        else ("--remotes=origin",)
    )
    try:
        gesperrt = uebergabe_sichern.gesperrte_pfade(worktree, commit, "--not", *ausschluss_refs)
    except OSError as fehler:
        raise RuntimeError(f"Prüfung gesperrter Pfade gescheitert: {fehler}") from None
    if gesperrt:
        log.error(
            "Sicherung #%s verweigert: %s nie öffentlich",
            ticket,
            ", ".join(gesperrt),
        )
        raise RuntimeError(f"Sicherung verweigert: {', '.join(gesperrt)} nie öffentlich")
    # #242: erst pushen, dann lokalen Ref nachziehen — ein gescheiterter Push darf
    # keinen ungepushten lokalen sicherung/<N>-Zweig hinterlassen.
    _git(worktree, "push", "-q", "origin", f"{commit}:{ref}")
    _git(worktree, "update-ref", ref, commit)
    return commit


def _crontab(*args: str, eingabe: str | None = None) -> subprocess.CompletedProcess[str]:
    """Ruft ``crontab`` auf; Dateipfade als Argument sind gesperrt (#757).

    Debian-/Vixie-``crontab`` speichert den Dateinamen in einem festen Puffer
    (``MAX_FNAME = 100``, also max. 99 Zeichen + NUL) und schneidet längere Pfade
    still ab. Neue Crontabs gehen darum immer über ``"-"`` + ``eingabe`` (stdin).
    """
    i = 0
    while i < len(args):
        teil = args[i]
        if teil == "-u":
            i += 2
            continue
        if teil == "-" or teil.startswith("-"):
            i += 1
            continue
        raise ValueError(
            f"crontab nie mit Dateipfad aufrufen ({teil!r}): Linux-Vixie-cron schneidet Pfade ab 99 Zeichen ab "
            "— stattdessen '-' mit eingabe=... (stdin) nutzen (#757)"
        )
    try:
        return subprocess.run(
            ["crontab", *args],
            input=eingabe,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=30,
            **prozessbaum.fensterlos(),
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("crontab antwortet nicht (30 s)") from None
    except FileNotFoundError:
        raise RuntimeError("crontab nicht installiert") from None


#: Speichergrenze für den Linux-Aufpasser-Cron (#1026): bricht selbst ab statt Bau-Sessions mitzureißen.
CRON_SPEICHER_MAX = "2G"
CRON_SWAP_MAX = "0"


def cron_einrichten(
    zustand: Path,
    skript: Path = SKRIPT_STARTER,
    python: str = sys.executable,
    jetzt: float | None = None,
    trocken: bool = False,
) -> str:
    """Cron-Zeile anlegen oder ersetzen (idempotent); alte crontab wird vorher gesichert.

    Ersetzt wird jede Zeile mit der Marke UND jede Alt-Zeile, die ``aufpasser.py``
    aufruft (z. B. der alte Pfad ``~/aufpasser/aufpasser.py`` ohne Marke) — danach
    gibt es genau eine Aufpasser-Zeile. Unter Linux mit ``systemd-run``-User-Bus
    läuft der Cron in einem speicherbegrenzten Scope (:data:`CRON_SPEICHER_MAX` /
    :data:`CRON_SWAP_MAX`, #1026). ``trocken``: nur zeigen, nichts schreiben.
    """
    alt = _crontab("-l")
    zeilen = alt.stdout.splitlines() if alt.returncode == 0 else []
    praefix = speicher.scope_speicher_praefix(memory_max=CRON_SPEICHER_MAX, swap_max=CRON_SWAP_MAX)
    befehl = " ".join([*praefix, python, str(skript)])
    zeile = f"{CRON_TAKT} {befehl} >> {zustand}/{CRON_LOG} 2>&1  {CRON_MARKE}"

    def ist_aufpasser(z: str) -> bool:
        return CRON_MARKE in z or ("aufpasser.py" in z and not z.lstrip().startswith("#"))

    neu = [z for z in zeilen if not ist_aufpasser(z)]
    stellen = [i for i, z in enumerate(zeilen) if ist_aufpasser(z)]
    neu.insert(stellen[0] if stellen else len(neu), zeile)
    if neu == zeilen:
        return f"Cron unverändert: {zeile}"
    if trocken:
        return f"[trocken] Cron würde eingerichtet: {zeile}"
    zustand.mkdir(parents=True, exist_ok=True)
    stempel = datetime.fromtimestamp(jetzt or time.time(), tz=UTC).astimezone()
    stempel = stempel.strftime("%Y%m%d-%H%M%S")
    (zustand / f"crontab.vorher.{stempel}").write_text(alt.stdout, encoding="utf-8")
    ergebnis = _crontab("-", eingabe="\n".join(neu) + "\n")
    if ergebnis.returncode != 0:
        raise RuntimeError(f"crontab schreiben: {ergebnis.stderr.strip()[:300]}")
    return f"Cron eingerichtet: {zeile}"


def _windows_takt_pruefen(takt_min: int) -> None:
    """Prüft den Takt (1–15 min) der Windows-PC-Aufpasser-Aufgabe (M5 ≤ 15 min, #999)."""
    if isinstance(takt_min, bool) or not isinstance(takt_min, int) or not 1 <= takt_min <= WINDOWS_TAKT_MAX_MIN:
        raise ValueError(
            f"Aufpasser-Takt muss zwischen 1 und {WINDOWS_TAKT_MAX_MIN} Minuten liegen, nicht {takt_min!r}"
        )


def windows_aufgabe_argumente(
    zustand: Path | None = None,
    *,
    skript: Path = SKRIPT_STARTER,
) -> str:
    """Argumente für ``pythonw.exe`` in der Windows-Aufgabenplanung (#999)."""
    basis = f'"{skript}"'
    if zustand is not None and zustand.resolve() != zustand_standard().resolve():
        return f'{basis} --zustand "{zustand.resolve()}"'
    return basis


def _ist_fluechtiges_python(pfad: str | Path) -> bool:
    """Alias auf :func:`to_spawn.starter.ist_fluechtiges_python`."""
    return starter.ist_fluechtiges_python(pfad)


def _stabile_pythonw_aus_path() -> str | None:
    """Sucht ``pythonw.exe`` im ``PATH`` außerhalb von Wegwerf-/venv-Ordnern."""
    return starter._stabiles_python_aus_path("pythonw.exe", ist_fluechtig=_ist_fluechtiges_python)


def _windows_python(python: str | None = None) -> str:
    """Stabiler Python-Interpreter für die Windows-Aufgabenplanung (eigene Naht für Tests, #999)."""
    return starter.stabiles_windows_python(python, _ist_fluechtig=_ist_fluechtiges_python)


def windows_aufgabe_pruefen(
    *,
    zustand: Path | None = None,
    takt_min: int = WINDOWS_TAKT_MIN,
    python: str | None = None,
    name: str = WINDOWS_AUFGABE_NAME,
    skript: Path = SKRIPT_STARTER,
) -> bool:
    """Prüft rein lesend, ob die Windows-PC-Aufpasser-Aufgabe passend eingerichtet ist (#999)."""
    from to_spawn import taktgeber  # spät: taktgeber importiert aufpasser

    _windows_takt_pruefen(takt_min)
    py = _windows_python(python)
    return taktgeber.windows_takt_aufgabe_pruefen(
        name,
        windows_aufgabe_argumente(zustand, skript=skript),
        takt_min=takt_min,
        python=py,
        trocken=False,
    )


def windows_aufgabe_einrichten(
    *,
    zustand: Path | None = None,
    takt_min: int = WINDOWS_TAKT_MIN,
    trocken: bool = False,
    python: str | None = None,
    name: str = WINDOWS_AUFGABE_NAME,
    skript: Path = SKRIPT_STARTER,
) -> str:
    """Richtet die wiederkehrende Windows-PC-Aufpasser-Aufgabe per ``schtasks`` idempotent ein (#999).

    Läuft alle ``takt_min`` Minuten (Vorgabe: 5 min, höchstens 15 min) fensterlos über ``pythonw.exe``.
    Bewusst ohne ``systemd-run``-Gegenstück (#1026): die Windows-Aufgabenplanung (``schtasks``)
    bietet keinen ``MemoryMax``/``MemorySwapMax``-Parameter; der eigentliche Speicherschutz
    (gestreamte ``git log | git patch-id``-Blöcke + Kandidaten-Obergrenze) wirkt auf beiden Systemen.
    """
    from to_spawn import taktgeber  # spät: taktgeber importiert aufpasser

    _windows_takt_pruefen(takt_min)
    py = _windows_python(python)
    return taktgeber.windows_takt_aufgabe_einrichten(
        name,
        windows_aufgabe_argumente(zustand, skript=skript),
        takt_min=takt_min,
        titel=f"Aufpasser-Aufgabe (alle {takt_min} min)",
        trocken=trocken,
        python=py,
    )


# --- Der Aufpasser -----------------------------------------------------------


@dataclass
class Stand:
    fenster: dict[str, dict] = field(default_factory=dict)
    meldungen: dict[str, float] = field(default_factory=dict)
    #: Start-Gedächtnis je Ticket: Zeitstempel der Fenster-Starts (Regel 1).
    starts: dict[str, list[float]] = field(default_factory=dict)
    #: Zeitstempel des letzten abgeschlossenen :meth:`Aufpasser.platz_schaffen`-Laufs (#624).
    platz_zuletzt: float = 0.0
    #: Letzte Limit-Probe je ``Programm|Modell``: ``{"zeit": t, "offen": bool}`` (#1453, #892).
    limit_proben: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Aufseher in der Obhut des Aufpassers je ``<repo>|<spec>`` (#1060): ``grund`` „lief“ (zuletzt
    #: laufend gesehen, ``boot`` = Systemstart) oder „mensch“ (selbst geschlossen, wieder zu wecken).
    #: Was hier nicht steht, wird ohne tmux-Sitzung nie gestartet.
    aufseher: dict[str, dict[str, str]] = field(default_factory=dict)
    #: Startstelle der Reihum-Abfrage für Specs ohne Sitzung (:data:`LAGE_JE_LAUF`).
    umlauf: int = 0


class Aufpasser:
    def __init__(self, e: Einstellungen) -> None:
        self.e = e
        self.jetzt = e.jetzt()
        #: Deploy-Muster dieses Laufs (mit Repo-Konfig) — Deploy-Wache vor jedem Eingriff (R4).
        self.muster = e.deploy_muster or DEPLOY_MUSTER
        #: Deploy-Skripte dieses Laufs (``deploy.skripte`` der Repos) für ``deploy_art``.
        self.skripte: list[dict[str, Any]] = VORGABE_SKRIPTE
        self.datum = datetime.fromtimestamp(self.jetzt, tz=UTC).astimezone().strftime("%Y-%m-%d")
        self.stand = self._stand_laden()
        #: Echte Fenster-Starts in diesem Tick (Speicher-Staffel, #257 Paket B):
        #: ab dem zweiten Start wartet der Tick ``staffel_s`` Sekunden, damit die
        #: Claude-Starts sich nicht stapeln. Am Tick-Anfang wieder 0.
        self._starts_in_tick = 0
        #: Letzte Beobachtung, warum :meth:`_start_nachweisen` ``False`` lieferte (#288).
        self._letzter_start_befund = ""
        #: Sammel-Liste für gemeinsame Gegenprobe in :meth:`platz_schaffen` (#624).
        self._platz_kandidaten: list[dict[str, Any]] | None = None
        #: Je Sitzung der Abschluss-Grund für stille ``leitstand``-/``wache``-Fenster (#624).
        self._platz_spec_grund: dict[str, str | None] = {}
        #: Spec-Lage je (Repo, Spec), einmal je Lauf gefragt (#1060).
        self._lagen: dict[tuple[Path, str], spec_lage.SpecLage] = {}

    # -- Werkzeuge ---------------------------------------------------------------

    def sh(self, *args: str, cwd: Path | None = None, timeout: float = 120, start: bool = False) -> str:
        """Befehl ausführen, Ausgabe zurück; Exit ≠ 0 → ``RuntimeError``.

        ``start=True`` für Aufrufe, die etwas starten — die gehen durch die Start-Tür (#1406).
        """
        optionen = {
            "cwd": str(cwd) if cwd else None,
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": timeout,
        }
        try:
            if start:
                ergebnis = starter.starte(args, warten=True, check=False, **optionen)
            else:
                ergebnis = subprocess.run(args, check=False, **optionen, **prozessbaum.fensterlos())
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{' '.join(args[:4])}: Zeitgrenze {timeout:g} s überschritten") from None
        except FileNotFoundError as fehler:
            # Fester Kennsatz: der Systemtext ist unter Windows übersetzt („WinError 2 …“).
            raise RuntimeError(f"{' '.join(args[:4])}: No such file — {fehler}") from None
        if ergebnis.returncode != 0:
            raise RuntimeError(f"{' '.join(args[:4])}: {ergebnis.stderr.strip()[:300]}")
        return ergebnis.stdout

    def tmux(self, *args: str, start: bool = False) -> str:
        socket = ["-L", self.e.tmux_socket] if self.e.tmux_socket else []
        return self.sh("tmux", *socket, *args, start=start)

    def _stand_laden(self) -> Stand:
        datei = self.e.zustand / "stand.json"
        try:
            roh = json.loads(datei.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return Stand()
        if not isinstance(roh, dict):
            log.warning("stand.json: Wurzelobjekt ist kein Dict (%s) — starte leer", datei)
            return Stand()
        verworfen = 0

        platz_roh = roh.get("platz_zuletzt")
        if platz_roh is None:
            platz_zuletzt = 0.0
        else:
            zahl = _als_zahl(platz_roh)
            if zahl is None:
                platz_zuletzt = 0.0
                verworfen += 1
            else:
                platz_zuletzt = zahl

        fenster: dict[str, dict[str, Any]] = {}
        fenster_roh = roh.get("fenster")
        if isinstance(fenster_roh, dict):
            for k, v in fenster_roh.items():
                eintrag = _fenster_eintrag_bereinigen(v) if isinstance(k, str) else None
                if eintrag is not None:
                    fenster[k] = eintrag
                else:
                    verworfen += 1
        elif fenster_roh is not None:
            verworfen += 1

        meldungen: dict[str, float] = {}
        meldungen_roh = roh.get("meldungen")
        if isinstance(meldungen_roh, dict):
            for k, v in meldungen_roh.items():
                zahl = _als_zahl(v)
                if isinstance(k, str) and zahl is not None:
                    meldungen[k] = zahl
                else:
                    verworfen += 1
        elif meldungen_roh is not None:
            verworfen += 1

        starts: dict[str, list[float]] = {}
        starts_roh = roh.get("starts")
        if isinstance(starts_roh, dict):
            for k, v in starts_roh.items():
                if not isinstance(k, str) or not isinstance(v, list):
                    verworfen += 1
                    continue
                zeiten: list[float] = []
                for t in v:
                    zahl = _als_zahl(t)
                    if zahl is None:
                        verworfen += 1
                    else:
                        zeiten.append(zahl)
                if zeiten:
                    starts[k] = zeiten
        elif starts_roh is not None:
            verworfen += 1

        limit_proben: dict[str, dict[str, Any]] = {}
        proben_roh = roh.get("limit_proben")
        if isinstance(proben_roh, dict):
            for k, v in proben_roh.items():
                if isinstance(k, str) and isinstance(v, dict) and _als_zahl(v.get("zeit")) is not None:
                    limit_proben[k] = v
                else:
                    verworfen += 1
        elif proben_roh is not None:
            verworfen += 1

        aufseher: dict[str, dict[str, str]] = {}
        aufseher_roh = roh.get("aufseher")
        if isinstance(aufseher_roh, dict):
            for k, v in aufseher_roh.items():
                if isinstance(v, dict) and all(isinstance(v.get(f), str) for f in ("repo", "spec", "grund", "boot")):
                    aufseher[k] = v
                else:
                    verworfen += 1
        elif aufseher_roh is not None:
            verworfen += 1

        if verworfen:
            log.warning("stand.json: %d beschädigte Einträge verworfen (%s)", verworfen, datei)
        return Stand(
            fenster=fenster,
            meldungen=meldungen,
            starts=starts,
            platz_zuletzt=platz_zuletzt,
            limit_proben=limit_proben,
            aufseher=aufseher,
            umlauf=int(_als_zahl(roh.get("umlauf")) or 0),
        )

    def _stand_schreiben(self) -> None:
        if self.e.trocken:
            return
        grenze = self.jetzt - 2 * 86400
        meldungen = {k: t for k, t in self.stand.meldungen.items() if t >= grenze}
        starts = {k: [t for t in v if self.jetzt - t < START_FENSTER_S] for k, v in self.stand.starts.items()}
        starts = {k: v for k, v in starts.items() if v}
        limit_proben = {
            k: v for k, v in self.stand.limit_proben.items() if isinstance(v, dict) and _probe_gueltig(v, self.jetzt)
        }
        self.e.zustand.mkdir(parents=True, exist_ok=True)
        daten: dict[str, Any] = {
            "fenster": self.stand.fenster,
            "meldungen": meldungen,
            "starts": starts,
            "limit_proben": limit_proben,
        }
        if self.stand.aufseher:
            daten["aufseher"] = self.stand.aufseher
        if self.stand.umlauf:
            daten["umlauf"] = self.stand.umlauf
        if self.stand.platz_zuletzt:
            daten["platz_zuletzt"] = self.stand.platz_zuletzt
        (self.e.zustand / "stand.json").write_text(
            json.dumps(
                daten,
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )

    # -- Lesen -------------------------------------------------------------------

    def deploy_muster_fuer(self, repos: Iterable[Path]) -> str:
        """Deploy-Muster dieses Laufs, ODER-verknüpft; setzt :attr:`skripte`.

        ``--deploy-muster`` (fest) oder sonst die Namen aus ``deploy.skripte`` der Repos
        (keine lesbare Konfig ⇒ Vorgabe), dazu ``deploy_befehl``/``staging_start`` der
        Repo-Konfigs (jeweils der Basename)."""
        teile = [self.e.deploy_muster] if self.e.deploy_muster else []
        skripte: dict[str, dict[str, Any]] = {}
        gelesen = False
        for repo in repos:
            try:
                konfig = config.lade(repo)
            except (OSError, ValueError) as fehler:
                log.warning("%s: Konfig nicht lesbar: %s", repo, fehler)
                continue
            gelesen = True
            for s in deploy_skripte(konfig):
                skripte.setdefault(s["name"], s)
            for schluessel in ("deploy_befehl", "staging_start"):
                wert = konfig.get(schluessel)
                if not isinstance(wert, str) or not wert.strip():
                    continue
                for wort in shlex.split(wert):
                    name = Path(wort).name
                    if name.endswith((".sh", ".py")):
                        teile.append(re.escape(name))
        self.skripte = list(skripte.values()) if gelesen else VORGABE_SKRIPTE
        if not self.e.deploy_muster and self.skripte:
            teile.insert(0, deploy_muster_aus(self.skripte))
        return "|".join(dict.fromkeys(teile)) or NIE_MUSTER

    def _prozess_alter_s(self, pid: int) -> float | None:
        if sys.platform == "win32":
            return prozessbaum.alter_s(pid)
        try:
            raus = self.sh("ps", "-o", "etimes=", "-p", str(pid), timeout=30).strip()
            return float(raus) if raus else None
        except (RuntimeError, ValueError):
            return None

    def deploy_laeuft(self, muster_text: str | None = None) -> list[str]:
        """Prozesse, die auf das Deploy-Muster passen (ohne uns selbst, ohne Waisen).

        Sperrt serverweit; Prüfläufe (``deploy_art`` „pruef“) zählen nicht — die
        sperren nur ihr Fenster (:meth:`gate_im_fenster`). Regeln der Trefferzählung
        in :meth:`_prozesse_treffer`.
        """
        return [kopf for _, kopf, art in self._prozesse_treffer(muster_text or self.muster) if art != "pruef"]

    def gate_im_fenster(self, f: Fenster, worktree: Path | None) -> str | None:
        """Läuft ein Gate/Prüflauf (``deploy_art`` „pruef“) genau dieses Fensters?
        Dann dessen Kopfzeile.

        Zählt nur, wenn der Prozess im Prozessbaum des Panes hängt oder sein
        Arbeitsordner im Ticket-Worktree liegt — fremde Testläufe (andere Worktrees,
        andere Repos) sperren dieses Fenster nicht (#592). ``worktree`` None (z. B.
        ``wache``-Fenster) ⇒ nur der Fensterbaum zählt.
        """
        treffer = [
            (pid, kopf) for pid, kopf, art in self._prozesse_treffer(f"{GATE_MUSTER}|{self.muster}") if art == "pruef"
        ]
        if not treffer:
            return None
        baum = set(prozess_baum(f.pane_pid)) if f.pane_pid else set()
        wt = worktree.resolve() if worktree is not None else None
        for pid, kopf in treffer:
            if pid in baum:
                return kopf
            if wt is not None:
                cwd = _prozess_cwd(pid)
                if cwd is not None and cwd.is_relative_to(wt):
                    return kopf
        return None

    def _prozesse_treffer(self, muster_text: str) -> list[tuple[int, str, DeployArt | None]]:
        """(PID, Kopfzeile, ``deploy_art``) der Prozesse, die auf ``muster_text`` passen.

        :func:`prozessbaum.passende` liefert die Kandidaten (Linux ``pgrep -af``, Windows
        Kernel-Prozessliste, eigene Aufrufkette nie dabei); gezählt wird nur ein Treffer im Programm,
        Skript oder ersten Argument (``argv[:3]``; Live-Tür per ssh: ``deploy_art``)
        — der Prompt einer Claude-Session
        nennt ``safe_deploy_vps.sh`` und ``pytest`` als Text, ist aber kein Deploy.
        Die eigene Aufrufkette (Cron, Shell) zählt nie; Prozesse älter als 6 h sind
        verwaist („Waise ignoriert“).
        """
        try:
            kandidaten = prozessbaum.passende(muster_text, zeitgrenze=30)
        except prozessbaum.ProzesslisteFehler as fehler:
            # Abfrage gestört: lieber nichts anfassen (fail-closed) als ein Deploy übersehen.
            raise RuntimeError(f"Deploy-Wache: {fehler}") from None
        muster = re.compile(muster_text)
        treffer = []
        for zahl, args in kandidaten:
            pid = str(zahl)
            argv = _argv(zahl)
            kopf = " ".join(argv[:3]) or args
            art = deploy_art(argv, self.skripte)
            if not muster.search(kopf) and art != "live":
                continue
            alter = self._prozess_alter_s(int(pid))
            if alter is not None and alter > DEPLOY_ALTER_MAX_S:
                log.info(
                    "Waise ignoriert: PID %s seit %.1f h (%s)",
                    pid,
                    alter / 3600,
                    kopf[:120],
                )
                continue
            treffer.append((int(pid), kopf[:200], art))
        return treffer

    def sitzungen(self) -> list[tuple[str, str]]:
        try:
            namen = self.tmux("list-sessions", "-F", "#{session_name}").split()
        except RuntimeError as fehler:
            log.info("kein tmux-Server erreichbar: %s", fehler)
            return []
        gefunden = []
        for name in namen:
            spec = tmux_aufruf.spec_aus_sitzung(name)
            if spec is not None:
                gefunden.append((name, spec))
        return gefunden

    def fenster(self, sitzung: str, spec: str) -> list[Fenster]:
        liste = []
        for zeile in self.tmux(
            "list-windows",
            "-t",
            f"={sitzung}",
            "-F",
            "#{window_index}\t#{window_name}\t#{pane_current_path}\t#{pane_pid}\t#{window_id}\t#{pane_id}\t#{pane_start_path}",
        ).splitlines():
            teile = zeile.split("\t")
            if len(teile) not in (6, 7):
                continue
            start_pfad = teile[6] if len(teile) == 7 else ""
            # Direkt nach ``tmux new-session -d`` kann ``pane_current_path`` unter Last noch
            # leer sein (Kindprozess hat tcgetpgrp/chdir noch nicht abgeschlossen);
            # ``pane_start_path`` kennt tmux sofort beim Anlegen des Panes.
            pfad = teile[2] or start_pfad
            liste.append(
                Fenster(
                    sitzung,
                    spec,
                    teile[0],
                    teile[1],
                    pfad,
                    int(teile[3] or 0),
                    teile[4],
                    teile[5],
                    start_pfad,
                )
            )
        return liste

    def belegte_tickets(self, ausser_pane: int = 0) -> set[int]:
        """Tickets, die in einem Pane dieses tmux-Servers laufen oder in dessen
        Fenster-Kette noch folgen (#598) — ``ausser_pane`` zählt nicht mit."""
        belegt: set[int] = set()
        try:
            raus = self.tmux("list-panes", "-a", "-F", "#{window_name}\t#{pane_pid}")
        except RuntimeError as fehler:
            log.warning("Panes nicht lesbar: %s — nur Fensternamen zählen", fehler)
            return belegt
        for zeile in raus.splitlines():
            name, _, pid_text = zeile.partition("\t")
            pane_pid = int(pid_text) if pid_text.isdigit() else 0
            if pane_pid == ausser_pane:
                continue
            f = Fenster("", "", "", name, "", pane_pid)
            ticket = echtes_ticket(f)
            if ticket is not None:
                belegt.add(ticket)
                belegt.update(kette_folge(pane_pid, ticket))
        return belegt

    def klone_nachziehen(self) -> None:
        """Jeden Ordner, in dem irgendein tmux-Pane steht (auch Leit-Sessions außerhalb
        ``spec-<S>``), per :func:`klon_nachziehen` vorspulen (#897, #1497)."""
        try:
            zeilen = self.tmux("list-panes", "-a", "-F", "#{pane_current_path}\t#{pane_id}").splitlines()
        except RuntimeError as fehler:
            log.warning("Panes nicht lesbar — kein Nachziehen: %s", fehler)
            return
        wurzeln: dict[str, set[str]] = {}
        for pfad, _, pane in (z.partition("\t") for z in zeilen):
            if not pfad.strip():
                continue
            try:
                wurzel = _git(Path(pfad), "rev-parse", "--show-toplevel").strip()
            except RuntimeError:
                continue  # kein git-Ordner
            wurzeln.setdefault(wurzel, set()).update([pane] if pane else [])
        for wurzel, panes in sorted(wurzeln.items()):
            if self.e.trocken:
                print(f"[trocken] nachziehen: {wurzel}")
                continue
            ergebnis = klon_nachziehen(
                Path(wurzel),
                lambda panes=panes: [self.pane_text(p) for p in sorted(panes)],
            )
            # Grund im Stand merken: eine Log-Zeile je Wechsel, nicht je Takt.
            praefix = f"nachziehen:{wurzel}:"
            alt = {k for k in self.stand.meldungen if k.startswith(praefix)}
            if ergebnis.startswith("übersprungen"):
                schluessel = praefix + ergebnis
                if schluessel not in alt:
                    log.info("nachziehen %s: %s", wurzel, ergebnis)
                alt.discard(schluessel)
                self.stand.meldungen[schluessel] = self.jetzt
            for k in alt:
                del self.stand.meldungen[k]

    def repo_ordner(self, fenster: list[Fenster]) -> Path | None:
        for attr in ("pfad", "start_pfad"):
            for f in fenster:
                roh_pfad = getattr(f, attr, "")
                if not roh_pfad:
                    continue
                pfad = Path(roh_pfad)
                if (pfad / config.KONFIG_PFAD).is_file():
                    return pfad
        if self.e.repo:
            return self.e.repo
        roh = os.environ.get("TO_SPAWN_REPO")
        return Path(roh) if roh else None

    def spec_repo_ordner(self, spec: str, fenster: list[Fenster], basis: Path | None) -> Path | None:
        """Ordner des Spec-Klons finden, in dem das Manifest liegt (#271 Nachtrag 4).

        Startet der Aufpasser den Aufseher im Hauptrepo statt im Spec-Klon, fehlt dort oft
        das Spec-Manifest (:func:`manifest.manifest_pfad`) und ``startklar.gate`` endet mit Exit 2.
        """
        kandidaten: list[Path] = []
        gesehen: set[Path] = set()

        def merk(pfad: Path | None) -> None:
            if pfad is None:
                return
            try:
                echt = pfad.resolve()
            except OSError:
                return
            if echt not in gesehen and echt.is_dir():
                gesehen.add(echt)
                kandidaten.append(echt)

        for f in fenster:
            for attr in ("pfad", "start_pfad"):
                f_pfad = getattr(f, attr, None)
                if not f_pfad:
                    continue
                p = Path(f_pfad)
                merk(p)
                merk(_hauptklon_aus_worktree(p))
        merk(basis)

        def hat_manifest(ordner: Path) -> bool:
            if not (ordner / config.KONFIG_PFAD).is_file():
                return False
            try:
                return manifest.manifest_pfad(ordner, spec).is_file()
            except (OSError, ValueError):
                return False

        for kand in kandidaten:
            if hat_manifest(kand):
                return kand

        # Nachbar-Klone im selben Elternordner prüfen (z. B. ``projekt-1330`` neben ``projekt-haupt``).
        basis_origin = _origin_kennung(basis) if basis is not None and basis.is_dir() else ""
        eltern = {k.parent for k in kandidaten if k.parent.is_dir()}
        treffer_origin: Path | None = None
        treffer_name: Path | None = None
        for ordner in sorted(eltern):
            try:
                kinder = sorted(ordner.iterdir())
            except OSError:
                continue
            for kind in kinder:
                try:
                    kind_echt = kind.resolve()
                except OSError:
                    continue
                if not kind.is_dir() or kind_echt in gesehen:
                    continue
                if not hat_manifest(kind):
                    continue
                if basis_origin and _origin_kennung(kind) == basis_origin:
                    treffer_origin = kind
                    break
                if kind.name.endswith(f"-{spec}") and treffer_name is None:
                    treffer_name = kind
            if treffer_origin is not None:
                return treffer_origin
        if treffer_name is not None:
            return treffer_name
        return basis

    def offene_tickets(self, spec: str, repo: Path) -> dict[int, dict]:
        """Unter-Tickets (Sub-Issues und zusätzliche Manifest-Tickets #867), die nicht
        :func:`ticket_zustand.endgueltig_zu` sind, je Nummer mit ``state``/``labels`` —
        Sub-Issues aus EINEM Listen-Aufruf (#279: ein hängendes ``gh`` hielt sonst den
        ganzen Takt auf), fehlende Manifest-Folge-Tickets einzeln über :meth:`ticket_lesen`.
        Unlesbar ⇒ ``RuntimeError``."""
        raus = self.sh(
            "gh",
            "api",
            f"repos/{{owner}}/{{repo}}/issues/{spec}/sub_issues",
            "--paginate",
            "--jq",
            ".[] | {number, state, state_reason, labels: [.labels[]?.name]} | tojson",
            cwd=repo,
        )
        try:
            tickets = [json.loads(z) for z in raus.splitlines() if z.strip()]
            if not all(isinstance(t, dict) for t in tickets):
                raise TypeError("Zeile ist kein JSON-Objekt")
            bekannt = {int(t["number"]) for t in tickets}
            offen = {int(t["number"]): t for t in tickets if not ticket_zustand.endgueltig_zu(t)}
        except (json.JSONDecodeError, KeyError, TypeError) as fehler:
            raise RuntimeError(f"sub_issues {spec}: unlesbar ({fehler})") from None
        for nummer in manifest.ticket_nummern(repo, spec):
            if nummer in bekannt:
                continue
            daten = self.ticket_lesen(nummer, repo)
            if not ticket_zustand.endgueltig_zu(daten):
                offen[nummer] = {"number": nummer, **daten}
        return offen

    def ticket_lesen(self, ticket: int, repo: Path) -> dict:
        """Ticket über :func:`ticket_zustand.lesen` — alle Felder des Bausteins, ``labels``
        als Menge der Namen (für ``& STOPP_LABELS``). ``RuntimeError``, wenn GitHub
        nichts Lesbares liefert; der Aufrufer entscheidet dann vorsichtig."""
        daten = ticket_zustand.lesen(ticket, repo)
        if daten is None:
            raise RuntimeError(f"#{ticket}: Ticket-Zustand nicht lesbar (gh)")
        return {**daten, "labels": ticket_zustand.label_namen(daten)}

    def zu_bauen(self, offen: dict[int, dict], *, repo: Path | None = None) -> set[int]:
        """Die offenen Tickets, die noch als Bau-Session starten dürfen (#279, #854).
        Urteil aus den Listen-Daten über :func:`ticket_zustand.bau_startbar`, kein weiterer Aufruf."""
        label = ticket_zustand.abnahme_label(repo)
        return {n for n, t in offen.items() if ticket_zustand.bau_startbar(t, checkpoint_label=label)}

    def pane_text(self, ziel: str) -> str:
        return self.tmux("capture-pane", "-p", "-t", ziel)

    _ORIGINAL_PANE_TEXT = pane_text

    def _pane_lesen(self, ziel: str) -> tuple[str, str]:
        """Liefert ``(klartext, farbig)`` für ein tmux-Pane (#624).

        Mit ``capture-pane -e -p`` erkennt :func:`pane_hash` auch gedimmte Claude-Code-
        Eingabevorschläge (SGR 2) über :func:`_ohne_gedimmtes`. Ist :meth:`pane_text`
        (z. B. per ``monkeypatch.setattr(Aufpasser, "pane_text", …)``) überschrieben,
        wird dessen Rückgabe für beide Werte genutzt.
        """
        if type(self).pane_text is not Aufpasser._ORIGINAL_PANE_TEXT or "pane_text" in self.__dict__:
            text = self.pane_text(ziel)
            return text, text
        farbig = self.tmux("capture-pane", "-e", "-p", "-t", ziel)
        klartext = "\n".join(z.rstrip() for z in ohne_farben(farbig).splitlines())
        if farbig.endswith("\n"):
            klartext += "\n"
        return klartext, farbig

    def session(self, f: Fenster) -> SessionInfo | None:
        if not f.pane_pid:
            return None
        return session_finden(f.pane_pid, f.window_id, f.pane_id, self.e.heim)

    # -- Melden ------------------------------------------------------------------

    def melden(self, spec: str, repo: Path, fenster: str, ereignis: str, text: str) -> None:
        """Logzeile + Kommentar im Spec-Issue. Jeder Eingriff bekommt seine Zeile;
        Meldungen ohne Eingriff (``MELDUNG_EINMAL_PRO_TAG``) je Fenster/Ereignis/Tag
        nur einmal — der Doppelschutz-Schlüssel wird erst nach erfolgreichem
        Kommentar gesetzt (R3)."""
        ereignis = EREIGNIS_ALIAS.get(ereignis, ereignis)
        log.info("spec %s: %s", spec, text)
        schluessel = f"{fenster}|{ereignis}|{self.datum}"
        if self.e.trocken:
            print(f"[trocken] spec {spec}: {text}")
            return
        # Vorfall VOR der Tages-Sperre: die Lernschleife hat ihren eigenen
        # Doppelschutz, sonst verlöre ein gescheiterter Schreibversuch den Tag.
        self.vorfall_notieren(spec, repo, fenster, ereignis, text)
        schon_gemeldet = schluessel in self.stand.meldungen or any(
            f"{fenster}|{alt}|{self.datum}" in self.stand.meldungen
            for alt, neu in EREIGNIS_ALIAS.items()
            if neu == ereignis
        )
        if ereignis in MELDUNG_EINMAL_PRO_TAG and schon_gemeldet:
            log.info("spec %s: Meldung heute schon abgesetzt (%s)", spec, ereignis)
            return
        try:
            self.sh("gh", "issue", "comment", spec, "--body", f"Aufpasser: {text}", cwd=repo)
        except RuntimeError as fehler:
            log.error("spec %s: Kommentar fehlgeschlagen: %s", spec, fehler)
            return
        self.stand.meldungen[schluessel] = self.jetzt

    @staticmethod
    def log_ordner(repo: Path, ticket: str) -> Path:
        """Wohin die Vorfall-Zeile gehört: Worktree des Tickets, sonst Hauptbaum.

        capo liest Laufdateien nur im Repo selbst und in ``wt-<Ticket>``. Ein
        Vorfall zu #291, der im Worktree von #286 landet, sieht niemand wieder.
        """
        if repo.name == f"wt-{ticket}":
            return repo
        haupt = bau_log.log_rueckfall()
        if haupt is not None and haupt.is_dir():
            return haupt
        return repo

    def _protokoll_schreiben(self, typ: str, *, repo: Path, **felder: Any) -> None:
        """Pflicht-Ereignis ins Ereignis-Protokoll schreiben — Fehler kippen nie den Aufpasser (#903)."""
        if self.e.trocken:
            return
        try:
            bau_log.schreibe(typ, repo=repo, **felder)
        except (OSError, ValueError, TimeoutError) as fehler:
            log.warning("Ereignis-Protokoll (%s) nicht geschrieben: %s", typ, fehler)

    def vorfall_notieren(
        self, spec: str, repo: Path, fenster: str, ereignis: str, text: str, *, beispiel: str = ""
    ) -> None:
        """Stillstand als ``vorfall``-Zeile ins Bau-Log — die Lernschleife (#286).

        Ticket aus dem Fenster-Namen (``bau <N>``), sonst die Spec. ``capo …
        --katalog`` hängt die Zeile später an den Fehlerkatalog. Ein Fehler beim
        Schreiben darf den Aufpasser-Lauf nie kippen.
        """
        treffer = _FENSTER_TICKET.search(fenster)
        ticket = treffer.group(1) if treffer else spec
        # Aufseher-Fenster arbeiten in einem Worktree; dessen ``.to-spawn`` liest
        # niemand für ein fremdes Ticket. Darum in den Hauptbaum schreiben, wenn
        # das Fenster nicht der Worktree dieses Tickets ist (#286, :meth:`log_ordner`).
        notiere_vorfall(repo, ticket, ereignis, beispiel or f"#{ticket} {self.datum}")

    # -- Eingreifen --------------------------------------------------------------

    def bau_befehl(self, repo: Path, ticket: int, resume: str | None) -> str:
        """Startbefehl eines Bau-Fensters über :func:`capo.bau_startzeile` (#419).

        Nur ein gesetztes ``--bau-vorlage`` (Tests/Überschreibung) nutzt die eigene
        Vorlage; sonst baut ``capo.bau_startzeile`` dieselbe Startzeile wie Folge-Runde
        und Ablösung — samt ``.to-spawn/fenster_<N>.log``.
        """
        if self.e.bau_vorlage:
            venv = repo / ".venv" / "bin" / "python"
            py = str(venv) if venv.is_file() else "python3"
            return self.e.bau_vorlage.format(
                repo=shlex.quote(str(repo)),
                py=shlex.quote(py),
                n=ticket,
                resume=f" --resume {resume}" if resume else "",
            )
        schalter = ("--resume", resume) if resume else ()
        return capo.bau_startzeile(repo, ticket, "", *schalter)

    def wache_befehl(self, repo: Path, spec: str, resume: str | None) -> str:
        """Startbefehl des Aufseher-Fensters (R1), analog ``bau_befehl``.

        Schreibt stderr und Exit-Code (bei Fehler) zusätzlich nach :func:`wache_log`,
        damit ein sofort verschwindendes Aufseher-Fenster seinen Grund belegt (#271).
        """
        venv = repo / ".venv" / "bin" / "python"
        py = str(venv) if venv.is_file() else "python3"
        skill = config.skill_ordner()
        skill_q = shlex.quote(skill.as_posix())
        wache_q = shlex.quote((skill / "skripte" / "wache.py").as_posix())
        if self.e.wache_vorlage:
            vorlage = self.e.wache_vorlage
        elif (repo / "scripts" / "wache.py").is_file():
            vorlage = VORLAGE_WACHE_REPO
        else:
            vorlage = VORLAGE_WACHE_SKILL
        kern = vorlage.format(
            repo=shlex.quote(str(repo)),
            py=shlex.quote(py),
            s=spec,
            resume=f" --resume {resume}" if resume else "",
            skill=skill_q,
            wache=wache_q,
        )
        log_pfad = wache_log(repo, spec)
        log_q = shlex.quote(str(log_pfad))
        ordner_q = shlex.quote(str(log_pfad.parent))
        vorspann = sitzung_env.shell_vorspann(
            repo,
            skill_home=skill.as_posix(),
            warte_datei=spawn_exit.warte_datei(repo, spec),
        )
        tee = f"exec 3>&2 2> >(tee -a {log_q} >&3); tee_pid=$!"
        spur = (
            f'rc=$?; exec 2>&3 3>&-; [ "$rc" -eq 0 ] || {{ '
            f'timeout 3 tail -s 0.1 --pid="$tee_pid" -f /dev/null 2>/dev/null; '
            f'echo "$(date -Is) wache.py #{spec} Exit $rc" >> {log_q}; }}; exit "$rc"'
        )
        return f"{vorspann} mkdir -p {ordner_q}; {tee}; {{ {kern}; }}; {spur}"

    def resume_aus_datei(self, repo: Path, name: str) -> tuple[str, Path] | None:
        """Gesprächs-ID + cwd aus ``.to-spawn/sessions/<name>.json`` — nur wenn das
        Transkript ``~/.claude/projects/<cwd-slug>/<id>.jsonl`` noch da ist (R2)."""
        daten = sessions_datei.lesen(repo, name)
        if not daten:
            return None
        sid = str(daten["session_id"])
        cwd = Path(str(daten.get("cwd") or repo))
        if not cwd.is_dir():
            cwd = repo
        transkript = transkript_ordner(cwd, self.e.heim) / f"{sid}.jsonl"
        if not transkript.is_file():
            log.info(
                "%s: Gesprächs-ID %s… gemerkt, aber Transkript %s fehlt — frischer Start",
                name,
                sid[:8],
                transkript,
            )
            return None
        pid = session_laeuft_schon(sid, self.e.heim)
        if pid is not None:
            log.warning(
                "%s: Gespräch %s… läuft schon (PID %d) — kein zweites --resume",
                name,
                sid[:8],
                pid,
            )
            return None
        return sid, cwd

    def fenster_starten(self, sitzung: str, name: str, cwd: Path, befehl: str) -> None:
        """Regel 1: neues Fenster ``bau <N>`` bzw. ``wache <S>`` anlegen."""
        log.info("%s: Fenster „%s“ starten: %s", sitzung, name, befehl)
        if self.e.trocken:
            print(f"[trocken] {sitzung}: Fenster „{name}“ starten: {befehl}")
            return
        self.tmux(
            "new-window",
            "-d",
            "-t",
            f"={sitzung}",
            "-n",
            name,
            "-c",
            str(cwd),
            f"bash -lc {shlex.quote(befehl)}",
            start=True,
        )

    def _start_nachweisen(self, sitzung: str, name: str) -> bool:
        """Bis ``START_NACHWEIS_S`` prüfen, dass das Fenster bleibt und sein
        Pane-Prozess lebt — erst dann gilt der Start (R6).

        Bei ``False`` hält :attr:`_letzter_start_befund` die konkrete tmux-/Prozess-Ursache (#288).
        """
        self._letzter_start_befund = ""
        frist = time.monotonic() + START_NACHWEIS_S
        while True:
            lebt = False
            gefunden = False
            pane_tot = False
            pid_tot = 0
            tmux_fehler = ""
            try:
                for zeile in self.tmux(
                    "list-windows",
                    "-t",
                    f"={sitzung}",
                    "-F",
                    "#{window_name}\t#{pane_pid}\t#{pane_dead}",
                ).splitlines():
                    teile = zeile.split("\t")
                    if len(teile) == 3 and teile[0] == name:
                        gefunden = True
                        pid = int(teile[1] or 0)
                        if teile[2] == "1":
                            pane_tot = True
                        elif _prozess_lebt(pid):
                            lebt = True
                        else:
                            pid_tot = pid
            except (RuntimeError, ValueError) as fehler:
                tmux_fehler = str(fehler).strip()
                lebt = False
            if not lebt:
                if tmux_fehler:
                    self._letzter_start_befund = f"tmux-Fehler: {tmux_fehler[:160]}"
                elif pane_tot:
                    self._letzter_start_befund = "Pane-Prozess sofort beendet (pane_dead=1)"
                elif gefunden:
                    self._letzter_start_befund = f"Pane-Prozess {pid_tot} lebt nicht mehr"
                else:
                    self._letzter_start_befund = "Fenster nach dem Start nicht mehr in tmux"
                return False
            if time.monotonic() >= frist:
                return True
            time.sleep(0.5)

    def _prozesse_beenden(self, pane_pid: int) -> None:
        """Alten Prozessbaum des Panes beenden: SIGHUP, bis 5 s warten, SIGTERM, nach
        weiteren 5 s SIGKILL — sonst liefe dieselbe Session doppelt."""
        baum = prozess_baum(pane_pid) if pane_pid else []
        _pids_beenden(list(reversed(baum)), f"Pane {pane_pid}")

    def _fenster_schliessen(
        self,
        ziel: str,
        freigabe: Freigabe,
        pane_pid: int = 0,
        kette_beenden: bool = False,
        ticket: int | None = None,
    ) -> Schliessart:
        """Einzige Stelle, die ein Fenster schließt — nur mit gültiger Freigabe.

        Lebt Claude im Fensterbaum, endet nur Claude (``/exit``, nach
        ``exit_warten_s`` beenden) samt seinen Kindern; Fenster und bau.py-Kette
        leben weiter (#592). ``kette_beenden``: das ganze Fenster endet samt Kette —
        wenn deren Folge-Ticket schon woanders läuft (#598). Läuft nach ``/exit`` keine
        Kette (``ticket``) weiter, bleibt nur eine Shell: das Fenster geht gleich zu
        („fenster“), statt 15 min später ein zweites Mal. Ergebnis siehe ``Schliessart``.
        """
        if not isinstance(freigabe, Freigabe):
            raise TypeError("Fenster schließen braucht eine Freigabe")
        log.info(
            "Fenster %s schließen (%s, Sicherung %s)",
            ziel,
            freigabe.grund,
            freigabe.sicherung,
        )
        if self.e.trocken:
            print(f"[trocken] Fenster {ziel} schließen ({freigabe.grund})")
            return "fenster"
        baum = prozess_baum(pane_pid) if pane_pid else []
        claude = [pid for pid in baum if werkzeug.ist_session_pid(pid)]
        nach_exit = bool(claude) and not kette_beenden
        if nach_exit:
            ende = self._claude_exit(ziel, claude)
            if ende == "offen" or (ticket is not None and self._kette_lebt(pane_pid, ticket)):
                return ende
            log.info("%s: nach /exit keine Kette, nur Shell — Fenster geht zu", ziel)
        try:
            self.tmux("kill-window", "-t", ziel)
        except RuntimeError as fehler:
            # Nach /exit kann das Fenster mit seiner Shell schon selbst zu sein.
            if not nach_exit:
                raise
            log.info("%s: Fenster schon zu (%s)", ziel, fehler)
        self._prozesse_beenden(pane_pid)
        return "fenster"

    def _claude_exit(self, ziel: str, claude: list[int]) -> Schliessart:
        """Claude per ``/exit`` beenden, nach ``exit_warten_s`` samt Kindern hart.

        Ergebnis „exit“ (sauber), „zwang“ (beendet) oder „offen“ (lebt noch).
        """
        # Claude-Teilbaum vor /exit merken: endet Claude, hängen seine Kinder
        # (MCP-Server, pytest) nicht mehr im Fensterbaum. bau.py und Shell liegen
        # über Claude und gehören nie dazu.
        # ponytail: gemerkte PIDs könnten Sekunden später neu vergeben sein,
        # Upgrade: Startzeit aus /proc/<pid>/stat mit vergleichen.
        teilbaum = list(dict.fromkeys(p for c in claude for p in prozess_baum(c)))
        # Halber Text im Eingabefeld machte aus /exit eine Nachricht.
        self.tmux("send-keys", "-t", ziel, "C-u")
        self._eingeben(ziel, anleitung.EXIT)
        frist = time.monotonic() + self.e.exit_warten_s
        while any(_prozess_lebt(pid) for pid in claude) and time.monotonic() < frist:
            time.sleep(0.2)
        sauber = not any(_prozess_lebt(pid) for pid in claude)
        if not sauber:
            log.warning("%s: Claude %s nach /exit noch da — wird beendet", ziel, claude)
        reste = [pid for pid in teilbaum if _prozess_lebt(pid)]
        if reste:
            log.info("%s: %d Prozesse aus Claudes Baum übrig — werden beendet", ziel, len(reste))
            _pids_beenden(list(reversed(reste)), ziel)
        if any(_prozess_lebt(pid) for pid in claude):
            log.error("%s: Claude %s lebt nach /exit und Beenden noch", ziel, claude)
            return "offen"
        return "exit" if sauber else "zwang"

    def _kette_lebt(self, pane_pid: int, ticket: int | None) -> bool:
        """Läuft nach ``/exit`` noch etwas außer Shells im Fenster (bau.py, nächster
        Kettenbefehl) oder steht ein Folge-Ticket in der Shell-Zeile? Die Shell bekommt
        ``KETTE_RUHE_S``, den nächsten Befehl zu starten. Unlesbar ⇒ ja (nichts kappen).
        """
        if ticket is not None and kette_folge(pane_pid, ticket):
            return True
        frist = time.monotonic() + KETTE_RUHE_S
        while True:
            try:
                if not session_beendet(pane_pid):
                    return True
            except OSError as fehler:
                log.warning("Prozessbaum %s nicht lesbar: %s", pane_pid, fehler)
                return True
            if time.monotonic() >= frist:
                return False
            time.sleep(0.1)

    def _fenster_fortsetzen(
        self,
        ziel: str,
        freigabe: Freigabe,
        cwd: Path,
        befehl: str,
        pane_pid: int = 0,
    ) -> None:
        """Einzige Stelle, die ein Fenster neu bestückt — nur mit gültiger Freigabe.

        tmux-Respawn (``-k``) behält Fenster, Index und Name; die Sitzung stirbt nie,
        auch wenn es das letzte Fenster ist. Vorher werden die Prozesse des alten
        Baums beendet (``_prozesse_beenden``).
        """
        if not isinstance(freigabe, Freigabe) or not freigabe.session_id:
            raise TypeError("Fenster fortsetzen braucht eine Freigabe mit Gesprächs-ID")
        log.info("Fenster %s fortsetzen (%s): %s", ziel, freigabe.grund, befehl)
        if self.e.trocken:
            print(f"[trocken] Fenster {ziel} fortsetzen: {befehl}")
            return
        # Das Fenster muss den Tod seines Prozesses überleben, sonst ist es weg,
        # bevor der neue Befehl hineinkommt.
        self.tmux("set-option", "-w", "-t", ziel, "remain-on-exit", "on")
        try:
            self._prozesse_beenden(pane_pid)
            self.tmux(
                "respawn-window",
                "-k",
                "-t",
                ziel,
                "-c",
                str(cwd),
                f"bash -lc {shlex.quote(befehl)}",
                start=True,
            )
        finally:
            self.tmux("set-option", "-w", "-t", ziel, "-u", "remain-on-exit")

    def _kette_fortsetzen(self, f: Fenster, ticket: int, freigabe: Freigabe, cwd: Path, befehl: str) -> Fenster:
        """Fenster-Kette (#598): Ticket ``ticket`` hängt im Fenster „bau N“.

        Nur sein bau.py samt Kindern endet — die Kette dahinter läuft weiter —, und
        die Session geht im eigenen Fenster „bau <ticket>“ mit ``befehl`` weiter.
        Ergebnis: das neue Fenster. Jeder Fehlschlag ist ein ``RuntimeError``.
        """
        if not isinstance(freigabe, Freigabe) or not freigabe.session_id:
            raise TypeError("Fenster fortsetzen braucht eine Freigabe mit Gesprächs-ID")
        name = f"bau {ticket}"
        if any(x.name == name for x in self.fenster(f.sitzung, f.spec)):
            raise RuntimeError(f"Fenster „{name}“ gibt es schon")
        log.info(
            "Fenster %s: Kette, #%d fortsetzen (%s): %s",
            f.ziel,
            ticket,
            freigabe.grund,
            befehl,
        )
        if self.e.trocken:
            print(f"[trocken] Fenster {f.ziel}: bau.py {ticket} beenden, „{name}“ starten: {befehl}")
            return f
        lauf = bau_lauf_im_baum(f.pane_pid)
        if lauf is None or lauf[1] != ticket:
            raise RuntimeError(f"bau.py {ticket} läuft nicht mehr in „{f.name}“")
        if not _pids_beenden(list(reversed(prozess_baum(lauf[0]))), f.name):
            raise RuntimeError(f"bau.py {ticket} lebt nach dem Beenden noch")
        self.fenster_starten(f.sitzung, name, cwd, befehl)
        neu = next((x for x in self.fenster(f.sitzung, f.spec) if x.name == name), None)
        if neu is None:
            raise RuntimeError(f"Fenster „{name}“ nach dem Start nicht da")
        return neu

    def _fortsetzen_nachweisen(self, f: Fenster, sid: str) -> bool:
        """Bis ``NACHWEIS_S`` prüfen, ob im Fenster wieder eine Session mit
        ``sessions/<pid>.json`` und derselben ID läuft.

        Gilt erst, wenn die Session bei zwei Abfragen nacheinander (1 s Abstand)
        da ist: eine Session, die gleich nach dem Start wieder endet, schreibt ihre
        Datei kurz und löscht sie — ein einzelner Treffer hinge an der Zeitplanung (#149)."""
        frist = time.monotonic() + NACHWEIS_S
        zuletzt_da = False
        while True:
            try:
                pane_pid = int(self.tmux("display-message", "-p", "-t", f.ziel, "#{pane_pid}").strip() or 0)
            except (RuntimeError, ValueError):
                pane_pid = 0
            da = False
            if pane_pid:
                info = session_finden(pane_pid, f.window_id, f.pane_id, self.e.heim)
                da = bool(info and info.aus_json and info.session_id == sid)
            if da and zuletzt_da:
                return True
            zuletzt_da = da
            if time.monotonic() >= frist:
                return False
            time.sleep(1)

    def _eingeben(self, ziel: str, text: str) -> None:
        """Text wörtlich ins Fenster tippen, 1 s warten, dann Enter."""
        self.tmux("send-keys", "-t", ziel, "-l", text)
        time.sleep(1)
        self.tmux("send-keys", "-t", ziel, "Enter")

    def anstupsen(self, ziel: str, still_min: float) -> None:
        text = ANSTUPS_TEXT.format(min=int(still_min))
        if self.e.trocken:
            print(f"[trocken] {ziel}: anstupsen")
            return
        self._eingeben(ziel, text)
        time.sleep(1)

    def sichern_worktree(self, repo: Path, ticket: int, cwd: Path | None = None) -> str | None:
        """Sicherung des Ticket-Worktrees; gibt es keinen oder ist er sauber → None."""
        worktree = worktree_finden(repo, ticket, cwd)
        if worktree is None:
            log.info("#%s: kein Worktree im Repo %s — nichts zu sichern", ticket, repo)
            return None
        if self.e.trocken:
            print(f"[trocken] #{ticket}: Worktree {worktree} würde gesichert")
            return None
        return sichern(worktree, ticket, self.jetzt)

    def vor_eingriff(self, f: Fenster, hash_start: str, repo: Path, *, limit_ignorieren: bool = False) -> bool:
        """Direkt vor jedem Eingriff neu lesen: Deploy (serverweit), Gate dieses
        Fensters (Fensterbaum oder Ticket-Worktree in ``repo``), Text anders als zu
        Laufbeginn oder arbeitend ⇒ Kette abbrechen (False).

        ``limit_ignorieren=True`` beim Schließen fertiger Fenster (#624): eine alte
        Limit-Meldung im Pane einer stillen Session (``status=idle``) ist keine Arbeit.
        """
        if self.e.verzoegerung_s:
            time.sleep(self.e.verzoegerung_s)
        deploy = self.deploy_laeuft(self.muster)
        if deploy:
            log.info(
                "%s: Deploy/Gate inzwischen gestartet (%s) — kein Eingriff",
                f.name,
                deploy[0],
            )
            return False
        info = self.session(f)
        worktree: Path | None = None
        ticket = echtes_ticket(f)
        if ticket is not None:
            try:
                worktree = worktree_finden(repo, ticket, info.cwd if info else None)
            except RuntimeError as fehler:
                # Ohne Worktree-Wissen kein sicheres Gate-Urteil — lieber nichts anfassen.
                log.error("%s: Worktree nicht lesbar: %s — kein Eingriff", f.name, fehler)
                return False
        gate = self.gate_im_fenster(f, worktree)
        if gate:
            log.info("%s: Gate läuft in diesem Fenster (%s) — kein Eingriff", f.name, gate)
            return False
        text, hash_text = self._pane_lesen(f.ziel)
        status = info.status if info else None
        aktiv = arbeitet_echt(text, status) if limit_ignorieren else self._arbeitet(f, text, status, repo)
        h_neu = pane_hash(hash_text)
        if h_neu != hash_start or aktiv:
            log.info("%s: inzwischen aktiv — kein Eingriff", f.name)
            schluessel = f"{f.sitzung}/{f.name}"
            if schluessel in self.stand.fenster and h_neu != hash_start:
                self.eintrag(
                    schluessel,
                    hash_text,
                    seit_hinweis=self._seit_hinweis(f, repo, info, aktiv, ticket=ticket),
                )
            return False
        return True

    # -- Regeln je Fenster -------------------------------------------------------

    def _arbeitet(self, f: Fenster, text: str, status: str | None, repo: Path) -> bool:
        """:func:`arbeitet`, aber ein ``bau``-Fenster in Limit-Pause gilt als still,
        sobald die Limit-Probe aus #1449 das Limit offen meldet (#1453, #892).

        Steht unter der Limit-Zeile schon neue Ausgabe, ist sie alt: dann zählt nur
        der Rest des Textes (B3, #1463) — fertige Arbeit darunter heißt „still“.

        Aufseher-Fenster bleiben außen vor: der Aufseher wartet sein Limit selbst ab.
        """
        if not arbeitet(text, status):
            return False
        if f.ist_wache or status == "busy":
            return True
        if limit_pause(text):
            return not self._limit_offen(f, repo)
        return arbeitet(ohne_limit_zeilen(text))

    def _fenster_modell(self, f: Fenster) -> str | None:
        """Modell, mit dem das Fenster zuletzt geantwortet hat (Transkript, #1463, #892)."""
        info = self.session(f)
        if not info or not info.cwd:
            return None
        return fenster_modell(transkript_ordner(info.cwd, self.e.heim) / f"{info.session_id}.jsonl")

    def _limit_offen(self, f: Fenster, repo: Path) -> bool:
        """Limit-Probe mit dem Modell des Fensters (#1463, #892), gedrosselt.

        Modell aus dem Session-Transkript; fehlt es, ``modelle.ticket`` der Repo-Konfig.

        Höchstens eine echte Probe je :data:`LIMIT_PROBE_ABSTAND_S` je (Programm, Modell),
        über Läufe hinweg (Merker in ``stand.json``); dazwischen gilt das letzte Ergebnis.
        Im Trockenlauf keine Probe (kostet Abo): nur melden, Limit gilt als zu.
        """
        konfig = config.lade(repo)
        claude = str(konfig.get("runner") or "claude")
        modell = self._fenster_modell(f) or str((konfig.get("modelle") or {}).get("ticket") or "")
        if not modell:
            log.warning("Limit-Probe: kein Modell (Transkript/Konfig) — gilt als zu.")
            return False
        schluessel = f"{claude}|{modell}"
        letzte = self.stand.limit_proben.get(schluessel)
        if isinstance(letzte, dict) and _probe_gueltig(letzte, self.jetzt):
            return bool(letzte.get("offen"))
        if self.e.trocken:
            print(f"[trocken] Limit-Probe würde laufen ({claude}, {modell}) — gilt als zu")
            return False
        offen = limit_offen(claude, modell, repo)
        self.stand.limit_proben[schluessel] = {"zeit": self.jetzt, "offen": offen}
        return offen

    def _agy_still_seit(self, f: Fenster, repo: Path | None, ticket: int | None) -> float | None:
        """Letzte Aktivitätszeit (``mtime`` des Transkripts) einer laufenden ``agy``-Session (#288)."""
        if not f.pane_pid:
            return None
        hat_agy = False
        for pid in prozess_baum(f.pane_pid):
            argv = _argv(pid)
            if argv and any(prozessbaum.programm_name(a) == "agy" for a in argv[:2]):
                hat_agy = True
                break
        if not hat_agy:
            return None
        agy_ordner = werkzeug.agy_daten_ordner(self.e.heim)
        kandidaten: list[Path] = []
        if ticket is not None and repo is not None:
            try:
                wt = worktree_finden(repo, ticket)
            except RuntimeError:
                wt = None
            if wt is not None and wt.is_dir():
                kandidaten.append(wt)
        if f.pfad:
            pane_ordner = Path(f.pfad)
            if pane_ordner.is_dir() and pane_ordner not in kandidaten:
                kandidaten.append(pane_ordner)
        if repo is not None and repo.is_dir() and repo not in kandidaten:
            kandidaten.append(repo)
        for ordner in kandidaten:
            cid = werkzeug.agy_gespraech_fuer_ordner(ordner, agy_ordner=agy_ordner)
            if not cid:
                continue
            transkript = werkzeug.agy_transkript_pfad(cid, agy_ordner=agy_ordner)
            try:
                if transkript.is_file():
                    return transkript.stat().st_mtime
            except OSError:
                continue
        return None

    def _seit_hinweis(
        self,
        f: Fenster,
        repo: Path | None,
        info: SessionInfo | None,
        arbeitend: bool,
        ticket: int | None = None,
    ) -> float | None:
        """Nachweislicher Beginn der Stille je Werkzeug: Claude-JSON ``mtime`` oder ``agy``-Transkript (#288/#624)."""
        if arbeitend:
            return None
        if info is not None and info.aus_json and info.status == "idle":
            return info.mtime
        if info is None:
            return self._agy_still_seit(f, repo, ticket)
        return None

    def _gueltiger_seit_hinweis(self, seit_hinweis: float | None) -> float | None:
        if seit_hinweis is not None and 0 < seit_hinweis < self.jetzt and abs(time.time() - self.jetzt) < 60:
            return seit_hinweis
        return None

    def eintrag(self, schluessel: str, text: str, *, seit_hinweis: float | None = None) -> dict:
        """Hash/Zeit fortschreiben. Ändert sich der Text nach einem Eingriff
        (``stufe`` > 0), hat der Eingriff gewirkt: Stufe 0 — kein Zeit-Reset.

        ``seit_hinweis`` (``mtime`` der Session-JSON bei ``status: idle`` oder des
        ``agy``-Transkripts, #624/#288) gilt bei realer Uhr beim Neuanlegen, bei
        Format-/Versionswechsel des Hashes und bei unverändertem Eintrag ohne jüngeren
        Eingriff oder jüngere echte Pane-Änderung — so bleibt ``seit`` auf dem echten
        Stille-Beginn statt bei Takt, Hash-Migration oder flüchtigem UI-Rauschen
        zurückgesetzt zu werden.
        """
        h = pane_hash(text)
        hinweis = self._gueltiger_seit_hinweis(seit_hinweis)
        vorhanden = self.stand.fenster.get(schluessel)
        if vorhanden is None:
            anfang = hinweis if hinweis is not None else self.jetzt
            e = {"hash": h, "seit": anfang, "stufe": 0}
        else:
            e = vorhanden
        e.setdefault("stufe", 0)
        sperr_zeit = max(float(e.get("eingriff") or 0), float(e.get("pane_aenderung") or 0))
        alt_hash = e.get("hash")
        if alt_hash != h:
            alt_seit = float(e.get("seit") or 0)
            e["hash"] = h
            alt_version = _pane_hash_version(alt_hash)
            if alt_version > 0 and alt_version != _pane_hash_version(h):
                # Hash-Format-/Versionswechsel (#624): bestehenden Stand migrieren, ohne
                # ``seit``/``pane_aenderung`` als vermeintliche Aktivität zurückzusetzen.
                if "pane_aenderung" in e and eingabe_leer(text):
                    e.pop("pane_aenderung", None)
                    sperr_zeit = float(e.get("eingriff") or 0)
                if not alt_seit:
                    e["seit"] = hinweis if hinweis is not None else self.jetzt
                elif hinweis is not None and not e["stufe"] and hinweis > sperr_zeit and hinweis < alt_seit:
                    e["seit"] = hinweis
            else:
                if hinweis is not None and hinweis > alt_seit and hinweis > sperr_zeit:
                    e["seit"] = hinweis
                    e.pop("pane_aenderung", None)
                else:
                    e["seit"] = self.jetzt
                    e["pane_aenderung"] = self.jetzt
                if e["stufe"]:
                    log.info(
                        "%s: Text geändert nach Eingriff (Stufe %s) — Kette zurück auf 0",
                        schluessel,
                        e["stufe"],
                    )
                    e["stufe"] = 0
        elif (
            hinweis is not None
            and not e["stufe"]
            and hinweis > sperr_zeit
            and hinweis < float(e.get("seit", self.jetzt))
        ):
            e["seit"] = hinweis
        self.stand.fenster[schluessel] = e
        return e

    def hashes_fortschreiben(self, sitzung: str, fenster: list[Fenster], repo: Path | None = None) -> None:
        for f in fenster:
            text, hash_text = self._pane_lesen(f.ziel)
            info = self.session(f)
            arbeitend = arbeitet_echt(text, info.status if info else None)
            ticket = echtes_ticket(f)
            self.eintrag(
                f"{sitzung}/{f.name}",
                hash_text,
                seit_hinweis=self._seit_hinweis(f, repo, info, arbeitend, ticket=ticket),
            )

    def _braucht_mensch(
        self,
        e: dict,
        f: Fenster,
        repo: Path,
        schluessel: str,
        ereignis: str,
        text: str,
    ) -> None:
        """Kette beenden: Stufe 3 (nichts mehr anfassen) + einmalige Meldung (R7)."""
        e.update(stufe=3, eingriff=self.jetzt)
        self.melden(f.spec, repo, schluessel, ereignis, text)

    def _braucht_david(  # Übergangs-Alias (#325)
        self,
        e: dict,
        f: Fenster,
        repo: Path,
        schluessel: str,
        ereignis: str,
        text: str,
    ) -> None:
        """Übergangs-Alias für :meth:`_braucht_mensch` (#325)."""
        self._braucht_mensch(e, f, repo, schluessel, ereignis, text)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(_METHODE_ALIAS.get(name, name), value)

    def __delattr__(self, name: str) -> None:
        super().__delattr__(_METHODE_ALIAS.get(name, name))

    def _stupser_zaehlen(self, e: dict) -> list[float]:
        """Anstupser der letzten 24 h (R5) — ältere fallen heraus."""
        stupser = [float(t) for t in e.get("stupser") or [] if self.jetzt - float(t) < STUPSER_FENSTER_S]
        e["stupser"] = stupser
        return stupser

    def folge_ab_handoff(self, f: Fenster, ticket: int, repo: Path, schluessel: str, hash_start: str) -> bool:
        """Eigener committeter Handoff + Session arbeitet nicht → Folge-Session (#542).

        Die Zeit seit dem Handoff-Commit zählt als Stille (nicht ``hang_min``); Regel in
        :mod:`to_spawn.eigener_handoff`. True = Fenster fertig geprüft (Neustart erledigt oder nichts zu tun, siehe
        :data:`eigener_handoff.EXIT_NICHTS`; nur bei echtem Start Meldung + Fensterstand weg).
        """
        treffer = eigener_handoff.pruefe(repo, ticket, self.jetzt)
        if treffer is None:
            return False
        eintrag = self.stand.fenster.get(schluessel)
        gemerkt = [treffer.datei, treffer.commit_zeit]
        if eintrag is not None and eintrag.get("handoff_fehler") == gemerkt:
            return False  # dieser Handoff ist schon einmal gescheitert — erst ein neuer startet wieder
        if not self.vor_eingriff(f, hash_start, repo):
            return False
        if self.e.trocken:
            print(f"[trocken] #{ticket}: Neustart ab eigenem Handoff {treffer.datei}")
            return True
        try:
            code = eigener_handoff.folge_starten(repo, int(f.spec), ticket, treffer, sperren=True)
        except Exception:
            log.exception("%s: Neustart ab Handoff %s abgestürzt", f.name, treffer.datei)
            code = -1
        if code == eigener_handoff.EXIT_NICHTS:
            # Sperre belegt / nicht mehr fällig: nichts gestartet — still, Fensterstand
            # bleibt, kein Merker; der nächste Takt prüft neu.
            return True
        if code != 0:
            log.error(
                "%s: Neustart ab Handoff %s gescheitert (Exit %s)",
                f.name,
                treffer.datei,
                code,
            )
            if eintrag is not None:
                eintrag["handoff_fehler"] = gemerkt
            self.melden(
                f.spec,
                repo,
                schluessel,
                "folge_handoff_fehler",
                f"„{f.name}“: Neustart ab Handoff {treffer.datei} gescheitert "
                f"(Exit {code}) — kein weiterer Versuch für diesen Handoff.",
            )
            return False
        self.stand.fenster.pop(schluessel, None)
        self._protokoll_schreiben(
            "uebergabe",
            repo=repo,
            ticket=ticket,
            wer="aufpasser",
            was=f"Folge-Session ab Handoff {treffer.datei} gestartet",
            session=f"bau-{ticket}",
            commit=bau_log.git_kopf_kurz(repo, ticket),
            grund=f"Eigener Handoff {treffer.datei} nach {treffer.still_min(self.jetzt)} min Stille",
            kontextstand=bau_log.kontextstand_aktuell(repo, ticket),
            ausloeser="eigener_handoff",
            handoff=treffer.datei,
            idempotenz_schluessel=f"uebergabe:{ticket}:handoff:{treffer.datei}",
        )
        self.melden(
            f.spec,
            repo,
            schluessel,
            "folge_handoff",
            f"„{f.name}“ hat Handoff {treffer.datei} committet und ist seit "
            f"{treffer.still_min(self.jetzt)} min still — Folge-Session ab Handoff gestartet.",
        )
        return True

    def _fertiges_fenster(
        self,
        f: Fenster,
        repo: Path,
        offen: set[int],
        ticket: int | None,
        text: str,
        info: SessionInfo | None,
        e: dict,
        still_min: float,
        schluessel: str,
        arbeitend: bool,
    ) -> bool:
        """Die einzige Regel „wann darf ein fertiges Fenster zu“ (#416/#592).

        Wahr ⇒ das Fenster ist erledigt (geschlossen oder von einer offenen Frage gehalten),
        :meth:`fenster_pruefen` macht nichts weiter damit. Falsch ⇒ weiter in der Stufenkette.
        """
        hash_start = e["hash"]
        if ticket is not None and ticket not in offen and not arbeitend:
            # Volle Grenze + idle Session: nicht 15 min Karenz absitzen, sondern kurz
            # warten und Text vergleichen — der Platz wird gebraucht (#592).
            platznot = still_min < KARENZ_MIN and self._platznot(repo, info, f.sitzung)
            if still_min >= KARENZ_MIN or platznot:
                try:
                    daten = self.ticket_lesen(ticket, repo)
                except RuntimeError as fehler:
                    log.error("%s: Ticket-Zustand nicht lesbar: %s", f.name, fehler)
                    daten = {}  # gilt als offen: nichts schließen
                if ticket_zustand.fertig_gebaut(daten):
                    if not self._frage_haelt(f, ticket, repo, daten, e):
                        if self._platz_kandidaten is not None:
                            self._platz_kandidaten.append(
                                {
                                    "art": "bau",
                                    "fenster": f,
                                    "ticket": ticket,
                                    "repo": repo,
                                    "schluessel": schluessel,
                                    "hash_start": hash_start,
                                    "info": info,
                                    "gegenprobe": platznot,
                                    "grund": ticket_zustand.wortlaut(daten),
                                }
                            )
                            return True
                        self.ticket_zu_schliessen(
                            f,
                            ticket,
                            repo,
                            schluessel,
                            hash_start,
                            info,
                            platznot,
                            grund=ticket_zustand.wortlaut(daten),
                        )
                        return True
                    # Frage hält nur das Schließen: lebt Claude, bleibt das Fenster
                    # unberührt; beendete Session läuft in die Stufenkette (#416).
                    return info is not None or not session_beendet(f.pane_pid)
        e.pop("frage_gehalten", None)
        return False

    def _spec_abgeschlossen_grund(
        self,
        spec: str,
        repo: Path,
        offen_roh: dict[int, dict],
        fenster: list[Fenster],
    ) -> str | None:
        """Ist die Spec abgeschlossen (alle Tickets zu oder nur Abnahme/fertig gebaut offen)?

        Fail-closed (#624/#460): bei unlesbarer Konfig, arbeitendem Bau-Fenster derselben
        Sitzung oder offener Briefkasten-Frage (bei offenen Tickets) liefert die Methode ``None``.
        """
        if not offen_roh:
            grund = GRUND_ALLE_ZU
        else:
            try:
                konfig = config.lade(repo)
            except (OSError, ValueError) as fehler:
                log.warning("%s: Konfig nicht lesbar: %s", repo, fehler)
                return None
            abnahme = manifest.checkpoint_label(konfig)
            if not all(
                ticket_zustand.fertig_gebaut(t) or abnahme in ticket_zustand.label_namen(t) for t in offen_roh.values()
            ):
                return None
            try:
                if briefkasten.offene(list(offen_roh), hauptbaum=repo):
                    return None
            except (OSError, ValueError, RuntimeError) as fehler:
                log.warning("spec %s: Briefkasten nicht lesbar (%s) — Fenster bleiben", spec, fehler)
                return None
            grund = "nur Abnahme offen"
        return grund if self._bau_ruht(fenster) else None

    def _bau_ruht(self, fenster: list[Fenster]) -> bool:
        """Arbeitet kein Bau-Fenster der Spec? Unlesbar zählt als arbeitend."""
        for fb in fenster:
            if echtes_ticket(fb) is None:
                continue
            try:
                fb_text = self.pane_text(fb.ziel)
            except RuntimeError:
                return False
            fb_info = self.session(fb)
            if arbeitet_echt(fb_text, fb_info.status if fb_info else None):
                return False
        return True

    def _spec_fenster_still(self, f: Fenster, info: SessionInfo | None, arbeitend: bool, still_min: float) -> bool:
        """Darf dieses ``leitstand``-/``wache``-Fenster zu? Still seit der Frist und Claude idle oder beendet."""
        return (
            not arbeitend
            and still_min >= self.e.fertige_spec_still_min
            and (
                (info is not None and info.aus_json and info.status == "idle")
                or (info is None and session_beendet(f.pane_pid))
            )
        )

    def _spec_fenster_schliessen(
        self,
        f: Fenster,
        repo: Path,
        schluessel: str,
        hash_start: str,
        grund: str,
        *,
        wecken: bool,
        nur_log: bool = False,
    ) -> bool:
        """Schließt ein stilles ``leitstand``-/``wache``-Fenster einer Spec ohne Arbeit (#624); True = zu.

        ``wecken``: gibt es wieder Arbeit, darf der Aufpasser den Aufseher neu starten (#1060).
        ``nur_log``: Logzeile statt Kommentar im Spec-Issue.
        """
        if not self.vor_eingriff(f, hash_start, repo, limit_ignorieren=True):
            return False
        ende = self._fenster_schliessen(
            f.fest,
            freigabe_spec_fertig(f.spec, grund),
            f.pane_pid,
            ticket=None,
        )
        if ende == "offen":
            log.error("%s: Claude lebt noch — nicht als geschlossen gemeldet", f.name)
            return False
        if not self.e.trocken:
            self.stand.fenster.pop(schluessel, None)
            if f.ist_wache and wecken:
                self._aufseher_merken(repo, f.spec, "mensch")
            commit_wert = bau_log.git_kopf_kurz(repo)
            self._protokoll_schreiben(
                "schliessen",
                repo=repo,
                ticket=f.spec,
                wer="aufpasser",
                was=f"Fenster „{f.name}“ geschlossen ({ende})",
                session=f"spec-{f.spec}",
                commit=commit_wert,
                grund=f"Spec #{f.spec} {grund}",
                kontextstand=bau_log.kontextstand_aktuell(repo, f.spec),
                idempotenz_schluessel=f"schliessen:aufpasser:spec:{f.spec}:{f.name}:{grund}:{commit_wert}",
            )
        text = f"„{f.name}“ geschlossen (Spec #{f.spec} {grund})."
        if nur_log:
            log.info("spec %s: %s", f.spec, text)
        else:
            self.melden(f.spec, repo, schluessel, "geschlossen", text)
        return True

    def _platz_fenster(self, f: Fenster, repo: Path, offen: set[int]) -> int:
        schluessel = f"{f.sitzung}/{f.name}"
        text, hash_text = self._pane_lesen(f.ziel)
        info = self.session(f)
        status = info.status if info else None
        ticket = echtes_ticket(f)
        arbeitend = arbeitet_echt(text, status)
        seit_hinweis = self._seit_hinweis(f, repo, info, arbeitend, ticket=ticket)
        e = self.eintrag(schluessel, hash_text, seit_hinweis=seit_hinweis)
        still_min = (self.jetzt - e["seit"]) / 60
        if self._fertiges_fenster(
            f,
            repo,
            offen,
            ticket,
            text,
            info,
            e,
            still_min,
            schluessel,
            arbeitend,
        ):
            return 1
        spec_grund = self._platz_spec_grund.get(f.sitzung)
        if (
            (f.ist_leitstand or f.ist_wache)
            and spec_grund is not None
            and self._spec_fenster_still(f, info, arbeitend, still_min)
        ):
            if self._platz_kandidaten is not None:
                self._platz_kandidaten.append(
                    {
                        "art": "spec_fertig",
                        "fenster": f,
                        "repo": repo,
                        "schluessel": schluessel,
                        "hash_start": e["hash"],
                        "grund": spec_grund,
                        "gegenprobe": True,
                    }
                )
            else:
                if not self.e.trocken:
                    time.sleep(self.e.karenz_platznot_s)
                self._spec_fenster_schliessen(f, repo, schluessel, e["hash"], spec_grund)
        return 1

    def platz_schaffen(self) -> int:
        """Nur die Schließ-Regel über alle Fenster, sofort statt im 5-min-Cron (#624/#460).

        Wartende Starts rufen das bei voller Gesamtgrenze. Schließt sowohl fertige stille
        ``bau``-Fenster als auch stille ``leitstand``-/``wache``-Fenster abgeschlossener Specs
        mit einer gemeinsamen Gegenprobe. Wartet bei gesetztem ``sperre_warten_s`` auf eine
        laufende Sperre und prüft danach sofort neu statt endlos „Sperre belegt“ zu melden.
        Kein Hausmeister, keine Stufenkette, kein Nachstarten. Gibt die Zahl der geprüften
        Fenster zurück.
        """
        wartebeginn = time.time()
        sperre = self._sperren(warten=self.e.sperre_warten_s)
        if sperre is None:
            log.info("Platz schaffen: Aufpasser läuft schon (Sperre belegt)")
            return 0
        geprueft = 0
        stand_schreiben = False
        try:
            self.stand = self._stand_laden()
            self.jetzt = self.e.jetzt()
            if self.e.sperre_warten_s > 0 and self.stand.platz_zuletzt >= wartebeginn:
                log.info("Platz schaffen: gerade von anderem Lauf erledigt — prüfe Platz neu")
                return 0
            stand_schreiben = True
            gesehen: list[tuple[str, str, list[Fenster], Path]] = []
            for sitzung, spec in self.sitzungen():
                try:
                    fenster = self.fenster(sitzung, spec)
                except RuntimeError as fehler:
                    log.error("%s: Fenster nicht lesbar: %s", sitzung, fehler)
                    continue
                repo = self.spec_repo_ordner(spec, fenster, self.repo_ordner(fenster))
                if repo is not None:
                    gesehen.append((sitzung, spec, fenster, repo))
            deploy = self._deploy_wache({repo for _, _, _, repo in gesehen})
            if deploy:
                log.info("Platz schaffen: Deploy/Gate läuft (%s): nichts angefasst", "; ".join(deploy[:3]))
                return 0
            self._platz_kandidaten = []
            self._platz_spec_grund = {}
            for sitzung, spec, fenster, repo in gesehen:
                try:
                    offen_roh = self.offene_tickets(spec, repo)
                except (RuntimeError, ValueError) as fehler:
                    log.error("%s: GitHub nicht lesbar: %s", sitzung, fehler)
                    continue
                offen = self.zu_bauen(offen_roh, repo=repo)
                if any(isinstance(fb, Fenster) and (fb.ist_leitstand or fb.ist_wache) for fb in fenster):
                    self._platz_spec_grund[sitzung] = self._spec_abgeschlossen_grund(spec, repo, offen_roh, fenster)
                for f in fenster:
                    try:
                        geprueft += self._platz_fenster(f, repo, offen)
                    except RuntimeError as fehler:
                        log.error("%s/%s: Fenster übersprungen: %s", sitzung, f.name, fehler)
            kandidaten = list(self._platz_kandidaten)
            if kandidaten:
                braucht_gegenprobe = any(k.get("gegenprobe") for k in kandidaten)
                if braucht_gegenprobe and not self.e.trocken:
                    namen = ", ".join(k["fenster"].name for k in kandidaten)
                    log.info(
                        "Platz schaffen: %d fertige stille Fenster (%s), Grenze voll — %g s Gegenprobe statt Karenz",
                        len(kandidaten),
                        namen,
                        self.e.karenz_platznot_s,
                    )
                    time.sleep(self.e.karenz_platznot_s)
                for k in kandidaten:
                    f = k["fenster"]
                    try:
                        if k["art"] == "bau":
                            self.ticket_zu_schliessen(
                                f,
                                k["ticket"],
                                k["repo"],
                                k["schluessel"],
                                k["hash_start"],
                                k["info"],
                                False,
                                grund=k["grund"],
                            )
                        else:
                            self._spec_fenster_schliessen(
                                f,
                                k["repo"],
                                k["schluessel"],
                                k["hash_start"],
                                k["grund"],
                                wecken=k["grund"] != GRUND_ALLE_ZU,
                            )
                    except RuntimeError as fehler:
                        log.error("%s/%s: Schließen übersprungen: %s", f.sitzung, f.name, fehler)
            self.stand.platz_zuletzt = time.time()
        finally:
            self._platz_kandidaten = None
            self._platz_spec_grund = {}
            if stand_schreiben:
                self._stand_schreiben()
            if hasattr(sperre, "close"):
                sperre.close()
        return geprueft

    def fenster_pruefen(self, f: Fenster, repo: Path, offen: set[int]) -> None:
        schluessel = f"{f.sitzung}/{f.name}"
        text, hash_text = self._pane_lesen(f.ziel)
        info = self.session(f)
        status = info.status if info else None
        ticket = echtes_ticket(f)
        if ticket != f.ticket:
            log.info("%s: bau.py arbeitet an Ticket %s", f.name, ticket)
        echt_arbeitend = arbeitet_echt(text, status)
        seit_hinweis = self._seit_hinweis(f, repo, info, echt_arbeitend, ticket=ticket)
        e = self.eintrag(schluessel, hash_text, seit_hinweis=seit_hinweis)
        hash_start = e["hash"]
        still_min = (self.jetzt - e["seit"]) / 60

        if self._fertiges_fenster(f, repo, offen, ticket, text, info, e, still_min, schluessel, echt_arbeitend):
            return

        if rueckfrage(text):
            if still_min >= RUECKFRAGE_MIN:
                self.melden(
                    f.spec,
                    repo,
                    schluessel,
                    "rueckfrage",
                    f"„{f.name}“ wartet seit {int(still_min)} min auf eine Ja/Nein-Bestätigung — braucht den Menschen.",
                )
            return
        arbeitend = self._arbeitet(f, text, status, repo)
        if (
            ticket is not None
            and ticket in offen
            and not arbeitend
            and self.blocker_falsch_gewartet(f, ticket, repo, schluessel, e, hash_start, text)
        ):
            return
        if (
            ticket is not None
            and ticket in offen
            and not arbeitend
            and self.folge_ab_handoff(f, ticket, repo, schluessel, hash_start)
        ):
            return
        # Kurze Schwelle nur fürs erste Anstupsen; Fortsetzen (Kill) bleibt bei hang_min ≥ 61.
        kurz = int(e.get("stufe", 0)) == 0 and steht_umsonst(text, ticket, repo)
        schwelle = FRAGE_PROMPT_MIN if kurz else self.e.hang_min
        if arbeitend or still_min < schwelle:
            return
        if ticket is None and (not f.ist_wache or not offen):
            return

        stufe = int(e.get("stufe", 0))
        # Session beendet, nur noch die Shell im Pane (R2): nie anstupsen — der
        # Text liefe als Befehl. Kette gleich bei Stufe 1 beginnen, ID aus der Datei.
        if stufe < 2 and info is None and session_beendet(f.pane_pid):
            gemerkt = self.resume_aus_datei(repo, f.sessions_name)
            if gemerkt is None:
                self._braucht_mensch(
                    e,
                    f,
                    repo,
                    schluessel,
                    "session_beendet",
                    f"„{f.name}“: Session beendet, keine Gesprächs-ID — braucht den Menschen.",
                )
                return
            sid, cwd = gemerkt
            self.sichern_und_fortsetzen(
                f,
                ticket,
                repo,
                schluessel,
                e,
                hash_start,
                SessionInfo(sid, cwd, None, 0, aus_json=False),
            )
            return
        if stufe == 0:
            if len(self._stupser_zaehlen(e)) >= STUPSER_MAX:
                self._braucht_mensch(
                    e,
                    f,
                    repo,
                    schluessel,
                    "stupser_erschoepft",
                    f"„{f.name}“ wurde {STUPSER_MAX}× angestupst und wird immer wieder still — braucht den Menschen.",
                )
                return
            if not self.vor_eingriff(f, hash_start, repo):
                return
            self.anstupsen(f.ziel, still_min)
            if not self.e.trocken:
                _, nachher = self._pane_lesen(f.ziel)
                e.update(hash=pane_hash(nachher))
                e["stupser"].append(self.jetzt)
            e.update(stufe=1, eingriff=self.jetzt, seit=self.jetzt)
            self.melden(
                f.spec,
                repo,
                schluessel,
                "angestupst",
                f"„{f.name}“ stand {int(still_min)} min still, angestupst.",
            )
        elif stufe == 1:
            self.sichern_und_fortsetzen(f, ticket, repo, schluessel, e, hash_start, info)
        elif stufe == 2:
            self._braucht_mensch(
                e,
                f,
                repo,
                schluessel,
                "braucht_mensch",
                f"„{f.name}“ reagiert nach Anstupsen und Fortsetzen nicht — braucht den Menschen.",
            )

    def blocker_falsch_gewartet(
        self, f: Fenster, ticket: int, repo: Path, schluessel: str, e: dict, hash_start: str, text: str
    ) -> bool:
        """Session wartet laut eigener ``WARTET``-Zeile, ``gh.blocker_gruende`` sieht alles erledigt (#269).

        Dann Vorfall ``blocker_falsch_gewartet`` mit Ticketnummern und sofort ein Anstoß ins
        Fenster (zählt als Anstupser, Grenze R5). Wartet sie zu Recht oder ist die Lage
        unbekannt (Abfrage scheitert), passiert nichts. True = Fenster fertig geprüft.
        """
        if gemeldete_blocker(text) is None:  # ohne WARTET-Zeile kein origin-Lesen
            return False
        blocker = erledigt_gewartet(text, ticket, repo, gh.repo_aus_origin(repo))
        if blocker is None:
            return False
        log.info("%s: wartet auf %s, laut GitHub erledigt — Anstoß", f.name, blocker)
        if self.e.trocken:
            print(f"[trocken] {f.ziel}: Blocker {blocker} erledigt, anstoßen")
            return True
        notiere_blocker_falsch(repo, ticket, blocker, self.datum)
        if len(self._stupser_zaehlen(e)) >= STUPSER_MAX or not self.vor_eingriff(f, hash_start, repo):
            return False  # Kette unten entscheidet (braucht den Menschen / nächster Lauf)
        self._eingeben(f.ziel, blocker_frei_text(blocker, ticket))
        e["stupser"].append(self.jetzt)
        _, nachher = self._pane_lesen(f.ziel)
        e.update(hash=pane_hash(nachher), seit=self.jetzt)
        return True

    def wartet_umsonst(self, text: str, ticket: int | None, repo: Path) -> bool:
        """Siehe :func:`wartet_umsonst` (Modul-Funktion, auch vom Wecker gefragt)."""
        return wartet_umsonst(text, ticket, repo)

    def _frage_haelt(self, f: Fenster, ticket: int, repo: Path, daten: dict[str, Any], e: dict[str, Any]) -> bool:
        """Offene Frage des Tickets im Briefkasten hält das Fenster, auch bei Platznot (#416).

        Die Bau-Session wartet auf die Antwort und schließt danach selbst das Ticket — ohne
        sie bliebe es ohne Schließer. Ist das Issue schon zu, braucht es keinen mehr: eine
        alte, nie beantwortete Frage hält dann nicht. Briefkasten nicht lesbar ⇒ hält.
        Die Log-Zeile wird über ``e["frage_gehalten"]`` entprellt: einmal beim Eintritt,
        danach erst wieder bei Änderung (#440).
        """
        if ticket_zustand.endgueltig_zu(daten):
            e.pop("frage_gehalten", None)
            return False
        try:
            fragen = briefkasten.offene([ticket], hauptbaum=repo)
        except (OSError, ValueError, RuntimeError) as fehler:
            stand = f"fehler:{fehler}"
            if e.get("frage_gehalten") != stand:
                log.warning("%s: Briefkasten nicht lesbar (%s) — Fenster bleibt", f.name, fehler)
                e["frage_gehalten"] = stand
            return True
        if fragen:
            anzeige = ", ".join(q["id"] or q["frage"] for q in fragen)
            stand = f"offen:{anzeige}"
            if e.get("frage_gehalten") != stand:
                log.info(
                    "%s: offene Frage im Briefkasten (%s) — Fenster bleibt, Ticket braucht die Session",
                    f.name,
                    anzeige,
                )
                e["frage_gehalten"] = stand
            return True
        e.pop("frage_gehalten", None)
        return False

    def _platznot(self, repo: Path, info: SessionInfo | None, sitzung: str) -> bool:
        """Grenze voll (Speicher/Session-Zahl der tmux-Sitzung) und die Session meldet selbst ``idle``."""
        if info is None or not info.aus_json or info.status != "idle":
            return False
        try:
            konfig = config.lade(repo)
        except (OSError, ValueError) as fehler:
            log.warning("%s: Konfig nicht lesbar: %s", repo, fehler)
            return False
        return not speicher.platz_frei(konfig, sitzung=sitzung, tmux_socket=self.e.tmux_socket)[0]

    def ticket_zu_schliessen(
        self,
        f: Fenster,
        ticket: int,
        repo: Path,
        schluessel: str,
        hash_start: str,
        info: SessionInfo | None,
        platznot: bool = False,
        *,
        grund: str,
    ) -> None:
        """``grund``: :func:`ticket_zustand.wortlaut` für die Meldung (#279)."""
        if platznot and not self.e.trocken:
            log.info(
                "%s: Ticket zu, Grenze voll — %g s Gegenprobe statt Karenz",
                f.name,
                self.e.karenz_platznot_s,
            )
            time.sleep(self.e.karenz_platznot_s)
        try:
            sha = self.sichern_worktree(repo, ticket, info.cwd if info else None)
        except RuntimeError as fehler:
            log.error("%s: Sicherung vor dem Schließen fehlgeschlagen: %s", f.name, fehler)
            self.melden(
                f.spec,
                repo,
                schluessel,
                "sicherung_fehlgeschlagen",
                f"„{f.name}“: Ticket zu, aber Sicherung fehlgeschlagen — braucht den Menschen.",
            )
            return
        if not self.vor_eingriff(f, hash_start, repo, limit_ignorieren=True):
            return
        # Folgt in der Kette ein Ticket, das schon woanders läuft, endet das ganze
        # Fenster — nach /exit startete die Kette sonst ein zweites bau.py (#598).
        folge = kette_folge(f.pane_pid, ticket)
        doppelt = sorted(set(folge) & self.belegte_tickets(f.pane_pid)) if folge else []
        if doppelt:
            log.info(
                "%s: Folge-Ticket %s läuft schon woanders — ganzes Fenster endet",
                f.name,
                doppelt,
            )
        ende = self._fenster_schliessen(
            f.fest,
            freigabe_ticket_zu(ticket, sha),
            f.pane_pid,
            kette_beenden=bool(doppelt),
            ticket=ticket,
        )
        if ende == "offen":
            log.error("%s: Claude lebt noch — nicht als geschlossen gemeldet", f.name)
            return
        if not self.e.trocken:
            self.stand.fenster.pop(schluessel, None)
            commit_wert = sha[:7] if sha else bau_log.git_kopf_kurz(repo, ticket)
            self._protokoll_schreiben(
                "schliessen",
                repo=repo,
                ticket=ticket,
                wer="aufpasser",
                was=f"Fenster „{f.name}“ geschlossen ({ende})",
                session=info.session_id if info else f"bau-{ticket}",
                commit=commit_wert,
                grund=grund,
                kontextstand=bau_log.kontextstand_aktuell(repo, ticket),
                idempotenz_schluessel=f"schliessen:aufpasser:{ticket}:{grund}:{commit_wert}",
            )
        zusatz = f" Änderungen auf sicherung/{ticket} gesichert ({sha[:7]})." if sha else ""
        if ende == "exit":
            zusatz += " Per /exit beendet, Kette läuft weiter."
        elif ende == "zwang":
            zusatz += " /exit ohne Wirkung, Claude beendet, Kette läuft weiter."
        self.melden(
            f.spec,
            repo,
            schluessel,
            "geschlossen",
            f"„{f.name}“ geschlossen ({grund}).{zusatz}",
        )

    def sichern_und_fortsetzen(
        self,
        f: Fenster,
        ticket: int | None,
        repo: Path,
        schluessel: str,
        e: dict,
        hash_start: str,
        info: SessionInfo | None,
    ) -> None:
        """Stufe 1 → 2: Worktree sichern (nur ``bau <N>``; der Aufseher hat keinen),
        Fenster mit ``--resume <id>`` fortsetzen, Nachweis (R1: auch ``wache <S>``)."""
        if info is None:
            self._braucht_mensch(
                e,
                f,
                repo,
                schluessel,
                "braucht_mensch",
                f"„{f.name}“ weiter still, aber keine Gesprächs-ID gefunden — braucht den Menschen.",
            )
            return
        sid = info.session_id
        sha: str | None = None
        if ticket is not None:
            try:
                sha = self.sichern_worktree(repo, ticket, info.cwd)
            except RuntimeError as fehler:
                log.error("%s: Sicherung fehlgeschlagen, Fenster bleibt: %s", f.name, fehler)
                self._braucht_mensch(
                    e,
                    f,
                    repo,
                    schluessel,
                    "sicherung_fehlgeschlagen",
                    f"„{f.name}“ weiter still — Sicherung fehlgeschlagen — braucht den Menschen.",
                )
                return
        if not self.vor_eingriff(f, hash_start, repo):
            return
        cwd = info.cwd if info.cwd and info.cwd.is_dir() else repo
        if ticket is not None:
            befehl = self.bau_befehl(repo, ticket, resume=sid)
        else:
            befehl = self.wache_befehl(repo, f.spec, resume=sid)
        # Kette: bau.py arbeitet an einem anderen Ticket als der Fenstername (#598).
        kette = ticket is not None and f.ticket is not None and ticket != f.ticket
        neu = f
        try:
            if kette:
                neu = self._kette_fortsetzen(f, ticket, freigabe_gesichert(sid, sha), cwd, befehl)
            else:
                self._fenster_fortsetzen(f.fest, freigabe_gesichert(sid, sha), cwd, befehl, f.pane_pid)
        except RuntimeError as fehler:
            # Prozess ist womöglich schon beendet, das Fenster aber leer: nicht
            # noch einmal versuchen, sondern den Menschen rufen (Stufe 3).
            log.error("Fenster %s fortsetzen fehlgeschlagen: %s", f.ziel, fehler)
            self._braucht_mensch(
                e,
                f,
                repo,
                schluessel,
                "fortsetzen_fehlgeschlagen",
                f"„{f.name}“: Fortsetzen fehlgeschlagen (tmux: {fehler}) — braucht den Menschen.",
            )
            return
        if ticket is None:
            gesichert = "nichts zu sichern (Aufseher ohne Worktree)"
        elif sha:
            gesichert = f"Änderungen auf sicherung/{ticket} gesichert ({sha[:7]})"
        else:
            gesichert = "nichts zu sichern"
        if kette and not self.e.trocken:
            # Die Session lebt jetzt in „bau <M>“; das alte Fenster fährt die Kette weiter.
            self.stand.fenster.pop(schluessel, None)
            schluessel = f"{neu.sitzung}/{neu.name}"
            self.stand.fenster[schluessel] = e
        nachgewiesen = self.e.trocken or self._fortsetzen_nachweisen(neu, sid)
        text_neu = ""
        if nachgewiesen and not self.e.trocken:
            # Unter Last kann die Session gleich nach dem Nachweis wieder sterben;
            # dann ist das Fenster weg und der Lauf darf nicht abbrechen (#149).
            try:
                _, text_neu = self._pane_lesen(neu.fest)
            except RuntimeError as fehler:
                log.error("Fenster %s nach dem Nachweis weg: %s", neu.ziel, fehler)
                nachgewiesen = False
        if not nachgewiesen:
            self._braucht_mensch(
                e,
                neu,
                repo,
                schluessel,
                "fortsetzen_fehlgeschlagen",
                f"„{neu.name}“: {gesichert}, aber Fortsetzen fehlgeschlagen "
                f"(Session {sid[:8]} nicht wieder da) — braucht den Menschen.",
            )
            return
        if not self.e.trocken:
            e.update(hash=pane_hash(text_neu))
            ziel_ticket = ticket if ticket is not None else f.spec
            commit_wert = sha[:7] if sha else bau_log.git_kopf_kurz(repo, ticket)
            self._protokoll_schreiben(
                "uebergabe",
                repo=repo,
                ticket=ziel_ticket,
                wer="aufpasser",
                was=f"Session {sid[:8]}… in „{neu.name}“ fortgesetzt",
                session=sid,
                commit=commit_wert,
                grund=f"Nach Anstupsen weiter still — {gesichert}",
                kontextstand=bau_log.kontextstand_aktuell(repo, ziel_ticket),
                ausloeser="stillstand_fortsetzen",
                idempotenz_schluessel=f"uebergabe:{ziel_ticket}:fortsetzen:{sid}:{commit_wert}",
            )
        e.update(stufe=2, eingriff=self.jetzt, seit=self.jetzt)
        self.melden(
            f.spec,
            repo,
            schluessel,
            "fortgesetzt",
            f"„{neu.name}“ nach Anstupsen weiter still — {gesichert}, Session {sid[:8]}… fortgesetzt.",
        )

    # -- Ein Lauf ----------------------------------------------------------------

    def halt_der_spec(self, repo: Path) -> halt.Halt | None:
        """Halt der Spec (#1444); im Trockenlauf wird nichts aufgehoben."""
        return halt.pruefen(repo, aufheben=not self.e.trocken, wer="aufpasser")

    def start_erlaubt(
        self,
        spec: str,
        repo: Path,
        ticket: int | None,
        *,
        sitzung: str = "",
        halt_geprueft: bool = False,
    ) -> bool:
        """Regel 1: kein Start bei Halt der Spec, außerhalb der gespeicherten Teil-Start-Auswahl (#271),
        bei Stopp-Label oder wenn das Fenster in 6 h schon ``START_MAX``-mal gestartet wurde.
        ``ticket`` None = Aufseher-Fenster (prüft Auswahl/``--ohne-wache``/Rechner,
        Start-Gedächtnis ``wache-<S>``).
        ``halt_geprueft``: Aufrufer hat den Halt für diese Spec schon geprüft."""
        name = f"bau {ticket}" if ticket is not None else f"wache {spec}"
        angehalten = None if halt_geprueft else self.halt_der_spec(repo)
        if angehalten is not None:
            log.info("%s: %s — kein Start", name, angehalten.text())
            return False
        auswahl_stand = auswahl.lesen(repo, spec)
        if ticket is None:
            if not auswahl.wache_erlaubt(repo, spec, auswahl=auswahl_stand, gelesen=True):
                log.info(
                    "spec %s: Aufseher laut Auswahl hier nicht erlaubt (%s) — kein Start",
                    spec,
                    auswahl.beschreibung(auswahl_stand),
                )
                return False
        else:
            if not auswahl.ticket_erlaubt(repo, spec, ticket, auswahl=auswahl_stand, gelesen=True):
                log.info(
                    "#%s: außerhalb der Auswahl für Spec #%s (%s) — kein Start",
                    ticket,
                    spec,
                    auswahl.beschreibung(auswahl_stand),
                )
                return False
            try:
                daten = self.ticket_lesen(ticket, repo)
            except RuntimeError as fehler:
                log.error("#%s: Ticket nicht lesbar, kein Start: %s", ticket, fehler)
                return False
            if not ticket_zustand.bau_startbar(daten, repo=repo):
                grund = (
                    f"Abnahme-Ticket ({ticket_zustand.abnahme_label(repo)})"
                    if ticket_zustand.ist_abnahme(daten, repo=repo)
                    else ticket_zustand.wortlaut(daten)
                )
                log.info("#%s: %s — kein Start", ticket, grund)
                return False
            gesperrt = daten["labels"] & STOPP_LABELS
            if gesperrt:
                log.info("#%s: Label %s — kein Start", ticket, ", ".join(sorted(gesperrt)))
                return False
        starts = [
            t
            for t in self.stand.starts.get(self._start_schluessel(spec, ticket), [])
            if self.jetzt - t < START_FENSTER_S
        ]
        if len(starts) >= START_MAX:
            wer = f"#{ticket}" if ticket is not None else f"„{name}“"
            self.melden(
                spec,
                repo,
                f"{sitzung or tmux_aufruf.sitzung_alt(spec)}/{name}",
                "startet_nicht",
                f"{wer} startet nicht (Fenster verschwindet wieder) — braucht den Menschen.",
            )
            return False
        return True

    @staticmethod
    def _start_schluessel(spec: str, ticket: int | None) -> str:
        return str(ticket) if ticket is not None else f"wache-{spec}"

    def fehlendes_fenster(self, sitzung: str, spec: str, repo: Path, ticket: int | None) -> None:
        """Regel 1 für ein Fenster: liegt ``.to-spawn/sessions/<name>.json`` samt
        Transkript, geht es mit ``--resume`` weiter (R2), sonst frisch. Erst nach
        dem Start-Nachweis (R6) gilt es als gestartet."""
        name = f"bau {ticket}" if ticket is not None else f"wache {spec}"
        datei_name = str(ticket) if ticket else f"wache-{spec}"
        gemerkt_roh = sessions_datei.lesen(repo, datei_name)
        if gemerkt_roh and session_laeuft_schon(str(gemerkt_roh.get("session_id") or ""), self.e.heim):
            # Gespräch lebt woanders (andere tmux-Sitzung, von Hand fortgesetzt):
            # kein zweites Fenster, sonst zwei Sessions auf demselben Ticket.
            log.info("%s: „%s“ läuft außerhalb dieser Sitzung — kein Start", sitzung, name)
            return
        gemerkt = self.resume_aus_datei(repo, datei_name)
        sid, cwd = gemerkt if gemerkt else (None, repo)
        if ticket is not None:
            befehl = self.bau_befehl(repo, ticket, resume=sid)
        else:
            befehl = self.wache_befehl(repo, spec, resume=sid)
        # Speicher-Schutz (#257 Paket B): kein Start, wenn RAM knapp oder die Obergrenze
        # an Claude-Sessions dieser tmux-Sitzung erreicht ist (#409) — der nächste Tick prüft neu. Zwischen zwei
        # echten Starts in einem Tick liegt die Staffel-Pause (nicht im Trockenlauf).
        konfig = config.lade(repo)
        frei, grund = speicher.platz_frei(konfig, sitzung=sitzung, tmux_socket=self.e.tmux_socket)
        if not frei:
            log.warning("%s: Fenster „%s“ nicht gestartet — %s", sitzung, name, grund)
            if self.e.trocken:
                print(f"[trocken] {sitzung}: Fenster „{name}“ nicht gestartet — {grund}")
            return
        if self._starts_in_tick > 0 and not self.e.trocken:
            pause = speicher.staffel_s(konfig)
            log.info("%s: Staffel — %d s Pause vor Fenster „%s“", sitzung, pause, name)
            time.sleep(pause)
        log_pfad = _fenster_log_pfad(repo, spec, ticket)
        try:
            log_offset = log_pfad.stat().st_size if log_pfad.is_file() else 0
        except OSError:
            log_offset = 0
        try:
            self.fenster_starten(sitzung, name, cwd, befehl)
        except RuntimeError as fehler:
            log.error("%s: Fenster „%s“ nicht startbar: %s", sitzung, name, fehler)
            return
        if not self.e.trocken:
            self._starts_in_tick += 1
        wer = f"#{ticket}" if ticket is not None else "Aufseher-Fenster"
        was = "hatte keine Session" if ticket is not None else "fehlte"
        if not self.e.trocken:
            self.stand.starts.setdefault(self._start_schluessel(spec, ticket), []).append(self.jetzt)
        if not self.e.trocken and not self._start_nachweisen(sitzung, name):
            auszug = _start_log_auszug(log_pfad, log_offset)
            if not auszug:
                # Kurz warten, falls tee/spur bei schnellem Ende die Log-Datei noch anlegt oder flusht (#288).
                time.sleep(0.2)
                auszug = _start_log_auszug(log_pfad, log_offset)
            if auszug:
                grund_text = f" — Grund: {auszug} (Log: {log_pfad})"
            elif self._letzter_start_befund:
                hinweis = f" (Log: {log_pfad})" if log_pfad.is_file() else ""
                grund_text = f" — Grund: {self._letzter_start_befund}{hinweis}"
            else:
                grund_text = ""
            self.melden(
                spec,
                repo,
                f"{sitzung}/{name}",
                "start_fehlgeschlagen",
                f"{wer}: Start fehlgeschlagen (Fenster gleich wieder weg){grund_text}.",
            )
            return
        wie = f"mit Gespräch {sid[:8]}… fortgesetzt." if sid else "gestartet."
        if not self.e.trocken:
            ziel_ticket = ticket if ticket is not None else spec
            commit_wert = bau_log.git_kopf_kurz(repo, ticket)
            self._protokoll_schreiben(
                "start",
                repo=repo,
                ticket=ziel_ticket,
                wer="aufpasser",
                was=f"{wer} {was}, {wie}",
                session=sid or (f"bau-{ticket}" if ticket is not None else f"wache-{spec}"),
                commit=commit_wert,
                grund=f"Fehlendes Fenster „{name}“ gestartet",
                kontextstand=bau_log.kontextstand_aktuell(repo, ziel_ticket),
                ausloeser="fehlendes_fenster",
                idempotenz_schluessel=f"start:aufpasser:{spec}:{ziel_ticket}:{sid or 'frisch'}:{commit_wert}",
            )
        self.melden(spec, repo, f"{sitzung}/{name}", "gestartet", f"{wer} {was}, {wie}")

    def offene_blocker_von(self, ticket: int, repo: Path, gh_repo: str) -> list[int]:
        """Noch nicht erledigte Blocker eines Tickets (#418, Regel: :func:`gh.offene_blocker`).

        Kein GitHub-Slug oder Abfrage fehlgeschlagen ⇒ ``[]`` (fail-open; ``bau.py``
        prüft seine Start-Schranke beim Anlauf selbst).
        """
        if not gh_repo:
            return []
        deps = gh.blocked_by(gh_repo, str(ticket), cwd=repo)
        if deps is None:
            log.warning("#%d: Blocker nicht lesbar — Start nicht gesperrt", ticket)
            return []
        return gh.offene_blocker(deps)

    def sitzung_pruefen(self, sitzung: str, spec: str, fenster: list[Fenster], repo: Path) -> None:
        try:
            offen = self.offene_tickets(spec, repo)
        except (RuntimeError, ValueError) as fehler:
            log.error("%s: GitHub nicht lesbar: %s", sitzung, fehler)
            return
        auswahl_stand = auswahl.lesen(repo, spec)
        offen_hier = {
            n: t for n, t in offen.items() if auswahl.ticket_erlaubt(repo, spec, n, auswahl=auswahl_stand, gelesen=True)
        }
        vorhanden = {f.name for f in fenster}
        log.info(
            "%s: %d Fenster (%s), offene Tickets %s%s",
            sitzung,
            len(fenster),
            ", ".join(sorted(vorhanden)),
            sorted(offen_hier) or "-",
            f" ({auswahl.beschreibung(auswahl_stand)})" if auswahl_stand is not None else "",
        )
        angehalten = self.halt_der_spec(repo)  # einmal je Spec (#1444)
        if angehalten is not None:
            log.info("%s: %s — kein Start", sitzung, angehalten.text())
        # Wartet die Spec nur auf den Menschen oder ist sie zu, geht der stille Aufseher (#1060).
        zu = self._aufseher_abbauen(spec, repo, fenster)
        fenster = [f for f in fenster if f.name not in zu]
        if any(f.ist_wache for f in fenster):
            self._aufseher_merken(repo, spec, "lief")
        # Aufseher-Fenster fehlt (R2): zuerst nachstarten (#418), solange die Spec (hier)
        # offene Tickets hat und die Auswahl einen Aufseher auf diesem Rechner erlaubt (#271).
        # Gehört die Auswahl einem anderen Rechner oder gilt --ohne-wache, keinen zweiten
        # Start versuchen und das in einer Zeile melden (#288).
        if offen and angehalten is None and f"wache {spec}" not in vorhanden:
            if not auswahl.wache_erlaubt(repo, spec, auswahl=auswahl_stand, gelesen=True):
                log.info(
                    "spec %s: Aufseher läuft laut Auswahl nicht auf diesem Rechner (%s) — kein zweiter Start",
                    spec,
                    auswahl.beschreibung(auswahl_stand),
                )
            elif (
                offen_hier
                and self.start_erlaubt(spec, repo, None, sitzung=sitzung, halt_geprueft=True)
                and self._aufseher_noetig(spec, repo)
            ):
                self.fehlendes_fenster(sitzung, spec, repo, None)
        # Bau-Fenster nur für „noch nicht fertig gebaut“ (#279) innerhalb der Auswahl (#271);
        # der Aufseher oben bleibt, bis alle gewählten Tickets endgültig zu sind.
        bauen = self.zu_bauen(offen_hier, repo=repo)
        fehlend = [t for t in sorted(bauen) if f"bau {t}" not in vorhanden]
        # Läuft das Ticket schon in einer Fenster-Kette (oder folgt dort noch),
        # kein eigenes Fenster — sonst zwei Sessions auf einem Ticket (#598).
        belegt = self.belegte_tickets() if fehlend and angehalten is None else set()
        gh_repo = gh.repo_aus_origin(repo) if fehlend and angehalten is None else ""
        for ticket in fehlend if angehalten is None else []:
            if ticket in belegt:
                log.info("%s: #%d läuft in einer Fenster-Kette — kein Start", sitzung, ticket)
                continue
            blocker = self.offene_blocker_von(ticket, repo, gh_repo)
            if blocker:
                log.info(
                    "%s: #%d hat offene Blocker (%s) — kein Start",
                    sitzung,
                    ticket,
                    ", ".join(f"#{b}" for b in blocker),
                )
                continue
            if not self.start_erlaubt(spec, repo, ticket, sitzung=sitzung, halt_geprueft=True):
                continue
            self.fehlendes_fenster(sitzung, spec, repo, ticket)
        for f in fenster:
            if f.ist_wache and not auswahl.wache_erlaubt(repo, spec, auswahl=auswahl_stand, gelesen=True):
                log.info("%s: Aufseher-Fenster „%s“ außerhalb der Auswahl — übersprungen", sitzung, f.name)
                continue
            if f.ticket is not None and not auswahl.ticket_erlaubt(
                repo, spec, f.ticket, auswahl=auswahl_stand, gelesen=True
            ):
                log.info("%s: Fenster „%s“ außerhalb der Auswahl — übersprungen", sitzung, f.name)
                continue
            try:
                self.fenster_pruefen(f, repo, bauen)
            except RuntimeError as fehler:
                log.error("%s: Fenster „%s“ übersprungen: %s", sitzung, f.name, fehler)

    # -- Aufseher nur bei Arbeit (#1060); was „Arbeit“ ist, entscheidet allein spec_lage --------

    def _lage(self, spec: str, repo: Path) -> spec_lage.SpecLage:
        """Spec-Lage, je Lauf und Spec nur einmal abgefragt."""
        schluessel = (repo, spec)
        if schluessel not in self._lagen:
            self._lagen[schluessel] = spec_lage.lage(repo, int(spec))
        return self._lagen[schluessel]

    @staticmethod
    def _aufseher_schluessel(repo: Path, spec: str) -> str:
        return f"{repo}|{spec}"

    def _aufseher_merken(self, repo: Path, spec: str, grund: Literal["lief", "mensch"]) -> None:
        self.stand.aufseher[self._aufseher_schluessel(repo, spec)] = {
            "repo": str(repo),
            "spec": spec,
            "grund": grund,
            "boot": _boot_kennung(),
        }

    def _aufseher_noetig(self, spec: str, repo: Path) -> bool:
        """Darf ein fehlendes Aufseher-Fenster (neu) starten?

        ``unklar`` startet wie bisher — außer der Aufpasser hat den Aufseher selbst schlafen
        gelegt: ein GitHub-Aussetzer ist keine Antwort des Menschen.
        """
        lage = self._lage(spec, repo)
        schlaeft = self.stand.aufseher.get(self._aufseher_schluessel(repo, spec), {}).get("grund") == "mensch"
        noetig = lage.zustand == "arbeit" or (lage.zustand == "unklar" and not schlaeft)
        if not noetig:
            log.info("spec %s: kein Aufseher-Start — %s (%s)", spec, lage.zustand, lage.grund)
        return noetig

    def _aufseher_abbauen(self, spec: str, repo: Path, fenster: list[Fenster]) -> set[str]:
        """Stille ``wache``-/``leitstand``-Fenster bei ``mensch``/``zu`` schließen; Namen der geschlossenen.

        Billige Prüfungen zuerst: GitHub wird nur gefragt, wenn alles still ist. Die Gesprächs-ID in
        ``.to-spawn/sessions/`` bleibt liegen, damit ``--resume`` später geht.
        """
        still: list[tuple[Fenster, str, str]] = []
        for f in fenster:
            if not (f.ist_wache or f.ist_leitstand):
                continue
            schluessel = f"{f.sitzung}/{f.name}"
            text, hash_text = self._pane_lesen(f.ziel)
            info = self.session(f)
            arbeitend = arbeitet_echt(text, info.status if info else None)
            e = self.eintrag(schluessel, hash_text, seit_hinweis=self._seit_hinweis(f, repo, info, arbeitend))
            if self._spec_fenster_still(f, info, arbeitend, (self.jetzt - e["seit"]) / 60):
                still.append((f, schluessel, e["hash"]))
            elif f.ist_wache:
                return set()
        if not still or not self._bau_ruht(fenster):
            return set()
        lage = self._lage(spec, repo)
        if lage.zustand not in ("mensch", "zu"):
            return set()
        return {
            f.name
            for f, schluessel, hash_start in still
            if self._spec_fenster_schliessen(
                f,
                repo,
                schluessel,
                hash_start,
                f"{lage.zustand}: {lage.grund}",
                wecken=lage.zustand == "mensch",
                nur_log=True,
            )
        }

    def _aufseher_ohne_sitzung(self, sitzungen: list[tuple[str, str]]) -> None:
        """Specs ohne tmux-Sitzung nachsehen: wecken, Waisen beenden, Cron-Zeile entfernen.

        Greift rechnerweit ein (Prozesse, Crontab, Standard-tmux). Ein Lauf auf eigenem
        tmux-Socket sieht die echten Fenster nicht und lässt darum alles stehen.
        """
        if self.e.tmux_socket:
            return
        namen = {name for name, _ in sitzungen}
        self._obhut_pflegen({spec for _, spec in sitzungen})
        waisen = self._aufseher_waisen()
        cron = self._cron_klone()
        obhut = {(Path(v["repo"]), v["spec"]) for v in self.stand.aufseher.values()}
        belegt = {spec for _, spec in sitzungen}
        kandidaten = sorted({k for k in obhut if k[1] not in belegt} | set(waisen) | cron)
        if not kandidaten:
            return
        start = self.stand.umlauf % len(kandidaten)
        auswahl_jetzt = (kandidaten[start:] + kandidaten[:start])[:LAGE_JE_LAUF]
        self.stand.umlauf = start + len(auswahl_jetzt)
        for repo, spec in auswahl_jetzt:
            lage = self._lage(spec, repo)
            log.info("spec %s (%s): %s — %s", spec, repo, lage.zustand, lage.grund)
            pids = waisen.get((repo, spec), [])
            if lage.zustand in ("mensch", "zu"):
                beendet = bool(pids) and self._waisen_beenden(repo, spec, pids)
                if beendet and lage.zustand == "mensch" and not self.e.trocken:
                    self._aufseher_merken(repo, spec, "mensch")
            if lage.zustand == "zu":
                if (repo, spec) in cron:
                    self._cron_zeile_entfernen(spec)
                if spec not in belegt and not self.e.trocken:
                    self.stand.aufseher.pop(self._aufseher_schluessel(repo, spec), None)
            elif lage.zustand == "arbeit" and (repo, spec) in obhut and not pids:
                self._aufseher_wecken(repo, spec, namen)

    def _obhut_pflegen(self, mit_sitzung: set[str]) -> None:
        """Bewusst abgestellte Aufseher vergessen: Sitzung weg, ohne Neustart und nicht durch uns."""
        boot = _boot_kennung()
        weg = [
            k
            for k, v in self.stand.aufseher.items()
            if v["spec"] not in mit_sitzung
            and (not Path(v["repo"]).is_dir() or (v["grund"] == "lief" and v["boot"] == boot))
        ]
        if weg and self._pane_pids() is not None:  # tmux gestört: „keine Sitzung“ beweist nichts
            for k in weg:
                log.info("Aufseher %s: nicht mehr da und nicht vom Aufpasser geschlossen — bleibt aus", k)
                del self.stand.aufseher[k]

    def _pane_pids(self) -> list[int] | None:
        """Prozess je tmux-Pane; ``[]`` = kein tmux-Server, ``None`` = tmux nicht lesbar."""
        try:
            return [int(z) for z in self.tmux("list-panes", "-a", "-F", "#{pane_pid}").split()]
        except ValueError:
            return None
        except RuntimeError as fehler:
            if "no server running" in str(fehler) or "error connecting to" in str(fehler):
                return []
            log.warning("tmux-Panes nicht lesbar: %s", fehler)
            return None

    @staticmethod
    def _aufseher_prozess(pid: int) -> tuple[Path, str] | None:
        """(Repo, Spec) eines Aufseher-Prozesses — nur wenn Befehlszeile, Arbeitsordner und Sessions-Datei passen."""
        spec = aufseher_aus_argv(_argv(pid))
        repo = _prozess_cwd(pid) if spec else None
        if spec is None or repo is None or not (repo / config.KONFIG_PFAD).is_file():
            return None
        return (repo, spec) if sessions_datei.lesen(repo, f"wache-{spec}") else None

    def _aufseher_waisen(self) -> dict[tuple[Path, str], list[int]]:
        """Aufseher-Prozesse, die in keinem tmux-Fenster hängen, je (Repo, Spec)."""
        if sys.platform == "win32":  # dort laufen Aufseher immer ohne tmux (pc_aufseher_pruefen)
            return {}
        try:
            pids = [pid for pid, _ in prozessbaum.passende(r"wache\.py", zeitgrenze=30)]
        except prozessbaum.ProzesslisteFehler as fehler:
            log.warning("Aufseher ohne Fenster: Prozessliste nicht lesbar: %s", fehler)
            return {}
        panes = self._pane_pids() if pids else []
        if panes is None:
            return {}
        in_tmux = {pid for pane in panes for pid in prozess_baum(pane)}
        waisen: dict[tuple[Path, str], list[int]] = {}
        for pid in pids:
            if pid in in_tmux:
                continue
            ziel = self._aufseher_prozess(pid)
            if ziel is None:
                log.info("PID %d nennt wache.py, ist aber nicht sicher ein Aufseher — bleibt", pid)
            else:
                waisen.setdefault(ziel, []).append(pid)
        return waisen

    def _waise_still(self, pid: int) -> bool:
        """Ist jede Claude-Session unter ``pid`` seit der Still-Frist idle? Ohne Beleg: nein."""
        frist_s = self.e.fertige_spec_still_min * 60
        claude = [p for p in prozess_baum(pid) if werkzeug.ist_session_pid(p)]
        if not claude:
            alter = self._prozess_alter_s(pid)
            return alter is not None and alter >= frist_s
        for p in claude:
            datei = (self.e.heim or Path.home()) / ".claude" / "sessions" / f"{p}.json"
            try:
                roh = json.loads(datei.read_text(encoding="utf-8"))
                still_s = self.jetzt - datei.stat().st_mtime
            except (OSError, ValueError):
                return False
            if not isinstance(roh, dict) or roh.get("status") != "idle" or still_s < frist_s:
                return False
        return True

    def _waisen_beenden(self, repo: Path, spec: str, pids: list[int]) -> bool:
        """Stille Aufseher ohne Fenster per SIGTERM beenden; True, wenn keiner mehr lebt."""
        alle = True
        for pid in pids:
            if not self._waise_still(pid):
                log.info("spec %s: Aufseher PID %d ohne Fenster arbeitet noch — bleibt", spec, pid)
                alle = False
                continue
            if self._aufseher_prozess(pid) != (repo, spec):  # direkt vorher: PID neu vergeben?
                log.warning("spec %s: PID %d ist nicht mehr dieser Aufseher — bleibt", spec, pid)
                alle = False
                continue
            log.info("spec %s: Aufseher PID %d ohne Fenster beenden", spec, pid)
            if self.e.trocken:
                print(f"[trocken] spec {spec}: Aufseher PID {pid} ohne Fenster beenden")
                continue
            tot = prozessbaum.beenden(
                list(reversed(prozess_baum(pid))),
                ((signal.SIGTERM, 5.0),),
                takt_s=0.1,
                eskalation=lambda _sig, _lebende: None,
            )
            if not tot:
                log.warning("spec %s: Aufseher PID %d lebt nach SIGTERM noch", spec, pid)
                alle = False
        return alle

    @staticmethod
    def _cron_klone() -> set[tuple[Path, str]]:
        """(Repo, Spec) je Taktgeber-Zeile; Zeilen ohne eindeutiges Repo bleiben außen vor."""
        from to_spawn import taktgeber  # spät: taktgeber importiert aufpasser

        klone: set[tuple[Path, str]] = set()
        for spec in taktgeber.cron_specs():
            repo = taktgeber.cron_repo(spec)
            if repo is not None and (repo / config.KONFIG_PFAD).is_file():
                klone.add((repo, str(spec)))
            else:
                log.info("Taktgeber #%s: Repo der Cron-Zeile nicht eindeutig — bleibt", spec)
        return klone

    def _cron_zeile_entfernen(self, spec: str) -> None:
        from to_spawn import taktgeber

        if self.e.trocken:
            print(f"[trocken] spec {spec}: Taktgeber-Cron-Zeile entfernen")
            return
        taktgeber.cron_entfernen(int(spec))

    def _aufseher_wecken(self, repo: Path, spec: str, sitzungsnamen: set[str]) -> None:
        """Aufseher einer Spec ohne Sitzung mit altem Gespräch starten — gleiche Schranken wie jeder Start."""
        from to_spawn import wiederaufnahme  # spät: wiederaufnahme importiert aufpasser

        gemerkt = sessions_datei.lesen(repo, f"wache-{spec}")
        if not gemerkt:
            log.info("spec %s: keine Gesprächs-ID gemerkt — kein Start", spec)
            return
        if session_laeuft_schon(str(gemerkt.get("session_id") or ""), self.e.heim):
            log.info("spec %s: Aufseher-Gespräch läuft schon — kein Start", spec)
            return
        sitzung, fremd = tmux_aufruf.sitzung_aufloesen(repo, spec)
        if fremd or sitzung in sitzungsnamen:
            log.warning("spec %s: kein Start — %s", spec, fremd or f"Sitzung {sitzung} gibt es schon")
            return
        if not self.start_erlaubt(spec, repo, None, sitzung=sitzung):
            return
        konfig = config.lade(repo)
        frei, grund = speicher.platz_frei(konfig, sitzung=sitzung, tmux_socket=self.e.tmux_socket)
        if not frei:
            log.warning("spec %s: Aufseher nicht gestartet — %s", spec, grund)
            return
        if self._starts_in_tick > 0 and not self.e.trocken:
            time.sleep(speicher.staffel_s(konfig))
        gestartet = wiederaufnahme.aufseher_starten(spec, repo, sitzung=sitzung, trocken=self.e.trocken)
        if gestartet and not self.e.trocken:
            self._starts_in_tick += 1
            self.stand.starts.setdefault(self._start_schluessel(spec, None), []).append(self.jetzt)

    def _sperren(self, warten: float = 0.0) -> object | None:
        """Lauf-Sperre ``<zustand>/lock`` (:func:`to_spawn.sperre.halte`).

        ``warten=0.0`` (Standard für Cron): nicht blockierend. Belegt ⇒ None. Sperr-Fehler
        (z. B. ENOLCK) gelten wie vor #94 als belegt: lieber einen Takt auslassen als
        ungesperrt doppelt eingreifen. Sperr-Datei nicht öffenbar ⇒
        :class:`to_spawn.sperre.SperreNichtOeffenbar` (#165).
        """
        if self.e.trocken:
            return object()
        stapel = ExitStack()
        try:
            gehalten = stapel.enter_context(_sperre.halte(self.e.zustand / "lock", warten=warten))
        except _sperre.SperreNichtOeffenbar:
            raise
        except OSError as fehler:
            log.warning("Lauf-Sperre %s nicht nutzbar (%s) — gilt als belegt", self.e.zustand / "lock", fehler)
            gehalten = False
        if not gehalten:
            stapel.close()
            return None
        return stapel

    def lauf(self) -> int:
        try:
            sperre = self._sperren()
        except _sperre.SperreNichtOeffenbar:
            log.exception("Lauf-Sperre nicht öffenbar — Aufpasser endet mit Fehler")
            return 1
        if sperre is None:
            log.info("Aufpasser läuft schon (Sperre belegt) — dieser Lauf endet")
            return 0
        code = 0
        try:
            self._lauf()
        except RuntimeError as fehler:
            # Werkzeug-Störung (z. B. Prozessliste der Deploy-Wache): Lauf endet ohne
            # Eingriff — lieber einmal nichts tun als blind eingreifen.
            log.error("Lauf abgebrochen, nichts angefasst: %s", fehler)
            code = 1
        finally:
            self._stand_schreiben()
            if hasattr(sperre, "close"):
                sperre.close()
        return code

    def _hausmeister_lauf(self) -> None:
        """Einmal je Takt alles Fertige aufräumen (#1369); die Regeln kennt nur der Hausmeister."""
        from to_spawn import hausmeister  # spät: hausmeister importiert aufpasser

        try:
            ergebnisse = hausmeister.aufraeumen_alles(loeschen=not self.e.trocken)
        except Exception:  # Aufräumen darf den Lauf nie aufhalten
            log.exception("Hausmeister-Lauf gescheitert")
            return
        weg = sum(1 for e in ergebnisse if e.art != "bleibt")
        fehler = sum(1 for e in ergebnisse if e.fehler)
        (log.warning if fehler else log.info)(
            "Hausmeister: %d gelöscht, %d bleibt, %d Fehler%s",
            weg,
            len(ergebnisse) - weg - fehler,
            fehler,
            " (trocken)" if self.e.trocken else "",
        )
        # #261: Bleib-Gründe gezählt auch im Aufpasser-Log (eine Format-Stelle im Hausmeister).
        for zeile in hausmeister.bleib_zeilen(ergebnisse):
            log.info("%s", zeile)

    def _wecker_lauf(self) -> None:
        """Sicherheitsnetz für den externen Wecker (#287): stößt fällige Weckaufträge an.

        Fehlt ``auftraege.json``, endet :func:`to_spawn.wecker.durchgang` sofort ohne
        Unterprozesse. Fehler halten den übrigen Aufpasser-Lauf nie auf.
        """
        from to_spawn import wecker  # spät: wecker importiert aufpasser

        try:
            ergebnisse = wecker.durchgang(
                self.e.wecker_zustand,
                tmux_socket=self.e.tmux_socket,
                trocken=self.e.trocken,
                jetzt=self.jetzt,
            )
        except NotImplementedError:
            return
        except Exception:  # Wecker darf den Aufpasser-Lauf nie aufhalten
            log.exception("Externer Wecker gescheitert")
            return
        if ergebnisse:
            geweckt = sum(1 for e in ergebnisse if e.ereignis == "geweckt")
            gescheitert = sum(1 for e in ergebnisse if e.ereignis == "gescheitert")
            (log.warning if gescheitert else log.info)(
                "Wecker: %d geweckt, %d gescheitert, %d gesamt%s",
                geweckt,
                gescheitert,
                len(ergebnisse),
                " (trocken)" if self.e.trocken else "",
            )

    def _auslastung_protokollieren(self, repos: Iterable[Path]) -> None:
        """Schreibt im 15-Minuten-Takt eine ticketfreie Auslastungszeile ins Ereignis-Protokoll (#904)."""
        if self.e.trocken:
            return
        ziele: list[Path] = []
        gesehen_pfade: set[Path] = set()
        kandidaten = list(repos)
        if not kandidaten and self.e.repo is not None:
            kandidaten = [self.e.repo]
        for pfad in kandidaten:
            if pfad.is_dir():
                aufgeloest = pfad.resolve()
                if aufgeloest not in gesehen_pfade:
                    gesehen_pfade.add(aufgeloest)
                    ziele.append(aufgeloest)
        if not ziele:
            return
        try:
            werte = speicher.auslastung_messen()
        except Exception:  # Messung darf den Aufpasser-Lauf nie kippen
            log.warning("Auslastung nicht messbar — Protokollzeile übersprungen.", exc_info=True)
            return
        takt_slot = int(self.jetzt // AUSLASTUNG_TAKT_S)
        zeit_iso = datetime.fromtimestamp(self.jetzt, tz=UTC).isoformat(timespec="seconds")
        idem = f"auslastung:aufpasser:{takt_slot}"
        for repo in ziele:
            try:
                bau_log.auslastung_schreiben(
                    repo,
                    platte_frei_prozent=werte["platte_frei_prozent"],
                    speicher_frei_mib=werte["speicher_frei_mib"],
                    speicher_gesamt_mib=werte["speicher_gesamt_mib"],
                    sessions=werte["sessions"],
                    sessions_gesamt=werte["sessions_gesamt"],
                    wer="aufpasser",
                    grund="15-Minuten-Takt",
                    zeit=zeit_iso,
                    idempotenz_schluessel=idem,
                )
            except (OSError, ValueError, TimeoutError) as fehler:
                log.warning("Auslastungszeile für %s nicht geschrieben: %s", repo, fehler)

    def _deploy_wache(self, repos: Iterable[Path]) -> list[str]:
        """Setzt das Deploy-Muster für diese Repos und liefert die laufenden Deploy-/Gate-Prozesse."""
        self.muster = self.deploy_muster_fuer(repos)
        return self.deploy_laeuft(self.muster)

    def _lauf(self) -> None:
        self._starts_in_tick = 0
        self._lagen = {}
        gesehen: list[tuple[str, str, list[Fenster], Path]] = []
        sitzungen = self.sitzungen()
        for sitzung, spec in sitzungen:
            try:
                fenster = self.fenster(sitzung, spec)
            except RuntimeError as fehler:
                log.error("%s: Fenster nicht lesbar: %s", sitzung, fehler)
                continue
            repo = self.spec_repo_ordner(spec, fenster, self.repo_ordner(fenster))
            if repo is None:
                log.warning("%s: kein Repo-Ordner gefunden — übersprungen", sitzung)
                continue
            gesehen.append((sitzung, spec, fenster, repo))
        deploy = self._deploy_wache({repo for _, _, _, repo in gesehen})
        if deploy:
            log.info("Deploy/Gate läuft (%s): nichts angefasst", "; ".join(deploy[:3]))
            if self.e.trocken:
                print(f"[trocken] Deploy/Gate läuft ({deploy[0]}): nichts angefasst")
            for sitzung, _, fenster, repo in gesehen:
                try:
                    self.hashes_fortschreiben(sitzung, fenster, repo=repo)
                except RuntimeError as fehler:
                    log.error("%s: Fenster nicht lesbar: %s", sitzung, fehler)
            return
        # Entscheidung #262: Die Deploy-Wache läuft immer VOR dem Hausmeister (und dem
        # externen Wecker). Ein laufender Deploy/Prüflauf (oder eine gestörte Deploy-Wache,
        # fail-closed) sperrt damit auch das Aufräumen von Ordnern, Zweigen und
        # Docker-Resten; außerhalb des Aufpassers schützen den Hausmeister weiter seine
        # eigenen Sperren je Ordner (laufender Prozess im Ordner, offenes Ticket, 24 h).
        self._hausmeister_lauf()
        self._wecker_lauf()
        self._auslastung_protokollieren([repo for _, _, _, repo in gesehen])
        # Vor sitzung_pruefen: frisch gestartete oder angestupste Sessions sehen so
        # gleich den neuen Stand samt Hooks; die Deploy/Gate-Sperre oben gilt schon.
        self.klone_nachziehen()
        for sitzung, spec, fenster, repo in gesehen:
            try:
                self.sitzung_pruefen(sitzung, spec, fenster, repo)
            except RuntimeError as fehler:
                log.error("%s: Sitzung übersprungen: %s", sitzung, fehler)
        try:
            self._aufseher_ohne_sitzung(sitzungen)
        except Exception:  # Nachsehen ohne Sitzung darf den Lauf nie kippen
            log.exception("Specs ohne Sitzung: Prüfung gescheitert")
        if (sys.platform == "win32" or pc_fenster.am_pc()) and not gesehen:
            self._pc_fertige_aufraeumen()
            self._pc_aufseher_pruefen()

    def _pc_fertige_aufraeumen(self) -> None:
        """Windows-PC ohne tmux (#997): laufende ``bau.py``-/``agy``-/Tab-Prozesse geschlossener Tickets abräumen."""
        try:
            ergebnisse = pc_fertige_aufraeumen(self.e.repo, trocken=self.e.trocken)
        except Exception:  # Aufräumen darf den Aufpasser-Lauf nie kippen
            log.exception("PC-Aufräumen fertiger Bau-Sessions gescheitert")
            return
        for erg in ergebnisse:
            log.info(
                "PC-Aufräumen #%d (%s): %s (%d Prozesse%s)",
                erg.ticket,
                erg.grund,
                "beendet" if erg.erfolg else "fehlgeschlagen",
                len(erg.beendete_pids),
                ", trocken" if erg.trocken else "",
            )

    def _pc_aufseher_pruefen(self) -> None:
        """Windows-PC ohne tmux (#999): toten/hängenden Aufseher aktiver Specs im ``wt``-Tab neu starten."""

        def _pc_start_schluessel(spec: int, ziel_repo: Path | None = None) -> str:
            basis = self._start_schluessel(str(spec), None)
            if ziel_repo is None:
                return basis
            return f"{prozessbaum.pfad_schluessel(ziel_repo)}::{basis}"

        def darf_starten(spec: int, ziel_repo: Path | None = None) -> bool:
            schluessel = _pc_start_schluessel(spec, ziel_repo)
            starts = [t for t in self.stand.starts.get(schluessel, []) if self.jetzt - t < START_FENSTER_S]
            return len(starts) < START_MAX

        def start_merken(spec: int, ziel_repo: Path | None = None) -> None:
            if not self.e.trocken:
                schluessel = _pc_start_schluessel(spec, ziel_repo)
                self.stand.starts.setdefault(schluessel, []).append(self.jetzt)

        try:
            ergebnisse = pc_aufseher_pruefen(
                self.e.repo,
                hang_min=self.e.hang_min,
                jetzt=self.jetzt,
                heim=self.e.heim,
                trocken=self.e.trocken,
                start_pruefen=darf_starten,
                start_merken=start_merken,
            )
        except Exception:  # PC-Aufseher-Prüfung darf den Aufpasser-Lauf nie kippen
            log.exception("PC-Aufseher-Prüfung gescheitert")
            return
        for erg in ergebnisse:
            (log.warning if erg.aktion == "fehler" else log.info)(
                "PC-Aufseher #%d (%s): %s — %s%s",
                erg.spec,
                erg.repo,
                erg.aktion,
                erg.grund,
                " (trocken)" if erg.trocken else "",
            )


# --- PC-Aufräumfunktion ohne tmux (Windows + Linux, #997) ----------------------

#: Kurze Ruhefrist (s) für das letzte Schreiben im ``agy``-Transkript vor dem PC-Aufräumen (#997).
PC_FERTIG_RUHE_S = 15.0


@dataclass(frozen=True)
class PcAufraeumErgebnis:
    """Ergebnis der gezielten Aufräumung einer Bau-Session ohne tmux (#997)."""

    ticket: int
    grund: str
    beendete_pids: tuple[int, ...]
    erfolg: bool
    trocken: bool = False


def _pc_ticket_fertig(
    ticket: int,
    repo: Path | None,
    stand: Mapping[str, Any] | None,
) -> str | None:
    """Prüft fail-closed, ob ``ticket`` abgeschlossen ist und seine PC-Session enden darf (#997).

    Gleiche Regeln wie ``hooks.fertig_pruefen_und_melden``:
    - ``stand is None`` oder ``offen`` ⇒ ``None`` (nie auf Verdacht beenden).
    - ``endgueltig_zu`` (geschlossen/verworfen) ohne laufenden ``warten``-Job ⇒ Wortlaut.
    - ``fertig_gebaut`` laut ``ticket_zustand`` mit bekanntem ``repo``: nur ohne offene
      Briefkasten-Frage, ohne Checkpoint-Label, ohne laufenden ``warten``-Job und bei
      ``wiederanlauf.feststellen(...).art == "nichts"``.
    """
    if stand is None:
        return None
    from to_spawn import hooks

    if ticket_zustand.endgueltig_zu(stand):
        if repo is not None and hooks._warten_laeuft(repo, str(ticket)):
            return None
        return ticket_zustand.wortlaut(stand)
    if repo is not None and ticket_zustand.fertig_gebaut(stand):
        try:
            if briefkasten.offene([str(ticket)], hauptbaum=repo):
                return None
        except (OSError, ValueError, RuntimeError) as fehler:
            log.warning("#%d: Briefkasten nicht lesbar (%s) — Session bleibt offen", ticket, fehler)
            return None
        try:
            konfig = config.lade(repo)
        except (OSError, ValueError) as fehler:
            log.warning("#%d: Konfig nicht lesbar (%s) — Session bleibt offen", ticket, fehler)
            return None
        if manifest.checkpoint_label(konfig) in ticket_zustand.label_namen(stand):
            return None
        if hooks._warten_laeuft(repo, str(ticket)):
            return None
        from to_spawn import wiederanlauf

        lage = wiederanlauf.feststellen(ticket, repo, daten=stand)
        if lage is None or lage.art != "nichts":
            return None
        return ticket_zustand.wortlaut(stand)
    return None


def _pc_gruppe_aktiv(
    gruppe: prozessbaum.TicketProzessGruppe,
    repo: Path | None,
    ruhe_s: float,
) -> bool:
    """Prüft lokal, ob eine Session-Gruppe noch aktiv schreibt (Claude ``busy`` oder frisches ``agy``-Transkript)."""
    sessions_ordner = config.heim_ordner() / ".claude" / "sessions"
    proc_pfad = Path("/proc") if sys.platform != "win32" else None
    for pid in gruppe.alle_pids:
        info = speicher.session_json_lesen(pid, sessions_ordner, proc_pfad)
        if info is not None and info.get("status") == "busy":
            return True
    if repo is not None and ruhe_s > 0:
        wt = Path(config.worktree_pfad(gruppe.ticket, repo)).expanduser()
        kandidaten = [p for p in (wt, repo) if p.is_dir()]
        for ordner in kandidaten:
            cid = werkzeug.agy_gespraech_fuer_ordner(ordner)
            if not cid:
                continue
            transkript = werkzeug.agy_transkript_pfad(cid)
            try:
                if transkript.is_file() and (time.time() - transkript.stat().st_mtime) < ruhe_s:
                    return True
            except OSError:
                continue
    return False


def pc_fertige_aufraeumen(
    repo: Path | None = None,
    *,
    tickets: Iterable[int] | None = None,
    prozesse: Mapping[int, tuple[int, str, int]] | None = None,
    stand_lesen: Callable[[int], Mapping[str, Any] | None] | None = None,
    beenden: Callable[[int, Sequence[int]], bool] | None = None,
    aktiv_pruefen: Callable[[prozessbaum.TicketProzessGruppe], bool] | None = None,
    ruhe_s: float = PC_FERTIG_RUHE_S,
    trocken: bool = False,
) -> list[PcAufraeumErgebnis]:
    """Räumt laufende ``bau.py``-/``agy``-/``claude``-/Tab-Prozesse abgeschlossener Tickets ohne tmux auf (#997).

    Funktioniert auf Linux und Windows ohne tmux:
    - Ermittelt je Ticket über :func:`to_spawn.prozessbaum.ticket_bau_prozesse` gezielt die
      eigenen ``bau.py``-, Session- und exklusiven Tab-Shell-Prozesse (fremde Tickets, geteilte
      Shells, Aufseher, Leitstand und eigene Vorfahren bleiben unangetastet).
    - Prüft je Ticket fail-closed über :func:`_pc_ticket_fertig` (``ticket_zustand.lesen`` oder
      ``stand_lesen``) und lokale Ruhe (:func:`_pc_gruppe_aktiv`).
    - Beendet ausschließlich Prozessbäume nachweislich geschlossener/erledigter Tickets sauber
      über :func:`to_spawn.prozessbaum.baum_beenden` (oder den übergebenen ``beenden``-Rückruf).
    """
    echt = prozesse is None
    liste = prozesse if prozesse is not None else prozessbaum.prozesse()
    if not liste:
        return []
    eigene = prozessbaum.eigene_pids()
    ziel_repos = [repo] if repo is not None else pc_kandidaten_repos(None)
    if not ziel_repos:
        return []
    ticket_auswahl = tuple(int(t) for t in tickets) if tickets is not None else None
    unbekannt_zulassen = len(ziel_repos) <= 1

    ergebnisse: list[PcAufraeumErgebnis] = []
    erledigte_wurzeln: set[int] = set()
    for ziel_repo in ziel_repos:
        gruppen = prozessbaum.ticket_bau_prozesse(
            liste,
            tickets=ticket_auswahl,
            ausschliessen=eigene,
            repo=ziel_repo,
            echte_prozesse=echt,
            unbekannt_zulassen=unbekannt_zulassen,
        )
        if not gruppen:
            continue

        for ticket, gruppe in sorted(gruppen.items()):
            offene_wurzeln = tuple(w for w in gruppe.wurzeln if w not in erledigte_wurzeln)
            if not offene_wurzeln:
                continue
            stand = stand_lesen(ticket) if stand_lesen is not None else ticket_zustand.lesen(ticket, ziel_repo)
            grund = _pc_ticket_fertig(ticket, ziel_repo, stand)
            if grund is None:
                continue
            ist_aktiv = (
                aktiv_pruefen(gruppe) if aktiv_pruefen is not None else _pc_gruppe_aktiv(gruppe, ziel_repo, ruhe_s)
            )
            if ist_aktiv:
                log.info("PC-Aufräumen #%d (%s): Session noch aktiv — verschoben", ticket, grund)
                continue
            if trocken:
                log.info("[trocken] PC-Aufräumen #%d (%s): würde PIDs %s beenden", ticket, grund, gruppe.alle_pids)
                erledigte_wurzeln.update(offene_wurzeln)
                ergebnisse.append(PcAufraeumErgebnis(ticket, grund, gruppe.alle_pids, True, trocken=True))
                continue
            ok = True
            for wurzel in offene_wurzeln:
                if beenden is not None:
                    ok = bool(beenden(wurzel, gruppe.alle_pids)) and ok
                else:
                    kinder_rest = [p for p in gruppe.alle_pids if p != wurzel]
                    ok = prozessbaum.baum_beenden(wurzel, frist_s=5.0, hart_s=2.0, bekannte_kinder=kinder_rest) and ok
                erledigte_wurzeln.add(wurzel)
            log.info(
                "PC-Aufräumen #%d (%s): %s (Wurzeln=%s, PIDs=%s)",
                ticket,
                grund,
                "beendet" if ok else "unvollständig",
                offene_wurzeln,
                gruppe.alle_pids,
            )
            ergebnisse.append(PcAufraeumErgebnis(ticket, grund, gruppe.alle_pids, ok, trocken=False))
    return ergebnisse


# --- PC-Aufseher-Prüfung ohne tmux (Windows-PC, #999) ---------------------------

_WACHE_SKRIPT_SPEC_RE = re.compile(
    r"(?:^|[\s\"'/\\])wache\.py[\"']?\s+(?:--repo(?:=(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+)|\s+(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+))\s+)?(\d+)(?:[\s\"']|$)",
    re.IGNORECASE,
)
_WACHE_NICHT_LAUF_RE = re.compile(r"(?:^|\s)--(?:dry-run|print-prompt|abloesen)(?:[\s=]|$)", re.IGNORECASE)
_WACHE_TAB_RE = re.compile(
    r"(?:wache\.py[\"']?|(?:^|[\s\"'])wache)\s+(?:--repo(?:=(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+)|\s+(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+))\s+)?(\d+)(?:[\s\"']|$)",
    re.IGNORECASE,
)
_FILETIME_SCHWELLE_1970 = 116444736000000000


@dataclass(frozen=True)
class PcAufseherErgebnis:
    """Ergebnis der Windows-PC-Aufpasser-Prüfung für den Aufseher einer Spec (#999)."""

    repo: Path
    spec: int
    aktion: str
    grund: str
    resume: str = ""
    beendete_pids: tuple[int, ...] = ()
    trocken: bool = False


def pc_wache_spec_aus_zeile(zeile: str) -> int | None:
    """Spec-Nummer aus einer laufenden ``wache.py <S>``-Kommandozeile; sonst ``None`` (#999)."""
    if not zeile or not zeile.strip() or prozessbaum.ist_wrapper_zeile(zeile) or _WACHE_NICHT_LAUF_RE.search(zeile):
        return None
    erstes = prozessbaum.erstes_befehlswort(zeile)
    if prozessbaum.programm_name(erstes, windows=True) in prozessbaum.SHELL_WRAPPER_NAMEN:
        return None
    if not prozessbaum.ist_direktes_skript_ziel(zeile, "wache.py", windows=True):
        return None
    treffer = _WACHE_SKRIPT_SPEC_RE.search(zeile)
    return int(treffer.group(1)) if treffer else None


def pc_wache_pids(
    prozesse: Mapping[int, tuple[int, str, int]],
    spec: int | str,
    *,
    repo: Path | None = None,
    echte_prozesse: bool = False,
    unbekannt_zulassen: bool = True,
) -> tuple[int, ...]:
    """Laufende ``wache.py <spec>``-PIDs aus einer Prozessliste (ohne Shell-Wrapper, #999).

    Ist ``repo`` gesetzt, werden Prozesse mit erkanntem Fremd-Repo strikt ausgeschlossen.
    """
    ziel = int(spec)
    treffer: list[int] = []
    for pid, (_eltern, zeile, _start) in prozesse.items():
        if pc_wache_spec_aus_zeile(zeile) != ziel:
            continue
        if repo is not None and not prozessbaum.passt_zu_ziel_repo(
            prozessbaum.prozess_repo(pid, prozesse, echte_prozesse=echte_prozesse),
            repo,
            unbekannt_zulassen=unbekannt_zulassen,
        ):
            continue
        treffer.append(pid)
    return tuple(sorted(treffer))


def _pc_wache_tab_spec_aus_zeile(zeile: str) -> int | None:
    if not zeile or not zeile.strip():
        return None
    erstes = prozessbaum.erstes_befehlswort(zeile)
    if prozessbaum.programm_name(erstes, windows=True) not in prozessbaum.TAB_SHELL_NAMEN:
        return None
    treffer = _WACHE_TAB_RE.search(zeile)
    return int(treffer.group(1)) if treffer else None


def _pc_kinder_karte(prozesse: Mapping[int, tuple[int, str, int]]) -> dict[int, list[int]]:
    kinder: dict[int, list[int]] = {}
    for pid, (eltern, _zeile, start) in prozesse.items():
        if pid == eltern or eltern not in prozesse:
            continue
        eltern_start = prozesse[eltern][2]
        if start and eltern_start and eltern_start > start:
            continue
        kinder.setdefault(eltern, []).append(pid)
    return kinder


def _pc_wache_teilbaum(
    prozesse: Mapping[int, tuple[int, str, int]],
    wache_pids: Sequence[int],
    spec: int,
    ausschliessen: set[int],
    *,
    repo: Path | None = None,
    echte_prozesse: bool = False,
    unbekannt_zulassen: bool = True,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Liefert ``(wurzeln, alle_pids)`` eines laufenden ``wache.py <spec>``-Baums samt exklusivem Tab-``pwsh``."""
    kinder = _pc_kinder_karte(prozesse)
    wache_menge = {p for p in wache_pids if p not in ausschliessen}

    def _ist_beiwerk(k_pid: int) -> bool:
        zeile = prozesse.get(k_pid, (0, "", 0))[1].lower()
        return any(b in zeile for b in prozessbaum.TAB_BEIWERK)

    aussen: list[int] = []
    for w_pid in sorted(wache_menge):
        hat_wache_vorfahr = False
        aktuell = w_pid
        besucht = {w_pid}
        while aktuell in prozesse:
            eltern = prozesse[aktuell][0]
            if eltern in besucht or eltern not in prozesse:
                break
            besucht.add(eltern)
            if eltern in wache_menge:
                hat_wache_vorfahr = True
                break
            aktuell = eltern
        if not hat_wache_vorfahr:
            aussen.append(w_pid)

    wurzeln: list[int] = []
    for w_pid in aussen:
        eltern = prozesse[w_pid][0]
        if (
            eltern in prozesse
            and eltern not in ausschliessen
            and w_pid in kinder.get(eltern, [])
            and _pc_wache_tab_spec_aus_zeile(prozesse[eltern][1]) == spec
            and (
                repo is None
                or prozessbaum.passt_zu_ziel_repo(
                    prozessbaum.prozess_repo(eltern, prozesse, echte_prozesse=echte_prozesse),
                    repo,
                    unbekannt_zulassen=unbekannt_zulassen,
                )
            )
        ):
            neben = [k for k in kinder.get(eltern, []) if k != w_pid and not _ist_beiwerk(k)]
            if not neben:
                if eltern not in wurzeln:
                    wurzeln.append(eltern)
                continue
        if w_pid not in wurzeln:
            wurzeln.append(w_pid)

    alle: list[int] = []
    gesehen: set[int] = set()
    for wurzel in wurzeln:
        offen = [wurzel]
        while offen:
            aktuell = offen.pop(0)
            if aktuell in gesehen or aktuell in ausschliessen:
                continue
            gesehen.add(aktuell)
            alle.append(aktuell)
            offen.extend(sorted(kinder.get(aktuell, [])))
    return tuple(wurzeln), tuple(alle)


def _pc_unix_startzeit(roh_start: int) -> float | None:
    """Konvertiert eine Windows-FILETIME (nach 1970) in Unix-Sekunden; sonst ``None``."""
    if roh_start > _FILETIME_SCHWELLE_1970:
        return pc_fenster._unix(roh_start)
    return None


def _pc_wache_haengt(
    repo: Path,
    spec: int,
    wache_pids: Sequence[int],
    prozesse: Mapping[int, tuple[int, str, int]],
    *,
    jetzt: float,
    hang_min: float,
    heim: Path,
) -> tuple[bool, str]:
    """Prüft ohne tmux fail-closed, ob ein laufender ``wache.py <spec>`` seit ≥ ``hang_min`` hängt (#999)."""
    grenze_min = max(float(hang_min), float(HANG_MIN_UNTERGRENZE))
    grenze_s = grenze_min * 60.0
    kinder = _pc_kinder_karte(prozesse)

    def _nachkommen(pid: int) -> list[int]:
        raus: list[int] = []
        offen = list(kinder.get(pid, []))
        gesehen: set[int] = set()
        while offen:
            k = offen.pop(0)
            if k in gesehen:
                continue
            gesehen.add(k)
            raus.append(k)
            offen.extend(kinder.get(k, []))
        return raus

    # 1) Läuft ein aktiver Claude-/Werkzeug-Prozess im Baum → nie als hängend werten
    sessions_ordner = heim / ".claude" / "sessions"
    proc_pfad = Path("/proc") if sys.platform != "win32" else None
    for w_pid in wache_pids:
        start_w = _pc_unix_startzeit(prozesse.get(w_pid, (0, "", 0))[2])
        if start_w is not None and (jetzt - start_w) < grenze_s:
            return False, ""
        for kind in _nachkommen(w_pid):
            info = speicher.session_json_lesen(kind, sessions_ordner, proc_pfad)
            if info is not None and info.get("status") == "busy":
                return False, ""
            zeile = prozesse.get(kind, (0, "", 0))[1]
            if werkzeug.ist_session_zeile(zeile, windows=True):
                start_s = _pc_unix_startzeit(prozesse.get(kind, (0, "", 0))[2])
                if start_s is not None and (jetzt - start_s) < grenze_s:
                    return False, ""
                if start_s is not None and any(
                    (t := _pc_unix_startzeit(prozesse.get(enkel, (0, "", 0))[2])) is not None
                    and (t - start_s) >= pc_fenster.WERKZEUG_NACH_S
                    for enkel in _nachkommen(kind)
                ):
                    return False, ""

    # 2) Aktivitäts-Zeitstempel aus Transkript, wache_<S>.log und stand-<S>.jsonl sammeln
    zeiten: list[float] = []
    kandidaten_dateien: list[Path] = [
        repo / ".to-spawn" / f"wache_{spec}.log",
        heim / ".local" / "state" / "to-spawn" / "aufseher" / f"stand-{spec}.jsonl",
    ]
    gemerkt = sessions_datei.lesen(repo, f"wache-{spec}")
    if gemerkt and gemerkt.get("session_id"):
        sid = str(gemerkt["session_id"])
        cwd = Path(str(gemerkt.get("cwd") or repo))
        if not cwd.is_dir():
            cwd = repo
        ordner = transkript_ordner(cwd, heim)
        kandidaten_dateien.append(ordner / f"{sid}.jsonl")
        sub_ordner = ordner / sid / "subagents"
        if sub_ordner.is_dir():
            kandidaten_dateien.extend(sub_ordner.glob("*.jsonl"))

    for datei in kandidaten_dateien:
        try:
            zeiten.append(datei.stat().st_mtime)
        except OSError:
            continue

    if not zeiten:
        return False, ""
    still_s = max(0.0, jetzt - max(zeiten))
    if still_s >= grenze_s:
        return True, f"seit {int(still_s // 60)} min still (≥ {int(grenze_min)} min)"
    return False, ""


def pc_kandidaten_repos(repo: Path | None = None) -> list[Path]:
    """Repos, die der Windows-PC-Aufpasser prüft: explizites ``repo`` oder alle aus ``config.maschine()``."""
    if repo is not None:
        aufgeloest = repo.resolve()
        return [aufgeloest] if aufgeloest.is_dir() else []
    repos: list[Path] = []
    gesehen: set[Path] = set()
    for eintrag in config.maschine().get("repos", []):
        roh = str(eintrag.get("pfad") or "").strip()
        if not roh:
            continue
        pfad = Path(roh).expanduser()
        if not pfad.is_dir():
            continue
        echt = pfad.resolve()
        if echt not in gesehen:
            gesehen.add(echt)
            repos.append(echt)
    return repos


#: Maximales Alter einer lokalen ``.to-spawn``-Spurdatei (ohne laufende Prozesse),
#: bis der PC-Aufpasser sie noch als aktive Spec wertet (verhindert Zombie-Specs aus alten Läufen).
PC_AKTIV_MAX_ALTER_S: float = 24 * 60 * 60


def _pc_spuren_frisch(dateien: Sequence[Path], jetzt: float, max_alter_s: float | None) -> bool:
    """``True``, wenn mindestens eine vorhandene Datei lesbar und höchstens ``max_alter_s`` alt ist."""
    for datei in dateien:
        try:
            if datei.is_dir():
                continue
            mtime = datei.stat().st_mtime
        except OSError:
            continue
        if max_alter_s is None or (jetzt - mtime) <= max_alter_s:
            return True
    return False


def _pc_wache_transkript_pfad(repo: Path, spec: int, heim: Path | None) -> Path | None:
    """Eindeutiger Transkript-Pfad aus ``.to-spawn/sessions/wache-<spec>.json``, falls vorhanden."""
    if heim is None:
        return None
    daten = sessions_datei.lesen(repo, f"wache-{spec}")
    if not daten:
        return None
    sid = str(daten["session_id"])
    cwd = Path(str(daten.get("cwd") or repo))
    if not cwd.is_dir():
        cwd = repo
    return transkript_ordner(cwd, heim) / f"{sid}.jsonl"


def pc_aktive_specs(
    repo: Path,
    *,
    prozesse: Mapping[int, tuple[int, str, int]] | None = None,
    echte_prozesse: bool = False,
    unbekannt_zulassen: bool = True,
    jetzt: float | None = None,
    max_alter_s: float | None = PC_AKTIV_MAX_ALTER_S,
    heim: Path | None = None,
) -> list[int]:
    """Aktive Specs eines Repos am Windows-PC ohne tmux (frische Spurdateien oder laufende ``bau.py``/``wache.py``).

    Historische ``.to-spawn``-Dateileichen älter als ``max_alter_s`` (Vorgabe: 24 h) ohne laufende
    Prozesse werden ignoriert, damit längst beendete oder vergessene Specs nicht als Zombies
    wiederbelebt werden. Ein eindeutig zugeordnetes Aufseher-Transkript (über ``wache-<S>.json``)
    verlängert die Frische bei lang laufenden Aufsehern. Laufende ``bau.py``- und ``wache.py``-Prozesse
    desselben Repos zählen altersunabhängig.
    """
    jetzt_zeit = time.time() if jetzt is None else float(jetzt)
    kandidaten: set[int] = set()
    spuren_je_spec: dict[int, list[Path]] = {}
    lokal = repo / ".to-spawn"
    if lokal.is_dir():
        for muster, praefix in (
            ("wache_*.log", "wache_"),
            ("auswahl-*.json", "auswahl-"),
        ):
            for datei in lokal.glob(muster):
                stamm = datei.stem.removeprefix(praefix)
                if stamm.isascii() and stamm.isdigit():
                    spuren_je_spec.setdefault(int(stamm), []).append(datei)
        sitzungen_dir = lokal / "sessions"
        if sitzungen_dir.is_dir():
            for datei in sitzungen_dir.glob("wache-*.json"):
                stamm = datei.stem.removeprefix("wache-")
                if stamm.isascii() and stamm.isdigit():
                    spuren_je_spec.setdefault(int(stamm), []).append(datei)

    for spec_nr, dateien in spuren_je_spec.items():
        pruef_dateien = list(dateien)
        tr_pfad = _pc_wache_transkript_pfad(repo, spec_nr, heim)
        if tr_pfad is not None:
            pruef_dateien.append(tr_pfad)
        if _pc_spuren_frisch(pruef_dateien, jetzt_zeit, max_alter_s):
            kandidaten.add(spec_nr)

    if prozesse:
        for pid, (_eltern, zeile, _start) in prozesse.items():
            wache_spec = pc_wache_spec_aus_zeile(zeile)
            if wache_spec is None:
                continue
            if prozessbaum.passt_zu_ziel_repo(
                prozessbaum.prozess_repo(pid, prozesse, echte_prozesse=echte_prozesse),
                repo,
                unbekannt_zulassen=unbekannt_zulassen,
            ):
                kandidaten.add(wache_spec)

        laufende_tickets = set(
            prozessbaum.ticket_bau_prozesse(
                prozesse,
                repo=repo,
                echte_prozesse=echte_prozesse,
                unbekannt_zulassen=unbekannt_zulassen,
            )
        )
        if laufende_tickets:
            for spec_str in manifest.alle_manifeste(repo):
                if not (spec_str.isascii() and spec_str.isdigit()):
                    continue
                if laufende_tickets.intersection(manifest.ticket_nummern(repo, spec_str)):
                    kandidaten.add(int(spec_str))
    return sorted(kandidaten)


def _pc_offene_tickets(spec: int, repo: Path, gh_repo: str) -> dict[int, dict[str, Any]] | None:
    """Offene Unter-Tickets einer offenen Spec (Sub-Issues + Manifest-Tickets); unlesbar → ``None`` (fail-closed).

    Prüft zuerst das Spec-Issue ``#<spec>`` selbst über ``gh_repo``: ist die Spec bereits geschlossen,
    wird ``{}`` zurückgegeben, damit vergessene oder alte Unter-Tickets keine Zombie-Aufseher wecken.
    """
    if not gh_repo:
        return None
    spec_daten = ticket_zustand.lesen(spec, repo, gh_repo=gh_repo)
    if spec_daten is None:
        return None
    if ticket_zustand.endgueltig_zu(spec_daten):
        log.info("PC-Aufseher #%d (%s): Spec ist geschlossen — kein Neustart", spec, repo)
        return {}
    liste = capo.kinder(gh_repo, spec)
    if liste is None:
        return None
    bekannt: set[int] = set()
    offen: dict[int, dict[str, Any]] = {}
    for eintrag in liste:
        try:
            nr = int(eintrag["number"])
        except (KeyError, TypeError, ValueError):
            continue
        bekannt.add(nr)
        if not ticket_zustand.endgueltig_zu(eintrag):
            offen[nr] = dict(eintrag)
    for nummer in manifest.ticket_nummern(repo, spec):
        if nummer in bekannt:
            continue
        daten = ticket_zustand.lesen(nummer, repo, gh_repo=gh_repo)
        if daten is None:
            continue
        if not ticket_zustand.endgueltig_zu(daten):
            offen[nummer] = {"number": nummer, **daten}
    return offen


def _pc_sperre_belegt(sperr_pfad: Path) -> bool:
    with _sperre.halte(sperr_pfad) as frei:
        return not frei


def _pc_wache_resume_id(repo: Path, spec: int, heim: Path) -> tuple[str | None, bool]:
    """``(session_id | None, laeuft_schon)`` aus ``.to-spawn/sessions/wache-<S>.json`` + Transkript-Prüfung."""
    daten = sessions_datei.lesen(repo, f"wache-{spec}")
    if not daten:
        return None, False
    sid = str(daten["session_id"])
    if session_laeuft_schon(sid, heim) is not None:
        return None, True
    cwd = Path(str(daten.get("cwd") or repo))
    if not cwd.is_dir():
        cwd = repo
    transkript = transkript_ordner(cwd, heim) / f"{sid}.jsonl"
    if not transkript.is_file():
        return None, False
    return sid, False


def _pc_wache_python(repo: Path, python: str | None = None) -> str:
    """Konsolen-Python für einen sichtbaren ``wache <S>``-Tab (nie ``pythonw.exe``, #999)."""
    if python:
        kandidat = Path(python)
        if kandidat.name.lower() == "pythonw.exe":
            konsole_py = kandidat.with_name("python.exe")
            return str(konsole_py) if konsole_py.is_file() else "python"
        return python
    venv = repo / ".venv" / "Scripts" / "python.exe"
    if venv.is_file():
        return str(venv)
    return "python"


def pc_wache_wt_befehl(
    repo: Path,
    spec: int | str,
    *,
    resume: str | None = None,
    python: str | None = None,
) -> list[str]:
    """argv für einen Windows-Terminal-Tab ``wache <S>`` ohne tmux (#999).

    Kein ``;`` im ``-Command``-Text (``wt`` trennt Tabs an ``;``). Bei Exit 0 schließt der
    Tab von selbst; bei Fehler ≠ 0 hält ``-NoExit`` ihn offen (wie ``spawn.wt_tab_befehl``).
    """
    repo_wache = repo / "scripts" / "wache.py"
    skript = repo_wache if repo_wache.is_file() else (config.skill_ordner() / "skripte" / "wache.py")
    skript_q = str(skript).replace("'", "''")
    repo_q = str(repo).replace("'", "''")
    py = _pc_wache_python(repo, python)
    py_teil = f"& '{py.replace(chr(39), chr(39) * 2)}'" if py != "python" else "python"
    innen = f"{py_teil} '{skript_q}' {int(spec)} --repo '{repo_q}'"
    if resume:
        sauber = resume.replace(";", "").replace("'", "''").strip()
        if sauber:
            innen += f" --resume '{sauber}'"
    innen += " && & { if ($LASTEXITCODE -eq 0) { exit 0 } }"
    vorspann_teile: list[str] = []
    if not repo_wache.is_file():
        vorspann_teile.append(sitzung_env._pwsh_env_setzen("TO_SPAWN_REPO", str(repo)))
    vorspann = sitzung_env.pwsh_vorspann(repo)
    if vorspann:
        vorspann_teile.append(vorspann)
    if vorspann_teile:
        innen = " && ".join([*vorspann_teile, innen])
    return [
        "wt",
        "-w",
        "0",
        "new-tab",
        "--title",
        f"wache {int(spec)}",
        "-d",
        str(repo),
        "pwsh",
        "-NoExit",
        "-Command",
        innen,
    ]


def pc_wache_tab_starten(repo: Path, spec: int | str, *, resume: str | None = None) -> None:
    """Öffnet den sichtbaren Windows-Terminal-Tab ``wache <S>`` (``wt`` selbst fensterlos, #999).

    :class:`OSError`, wenn ``wt`` fehlt oder mit Exit ≠ 0 endet.
    """
    befehl = pc_wache_wt_befehl(repo, spec, resume=resume)
    log.info("Neuer Aufseher-Tab: %s", befehl)
    ersatz = pc_fenster.subprocess._ersatz_run()
    if ersatz is not None:
        argv = [str(teil) for teil in befehl]
        if starter.unter_test():
            argv = starter._nur_attrappe(argv)
        erg = ersatz(
            argv,
            cwd=str(repo),
            capture_output=True,
            **konsole.UNTERPROZESS_TEXT,
            check=False,
            **{**prozessbaum.fensterlos(), **prozessbaum.ohne_fenster()},
        )
    else:
        erg = starter.starte(
            befehl,
            cwd=repo,
            capture_output=True,
            **konsole.UNTERPROZESS_TEXT,
            check=False,
            warten=True,
            **prozessbaum.ohne_fenster(),
        )
    if erg.returncode != 0:
        raise OSError(f"wt Exit {erg.returncode}: {(erg.stderr or '').strip() or 'ohne Meldung'}")


def _pc_start_rueckruf(fn: Callable[..., Any], spec: int, ziel_repo: Path) -> Any:
    """Ruft ``start_pruefen``/``start_merken`` mit ``(spec, ziel_repo)`` auf, sofern zwei Argumente passen."""
    import inspect

    params = list(inspect.signature(fn).parameters.values())
    pos_anzahl = sum(
        1 for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    )
    hat_var = any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params)
    if hat_var or pos_anzahl >= 2:
        return fn(spec, ziel_repo)
    return fn(spec)


def pc_aufseher_pruefen(
    repo: Path | None = None,
    *,
    specs: Iterable[int] | None = None,
    prozesse: Mapping[int, tuple[int, str, int]] | None = None,
    offene_tickets_fn: Callable[[int, Path], Mapping[int, Mapping[str, Any]] | None] | None = None,
    tab_starten: Callable[[Path, int, str | None], None] | None = None,
    beenden: Callable[[int, Sequence[int]], bool] | None = None,
    start_pruefen: Callable[..., bool] | None = None,
    start_merken: Callable[..., None] | None = None,
    hang_min: float = HANG_MIN,
    jetzt: float | None = None,
    heim: Path | None = None,
    trocken: bool = False,
    gh_repo: str = "",
    uebernahme_warte_s: float = PC_WACHE_UEBERNAHME_WARTE_S,
) -> list[PcAufseherErgebnis]:
    """Prüft ohne tmux, ob der Aufseher (``wache.py``) aktiver Specs läuft, und startet ihn im ``wt``-Tab neu (#999).

    Funktioniert am Windows-PC (und in Linux-Tests mit simulierter Prozessliste):
    - Prüft je aktiver Spec zuerst Halt, Teil-Start-Auswahl (``wache_erlaubt``) und offene Tickets (fail-closed).
    - Schützt mit nicht-blockierender OS-Neustart-Sperre + ``wache-<S>``-Sperre + Prozessliste gegen Doppelstart.
    - Erkennt hängende Aufseher (still ≥ ``hang_min``), beendet deren Prozessbaum sauber vor dem Neustart
      und bricht ohne Doppelstart ab, falls das Beenden scheitert.
    - Startet genau einen neuen ``wt``-Tab ``wache <S>`` (fensterloser ``wt``-Aufruf, mit ``--resume`` bei
      vorhandenem Transkript).
    """
    jetzt_zeit = time.time() if jetzt is None else float(jetzt)
    heim_ordner = heim or config.heim_ordner()
    echt = prozesse is None
    liste = prozesse if prozesse is not None else prozessbaum.prozesse()
    eigene = prozessbaum.eigene_pids()
    repos = pc_kandidaten_repos(repo)
    spec_auswahl = sorted({int(s) for s in specs}) if specs is not None else None
    unbekannt_zulassen = len(repos) <= 1

    ergebnisse: list[PcAufseherErgebnis] = []
    for ziel_repo in repos:
        ziel_specs = (
            spec_auswahl
            if spec_auswahl is not None
            else pc_aktive_specs(
                ziel_repo,
                prozesse=liste,
                echte_prozesse=echt,
                unbekannt_zulassen=unbekannt_zulassen,
                jetzt=jetzt_zeit,
                heim=heim_ordner,
            )
        )
        if not ziel_specs:
            continue
        repo_slug = gh_repo or gh.repo_aus_origin(ziel_repo, fallback="")
        angehalten = halt.pruefen(ziel_repo, aufheben=not trocken, wer="aufpasser")
        for spec in ziel_specs:
            if angehalten is not None:
                ergebnisse.append(
                    PcAufseherErgebnis(
                        ziel_repo, spec, "uebersprungen", f"Spec angehalten: {angehalten.text()}", trocken=trocken
                    )
                )
                continue
            auswahl_stand = auswahl.lesen(ziel_repo, spec)
            if not auswahl.wache_erlaubt(ziel_repo, spec, auswahl=auswahl_stand, gelesen=True):
                ergebnisse.append(
                    PcAufseherErgebnis(
                        ziel_repo,
                        spec,
                        "uebersprungen",
                        f"Aufseher laut Auswahl nicht auf diesem Rechner ({auswahl.beschreibung(auswahl_stand)})",
                        trocken=trocken,
                    )
                )
                continue
            offen = (
                offene_tickets_fn(spec, ziel_repo)
                if offene_tickets_fn is not None
                else _pc_offene_tickets(spec, ziel_repo, repo_slug)
            )
            if offen is None:
                ergebnisse.append(
                    PcAufseherErgebnis(
                        ziel_repo,
                        spec,
                        "uebersprungen",
                        "offene Tickets nicht lesbar (fail-closed)",
                        trocken=trocken,
                    )
                )
                continue
            offen_hier = {
                n: t
                for n, t in offen.items()
                if auswahl.ticket_erlaubt(ziel_repo, spec, n, auswahl=auswahl_stand, gelesen=True)
            }
            if not offen_hier:
                ergebnisse.append(
                    PcAufseherErgebnis(ziel_repo, spec, "uebersprungen", "keine offenen Tickets", trocken=trocken)
                )
                continue

            wache_sperre = startstelle.sperr_datei(f"wache-{spec}", repo_slug)
            neustart_sperre = wache_sperre.with_suffix(".neustart.lock")
            with _sperre.halte(neustart_sperre) as frei:
                if not frei:
                    ergebnisse.append(
                        PcAufseherErgebnis(
                            ziel_repo,
                            spec,
                            "uebersprungen",
                            "paralleler Aufseher-Neustart läuft bereits",
                            trocken=trocken,
                        )
                    )
                    continue

                wache_pids = pc_wache_pids(
                    liste,
                    spec,
                    repo=ziel_repo,
                    echte_prozesse=echt,
                    unbekannt_zulassen=unbekannt_zulassen,
                )
                war_haengend = False
                beendete: tuple[int, ...] = ()
                anlass = "tot/fehlt"

                if wache_pids:
                    haengt, haengt_grund = _pc_wache_haengt(
                        ziel_repo,
                        spec,
                        wache_pids,
                        liste,
                        jetzt=jetzt_zeit,
                        hang_min=hang_min,
                        heim=heim_ordner,
                    )
                    if not haengt:
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "laeuft",
                                f"Aufseher läuft (PIDs {', '.join(str(p) for p in wache_pids)})",
                                trocken=trocken,
                            )
                        )
                        continue
                    wurzeln, alle_pids = _pc_wache_teilbaum(
                        liste,
                        wache_pids,
                        spec,
                        eigene,
                        repo=ziel_repo,
                        echte_prozesse=echt,
                        unbekannt_zulassen=unbekannt_zulassen,
                    )
                    if trocken:
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "neugestartet_haengt",
                                f"[trocken] würde hängenden Aufseher ({haengt_grund}) beenden und im Tab „wache {spec}“ neu starten",
                                beendete_pids=alle_pids,
                                trocken=True,
                            )
                        )
                        continue
                    if start_pruefen is not None and not _pc_start_rueckruf(start_pruefen, spec, ziel_repo):
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "uebersprungen",
                                f"Start-Obergrenze ({START_MAX} Starts in {START_FENSTER_S // 3600} h) erreicht",
                            )
                        )
                        continue
                    ok_beendet = bool(wurzeln)
                    for wurzel in wurzeln:
                        if beenden is not None:
                            ok_beendet = bool(beenden(wurzel, alle_pids)) and ok_beendet
                        else:
                            kinder_rest = [p for p in alle_pids if p != wurzel]
                            ok_beendet = (
                                prozessbaum.baum_beenden(wurzel, frist_s=5.0, hart_s=2.0, bekannte_kinder=kinder_rest)
                                and ok_beendet
                            )
                    if not ok_beendet:
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "fehler",
                                f"hängender Aufseher ({haengt_grund}) konnte nicht beendet werden — kein Doppelstart",
                                beendete_pids=alle_pids,
                            )
                        )
                        continue
                    if beenden is None and _pc_sperre_belegt(wache_sperre):
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "fehler",
                                f"Aufseher-Sperre nach Beenden noch belegt ({haengt_grund}) — kein Doppelstart",
                                beendete_pids=alle_pids,
                            )
                        )
                        continue
                    war_haengend = True
                    beendete = alle_pids
                    anlass = f"hängend ({haengt_grund})"
                else:
                    if _pc_sperre_belegt(wache_sperre):
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "laeuft",
                                "Aufseher-Sperre belegt — kein Doppelstart",
                                trocken=trocken,
                            )
                        )
                        continue
                    if start_pruefen is not None and not _pc_start_rueckruf(start_pruefen, spec, ziel_repo):
                        ergebnisse.append(
                            PcAufseherErgebnis(
                                ziel_repo,
                                spec,
                                "uebersprungen",
                                f"Start-Obergrenze ({START_MAX} Starts in {START_FENSTER_S // 3600} h) erreicht",
                                trocken=trocken,
                            )
                        )
                        continue

                resume_sid, laeuft_schon = _pc_wache_resume_id(ziel_repo, spec, heim_ordner)
                if not war_haengend and laeuft_schon:
                    ergebnisse.append(
                        PcAufseherErgebnis(
                            ziel_repo,
                            spec,
                            "laeuft",
                            "Aufseher-Gespräch läuft bereits außerhalb — kein Doppelstart",
                            trocken=trocken,
                        )
                    )
                    continue

                if tab_starten is None and not pc_fenster.wt_verfuegbar():
                    ergebnisse.append(
                        PcAufseherErgebnis(
                            ziel_repo,
                            spec,
                            "fehler",
                            "Windows Terminal (wt) fehlt — kein unsichtbarer Hintergrundstart am PC",
                            beendete_pids=beendete,
                            trocken=trocken,
                        )
                    )
                    continue

                if trocken:
                    ergebnisse.append(
                        PcAufseherErgebnis(
                            ziel_repo,
                            spec,
                            "gestartet",
                            f"[trocken] würde Tab „wache {spec}“ starten ({anlass})",
                            resume=resume_sid or "",
                            beendete_pids=beendete,
                            trocken=True,
                        )
                    )
                    continue

                try:
                    if tab_starten is not None:
                        tab_starten(ziel_repo, spec, resume_sid)
                    else:
                        pc_wache_tab_starten(ziel_repo, spec, resume=resume_sid)
                except OSError as fehler:
                    ergebnisse.append(
                        PcAufseherErgebnis(
                            ziel_repo,
                            spec,
                            "fehler",
                            f"Tab-Start fehlgeschlagen: {fehler}",
                            resume=resume_sid or "",
                            beendete_pids=beendete,
                        )
                    )
                    continue

                if start_merken is not None:
                    _pc_start_rueckruf(start_merken, spec, ziel_repo)

                # Kurz warten, bis der gestartete Aufseher seine Sperre übernimmt (nur bei echtem Tab-Start).
                if tab_starten is None and uebernahme_warte_s > 0 and pc_fenster.subprocess._ersatz_run() is None:
                    frist = time.monotonic() + uebernahme_warte_s
                    while time.monotonic() < frist:
                        if _pc_sperre_belegt(wache_sperre):
                            break
                        time.sleep(0.1)

                aktion = "neugestartet_haengt" if war_haengend else "gestartet"
                wie = f"mit Gespräch {resume_sid[:8]}… fortgesetzt" if resume_sid else "gestartet"
                grund_text = f"Aufseher #{spec} ({anlass}) im Tab „wache {spec}“ {wie}"
                try:
                    commit_wert = bau_log.git_kopf_kurz(ziel_repo, None)
                    bau_log.schreibe(
                        "start",
                        repo=ziel_repo,
                        ticket=spec,
                        wer="aufpasser",
                        was=grund_text,
                        session=resume_sid or f"wache-{spec}",
                        commit=commit_wert,
                        grund=f"PC-Aufpasser: {anlass}",
                        kontextstand=bau_log.kontextstand_aktuell(ziel_repo, spec),
                        ausloeser="pc_aufseher_pruefen",
                        idempotenz_schluessel=f"start:pc-aufpasser:{spec}:{aktion}:{resume_sid or 'frisch'}:{int(jetzt_zeit // 60)}",
                    )
                except (OSError, ValueError, TimeoutError) as fehler:
                    log.warning("PC-Aufseher #%d: Ereignis-Protokoll nicht geschrieben: %s", spec, fehler)
                ergebnisse.append(
                    PcAufseherErgebnis(
                        ziel_repo,
                        spec,
                        aktion,
                        grund_text,
                        resume=resume_sid or "",
                        beendete_pids=beendete,
                    )
                )
    return ergebnisse


# --- Kommandozeile -------------------------------------------------------------


def parser_fuellen(ap: argparse.ArgumentParser) -> argparse.ArgumentParser:
    ap.add_argument("--trocken", action="store_true", help="nur zeigen, nichts ausführen")
    ap.add_argument("--tmux-socket", help="tmux-Socket-Name (-L); Vorgabe: Standard-Server")
    ap.add_argument(
        "--zustand",
        type=Path,
        default=None,
        help="Zustandsordner (Vorgabe: ~/.local/state/to-spawn/aufpasser)",
    )
    ap.add_argument(
        "--hang-min",
        type=float,
        default=HANG_MIN,
        help=f"Minuten Stille ({HANG_MIN}; nie unter {HANG_MIN_UNTERGRENZE})",
    )
    ap.add_argument(
        "--bau-vorlage",
        help="Startbefehl mit {repo} {py} {n} {resume} (Vorgabe: capo.bau_startzeile)",
    )
    ap.add_argument(
        "--wache-vorlage",
        help="Startbefehl des Aufseher-Fensters mit {repo} {py} {s} {resume} (Vorgabe: scripts/wache.py bzw. Skill)",
    )
    ap.add_argument(
        "--deploy-muster",
        default=None,
        help="Regex für pgrep -af (Vorgabe: aus deploy.skripte der Repo-Konfig)",
    )
    ap.add_argument("--repo", type=Path, help="Repo-Ordner, falls kein Fenster ihn verrät")
    ap.add_argument(
        "--cron-einrichten",
        action="store_true",
        help="Cron-Zeile (alle 5 min) anlegen/ersetzen",
    )
    return ap


def _logging_einrichten(zustand: Path, trocken: bool) -> logging.Handler:
    """Log in ``<zustand>/aufpasser.log`` — im Trockenlauf auf stderr (kein Ordner)."""
    handler: logging.Handler
    if trocken:
        handler = logging.StreamHandler(sys.stderr)
    else:
        zustand.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(zustand / "aufpasser.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    return handler


def lauf_mit_einstellungen(e: Einstellungen) -> int:
    handler = _logging_einrichten(e.zustand, e.trocken)
    try:
        return Aufpasser(e).lauf()
    except Exception:  # Cron darf nie still sterben — jede Überraschung ins Log.
        log.exception("Aufpasser-Lauf abgebrochen")
        return 1
    finally:
        log.removeHandler(handler)
        handler.close()


def lauf_mit_args(args: argparse.Namespace) -> int:
    zustand = args.zustand or zustand_standard()
    if args.cron_einrichten:
        handler = _logging_einrichten(zustand, args.trocken)
        try:
            if pc_fenster.am_pc():
                ausgabe = windows_aufgabe_einrichten(zustand=args.zustand, trocken=args.trocken)
            else:
                ausgabe = cron_einrichten(zustand, trocken=args.trocken)
            if sys.stdout is not None:
                print(ausgabe)
            return 0
        except (RuntimeError, ValueError) as fehler:
            log.error("Cron/Windows-Aufgabe einrichten: %s", fehler)
            return 1
        finally:
            log.removeHandler(handler)
            handler.close()
    try:
        einstellungen = Einstellungen(
            zustand=zustand,
            tmux_socket=args.tmux_socket,
            hang_min=args.hang_min,
            bau_vorlage=args.bau_vorlage,
            wache_vorlage=args.wache_vorlage,
            deploy_muster=args.deploy_muster,
            repo=args.repo.resolve() if args.repo else None,
            trocken=args.trocken,
        )
    except ValueError as fehler:  # z. B. --hang-min unter 61 über to_spawn.py
        print(f"aufpasser: {fehler}", file=sys.stderr)
        return 2
    return lauf_mit_einstellungen(einstellungen)


def platz_schaffen(
    tmux_socket: str | None = None,
    *,
    sperre_warten_s: float = PLATZ_SPERRE_WARTEN_S,
) -> int:
    """Die eine Tür für wartende Starts (#624/#460): fertige, stille Fenster jetzt schließen.

    Gleiche Regeln wie der Cron-Lauf (:meth:`Aufpasser._fertiges_fenster`), plus stille
    ``leitstand``-/``wache``-Fenster abgeschlossener Specs. Wartet bis ``sperre_warten_s``
    auf eine laufende Sperre statt sofort mit „Sperre belegt“ abzubrechen. Fehler gehen nie
    nach außen: ``-1`` ⇒ der Start wartet wie bisher.
    """
    zustand = zustand_standard()
    try:
        handler = _logging_einrichten(zustand, False)
    except OSError:
        log.warning("Platz schaffen: Log nicht schreibbar")
        return -1
    try:
        return Aufpasser(
            Einstellungen(zustand=zustand, tmux_socket=tmux_socket, sperre_warten_s=sperre_warten_s)
        ).platz_schaffen()
    except Exception:  # Start darf daran nie scheitern
        log.exception("Platz schaffen gescheitert — Start wartet normal weiter")
        return -1
    finally:
        log.removeHandler(handler)
        handler.close()


def main(argv: list[str] | None = None) -> int:
    ap = parser_fuellen(argparse.ArgumentParser(description="Aufpasser für Bau-Sessions im tmux."))
    args = ap.parse_args(argv)
    if args.hang_min < HANG_MIN_UNTERGRENZE:
        ap.error(
            f"--hang-min {args.hang_min:g} liegt unter {HANG_MIN_UNTERGRENZE} "
            "(Wakeups wartender Sessions kommen alle ≤ 60 min)"
        )
    return lauf_mit_args(args)


if __name__ == "__main__":
    sys.exit(main())
