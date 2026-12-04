"""Prüf-Protokoll: eine JSON-Zeile je Lauf, Format und Ort nur hier (Paket-intern, #99)."""

from __future__ import annotations

import json
import logging
import math
import statistics
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from to_spawn import konsole

log = logging.getLogger("to_spawn.pruef")

#: Ort im geprüften Repo; der Ordner bekommt ein eigenes ``.gitignore``, damit nichts mitcommittet wird.
ORDNER = Path(".to-spawn") / "pruef"
DATEI = "protokoll.jsonl"
#: Alternativer Dateiname im Schlangen-Ordner der Deploy-Schlange (#982).
FAHRTENBUCH_DATEI = "fahrtenbuch.jsonl"
#: Liste aller Wackler mit Datum, eine Zeile je Test (3b-4).
WACKLER_DATEI = "wackler.jsonl"
#: Quarantäne-Ledger für wiederkehrende Wackler (Stufe 3, #798).
QUARANTAENE_DATEI = "quarantaene.json"
#: Aufräum-Bericht mit Doppelte-Vorschlägen und Schutzlisten-Status (Stufe 3, #800).
AUFRAEUMEN_DATEI = "aufraeumen.json"
URTEIL = {0: "grün", 1: "rot", 2: "gate-fehler"}

#: M9-Schwelle: Prüftor-Zeit Push→Urteil unter 5 min (ABNAHME_L1 M9, #982).
M9_MAX_S: float = 300.0
#: M13-Zielschwellen (Hälfte von [VZ] 223 s / 2426 s, PRUEFTOR_VERGLEICH 6.4, #982).
M13_MEDIAN_MAX_S: float = 112.0
M13_P90_MAX_S: float = 1213.0
M13_WARTE_MAX_S: float = 900.0


def parse_zeitstempel(wert: str | datetime | None) -> datetime | None:
    """Parst einen ISO-8601-Zeitstempel (auch mit ``Z``) sicher nach UTC; ungültig → ``None``."""
    if wert is None:
        return None
    if isinstance(wert, datetime):
        return wert.astimezone(UTC) if wert.tzinfo is not None else wert.replace(tzinfo=UTC)
    text_wert = str(wert).strip()
    if not text_wert:
        return None
    try:
        dt = datetime.fromisoformat(text_wert)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def normalisiere_zeitstempel(wert: str | datetime | None) -> str | None:
    """Normiert einen Zeitstempel auf ISO-8601 in UTC (Sekundengenauigkeit); ungültig → ``None``."""
    dt = parse_zeitstempel(wert)
    return dt.isoformat(timespec="seconds") if dt is not None else None


def commit_zeit(repo: Path, ref: str) -> str | None:
    """Liest die Committer-Zeit (ISO-8601 UTC) von ``ref`` (auch annotierte Tags) als Rückfall für ``push_zeit`` (#982)."""
    ziel = ref.strip()
    if not ziel:
        return None
    try:
        erg = konsole.lauf_daten(["git", "log", "-1", "--format=%cI", f"{ziel}^{{commit}}"], cwd=repo, check=False)
    except OSError:
        return None
    if erg is None or erg.returncode != 0:
        return None
    return normalisiere_zeitstempel(erg.stdout.strip())


def loese_push_zeit(
    push_zeit: str | datetime | None,
    repo: Path,
    ref: str,
) -> str | None:
    """Bestimmt die wirksame ``push_zeit`` (ISO-8601 UTC): expliziter Wert vor Commit-Zeit-Rückfall (#982).

    Fehlende oder leere/Whitespace-Angaben greifen auf :func:`commit_zeit` zurück;
    ein nicht-leerer, ungültiger Wert wird nicht still überschrieben (``None``).
    """
    if isinstance(push_zeit, datetime):
        return normalisiere_zeitstempel(push_zeit)
    if push_zeit is not None and str(push_zeit).strip():
        return normalisiere_zeitstempel(push_zeit)
    return commit_zeit(repo, ref)


def _nicht_negative_zahl(wert: Any) -> float | None:
    if isinstance(wert, (int, float)) and not isinstance(wert, bool) and math.isfinite(wert) and wert >= 0:
        return float(wert)
    return None


def dauer_push_zu_urteil_s(
    push_zeit: str | datetime | None,
    urteil_zeit: str | datetime | None,
) -> float | None:
    """Berechnet die Dauer Push→Urteil in Sekunden; bei negativer oder fehlender Angabe ``None``."""
    push_dt = parse_zeitstempel(push_zeit)
    urteil_dt = parse_zeitstempel(urteil_zeit)
    if push_dt is None or urteil_dt is None:
        return None
    diff = (urteil_dt - push_dt).total_seconds()
    if diff < 0 or not math.isfinite(diff):
        log.warning("Ungültige Push→Urteil-Dauer ignoriert (push=%s, urteil=%s)", push_zeit, urteil_zeit)
        return None
    return round(diff, 2)


def zeile(
    *,
    basis: str,
    ziel: str,
    exit_code: int,
    stufen: list[dict[str, Any]],
    werkzeug: list[str],
    fehler_kurz: str,
    gesamt_s: float,
    wackler: list[dict[str, str]] | None = None,
    cache_treffer: bool = False,
    auswahl: list[dict[str, Any]] | None = None,
    rote_tests: list[dict[str, str]] | None = None,
    schluessel: str | None = None,
    push_zeit: str | datetime | None = None,
    urteil_zeit: str | datetime | None = None,
    weg: str | None = None,
    warte_s: float | None = None,
) -> dict[str, Any]:
    """Felder nach PRUEFTOR_VERGLEICH 6.2 und M9/M13-Messbarkeit (#982).

    ``auswahl`` = je Adapter {adapter, n, gesamt, sicher, grund}; ``None`` = keine Test-Stufe lief.

    ``cache_treffer`` = Stand war schon grün geprüft, Stufe 0 (``cache``) hat nichts laufen lassen.

    ``wackler`` = [{test, adapter}]: erst rot, in der Wiederholung grün. Ist sonst alles grün,
    heißt das Urteil ``wackler`` (Exit bleibt 0) — nie still „grün“.

    ``rote_tests`` = [{test, adapter}]: rote Tests dieses Laufs für die „Nach Rot“-Regel (#795).

    ``push_zeit`` / ``urteil_zeit`` (#982): UTC-Zeitstempel für Push und Urteil, aus denen
    ``push_zu_urteil_s`` für M9/M13 berechnet wird. ``weg`` kennzeichnet z. B. ``staging`` oder
    ``lokal``, ``warte_s`` die Wartezeit in der Schlange.
    """
    wackler = wackler or []
    jetzt = normalisiere_zeitstempel(urteil_zeit) or datetime.now(UTC).isoformat(timespec="seconds")
    daten: dict[str, Any] = {
        "zeit": jetzt,
        "urteil_zeit": jetzt,
        "basis": basis,
        "ziel": ziel,
        "urteil": "wackler" if exit_code == 0 and wackler else URTEIL[exit_code],
        "stufen": stufen,
        "auswahl": auswahl,
        "cache_treffer": cache_treffer,
        "fehler_kurz": fehler_kurz,
        "wackler": wackler,
        "rote_tests": list(rote_tests or []),
        "gesamt_s": round(gesamt_s, 2),
        "werkzeug": werkzeug,
    }
    if schluessel is not None:
        daten["schluessel"] = schluessel
    norm_push = normalisiere_zeitstempel(push_zeit)
    if norm_push is not None:
        daten["push_zeit"] = norm_push
        pzu = dauer_push_zu_urteil_s(norm_push, jetzt)
        if pzu is not None:
            daten["push_zu_urteil_s"] = pzu
    if weg:
        daten["weg"] = weg.strip()
    if warte_s is not None and math.isfinite(warte_s) and warte_s >= 0:
        daten["warte_s"] = round(warte_s, 3)
    return daten


def letzter_lauf(repo: Path) -> dict[str, Any] | None:
    """Letzte Protokoll-Zeile ohne Cache-Treffer; ``None`` = keine oder unlesbar."""
    try:
        zeilen = (repo / ORDNER / DATEI).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for roh in reversed(zeilen):
        try:
            daten = json.loads(roh)
        except ValueError:
            continue
        if isinstance(daten, dict) and not daten.get("cache_treffer"):
            return daten
    return None


def letztes_urteil(repo: Path) -> str:
    """Urteil der letzten Protokoll-Zeile ohne Cache-Treffer; ``""`` = keine oder unlesbar."""
    daten = letzter_lauf(repo)
    return str(daten.get("urteil", "")) if daten is not None else ""


def letzte_rote(repo: Path, adapter: str | None = None) -> tuple[str, ...]:
    """Gemerkte rote Tests des letzten nicht-gecachten Laufs (#795).

    Liefert ``()``, wenn der letzte Lauf nicht rot war oder keine einzelnen roten Tests protokolliert
    wurden. Akzeptiert sowohl ``{"test": ..., "adapter": ...}`` als auch reine Zeichenketten.
    """
    daten = letzter_lauf(repo)
    if daten is None or str(daten.get("urteil", "")) != "rot":
        return ()
    roh = daten.get("rote_tests")
    if not isinstance(roh, list):
        return ()
    gefunden: list[str] = []
    gesehen: set[str] = set()
    for eintrag in roh:
        if isinstance(eintrag, str):
            name, eintrag_adapter = eintrag.strip(), ""
        elif isinstance(eintrag, dict):
            name = str(eintrag.get("test", "")).strip()
            eintrag_adapter = str(eintrag.get("adapter", "")).strip()
        else:
            continue
        if not name or name in gesehen:
            continue
        if adapter and eintrag_adapter and eintrag_adapter != adapter:
            continue
        gesehen.add(name)
        gefunden.append(name)
    return tuple(gefunden)


def text(daten: dict[str, Any]) -> str:
    return json.dumps(daten, ensure_ascii=False, separators=(",", ":"))


def schreibe(repo: Path, daten: dict[str, Any]) -> None:
    """Hängt die Zeile an; scheitert das Schreiben, bleibt es bei einer Warnung (stdout trägt sie)."""
    ordner = repo / ORDNER
    try:
        ordner.mkdir(parents=True, exist_ok=True)
        ignorieren = ordner / ".gitignore"
        if not ignorieren.exists():
            ignorieren.write_text("*\n", encoding="utf-8")
        with (ordner / DATEI).open("a", encoding="utf-8", newline="\n") as datei:
            datei.write(text(daten) + "\n")
        if daten["wackler"]:
            kopf = {feld: daten[feld] for feld in ("zeit", "basis", "ziel")}
            with (ordner / WACKLER_DATEI).open("a", encoding="utf-8", newline="\n") as datei:
                for eintrag in daten["wackler"]:
                    datei.write(text({**kopf, **eintrag}) + "\n")
    except OSError as fehler:
        log.warning("Prüf-Protokoll nicht geschrieben (%s): %s", ordner / DATEI, fehler)


def _protokoll_pfad(quelle: Path) -> Path:
    """Löst Repo-Ordner, Schlangen-Ordner (``fahrtenbuch.jsonl``) oder JSONL-Pfad auf."""
    if quelle.is_file() or quelle.suffix == ".jsonl":
        return quelle
    standard = quelle / ORDNER / DATEI
    if standard.is_file():
        return standard
    fahrtenbuch = quelle / FAHRTENBUCH_DATEI
    if fahrtenbuch.is_file():
        return fahrtenbuch
    return standard


def lies_alle(quelle: Path) -> list[dict[str, Any]]:
    """Liest alle gültigen JSON-Zeilen aus dem Prüf-Protokoll (Repo-Ordner oder JSONL-Datei)."""
    pfad = _protokoll_pfad(quelle)
    try:
        zeilen = pfad.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    ergebnis: list[dict[str, Any]] = []
    for roh in zeilen:
        if not roh.strip():
            continue
        try:
            daten = json.loads(roh)
        except ValueError:
            continue
        if isinstance(daten, dict):
            ergebnis.append(daten)
    return ergebnis


def _perzentil(werte: list[float], anteil: float) -> float | None:
    """Lineares Perzentil (wie ``anteil=0.9`` für P90); leere Liste → ``None``."""
    if not werte:
        return None
    sortiert = sorted(werte)
    if len(sortiert) == 1:
        return round(sortiert[0], 2)
    pos = (len(sortiert) - 1) * anteil
    unten = math.floor(pos)
    oben = math.ceil(pos)
    if unten == oben:
        return round(sortiert[unten], 2)
    bruch = pos - unten
    return round(sortiert[unten] + (sortiert[oben] - sortiert[unten]) * bruch, 2)


def _eintrag_urteil_dt(daten: dict[str, Any]) -> datetime | None:
    return parse_zeitstempel(daten.get("urteil_zeit")) or parse_zeitstempel(daten.get("zeit"))


def _eintrag_weg(daten: dict[str, Any]) -> str:
    """Ermittelt den Weg (``staging``/``live``/``lokal``/…) aus Protokoll- oder Fahrtenbuch-Zeile."""
    weg = str(daten.get("weg") or "").strip().lower()
    if weg:
        return weg
    ergebnis = str(daten.get("ergebnis") or "").strip().lower()
    if ergebnis in ("live", "teil-live") or ergebnis.startswith("live-"):
        return "live"
    if ergebnis == "staging" or ergebnis.startswith(("staging-", "ticket-")):
        return "staging"
    return ""


def _ist_vorpruefung(daten: dict[str, Any]) -> bool:
    """Erkennt Vorprüfungs-Zeilen aus ``protokoll.jsonl`` und ``fahrtenbuch.jsonl``."""
    if str(daten.get("art") or "").strip().lower() == "vorpruefung":
        return True
    if str(daten.get("gate_art") or "").strip().upper() == "VORPRUEFUNG":
        return True
    ergebnis = str(daten.get("ergebnis") or "").strip().lower()
    return "vorpruefung" in ergebnis


def _ist_vorpruefung_gruen(daten: dict[str, Any]) -> bool:
    """Prüft, ob eine Vorprüfungs-Zeile (Protokoll oder Fahrtenbuch) bestanden/grün ist."""
    urteil = str(daten.get("urteil") or "").strip().lower()
    if urteil:
        return urteil in ("grün", "gruen", "wackler")
    ergebnis = str(daten.get("ergebnis") or "").strip().lower()
    if ergebnis:
        return ergebnis in ("grün", "gruen", "wackler", "staging") or ergebnis.endswith(("-gruen", "-grün"))
    return False


def _eintrag_push_zu_urteil_s(daten: dict[str, Any]) -> float | None:
    """Liest die echte Push→Urteil-Dauer aus ``push_zu_urteil_s`` oder ``push_zeit``/``urteil_zeit``.

    ``warte_bis_master_s`` aus Alt-Fahrtenbüchern wird bewusst nicht als Push→Urteil gewertet:
    es zählt erst ab erstem Sichten im Poll-Takt und existiert nur bei ``ticket-gruen`` (#982).
    """
    direkt = _nicht_negative_zahl(daten.get("push_zu_urteil_s"))
    if direkt is not None:
        return round(direkt, 2)
    return dauer_push_zu_urteil_s(daten.get("push_zeit"), daten.get("urteil_zeit") or daten.get("zeit"))


def _eintrag_warte_s(daten: dict[str, Any]) -> float | None:
    """Liest ausschließlich echt gemessenes ``warte_s`` (nie aus ``warte_bis_master_s - gate_s``)."""
    direkt = _nicht_negative_zahl(daten.get("warte_s"))
    return round(direkt, 3) if direkt is not None else None


@dataclass(frozen=True)
class TagesKennzahl:
    """Verdichtete M9/M13-Kennzahlen eines einzelnen Kalendertags (UTC)."""

    datum: str
    laeufe: int
    vorpruefungen: int
    vorpruefung_abgewiesen: int
    mit_push_zeit: int
    push_zu_urteil_median_s: float | None
    push_zu_urteil_p90_s: float | None
    push_zu_urteil_max_s: float | None


@dataclass(frozen=True)
class M9M13Auswertung:
    """Mehr-Tages-Auswertung für M9 (Push→Urteil) und M13 (Prüftor-Schwellen, #982)."""

    quelle: str
    weg_filter: str | None
    tage_filter: int | None
    zeitraum_von: str | None
    zeitraum_bis: str | None
    zeitraum_tage: int
    laeufe_gesamt: int
    staging_laeufe: int
    vorpruefungen_gesamt: int
    vorpruefung_abgewiesen: int
    vorpruefung_gruen: int
    vorpruefung_fangquote: float | None
    mit_push_zeit: int
    push_zu_urteil_min_s: float | None
    push_zu_urteil_median_s: float | None
    push_zu_urteil_p90_s: float | None
    push_zu_urteil_max_s: float | None
    ueber_m9_anzahl: int
    max_warte_s: float | None
    schwellen: dict[str, Any]
    tage_detail: tuple[TagesKennzahl, ...]

    def als_dict(self) -> dict[str, Any]:
        """Serialisierbare Wörterbuch-Darstellung für ``--json``."""
        daten = asdict(self)
        daten["tage_detail"] = [asdict(tag) for tag in self.tage_detail]
        return daten


def auswerten_m9_m13(
    quelle: Path,
    *,
    tage: int | None = None,
    weg: str | None = None,
    heute: datetime | None = None,
) -> M9M13Auswertung:
    """Wertet ``protokoll.jsonl`` oder ``fahrtenbuch.jsonl`` über mehrere Tage gegen M9/M13 aus (#982).

    ``quelle`` kann ein Repo-Ordner oder direkt eine JSONL-Datei (Prüf-Protokoll oder
    Deploy-Schlangen-Fahrtenbuch) sein. Ohne Push→Urteil-Messwerte (``mit_push_zeit == 0``)
    bleiben ``m9_ok``, ``m13_ok`` und ``belegt`` ehrlich ``False``; ohne gemessene Wartezeiten
    (``max_warte_s is None``) bleiben auch ``m13_warte_ok`` und ``m13_ok`` ehrlich ``False``.
    """
    pfad = _protokoll_pfad(quelle)
    roh_zeilen = lies_alle(pfad)
    weg_norm = weg.strip().lower() if weg and weg.strip() and weg.strip().lower() != "alle" else None

    stichtag: date | None = None
    if tage is not None:
        if tage < 1:
            raise ValueError(f"tage muss >= 1 sein, nicht {tage}")
        bezug = parse_zeitstempel(heute) or datetime.now(UTC)
        stichtag = bezug.date() - timedelta(days=tage - 1)

    gefiltert: list[tuple[dict[str, Any], datetime | None]] = []
    for daten in roh_zeilen:
        if weg_norm is not None and _eintrag_weg(daten) != weg_norm:
            continue
        urteil_dt = _eintrag_urteil_dt(daten)
        if stichtag is not None and (urteil_dt is None or urteil_dt.date() < stichtag):
            continue
        gefiltert.append((daten, urteil_dt))

    dauern: list[float] = []
    warten: list[float] = []
    pro_tag: dict[str, list[dict[str, Any]]] = {}
    staging_laeufe = 0
    vorpruefungen_gesamt = 0
    vorpruefung_abgewiesen = 0
    vorpruefung_gruen = 0

    for daten, urteil_dt in gefiltert:
        if _eintrag_weg(daten) == "staging":
            staging_laeufe += 1
        if _ist_vorpruefung(daten):
            vorpruefungen_gesamt += 1
            if _ist_vorpruefung_gruen(daten):
                vorpruefung_gruen += 1
            else:
                vorpruefung_abgewiesen += 1
        pzu = _eintrag_push_zu_urteil_s(daten)
        if pzu is not None:
            dauern.append(pzu)
        warte_wert = _eintrag_warte_s(daten)
        if warte_wert is not None:
            warten.append(warte_wert)
        if urteil_dt is not None:
            tag_str = urteil_dt.date().isoformat()
            pro_tag.setdefault(tag_str, []).append(daten)

    tage_detail: list[TagesKennzahl] = []
    for tag_str in sorted(pro_tag):
        eintraege = pro_tag[tag_str]
        tag_dauern = [d for d in (_eintrag_push_zu_urteil_s(e) for e in eintraege) if d is not None]
        tag_vor = [e for e in eintraege if _ist_vorpruefung(e)]
        tag_abg = sum(1 for e in tag_vor if not _ist_vorpruefung_gruen(e))
        tage_detail.append(
            TagesKennzahl(
                datum=tag_str,
                laeufe=len(eintraege),
                vorpruefungen=len(tag_vor),
                vorpruefung_abgewiesen=tag_abg,
                mit_push_zeit=len(tag_dauern),
                push_zu_urteil_median_s=round(statistics.median(tag_dauern), 2) if tag_dauern else None,
                push_zu_urteil_p90_s=_perzentil(tag_dauern, 0.9),
                push_zu_urteil_max_s=round(max(tag_dauern), 2) if tag_dauern else None,
            )
        )

    min_s = round(min(dauern), 2) if dauern else None
    median_s = round(statistics.median(dauern), 2) if dauern else None
    p90_s = _perzentil(dauern, 0.9)
    max_s = round(max(dauern), 2) if dauern else None
    max_warte_s = round(max(warten), 3) if warten else None
    ueber_m9 = sum(1 for d in dauern if d >= M9_MAX_S)
    fangquote = round(vorpruefung_abgewiesen / vorpruefungen_gesamt, 4) if vorpruefungen_gesamt else None

    belegt = len(dauern) > 0
    m9_ok = belegt and p90_s is not None and p90_s < M9_MAX_S and (median_s is not None and median_s < M9_MAX_S)
    m13_median_ok = belegt and median_s is not None and median_s <= M13_MEDIAN_MAX_S
    m13_p90_ok = belegt and p90_s is not None and p90_s <= M13_P90_MAX_S
    m13_warte_ok = max_warte_s is not None and max_warte_s <= M13_WARTE_MAX_S
    m13_ok = belegt and m13_median_ok and m13_p90_ok and m13_warte_ok

    schwellen = {
        "m9_max_s": M9_MAX_S,
        "m13_median_max_s": M13_MEDIAN_MAX_S,
        "m13_p90_max_s": M13_P90_MAX_S,
        "m13_warte_max_s": M13_WARTE_MAX_S,
        "m9_ok": m9_ok,
        "m13_median_ok": m13_median_ok,
        "m13_p90_ok": m13_p90_ok,
        "m13_warte_ok": m13_warte_ok,
        "m13_ok": m13_ok,
        "belegt": belegt,
    }

    return M9M13Auswertung(
        quelle=str(pfad),
        weg_filter=weg_norm,
        tage_filter=tage,
        zeitraum_von=tage_detail[0].datum if tage_detail else None,
        zeitraum_bis=tage_detail[-1].datum if tage_detail else None,
        zeitraum_tage=len(tage_detail),
        laeufe_gesamt=len(gefiltert),
        staging_laeufe=staging_laeufe,
        vorpruefungen_gesamt=vorpruefungen_gesamt,
        vorpruefung_abgewiesen=vorpruefung_abgewiesen,
        vorpruefung_gruen=vorpruefung_gruen,
        vorpruefung_fangquote=fangquote,
        mit_push_zeit=len(dauern),
        push_zu_urteil_min_s=min_s,
        push_zu_urteil_median_s=median_s,
        push_zu_urteil_p90_s=p90_s,
        push_zu_urteil_max_s=max_s,
        ueber_m9_anzahl=ueber_m9,
        max_warte_s=max_warte_s,
        schwellen=schwellen,
        tage_detail=tuple(tage_detail),
    )


def formatiere_auswertung(bericht: M9M13Auswertung) -> str:
    """Formatiert eine :class:`M9M13Auswertung` als lesbare Klartext-Übersicht."""

    def _s(wert: float | None) -> str:
        return f"{wert:.1f} s" if wert is not None else "—"

    zeitraum = (
        f"{bericht.zeitraum_von} .. {bericht.zeitraum_bis} ({bericht.zeitraum_tage} Tag(e))"
        if bericht.zeitraum_von and bericht.zeitraum_bis
        else "keine Daten"
    )
    fang = f"{bericht.vorpruefung_fangquote * 100:.1f} %" if bericht.vorpruefung_fangquote is not None else "—"
    zeilen = [
        f"Prüf-Auswertung M9/M13 ({bericht.quelle})",
        f"  Zeitraum:      {zeitraum}" + (f" | Weg: {bericht.weg_filter}" if bericht.weg_filter else ""),
        (
            f"  Läufe:         {bericht.laeufe_gesamt} gesamt "
            f"(Staging: {bericht.staging_laeufe}, mit Push-Zeit: {bericht.mit_push_zeit})"
        ),
        (
            f"  Vorprüfung:    {bericht.vorpruefungen_gesamt} gesamt "
            f"(abgewiesen: {bericht.vorpruefung_abgewiesen}, grün: {bericht.vorpruefung_gruen}, Fangquote: {fang})"
        ),
        (
            f"  Push→Urteil:   Min {_s(bericht.push_zu_urteil_min_s)} | "
            f"Median {_s(bericht.push_zu_urteil_median_s)} | "
            f"P90 {_s(bericht.push_zu_urteil_p90_s)} | "
            f"Max {_s(bericht.push_zu_urteil_max_s)}"
        ),
        (
            f"  M9 (< {M9_MAX_S:.0f} s):   "
            f"{'OK' if bericht.schwellen['m9_ok'] else 'NICHT ERFÜLLT/UNBELEGT'} "
            f"(>= 5 min: {bericht.ueber_m9_anzahl})"
        ),
        (
            f"  M13 (Med <= {M13_MEDIAN_MAX_S:.0f} s, P90 <= {M13_P90_MAX_S:.0f} s, Warte <= {M13_WARTE_MAX_S:.0f} s): "
            f"{'OK' if bericht.schwellen['m13_ok'] else 'NICHT ERFÜLLT/UNBELEGT'} "
            f"(Max-Warte: {_s(bericht.max_warte_s)})"
        ),
    ]
    if bericht.tage_detail:
        zeilen.append("  Tage:")
        for tag in bericht.tage_detail:
            zeilen.append(
                f"    {tag.datum}: Läufe={tag.laeufe} Vorpr={tag.vorpruefungen} "
                f"Abgewiesen={tag.vorpruefung_abgewiesen} Push→Urteil "
                f"Med={_s(tag.push_zu_urteil_median_s)} P90={_s(tag.push_zu_urteil_p90_s)}"
            )
    return "\n".join(zeilen)
