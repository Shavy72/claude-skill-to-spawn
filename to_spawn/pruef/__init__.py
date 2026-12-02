"""Prüf-Werkzeugkasten — die eine Tür ``pruefen(repo, basis, ziel) -> Urteil`` (L3, #99).

Der Aufrufer sagt nur „von wo bis wo“ und liest ``Urteil.exit`` (0 grün · 1 rot · 2 Gate-Fehler,
also Werkzeug kaputt, nicht der Code) plus ``Urteil.zeile["fehler_kurz"]``. Sprache, Test-Werkzeug,
Stufen und Protokoll-Format bleiben im Paket. Jeder Lauf hängt ``Urteil.zeile`` an
``<repo>/.to-spawn/pruef/protokoll.jsonl`` an. Ohne ``.to-spawn/config.json`` lauffähig.

``art`` (#425) sagt, welche Prüfung dran ist — die Regel dafür lebt nur in ``to_spawn.pruefplan``,
der Aufrufer reicht deren Antwort durch. ``schnell``: eingerichteter Befehl ``pruefung.schnell``,
sonst Sofort-Stufen + betroffene Tests, nie der volle Lauf. ``komplett``: ``pruefung.komplett``,
sonst voller Lauf. Ohne ``art`` läuft die Leiter wie vor #425 (Auswahl, sonst voll). Mit ``art``
steht sie in der Protokoll-Zeile (``art``) und die Dauer im Log.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from to_spawn import config, konsole, ort_wahl, pruefplan, temp_ordner
from to_spawn.pruef import (
    adapter_node,
    adapter_py,
    cache,
    leiter,
    protokoll,
    regeln,
    sofort,
    vorpruefung,
)

vorpruefen = vorpruefung.vorpruefen
staging_vorpruefen = vorpruefung.staging_vorpruefen
auswerten_m9_m13 = protokoll.auswerten_m9_m13

_ADAPTER: tuple[leiter.Adapter, ...] = (adapter_py.ADAPTER, adapter_node.ADAPTER)
log = logging.getLogger("to_spawn.pruef")

#: Prüf-Arten, die ``pruefen`` ausführt (``keine`` aus ``pruefplan.welche`` heißt: nicht aufrufen).
_ARTEN = ("schnell", "komplett")
_DAUER_NAME = {"schnell": "schnellen", "komplett": "Komplett-"}


@dataclass(frozen=True)
class Urteil:
    exit: int
    zeile: dict[str, Any]


def _sha(repo: Path, ref: str) -> str | None:
    try:
        erg = konsole.lauf_daten(
            ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=repo,
            check=False,
        )
    except OSError:
        return None
    if erg is None:
        return None
    return erg.stdout.strip() if erg.returncode == 0 else None


_ungespeichert = sofort.ungespeichert  # eine Stelle für „schmutzig“ (#218), Name für Alt-Tests


def _schreibe(repo: Path, zeile: dict[str, Any], art: str | None, warnung: str = "") -> None:
    """Protokoll-Zeile anhängen; mit ``art`` samt Feld ``art`` und Messwert „Dauer“ im Log.

    ``warnung`` ≠ "" steht als Feld ``warnung`` in der Zeile (Log schreibt der Aufrufer, einmal).
    """
    if warnung:
        zeile["warnung"] = warnung
    if art is not None:
        zeile["art"] = art
        log.info("Dauer der %s Prüfung: %.2f s (Urteil %s)", _DAUER_NAME[art], zeile["gesamt_s"], zeile["urteil"])
    protokoll.schreibe(repo, zeile)


def _gate_fehler(
    repo: Path,
    basis: str,
    ziel: str,
    grund: str,
    start: float,
    art: str | None = None,
    warnung: str = "",
    *,
    push_zeit: str | datetime | None = None,
    weg: str | None = None,
) -> Urteil:
    zeile = protokoll.zeile(
        basis=basis,
        ziel=ziel,
        exit_code=leiter.GATE_FEHLER,
        stufen=[],
        werkzeug=[],
        fehler_kurz=grund,
        gesamt_s=time.monotonic() - start,
        push_zeit=push_zeit,
        weg=weg,
    )
    _schreibe(repo, zeile, art, warnung)
    return Urteil(leiter.GATE_FEHLER, zeile)


def hat_werkzeug(repo: Path) -> bool:
    """Erkennt die Prüf-Tür in ``repo`` eine Sprache (Python/Node), die sie prüfen kann?

    ``False`` heißt: es gibt nichts zu testen (z. B. reines Doku-Repo). ``pruefen`` meldet das
    als Gate-Fehler; wer einen solchen Stand trotzdem durchlassen darf, fragt vorher hier.
    """
    return any(adapter.erkennt(repo) for adapter in _ADAPTER)


def pruefen(
    repo: Path,
    basis: str,
    ziel: str,
    art: pruefplan.Art | None = None,
    warnung: str = "",
    *,
    push_zeit: str | datetime | None = None,
    weg: str | None = None,
) -> Urteil:
    """Prüft den Stand ``ziel`` gegen ``basis`` und protokolliert das Urteil.

    ``art`` = Antwort von ``pruefplan.welche`` (``schnell``/``komplett``); ``None`` = Leiter wie
    vor #425. ``keine`` ist kein Prüf-Auftrag (``ValueError``) — der Aufrufer ruft dann nicht.
    ``warnung`` steht unverändert in der Protokoll-Zeile.
    ``komplett`` aus einem Bau-Ticket: Gate-Fehler mit Handlung, nichts läuft (#496).
    """
    if art is not None and art not in _ARTEN:
        raise ValueError(f"pruefen: art={art!r} ist keine Prüfung (erlaubt: {', '.join(_ARTEN)})")
    if art == "komplett":
        # #496: Bau-Ticket-Sperre an der einen Stelle im Skill, auch für eigene Repo-Skripte. Wie dort:
        # kein Lauf, keine Protokoll-Zeile. Import hier, weil komplett_lauf selbst pruef importiert.
        from to_spawn import komplett_lauf

        spec = os.environ.get("TO_SPAWN_SPEC", "").strip()  # setzt bau.py; sonst unbekannt
        abgelehnt = komplett_lauf.bau_ticket_ablehnung(int(spec) if spec.isdigit() else None, "pruef.pruefen")
        if abgelehnt is not None:
            zeile = protokoll.zeile(
                basis=basis,
                ziel=ziel,
                exit_code=leiter.GATE_FEHLER,
                stufen=[],
                werkzeug=[],
                fehler_kurz=abgelehnt,
                gesamt_s=0.0,
            )
            zeile["art"] = art
            return Urteil(leiter.GATE_FEHLER, zeile)
    start = time.monotonic()
    basis_sha, ziel_sha, kopf = _sha(repo, basis), _sha(repo, ziel), _sha(repo, "HEAD")
    if basis_sha is None or ziel_sha is None:
        fehlt = basis if basis_sha is None else ziel
        return _gate_fehler(
            repo,
            basis,
            ziel,
            f"Stand „{fehlt}“ in {repo} nicht gefunden (git)",
            start,
            art,
            warnung,
            push_zeit=push_zeit,
            weg=weg,
        )
    # ponytail: geprüft wird der Arbeitsbaum, darum muss ziel ausgecheckt sein;
    # Upgrade: eigener Worktree je ziel, wenn die Schlange fremde Stände prüft (3b-6).
    if ziel_sha != kopf:
        return _gate_fehler(
            repo,
            basis_sha,
            ziel_sha,
            f"ziel {ziel} ist nicht ausgecheckt (HEAD {kopf})",
            start,
            art,
            warnung,
            push_zeit=push_zeit,
            weg=weg,
        )
    offen = _ungespeichert(repo)
    if offen:
        return _gate_fehler(
            repo,
            basis_sha,
            ziel_sha,
            f"Arbeitsbaum nicht gespeichert (erst committen): {', '.join(offen[:5])}",
            start,
            art,
            warnung,
            push_zeit=push_zeit,
            weg=weg,
        )
    schluessel = cache.schluessel(repo, basis_sha, ziel_sha)
    if schluessel is not None and art is not None:
        schluessel = f"{schluessel}-{art}"  # grün „schnell“ ersetzt nie „komplett“
    if cache.treffer(schluessel):
        zeile = protokoll.zeile(
            basis=basis_sha,
            ziel=ziel_sha,
            exit_code=leiter.GRUEN,
            stufen=[
                {
                    "name": "cache",
                    "adapter": "",
                    "lief": True,
                    "grund": "Stand schon grün geprüft (Stufe 0)",
                    "dauer_s": round(time.monotonic() - start, 2),
                    "befehl": "",
                }
            ],
            werkzeug=[],
            fehler_kurz="",
            gesamt_s=time.monotonic() - start,
            cache_treffer=True,
            push_zeit=push_zeit,
            weg=weg,
        )
        _schreibe(repo, zeile, art, warnung)
        return Urteil(leiter.GRUEN, zeile)
    letzter = protokoll.letzter_lauf(repo)
    wiederholt_grund = regeln.blinde_wiederholung(letzter, basis_sha, ziel_sha, schluessel)
    if wiederholt_grund:
        gemerkte_rote = (
            list(letzter.get("rote_tests", []))
            if isinstance(letzter, dict) and isinstance(letzter.get("rote_tests"), list)
            else []
        )
        rote_namen = protokoll.letzte_rote(repo)
        hinweis = f" — zuletzt rot: {', '.join(rote_namen)}" if rote_namen else ""
        zeile = protokoll.zeile(
            basis=basis_sha,
            ziel=ziel_sha,
            exit_code=leiter.ROT,
            stufen=[
                {
                    "name": "nach_rot",
                    "adapter": "",
                    "lief": False,
                    "grund": wiederholt_grund,
                    "dauer_s": round(time.monotonic() - start, 2),
                    "befehl": "",
                }
            ],
            werkzeug=[regeln.stand()],
            fehler_kurz=f"{wiederholt_grund}{hinweis}",
            gesamt_s=time.monotonic() - start,
            rote_tests=gemerkte_rote,
            schluessel=schluessel,
            push_zeit=push_zeit,
            weg=weg,
        )
        _schreibe(repo, zeile, art, warnung)
        return Urteil(leiter.ROT, zeile)
    konfig = config.lade(repo)
    ort_art: ort_wahl.LaufArt = "gross" if art == "komplett" else "klein"
    wahl = ort_wahl.entscheiden(konfig, art=ort_art, repo=repo)
    eigen = pruefplan.befehl(konfig, art) if art is not None else None
    ort_genutzt = wahl.ort
    ort_grund = wahl.grund
    if wahl.ort == ort_wahl.ORT_GITHUB:
        gh_befehl = ort_wahl.github_befehl_fuer(konfig, art or "schnell")
        if not gh_befehl:
            grund = (
                f"Ort-Wahl: github ({wahl.grund}) — Tests auf GitHub Actions laufen lassen "
                "(kein ort_wahl.github_befehl konfiguriert)"
            )
            zeile = protokoll.zeile(
                basis=basis_sha,
                ziel=ziel_sha,
                exit_code=leiter.GATE_FEHLER,
                stufen=[],
                werkzeug=[],
                fehler_kurz=grund,
                gesamt_s=time.monotonic() - start,
                push_zeit=push_zeit,
                weg=weg,
            )
            zeile["ort"] = wahl.ort
            zeile["ort_grund"] = wahl.grund
            _schreibe(repo, zeile, art, warnung)
            return Urteil(leiter.GATE_FEHLER, zeile)
        with temp_ordner.lauf(repo, von="pruef"):
            gh_stufe = leiter.eigener_befehl(repo, gh_befehl, art or "schnell")
        if gh_stufe.ergebnis == leiter.GATE_FEHLER:
            hinweis = f"GitHub-Lauf meldete Gate-Fehler ({gh_stufe.grund}) — Rückfall auf lokal"
            log.warning("Hinweis: %s", hinweis)
            ort_genutzt = ort_wahl.ORT_LOKAL
            ort_grund = hinweis
            with temp_ordner.lauf(repo, von="pruef"):
                if eigen:
                    liste = [leiter.eigener_befehl(repo, eigen, art)]
                else:
                    liste = leiter.stufen(repo, _ADAPTER, basis_sha, art)
        else:
            liste = [gh_stufe]
    else:
        with temp_ordner.lauf(repo, von="pruef"):
            if eigen:
                liste = [leiter.eigener_befehl(repo, eigen, art)]
            else:
                liste = leiter.stufen(repo, _ADAPTER, basis_sha, art)
        if any(ort_wahl.ist_speicher_deckel(stufe.roh_exit, stufe.ausgabe) for stufe in liste):
            gh_befehl = ort_wahl.github_befehl_fuer(konfig, art or "schnell")
            if gh_befehl:
                hinweis = "Speicher-Deckel gerissen — Übergabe an GitHub (#1022/#1031)"
                log.warning("Ort-Wahl: %s", hinweis)
                with temp_ordner.lauf(repo, von="pruef"):
                    gh_stufe = leiter.eigener_befehl(repo, gh_befehl, art or "schnell")
                liste = [gh_stufe]
                ort_genutzt = ort_wahl.ORT_GITHUB
                ort_grund = hinweis
            else:
                ort_grund = (
                    "Speicher-Deckel gerissen (kein ort_wahl.github_befehl konfiguriert) — "
                    "GitHub-Prüfung (#1022) einrichten, nicht den Nutzer fragen"
                )
                log.warning("Ort-Wahl: %s", ort_grund)
    if not liste:
        return _gate_fehler(
            repo,
            basis_sha,
            ziel_sha,
            "keine Sprache erkannt (weder Python noch Node)",
            start,
            art,
            warnung,
            push_zeit=push_zeit,
            weg=weg,
        )
    exit_code, fehler_kurz = leiter.ergebnis(liste)
    zeile = protokoll.zeile(
        basis=basis_sha,
        ziel=ziel_sha,
        exit_code=exit_code,
        stufen=[
            {
                "name": stufe.name,
                "adapter": stufe.adapter,
                "lief": stufe.lief,
                "grund": stufe.grund,
                "dauer_s": stufe.dauer_s,
                "befehl": stufe.befehl,
                "wiederholung": stufe.wiederholung,
                "wiederholung_s": stufe.wiederholung_s,
                "voll_nochmal_s": stufe.voll_nochmal_s,
            }
            for stufe in liste
        ],
        werkzeug=[stufe.werkzeug for stufe in liste if stufe.werkzeug] + [regeln.stand()],
        fehler_kurz=fehler_kurz,
        gesamt_s=time.monotonic() - start,
        auswahl=[stufe.auswahl for stufe in liste if stufe.auswahl] or None,
        wackler=[{"test": test, "adapter": stufe.adapter} for stufe in liste for test in stufe.wackler],
        rote_tests=[
            {"test": test, "adapter": stufe.adapter}
            for stufe in liste
            if stufe.ergebnis == leiter.ROT
            for test in stufe.rote_tests
        ],
        schluessel=schluessel,
        push_zeit=push_zeit,
        weg=weg,
    )
    zeile["ort"] = ort_genutzt
    zeile["ort_grund"] = ort_grund
    _schreibe(repo, zeile, art, warnung)
    cache.merke(schluessel, zeile)
    return Urteil(exit_code, zeile)
