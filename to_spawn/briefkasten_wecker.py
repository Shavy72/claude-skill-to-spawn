"""Briefkasten-Wecker (#414): Frage und Antwort im Briefkasten wecken den Empfänger.

Bisher sah der Aufseher eine neue Frage erst in seinem Takt (``wache.py``, 30 min) und die
Bau-Session die Antwort erst beim nächsten Briefkasten-Blick (20 min). Dieser Faden läuft im
Aufseher-Prozess (``wache.py``, neben dem Handoff-Blick) und schaut alle :data:`TAKT_S` Sekunden
in den Briefkasten der Spec (nur Dateien, kein GitHub):

* neue offene Frage (mit id) → ein Weckruf ins eigene Pane des Aufsehers (``TMUX_PANE``);
* Antwort auf eine gesehene Frage liegt → ein Weckruf ins Fenster ``bau <N>`` der Spec-Sitzung;
* Ticket der Spec geschlossen oder Live gelaufen (Merker :func:`capo.live_gelaufen`) → Aufseher-Pane,
  Aufseher-Kommentar an offenem Ticket → ``bau <N>`` (#554, :func:`ereignisse`; eine GraphQL-Abfrage
  je Durchgang für alle Tickets der Spec);
* Bau-Session wartet laut ``WARTET``-Zeile auf Blocker, die schon erledigt sind → ``bau <N>``
  (#596, :meth:`Wecker._blocker_blick`; GitHub nur für Fenster, die ``WARTET`` zeigen);
* Bau-Session steht umsonst am Prompt — wartet auf einen Nachfolger ohne eigenen Handoff (#613)
  oder endet mit einer Frage (#485) → ``bau <N>`` (:meth:`Wecker._prompt_blick`; ohne GitHub);
* Warte-Zustand ``.to-spawn/warten/<N>[-<name>].json`` wechselt auf ``fertig``, ``fehlgeschlagen``
  oder ``blockiert`` → ``bau <N>`` (#783, :meth:`Wecker._warten_blick`; rein lokal, ohne GitHub).

Jede Frage weckt je Richtung höchstens einmal. Getippt wird nur, wenn :meth:`Wecker._darf_tippen`
es erlaubt (die eine Stelle der Regel): im Pane läuft Claude, das Bild zeigt ein leeres
Eingabefeld, nichts arbeitet oder fragt zurück, und das Fenster ist seit :data:`RUHE_S` ruhig.
Sonst versucht es der nächste Durchgang wieder. Was beim Start schon offen ist, weckt den
Aufseher nicht (er liest es im ersten Tick), seine Antwort weckt die Bau-Session aber; scheitert
dieser erste Blick, steht das im Log, und der nächste Durchgang weckt mit allen offenen Fragen.

Grenzen (bewusst): Für Briefkasten und Abnahme-Kommentare liegt das Gedächtnis „schon geweckt“
nur im Speicher; nach einem Neustart des Aufsehers können diese Weckrufe verloren gehen — Netz
ist der feste Takt. Die GitHub-Ereignisse (#554) merkt :func:`gedaechtnis_datei` über Neustarts.
Ohne ``TMUX_PANE`` auf Linux läuft kein Faden, und der Cron-Modus (``waechter_takt``) hat
keinen Wecker; dort gilt allein der Takt. Am Windows-PC ohne tmux (#998,
:func:`to_spawn.pc_fenster.am_pc`) übernimmt derselbe Faden im PC-Modus (ohne tmux-Aufrufe):
neue Briefkasten-Fragen, Nutzer-Antworten, Mensch-Kommentare am Abnahme-Issue (z. B. „passt“)
sowie geschlossene Tickets/Live-Merker lösen über :class:`WeckSignal` einen sofortigen
Aufseher-Weckruf (``--resume`` in :func:`to_spawn.waechter_lauf.fahre`) aus. Der Weckruf ist
nur ein Anstoß: was gilt, steht im Briefkasten bzw. im Ticket.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

from to_spawn import (
    aufpasser,
    aufseher_stand,
    befugnis,
    briefkasten,
    capo,
    config,
    gh,
    manifest,
    pc_fenster,
    respawn,
    warten,
)
from to_spawn.tmux_aufruf import FensterWeg, TmuxFehler

log = logging.getLogger(__name__)

#: Abstand zweier Durchgänge (s): Frage bzw. Antwort weckt spätestens nach ~1 min.
TAKT_S = 60.0
#: Abstand zweier Durchgänge am Windows-PC ohne tmux (s): Reaktion deutlich unter 2 min (#998).
PC_TAKT_S = 30.0
#: So lange muss ein Fenster ohne Aktivität sein, bevor getippt wird (s).
RUHE_S = 60.0
#: So lange wartet :func:`laeuft` beim Verlassen auf das Ende des Fadens (s).
STOPP_S = 5.0
AUFSEHER_TEXT = (
    "Briefkasten: neue Frage {fragen} — jetzt `to_spawn.py offene` ansehen und entscheiden bzw. an den "
    "Nutzer weitergeben (Befugnis-Abschnitt). Deinen Takt (ScheduleWakeup) nicht ändern."
)
BAU_TEXT = "Briefkasten: Antwort auf Frage {id} liegt — jetzt `{befehl}` nachsehen und weiterbauen."
NUTZER_ANTWORT_TEXT = (
    "Briefkasten: Antwort des Nutzers auf #{ticket} Frage {id} liegt — jetzt Stand prüfen und "
    "den nächsten Schritt anstoßen."
)

KOMMENTAR_TEXT = (
    "Abnahme-Issue #{ticket}: neuer Kommentar des Menschen (Kritik oder „passt“) — jetzt "
    "`gh issue view {ticket} --comments` lesen und darauf reagieren (bei „passt“ des Menschen = "
    "Live-Freigabe: direkt `to_spawn.py live <S>` ohne Briefkasten-Frage/zweites Live-Ja), "
    "nicht auf den eigenen Weckruf warten."
)

ZU_TEXT = (
    "Ticket #{ticket} ist geschlossen — jetzt den Stand der Spec ansehen und den nächsten Schritt "
    "(nächstes Ticket, Rundschau, Abschluss) anstoßen. Deinen Takt (ScheduleWakeup) nicht ändern."
)
LIVE_TEXT = (
    "Spec #{spec}: Live ist gelaufen — jetzt Aufräumen und Schließen der Spec anstoßen. "
    "Deinen Takt (ScheduleWakeup) nicht ändern."
)
#: Schlüssel in der Lage (:func:`ereignisse`) für „Live gelaufen“: Spec-Nummer oder ``None``.
LIVE = "live"
AUFSEHER_KOMMENTAR_TEXT = (
    "Ticket #{ticket}: neuer Kommentar des Aufsehers — jetzt `gh issue view {ticket} --comments` lesen und umsetzen."
)
WARTEN_TEXT = (
    "Warten #{ticket}: Zustand ist jetzt „{status}“{zusatz} — jetzt `{befehl}` prüfen und "
    "sofort reagieren, nicht auf den eigenen Weckruf warten."
)
#: So viele jüngste Kommentare je Ticket liest die GitHub-Abfrage (ein Durchgang ≈ 1 min).
KOMMENTARE_JE_TICKET = 20

Schluessel = tuple[str, str]  # (Ticket, Frage-id)


def _warten_text(ticket: str, stand: dict[str, Any]) -> str:
    """Einzeiliger Weckruf für einen beendeten Warte-Schritt (#783)."""
    status = str(stand.get("status") or "").strip()
    name = str(stand.get("name") or "").strip()
    befehl = (
        f"to_spawn.py warten {ticket} --name {name} --pruefen" if name else f"to_spawn.py warten {ticket} --pruefen"
    )
    zeile = " ".join(warten.letzte_zeile(str(stand.get("ergebnis_text") or ""), max_zeichen=120).split())
    code = stand.get("ergebnis_exit")
    if isinstance(code, int) and not isinstance(code, bool) and code != 0 and zeile:
        zusatz = f" (Exit {code}: {zeile})"
    elif zeile:
        zusatz = f" ({zeile})"
    elif isinstance(code, int) and not isinstance(code, bool) and code != 0:
        zusatz = f" (Exit {code})"
    else:
        zusatz = ""
    return WARTEN_TEXT.format(ticket=ticket, status=status, zusatz=zusatz, befehl=befehl)


class Ereignis(NamedTuple):
    """Ein Weckruf aus der GitHub-Lage (#554)."""

    schluessel: str  # über Neustarts stabil, z. B. ``zu:12`` oder ``kommentar:<id>``
    bau: str | None  # Ticket der zu weckenden Bau-Session; ``None`` = Aufseher-Pane
    text: str


def ereignisse(lage: dict[str, Any]) -> list[Ereignis]:
    """Die eine Ereignis-Quelle (#554): GitHub-Lage der Spec-Tickets → wen mit welchem Text wecken.

    ``lage`` = Ticket → ``{"state", "comments": {"nodes": [...]}}`` (Form von :meth:`Wecker._lage`),
    dazu :data:`LIVE` → Spec-Nummer, wenn der Live-Schritt gelaufen ist (sonst fehlt er oder ``None``).
    Ein weiteres Ereignis ist ein weiterer Zweig hier; Gedächtnis und Wecken bleiben unberührt.
    """
    aus: list[Ereignis] = []
    for t in sorted((k for k in lage if k != LIVE), key=int):
        issue = lage[t]
        if not isinstance(issue, dict):
            continue
        if issue.get("state") == "CLOSED":
            aus.append(Ereignis(f"zu:{t}", None, ZU_TEXT.format(ticket=t)))
            continue
        for k in (issue.get("comments") or {}).get("nodes") or []:
            if (
                isinstance(k, dict)
                and k.get("authorAssociation") in capo.BETEILIGTE_ROLLEN
                and str(k.get("body") or "").lstrip().startswith(capo.AUFSEHER_KOEPFE)
            ):
                aus.append(Ereignis(f"kommentar:{k['databaseId']}", t, AUFSEHER_KOMMENTAR_TEXT.format(ticket=t)))
    if lage.get(LIVE) is not None:
        aus.append(Ereignis(f"live:{lage[LIVE]}", None, LIVE_TEXT.format(spec=lage[LIVE])))
    return aus


def gedaechtnis_datei(repo: Path, spec: int) -> Path:
    """Gedächtnis „schon geweckt“ der GitHub-Ereignisse (#554), neben dem übrigen Zustand."""
    return repo / ".to-spawn" / f"wecker-{spec}.json"


class WeckSignal:
    """Thread-sicherer Weck-Speicher für den PC-Wecker ohne tmux (#998).

    Der Hintergrund-Faden (:func:`laeuft`) legt erkannte Aufseher-Weckrufe über :meth:`wecken`
    ab (doppelte Texte zusammengefasst); die Aufsicht (:func:`to_spawn.waechter_lauf.fahre`)
    prüft :meth:`ausstehend` und holt sie über :meth:`abholen`, sobald die Aufseher-Session
    ruhig ist, um sie per ``--resume`` sofort fortzusetzen.
    """

    def __init__(self) -> None:
        self._sperre = threading.Lock()
        self._texte: list[str] = []
        self._event = threading.Event()

    def wecken(self, text: str) -> bool:
        """Weck-Text vormerken; ``True`` = angenommen."""
        sauber = text.strip()
        if not sauber:
            return False
        with self._sperre:
            if sauber not in self._texte:
                self._texte.append(sauber)
            self._event.set()
        return True

    def ausstehend(self) -> bool:
        """Liegt mindestens ein noch nicht abgeholter Weckruf vor?"""
        return self._event.is_set()

    def abholen(self) -> str | None:
        """Alle ausstehenden Weck-Texte gesammelt abholen und leeren; ``None``, wenn leer."""
        with self._sperre:
            if not self._texte:
                self._event.clear()
                return None
            text = "\n".join(self._texte)
            self._texte.clear()
            self._event.clear()
            return text


class Wecker:
    """Ein Durchgang je :meth:`einmal`; der Konstruktor legt nur den Ausgangsstand fest.

    Nicht thread-sicher: :meth:`einmal` läuft nur in einem Faden (siehe :func:`laeuft`).
    """

    def __init__(
        self,
        spec: int,
        repo: Path,
        pane: str,
        werkzeug: respawn.TmuxWerkzeug | None = None,
        gh_repo: str = "",
        *,
        aufseher_wecken: Callable[[str], bool] | None = None,
    ) -> None:
        self.spec, self.repo, self.pane, self.gh_repo = spec, repo, pane, gh_repo
        self._hat_tmux = bool(pane.strip())
        self._aufseher_wecken = aufseher_wecken
        # Abnahme-Issues (#528): Ticket → bekannte Mensch-Kommentar-ids; fehlt das Ticket, steht der Ausgangsstand aus.
        self._checkpoints: set[str] | None = None
        self._kommentare: dict[str, set[int]] = {}
        self._kommentar_aufseher: set[str] = set()
        self._kommentar_bau: set[str] = set()
        self.werkzeug = werkzeug or respawn.TmuxWerkzeug()
        self._bekannt: set[Schluessel] = set()  # je gesehene offene Frage
        self._fuer_aufseher: set[Schluessel] = set()
        self._fuer_bau: set[Schluessel] = set()  # gesehen, Bau-Session noch nicht geweckt
        self._gemeldet: set[str] = set()
        self._ruhe: dict[str, tuple[str, float]] = {}  # Ziel → (Bild-Hash, gleich seit)
        self._geweckt: set[str] | None = None  # #554: Schlüssel schon geweckter Ereignisse
        self._geschrieben: set[str] | None = None  # Stand der Gedächtnis-Datei
        self._blocker_geweckt: dict[int, str] = {}  # #596: Ticket → WARTET-Gründe, zu denen schon angestoßen
        self._prompt_geweckt: set[int] = set()  # #613/#485: Tickets, deren jetziges Stehen schon angestoßen ist
        self._prompt_stupser: dict[int, int] = {}  # #613/#485: Anstöße je Ticket, höchstens STUPSER_MAX
        self._warten_stand: dict[Path, tuple[str, str]] | None = None  # #783: Datei → (status, gestartet_am)
        self._warten_wecken: dict[Path, tuple[str, str]] = {}  # #783: Datei → (Ticket, Weckruf-Text)
        try:
            self._bekannt = self._offen()
        except Exception as fehler:  # noqa: BLE001 — ohne Ausgangsstand weckt der nächste Durchgang alles
            log.warning(
                "Briefkasten-Wecker Spec #%s: erster Blick gescheitert (%r) — nächster Durchgang weckt mit allen offenen Fragen",
                spec,
                fehler,
            )
        self._fuer_bau = set(self._bekannt)
        if self._hat_tmux:
            try:
                self._warten_stand = {
                    pfad: (status, gestartet)
                    for pfad, (_t, status, gestartet, _stand) in self._warten_staende().items()
                }
            except Exception as fehler:  # noqa: BLE001 — ohne Ausgangsstand merkt der nächste Durchgang den Bestand
                log.warning(
                    "Briefkasten-Wecker Spec #%s: erster Warte-Blick gescheitert (%r) — nächster Durchgang setzt Ausgangsstand",
                    spec,
                    fehler,
                )

    def einmal(self) -> None:
        """Ein Durchgang; wirft nie (gleicher Fehler-Text nur einmal laut)."""
        try:
            self._durchgang()
        except Exception as fehler:  # noqa: BLE001 — der Faden darf nie sterben
            self._melde(f"Briefkasten-Wecker Spec #{self.spec}: {fehler!r}")

    def _offen(self) -> set[Schluessel]:
        tickets = manifest.lade_manifest(self.repo, self.spec)["tickets"]
        return {(f["ticket"], f["id"]) for f in briefkasten.offene(tickets, hauptbaum=self.repo) if f["id"]}

    def _durchgang(self) -> None:
        # Lokaler Briefkasten und Warte-Zustände zuerst: langsames/hängendes GitHub oder tmux-Scans dürfen sie nicht verzögern.
        try:
            self._briefkasten_blick()
        except Exception as fehler:  # noqa: BLE001 — Briefkasten-Fehler darf die übrigen Blicke nicht aufhalten
            self._melde(f"Briefkasten-Wecker Spec #{self.spec}: {fehler!r}")
        if self._hat_tmux:
            try:
                self._warten_blick()
            except Exception as fehler:  # noqa: BLE001 — Warte-Blick-Fehler darf die übrigen Blicke nicht aufhalten
                self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Warten: {fehler!r}")
        try:
            self._kommentare_blick()
        except Exception as fehler:  # noqa: BLE001 — GitHub-Ausfall darf den Briefkasten nicht aufhalten
            self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Kommentare: {fehler!r}")
        try:
            self._tickets_blick()
        except Exception as fehler:  # noqa: BLE001 — GitHub-Ausfall darf den Briefkasten nicht aufhalten
            self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Tickets: {fehler!r}")
        if self._hat_tmux:
            try:
                self._blocker_blick()
            except Exception as fehler:  # noqa: BLE001 — GitHub-/tmux-Ausfall darf den Briefkasten nicht aufhalten
                self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Blocker: {fehler!r}")
            try:
                self._prompt_blick()
            except Exception as fehler:  # noqa: BLE001 — tmux-/git-Ausfall darf den Briefkasten nicht aufhalten
                self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Prompt: {fehler!r}")

    def _briefkasten_blick(self) -> None:
        """Neue offene Fragen → Aufseher; eingegangene Antworten → Bau-Fenster bzw. PC-Aufseher bei Nutzer-Antwort."""
        offen = self._offen()
        neu = offen - self._bekannt
        self._bekannt |= neu
        self._fuer_bau |= neu
        self._fuer_aufseher = (self._fuer_aufseher | neu) & offen  # schon Beantwortetes weckt nicht mehr
        if self._fuer_aufseher:
            fragen = ", ".join(f"#{t} id {fid}" for t, fid in sorted(self._fuer_aufseher))
            if self._wecke_aufseher(AUFSEHER_TEXT.format(fragen=fragen)):
                self._fuer_aufseher.clear()
        for t, fid in sorted(self._fuer_bau - offen):
            try:
                stand = briefkasten.lesen(t, fid, hauptbaum=self.repo)
                if stand == briefkasten.UNBEKANNT:
                    erledigt = True
                elif isinstance(stand, briefkasten.Antwort):
                    if self._hat_tmux:
                        erledigt = self._wecke_bau(t, fid)
                    elif stand.von == briefkasten.NUTZER_VON:
                        erledigt = self._wecke_aufseher(NUTZER_ANTWORT_TEXT.format(ticket=t, id=fid))
                    else:
                        erledigt = True  # eigene Aufseher-Antwort am PC: kein tmux für bau <N>
                else:
                    erledigt = False
            except Exception as fehler:  # noqa: BLE001 — ein kaputtes Ticket hält die anderen nicht auf
                self._melde(f"Briefkasten-Wecker #{t} Frage {fid}: {fehler!r}")
                continue
            if erledigt:
                self._fuer_bau.discard((t, fid))

    def _warten_staende(self) -> dict[Path, tuple[str, str, str, dict[str, Any]]]:
        """Aktuelle Warte-Zustände aller Spec-Tickets: Datei → (Ticket, Status, gestartet_am, Stand)."""
        tickets = manifest.lade_manifest(self.repo, self.spec)["tickets"]
        ergebnis: dict[Path, tuple[str, str, str, dict[str, Any]]] = {}
        for t in tickets:
            nummer = str(t).strip()
            if not nummer.isdigit():
                continue
            for pfad, stand in warten.zustaende_fuer_ticket(self.repo, nummer):
                status = str(stand.get("status") or "").strip()
                if status != "laeuft" and status not in warten.ENDZUSTAENDE:
                    continue
                gestartet = str(stand.get("gestartet_am") or "").strip()
                ergebnis[pfad] = (nummer, status, gestartet, stand)
        return ergebnis

    def _warten_blick(self) -> None:
        """Warte-Ende (``laeuft`` → ``fertig``/``fehlgeschlagen``/``blockiert``) weckt ``bau <N>`` (#783).

        Rein lokal (nur Dateien + tmux, kein GitHub). Beim Start schon beendete Dateien gelten als
        Bestand und wecken nicht. Ist das Fenster noch beschäftigt/unruhig, merkt
        ``_warten_wecken`` den Übergang bis zum nächsten stillen Durchgang; ein neuer Lauf
        (``laeuft``) verwirft einen alten offenen Weckruf für dieselbe Datei.
        """
        aktuell = self._warten_staende()
        if self._warten_stand is None:
            self._warten_stand = {
                pfad: (status, gestartet) for pfad, (_t, status, gestartet, _stand) in aktuell.items()
            }
            return
        for pfad in list(self._warten_stand):
            if pfad not in aktuell:
                self._warten_stand.pop(pfad, None)
                self._warten_wecken.pop(pfad, None)
        for pfad, (ticket, status, gestartet, stand) in sorted(aktuell.items(), key=lambda x: str(x[0])):
            vorher = self._warten_stand.get(pfad)
            if status == "laeuft":
                self._warten_stand[pfad] = (status, gestartet)
                self._warten_wecken.pop(pfad, None)
                continue
            neu_beendet = vorher is None or vorher[0] == "laeuft" or (bool(gestartet) and vorher[1] != gestartet)
            if neu_beendet:
                self._warten_wecken[pfad] = (ticket, _warten_text(ticket, stand))
            self._warten_stand[pfad] = (status, gestartet)
        for pfad, (ticket, text) in sorted(self._warten_wecken.items(), key=lambda x: str(x[0])):
            if self._wecke_bau_text(ticket, text):
                self._warten_wecken.pop(pfad, None)

    def _lage(self, tickets: dict[str, Any]) -> dict[str, Any] | None:
        """Zustand + jüngste Kommentare aller Tickets in EINER GraphQL-Abfrage; ``None`` = Fehler.

        Eine Nummer, die kein Issue ist (Pull-Request, gelöscht, Unsinn im Manifest), kostet nur sich
        selbst: GitHub liefert dann ``null`` für ihr Feld, ``errors`` und Exit 1 — die übrigen Felder
        gelten trotzdem, der Grund steht einmal im Log.
        """
        nummern = [str(t) for t in tickets if str(t).isdigit()]
        for t in tickets:
            if not str(t).isdigit():
                self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Manifest-Eintrag {t!r} ist keine Issue-Nummer")
        besitzer, _, name = self.gh_repo.partition("/")
        felder = " ".join(
            f"t{t}: issue(number: {t}) {{ state comments(last: {KOMMENTARE_JE_TICKET}) "
            "{ nodes { databaseId body authorAssociation } } }"
            for t in nummern
        )
        if not felder:
            return {}
        _code, ausgabe = gh.lauf(
            [
                "api",
                "graphql",
                "-f",
                f"owner={besitzer}",
                "-f",
                f"name={name}",
                "-f",
                f"query=query($owner: String!, $name: String!) {{ repository(owner: $owner, name: $name) {{ {felder} }} }}",
            ]
        )
        try:
            daten = json.loads(ausgabe) if ausgabe else None
        except ValueError:
            daten = None
        repo = (daten.get("data") or {}).get("repository") if isinstance(daten, dict) else None
        if not isinstance(repo, dict):
            return None
        for fehler in daten.get("errors") or []:
            meldung = fehler.get("message") if isinstance(fehler, dict) else fehler
            self._melde(f"Briefkasten-Wecker Spec #{self.spec}: GitHub-Abfrage: {meldung}")
        return {t: repo.get(f"t{t}") for t in nummern}

    def _lies_gedaechtnis(self) -> set[str] | None:
        """``None`` = keine (lesbare) Datei: dann wird der Bestand nur gemerkt, nicht geweckt."""
        datei = gedaechtnis_datei(self.repo, self.spec)
        if not datei.is_file():
            return None
        try:
            return {str(k) for k in json.loads(datei.read_text(encoding="utf-8"))["geweckt"]}
        except (OSError, ValueError, KeyError, TypeError) as fehler:
            log.warning("Wecker-Gedächtnis %s unlesbar (%r) — Bestand gilt als geweckt", datei, fehler)
            return None

    def _tickets_blick(self) -> None:
        """GitHub-Ereignisse (#554) wecken; erst nach erfolgreichem Wecken als „geweckt“ merken.

        Ohne Gedächtnis-Datei (erster Lauf) wird der Bestand nur gemerkt. Abfrage gescheitert:
        nichts wecken, nichts merken. Gemerkt bleibt nur, was GitHub noch zeigt — so weckt ein
        wieder geöffnetes und erneut geschlossenes Ticket noch einmal, und die Datei wächst nicht.
        """
        if not self.gh_repo:
            return
        lage = self._lage(manifest.lade_manifest(self.repo, self.spec)["tickets"])
        if lage is None:
            self._melde(
                f"Briefkasten-Wecker Spec #{self.spec}: GitHub-Abfrage der Tickets gescheitert — Takt übernimmt"
            )
            return
        lage[LIVE] = self.spec if capo.live_gelaufen(self.repo, self.spec, self.gh_repo) else None
        jetzt = ereignisse(lage)
        if not self._hat_tmux:
            jetzt = [e for e in jetzt if e.bau is None]
            geschlossene = {
                int(t): lage[t]
                for t in lage
                if t != LIVE and str(t).isdigit() and isinstance(lage[t], dict) and lage[t].get("state") == "CLOSED"
            }
            if geschlossene:
                try:
                    aufpasser.pc_fertige_aufraeumen(
                        self.repo,
                        tickets=sorted(geschlossene),
                        stand_lesen=geschlossene.get,
                    )
                except Exception as fehler:  # noqa: BLE001 — Aufräumen darf den Wecker nie kippen
                    self._melde(f"Briefkasten-Wecker Spec #{self.spec}: PC-Aufräumen: {fehler!r}")
        if self._geweckt is None:
            self._geweckt = self._lies_gedaechtnis()
        if self._geweckt is None:
            self._geweckt = {e.schluessel for e in jetzt}
        offen = [e for e in jetzt if e.schluessel not in self._geweckt]
        for wen in dict.fromkeys(e.bau for e in offen):
            gruppe = [e for e in offen if e.bau == wen]
            text = " ".join(dict.fromkeys(e.text for e in gruppe))
            if self._wecke_aufseher(text) if wen is None else self._wecke_bau_text(wen, text):
                self._geweckt |= {e.schluessel for e in gruppe}
        self._geweckt &= {e.schluessel for e in jetzt}
        if self._geweckt != self._geschrieben:
            datei = gedaechtnis_datei(self.repo, self.spec)
            datei.parent.mkdir(parents=True, exist_ok=True)
            manifest.schreibe_atomar(datei, {"geweckt": sorted(self._geweckt)})
            self._geschrieben = set(self._geweckt)

    def _blocker_blick(self) -> None:
        """Falsches Warten auf fertige Blocker in Sekunden beenden (#596, Rest aus #269).

        Dieselbe Regel wie der Aufpasser (:func:`aufpasser.erledigt_gewartet`), nur im Wecker-Takt
        statt alle 15 min. Je gemeldeter ``WARTET``-Zeile ein Anstoß; erst nach erfolgreichem Tippen
        der Vorfall über die eine Stelle :func:`aufpasser.notiere_blocker_falsch` (Doppelte aus
        Aufpasser und Wecker hält :func:`vorfall.schreibe` fern). Abfrage gescheitert: kein Anstoß.
        """
        if not self.gh_repo:
            return
        for t, ziel in sorted((aufseher_stand.bau_fenster(self.spec, self.repo) or {}).items()):
            try:
                bild = self.werkzeug.bildschirm(ziel) or ""
            except (FensterWeg, TmuxFehler):
                continue
            gemeldet = aufpasser.gemeldete_blocker(bild)
            if gemeldet is None:
                self._blocker_geweckt.pop(t, None)
                continue
            if self._blocker_geweckt.get(t) == gemeldet or aufpasser.arbeitet(bild):
                continue
            blocker = aufpasser.erledigt_gewartet(bild, t, self.repo, self.gh_repo)
            if blocker is None:
                continue
            if self._tippe(ziel, aufpasser.blocker_frei_text(blocker, t)):
                self._blocker_geweckt[t] = gemeldet
                aufpasser.notiere_blocker_falsch(self.repo, t, blocker, time.strftime("%Y-%m-%d"))

    def _prompt_blick(self) -> None:
        """Umsonst-Stehen am Prompt in Sekunden beenden: Warten auf einen Nachfolger (#613, Rest
        aus #381) oder Frage am Prompt (#485, Rest aus #459).

        Dieselbe Regel wie der Aufpasser (:func:`aufpasser.steht_umsonst`) und derselbe
        Anstupser-Text (:data:`aufpasser.ANSTUPS_TEXT`), nur im Wecker-Takt statt nach 5 min
        Stille. Je Stehen ein Anstoß: der Merker fällt erst, wenn das Fenster nicht mehr steht.
        Das Tippen ändert das Bild, darum stupst der Aufpasser dasselbe Stehen nicht nach.
        """
        for t, ziel in sorted((aufseher_stand.bau_fenster(self.spec, self.repo) or {}).items()):
            try:
                self._prompt_fenster(t, ziel)
            except (FensterWeg, TmuxFehler):
                continue
            except Exception as fehler:  # noqa: BLE001 — ein kaputtes Fenster darf die übrigen nicht aufhalten
                self._melde(f"Briefkasten-Wecker Spec #{self.spec}: Prompt #{t}: {fehler!r}")

    def _prompt_fenster(self, t: int, ziel: str) -> None:
        """Ein Fenster von :meth:`_prompt_blick`; Fehler fängt der Aufrufer je Fenster."""
        bild = aufpasser.ohne_farben(self.werkzeug.bildschirm(ziel, farben=True) or "")
        if self._prompt_stupser.get(t, 0) >= aufpasser.STUPSER_MAX:
            if aufpasser.arbeitet(bild):  # #618: Session hat wieder gearbeitet → Zähler neu
                self._prompt_stupser.pop(t, None)
                self._prompt_geweckt.discard(t)
            return  # Obergrenze erreicht: keine GitHub-Abfrage mehr je Takt
        if not aufpasser.steht_umsonst(bild, t, self.repo):
            self._prompt_geweckt.discard(t)
            return
        # ponytail: Zähler nur im Speicher (Neustart des Aufsehers setzt ihn zurück); danach greift die Aufpasser-Kette
        if t in self._prompt_geweckt or aufpasser.arbeitet(bild):
            return
        if self._tippe(ziel, aufpasser.ANSTUPS_TEXT.format(min=int(RUHE_S // 60))):
            self._prompt_geweckt.add(t)
            self._prompt_stupser[t] = self._prompt_stupser.get(t, 0) + 1

    def _abnahme_tickets(self) -> set[str] | None:
        """Tickets der Spec mit Checkpoint-Label (einmal gelesen); ``None`` = GitHub nicht lesbar."""
        if self._checkpoints is not None:
            return self._checkpoints
        label = manifest.checkpoint_label(config.lade(self.repo))
        gefunden: set[str] = set()
        for t in manifest.lade_manifest(self.repo, self.spec)["tickets"]:
            daten = gh.json_lauf(["api", f"repos/{self.gh_repo}/issues/{t}"])
            if not isinstance(daten, dict):
                return None
            if any(isinstance(e, dict) and e.get("name") == label for e in daten.get("labels") or []):
                gefunden.add(str(t))
        self._checkpoints = gefunden
        return gefunden

    def _kommentare_blick(self) -> None:
        """Neuer Mensch-Kommentar am Abnahme-Issue → Aufseher-Pane und Bau-Fenster wecken (#528).

        Mensch = Kommentar ohne Marke des Aufsehers, Aufpassers oder der Bau-Session
        (``capo.EIGENE_KOEPFE``/``SESSION_KOPF``); Zitate beginnen mit ``>`` und zählen.
        Je Kommentar höchstens ein Weckruf je Richtung. Beim ersten Lesen (Neustart) weckt, was nach dem
        letzten Kommentar von Aufseher oder Bau-Session steht; alles davor ist Bestand. Deploy-Schlange
        und Aufpasser melden sich von allein und beantworten nichts (#1060, wie :mod:`spec_lage`).
        """
        if not self.gh_repo:
            return
        tickets = self._abnahme_tickets()
        for t in sorted(tickets or ()):
            kommentare = capo.issue_kommentare(self.gh_repo, int(t))
            if kommentare is None:
                continue
            koepfe = (*capo.EIGENE_KOEPFE, capo.SESSION_KOPF)
            eigen = [str(c.get("body") or "").startswith(koepfe) for c in kommentare]
            mensch = [(int(c["id"]), i) for i, (c, e) in enumerate(zip(kommentare, eigen, strict=True)) if not e]
            ids = {i for i, _ in mensch}
            bekannt = self._kommentare.get(t)
            if bekannt is None:
                # Ausgangsstand: was nach dem letzten Bearbeiter-Kommentar steht, ist unbeantwortet und weckt.
                bearbeiter = (*capo.AUFSEHER_KOEPFE, capo.SESSION_KOPF)
                letzter = max(
                    (i for i, c in enumerate(kommentare) if str(c.get("body") or "").startswith(bearbeiter)),
                    default=-1,
                )
                bekannt = {k for k, pos in mensch if pos < letzter}
            self._kommentare[t] = bekannt | ids
            if ids - bekannt:
                self._kommentar_aufseher.add(t)
                if self._hat_tmux:
                    self._kommentar_bau.add(t)
        for t in sorted(self._kommentar_aufseher):
            if self._wecke_aufseher(KOMMENTAR_TEXT.format(ticket=t)):
                self._kommentar_aufseher.discard(t)
        if self._hat_tmux:
            for t in sorted(self._kommentar_bau):
                if self._wecke_bau_text(t, KOMMENTAR_TEXT.format(ticket=t)):
                    self._kommentar_bau.discard(t)

    def _wecke_aufseher(self, text: str) -> bool:
        """Aufseher wecken: per tmux-Pane auf Linux/tmux, per Rückruf am PC ohne tmux (#998)."""
        if self._hat_tmux:
            return self._tippe(self.pane, text)
        if self._aufseher_wecken is None:
            return False
        try:
            geweckt = bool(self._aufseher_wecken(text))
        except Exception as fehler:  # noqa: BLE001 — ein kaputter Rückruf darf den Faden nicht stoppen
            self._melde(f"Briefkasten-Wecker Spec #{self.spec}: PC-Weckruf gescheitert: {fehler!r}")
            return False
        if geweckt:
            log.info("Briefkasten-Wecker (PC): Aufseher #%s geweckt — %s", self.spec, text[:80])
        return geweckt

    def _wecke_bau(self, t: str, fid: str) -> bool:
        """``True`` = erledigt (geweckt oder kein Fenster mehr), ``False`` = nächster Durchgang."""
        return self._wecke_bau_text(t, BAU_TEXT.format(id=fid, befehl=befugnis.antwort_befehl(t, fid)))

    def _wecke_bau_text(self, t: str, text: str) -> bool:
        ziele = aufseher_stand.bau_fenster(self.spec, self.repo)
        if ziele is None:
            return False
        ziel = ziele.get(int(t))
        if ziel is None:
            log.debug("#%s: Weckruf fällig, aber kein Fenster bau %s — Takt übernimmt", t, t)
            return True
        return self._tippe(ziel, text)

    def _darf_tippen(self, ziel: str) -> bool:
        """Die eine Regel „darf ich in dieses Fenster tippen“ (#414); alle Teile müssen gelten:

        * im Pane läuft Claude, nicht nur die Shell (sonst führt Bash den Weckruf aus);
        * das Bild zeigt das Claude-Eingabefeld, und hinter ``❯`` steht nichts
          (kein halber Text eines Menschen, kein Prompt-Vorschlag);
        * nichts arbeitet und keine Rückfrage steht offen (:func:`aufpasser.arbeitet`);
        * seit :data:`RUHE_S` keine Aktivität: ``window_activity`` alt genug, oder — weil tmux die
          tickende Statuszeile als Aktivität zählt — das Bild ohne Statuszeile so lange gleich.

        :class:`FensterWeg` und :class:`TmuxFehler` fliegen weiter.
        """
        pid, aktiv = self.werkzeug.pane_lage(ziel)
        if pid is None or not self.werkzeug.claude_laeuft(pid):
            return False
        farbig = self.werkzeug.bildschirm(ziel, farben=True)
        if farbig is None:
            return False
        bild = aufpasser.ohne_farben(farbig)
        if aufpasser.arbeitet(bild) or not aufpasser.eingabe_leer(farbig):
            return False
        jetzt = self.werkzeug.jetzt()
        bild_hash = aufpasser.pane_hash(bild)
        vorher = self._ruhe.get(ziel)
        if vorher is None or vorher[0] != bild_hash:
            vorher = self._ruhe[ziel] = (bild_hash, jetzt)
        ruhig_seit = vorher[1] if aktiv is None else min(aktiv, vorher[1])
        return jetzt - ruhig_seit >= RUHE_S

    def _tippe(self, ziel: str, text: str) -> bool:
        """Nur tippen, wenn :meth:`_darf_tippen`; ``False`` = nächster Durchgang versucht es wieder."""
        try:
            if not self._darf_tippen(ziel):
                return False
            self.werkzeug.tippen(ziel, text)
            self._ruhe.pop(ziel, None)
        except FensterWeg:
            return True  # Fenster weg: niemand mehr zu wecken
        except TmuxFehler as fehler:
            self._melde(f"Briefkasten-Wecker: Tippen in {ziel} gescheitert: {fehler}")
            return False
        log.info("Briefkasten-Wecker: %s geweckt — %s", ziel, text[:80])
        return True

    def _melde(self, text: str) -> None:
        if text in self._gemeldet:
            log.debug("%s", text)
            return
        self._gemeldet.add(text)
        log.warning("%s", text)


@contextmanager
def laeuft(
    spec: int,
    repo: Path,
    *,
    takt_s: float | None = None,
    gh_repo: str = "",
    aufseher_wecken: Callable[[str], bool] | None = None,
) -> Iterator[Wecker | None]:
    """Wecker als Daemon-Faden ``briefkasten-wecker-<S>``, solange der ``with``-Block läuft.

    Mit ``TMUX_PANE`` läuft der tmux-Wecker (#414, #554) unverändert. Ohne ``TMUX_PANE`` läuft
    am Windows-PC (:func:`to_spawn.pc_fenster.am_pc`) mit übergebenem ``aufseher_wecken``-Rückruf
    der PC-Wecker ohne tmux (#998). Ohne ``TMUX_PANE`` und ohne PC-Weckruf (oder auf Linux ohne
    tmux) liefert der Kontext ``None`` und startet keinen Faden.
    """
    pane = (os.environ.get("TMUX_PANE") or "").strip()
    if pane:
        abstand = TAKT_S if takt_s is None else takt_s
        wecker = Wecker(spec, repo, pane, gh_repo=gh_repo)
        modus = f"Pane {pane}"
    elif pc_fenster.am_pc() and aufseher_wecken is not None:
        abstand = min(TAKT_S, PC_TAKT_S) if takt_s is None else takt_s
        wecker = Wecker(spec, repo, "", gh_repo=gh_repo, aufseher_wecken=aufseher_wecken)
        modus = "PC ohne tmux"
    else:
        log.info("Briefkasten-Wecker Spec #%s aus: kein tmux-Pane — Fragen und Antworten nur im Takt", spec)
        yield None
        return
    stopp = threading.Event()

    def schleife() -> None:
        while not stopp.wait(abstand):
            wecker.einmal()

    faden = threading.Thread(target=schleife, name=f"briefkasten-wecker-{spec}", daemon=True)
    faden.start()
    log.info("Briefkasten-Wecker Spec #%s läuft (Takt %.0f s, %s)", spec, abstand, modus)
    try:
        yield wecker
    finally:
        stopp.set()
        faden.join(timeout=STOPP_S)
