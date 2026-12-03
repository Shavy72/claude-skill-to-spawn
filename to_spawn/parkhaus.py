"""Parkhaus für teure Aktionen (#1035, #1038): begrenzt, wie viele schwere Läufe je Maschine gleichzeitig laufen.

Eine Tür: ``with parkhaus.platz("voll"|"gate"|"browser", *, warte_max=None):`` wartet, bis
genug Plätze frei sind, und hält sie bis zum Block-Ende. Mit ``warte_max`` (Sekunden) bricht
sie nach Ablauf mit :class:`ParkhausVollError` (Unterklasse von ``TimeoutError``, samt
aktuellem Belegungsstand) ab. Wer im Block weitere Prozesse startet, vererbt
:data:`HAELT_VARIABLE` und :data:`HAELT_PID_VARIABLE`; ein Kind, das selbst ``platz`` aufruft,
nimmt nur dann keinen zweiten Platz, wenn der Halter dieser Prozess oder ein echter Vorfahr
ist (:func:`haelt_platz`, kein stilles Abschalten durch geerbte fremde Umgebung). Gemessener
Bedarf einer Art fließt über :func:`bedarf_merken` ins Gewicht späterer Läufe.

Versteckt wird hier:
- die Rechnung: 1 Einheit = 1 GiB RAM und ½ Kern, ⅓ Puffer (für Claude-Sessions & Co.),
  mindestens 1 Einheit (:func:`einheiten`, öffentlich für diese Maschine: :func:`kapazitaet`);
- die Arten mit vorsichtigen Startwerten und das Gewicht = Maximum der letzten 5 Messungen
  (:func:`gewicht`), gekappt auf ``[1, kapazitaet()]``;
- die Mechanik: je Einheit eine Sperrdatei ``platz-NN.lock`` im Parkhaus-Ordner, gesperrt
  nur über :func:`to_spawn.sperre.halte` — ein toter Halter gibt seine Plätze mit dem
  Prozess frei. Belegen ist alles oder nichts; normale Arten sammeln über ``eingang.lock``,
  Vorrang-Arten (:data:`VORRANG_ARTEN`, d. h. ``"gate"``) über ``eingang-gate.lock`` und
  dürfen wartende Nicht-Gate-Läufe überholen, bleiben aber im gemeinsamen Einheiten-Budget.
  Halter-Metadaten (PID/Art/seit/cwd) liegen je belegtem Platz in Begleitdateien
  ``platz-NN.json`` (unter Windows ohne Konflikt mit ``msvcrt`` lesbar) und werden von
  :func:`stand` nur bei aktiv gesperrter ``platz-NN.lock`` gezählt.

Wartende schreiben genau eine Log-Zeile beim Warte-Beginn und eine beim Bekommen.
Parkhaus-Ordner: ``TO_SPAWN_PARKHAUS_ORDNER``, sonst neben dem Platz-Zettel von
:mod:`to_spawn.speicher` (``$XDG_CACHE_HOME`` bzw. ``~/.cache``) unter ``to-spawn/parkhaus``.
Test-Nähte: :data:`WARTE_TAKT_S`, Hardware über die Test-Türen von :mod:`to_spawn.speicher`.

CLI-Tür :func:`ausfuehren` (``to_spawn.py platz [--warte-max SEK] <art> -- <befehl…>``):
derselbe Platz um einen Befehl, misst dabei die Spitze des Arbeitsspeichers (RSS) im
Prozessbaum und merkt sie als Bedarf.
"""

from __future__ import annotations

import contextlib
import ctypes
import functools
import json
import logging
import math
import os
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from to_spawn import bau_log, config, manifest, prozessbaum, speicher, sperre, starter

log = logging.getLogger("to_spawn.parkhaus")

#: RAM einer Einheit.
EINHEIT_MIB = 1024
#: Einheiten je CPU-Kern (eine Einheit = ½ Kern).
EINHEITEN_JE_KERN = 2
#: Anteil, der als Puffer frei bleibt (Teiler: roh // 3).
PUFFER_TEILER = 3
#: Vorsichtiger Bedarf je Art ohne Messung (MiB).
ARTEN: dict[str, int] = {"voll": 4096, "gate": 4096, "browser": 2048}
#: Arten mit Eingangs-Vorrang vor wartenden Nicht-Vorrang-Läufen (#1038).
VORRANG_ARTEN: frozenset[str] = frozenset({"gate"})
#: So viele letzte Messungen zählen fürs Gewicht.
LETZTE_MESSUNGEN = 5
#: Abstand zwischen zwei Sammel-Versuchen des vordersten Wartenden.
WARTE_TAKT_S = 0.5
#: Abstand zwischen zwei RSS-Messungen des Prozessbaums in :func:`ausfuehren`.
MESS_TAKT_S = 2.0
#: Exit-Code, wenn der Befehl gar nicht startet (wie die Shell).
NICHT_STARTBAR_EXIT = 127
#: Exit-Code von :func:`ausfuehren`, wenn ``warte_max`` abläuft (wie ``timeout``).
VOLL_EXIT = 124
#: Von einem Halter für seine Kinder gesetzt: Kinder nehmen keinen eigenen Platz.
HAELT_VARIABLE = "TO_SPAWN_PARKHAUS_HAELT"
#: PID des Halters zu :data:`HAELT_VARIABLE` für Vorfahren-Prüfung (:func:`haelt_platz`, #1038).
HAELT_PID_VARIABLE = "TO_SPAWN_PARKHAUS_HAELT_PID"
ORDNER_VARIABLE = "TO_SPAWN_PARKHAUS_ORDNER"

_EINGANG = "eingang.lock"
_EINGANG_VORRANG = "eingang-gate.lock"
_BEDARF = "bedarf.json"
_BEDARF_SPERRE = "bedarf.lock"


@dataclass(frozen=True)
class Halter:
    """Ein aktiver Halter im Parkhaus (über alle von ihm gehaltenen Einheiten gruppiert, #1038)."""

    pid: int | None
    art: str
    einheiten: int
    seit: str
    plaetze: tuple[int, ...]
    cwd: str = ""

    def text(self) -> str:
        pid_text = f"pid {self.pid}" if self.pid is not None else "pid ?"
        teile = [f"{pid_text} {self.art} ({self.einheiten} Einheiten)"]
        if self.cwd:
            teile.append(self.cwd)
        if self.seit:
            teile.append(f"seit {self.seit}")
        return ", ".join(teile)


@dataclass(frozen=True)
class ParkhausStand:
    """Aktuelle Belegung des Parkhauses auf dieser Maschine (#1038)."""

    kapazitaet: int
    belegt: int
    halter: tuple[Halter, ...]
    gewichte: dict[str, int]
    ordner: Path
    gate_wartet: bool = False

    @property
    def frei(self) -> int:
        return max(0, self.kapazitaet - self.belegt)

    def zeilen(self) -> list[str]:
        """Lesbare Status-Zeilen für Diagnose und CLI."""
        kopf = f"parkhaus: {self.belegt} von {self.kapazitaet} Einheiten belegt ({self.ordner})"
        if self.gate_wartet:
            kopf += " [Gate wartet]"
        gew = ", ".join(f"{art}={wert}" for art, wert in self.gewichte.items())
        raus = [kopf, f"  gewichte: {gew}"]
        for eintrag in self.halter:
            raus.append(f"  halter: {eintrag.text()}")
        return raus

    def text(self) -> str:
        return "\n".join(self.zeilen())

    def __str__(self) -> str:
        return self.text()


class ParkhausVollError(TimeoutError):
    """Wartegrenze in :func:`platz` erreicht — kein freier Platz innerhalb von ``warte_max`` (#1038)."""

    def __init__(self, art: str, noetig: int, warte_max: float, belegung: ParkhausStand) -> None:
        self.art = art
        self.noetig = noetig
        self.warte_max = warte_max
        self.stand = belegung
        halter_text = "; ".join(h.text() for h in belegung.halter) or "keine"
        zusatz = ", Gate wartet" if belegung.gate_wartet else ""
        super().__init__(
            f"Parkhaus voll: Wartegrenze {warte_max:g} s für {art} ({noetig} Einheiten) erreicht "
            f"({belegung.belegt}/{belegung.kapazitaet} belegt{zusatz}; Halter: {halter_text})"
        )


def einheiten(gesamt_mib: int | None, kerne: int | None) -> int:
    """Plätze einer Maschine: ``min(RAM in GiB, 2 × Kerne)`` minus ⅓ Puffer, mindestens 1.

    Ist nur ein Wert unbekannt (``None``), zählt der andere allein; sind beide unbekannt,
    gibt es vorsichtig genau 1 Einheit.
    """
    teile = []
    if gesamt_mib is not None:
        teile.append(gesamt_mib // EINHEIT_MIB)
    if kerne is not None:
        teile.append(kerne * EINHEITEN_JE_KERN)
    if not teile:
        return 1
    roh = min(teile)
    return max(1, roh - roh // PUFFER_TEILER)


def kapazitaet() -> int:
    """Gesamtzahl der Parkhaus-Einheiten auf dieser Maschine (Hardware minus Puffer, #1038)."""
    _, gesamt = speicher.system_speicher_mib()
    return einheiten(gesamt, speicher.cpu_kerne())


_maschine = kapazitaet


def ordner() -> Path:
    """Maschinenweiter Parkhaus-Ordner (nie im Repo/Klon)."""
    eigen = os.environ.get(ORDNER_VARIABLE)
    if eigen:
        return Path(eigen)
    cache = os.environ.get("XDG_CACHE_HOME")
    basis = Path(cache) if cache else config.heim_ordner() / ".cache"
    return basis / "to-spawn" / "parkhaus"


def _pruefe_art(art: str) -> None:
    if art not in ARTEN:
        raise ValueError(f"Unbekannte Art {art!r} — erlaubt: {', '.join(ARTEN)}")


def _pruefe_warte_max(warte_max: float | None) -> float | None:
    if warte_max is None:
        return None
    if isinstance(warte_max, bool) or not isinstance(warte_max, (int, float)):
        raise ValueError(f"warte_max muss eine Zahl >= 0 oder None sein, nicht {warte_max!r}")
    wert = float(warte_max)
    if math.isnan(wert) or wert < 0:
        raise ValueError(f"warte_max muss >= 0 sein, nicht {warte_max!r}")
    return wert


def haelt_platz(env: Mapping[str, str] | None = None) -> bool:
    """``True``, wenn dieser Prozess oder ein echter Vorfahr bereits einen Parkhaus-Platz hält (#1038).

    Prüft :data:`HAELT_VARIABLE` zusammen mit :data:`HAELT_PID_VARIABLE` gegen
    :func:`prozessbaum.eigene_pids`: eine aus einer fremden Shell geerbte Variable schaltet
    das Parkhaus nicht mehr still ab.
    """
    umg = os.environ if env is None else env
    if not (umg.get(HAELT_VARIABLE) or "").strip():
        return False
    pid_text = (umg.get(HAELT_PID_VARIABLE) or "").strip()
    if not pid_text.isdigit():
        return False
    pid = int(pid_text)
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    return pid in prozessbaum.eigene_pids()


def _bedarf_lesen(datei: Path) -> dict[str, list[int]]:
    try:
        daten = json.loads(datei.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as fehler:
        log.warning("Bedarf-Datei %s unlesbar, nutze Startwerte: %s", datei, fehler)
        return {}
    if not isinstance(daten, dict):
        return {}
    return {k: [int(x) for x in v if isinstance(x, int) and x > 0] for k, v in daten.items() if isinstance(v, list)}


def gewicht(art: str) -> int:
    """Einheiten, die ein Lauf der Art belegt: Maximum der letzten Messungen (sonst Startwert)."""
    _pruefe_art(art)
    messungen = _bedarf_lesen(ordner() / _BEDARF).get(art, [])[-LETZTE_MESSUNGEN:]
    bedarf = max(messungen) if messungen else ARTEN[art]
    return min(max(1, math.ceil(bedarf / EINHEIT_MIB)), kapazitaet())


def bedarf_merken(art: str, spitze_mib: int) -> None:
    """Merkt die gemessene Spitze eines Laufs; ältere als die letzten 5 fallen weg."""
    _pruefe_art(art)
    if not isinstance(spitze_mib, int) or spitze_mib <= 0:
        raise ValueError(f"Spitze muss eine positive Zahl MiB sein, nicht {spitze_mib!r}")
    basis = ordner()
    with sperre.halte(basis / _BEDARF_SPERRE, warten=10) as gehalten:
        if not gehalten:
            log.warning("Bedarf %s (%d MiB) nicht gemerkt: Bedarf-Sperre belegt", art, spitze_mib)
            return
        datei = basis / _BEDARF
        daten = _bedarf_lesen(datei)
        daten[art] = [*daten.get(art, []), spitze_mib][-LETZTE_MESSUNGEN:]
        manifest.schreibe_atomar(datei, dict(daten))


def _meta_pfad(basis: Path, nr: int) -> Path:
    return basis / f"platz-{nr:02d}.json"


def _meta_schreiben(basis: Path, nummern: Sequence[int], art: str) -> None:
    """Schreibt Halter-Metadaten atomar in die Begleitdateien der gehaltenen Plätze (nur unter gehaltener Sperre)."""
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = ""
    pid = os.getpid()
    daten: dict[str, Any] = {
        "pid": pid,
        "art": art,
        "einheiten": len(nummern),
        "seit": bau_log.jetzt(),
        "cwd": cwd,
    }
    start = prozessbaum.startzeit(pid)
    if start is not None:
        daten["startzeit"] = start
    for nr in nummern:
        pfad = _meta_pfad(basis, nr)
        try:
            manifest.schreibe_atomar(pfad, daten)
        except OSError as fehler:
            log.warning("Parkhaus-Metadaten %s nicht geschrieben: %s", pfad, fehler)
            # Verwaiste Begleitdatei eines Vorhalters entfernen, damit sie nicht dem neuen Halter zugerechnet wird.
            with contextlib.suppress(OSError):
                pfad.unlink(missing_ok=True)


def _meta_entfernen(basis: Path, nummern: Sequence[int]) -> None:
    """Entfernt Begleitdateien vor der Sperr-Freigabe; Fehler (z. B. Leser unter Windows) werden ignoriert."""
    for nr in nummern:
        with contextlib.suppress(OSError):
            _meta_pfad(basis, nr).unlink(missing_ok=True)


def _meta_lesen(datei: Path) -> tuple[int, str, str, str] | None:
    """Liest ``(pid, art, seit, cwd)`` aus einer Begleitdatei; fehlend/kaputt/toter Halter ⇒ ``None``."""
    try:
        daten = json.loads(datei.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(daten, dict):
        return None
    pid = daten.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    start = daten.get("startzeit")
    erwartet_start = start if isinstance(start, int) and not isinstance(start, bool) else None
    if not prozessbaum.aktiv(pid, erwartet_start=erwartet_start):
        return None
    art = str(daten.get("art") or "?")
    seit = str(daten.get("seit") or "")
    cwd = str(daten.get("cwd") or "")
    return pid, art, seit, cwd


def stand() -> ParkhausStand:
    """Aktuelle Belegung des Parkhauses samt Halter-Metadaten (legt keine Ordner/Dateien an, #1038)."""
    basis = ordner()
    gesamt = kapazitaet()
    gewichte = {art: gewicht(art) for art in ARTEN}
    belegt = 0
    gruppen: dict[tuple[int, str, str, str], list[int]] = {}
    unbekannt: list[int] = []
    gate_wartet = False
    if basis.is_dir():
        for pfad in sorted(basis.glob("platz-*.lock")):
            nr_text = pfad.stem.removeprefix("platz-")
            if not nr_text.isdigit():
                continue
            nr = int(nr_text)
            with sperre.halte(pfad) as frei:
                if frei:
                    continue
            belegt += 1
            meta = _meta_lesen(pfad.with_suffix(".json"))
            if meta is not None:
                gruppen.setdefault(meta, []).append(nr)
            else:
                unbekannt.append(nr)
        vorrang_pfad = basis / _EINGANG_VORRANG
        if vorrang_pfad.is_file():
            with sperre.halte(vorrang_pfad) as frei:
                gate_wartet = not frei
    halter_liste = [
        Halter(pid=pid, art=art, einheiten=len(nrn), seit=seit, plaetze=tuple(nrn), cwd=cwd)
        for (pid, art, seit, cwd), nrn in gruppen.items()
    ]
    if unbekannt:
        halter_liste.append(Halter(pid=None, art="?", einheiten=len(unbekannt), seit="", plaetze=tuple(unbekannt)))
    return ParkhausStand(
        kapazitaet=gesamt,
        belegt=belegt,
        halter=tuple(halter_liste),
        gewichte=gewichte,
        ordner=basis,
        gate_wartet=gate_wartet,
    )


def _sammeln(basis: Path, gesamt: int, noetig: int) -> tuple[contextlib.ExitStack | None, list[int], int]:
    """Ein Versuch, ``noetig`` Plätze zu halten: (Halter, Nummern, 0) oder (None, [], Zahl belegter Plätze)."""
    gehalten = contextlib.ExitStack()
    nummern: list[int] = []
    try:
        for nr in range(gesamt):
            einzel = contextlib.ExitStack()
            if einzel.enter_context(sperre.halte(basis / f"platz-{nr:02d}.lock")):
                gehalten.push(einzel)
                nummern.append(nr)
                if len(nummern) == noetig:
                    return gehalten.pop_all(), nummern, 0
            else:
                einzel.close()
    finally:
        gehalten.close()
    return None, [], gesamt - len(nummern)


def _belegen(
    basis: Path,
    art: str,
    gesamt: int,
    noetig: int,
    warte_max: float | None,
) -> tuple[contextlib.ExitStack, list[int], bool, float]:
    """Sammelt ``noetig`` Plätze mit Gate-Vorrang und optionaler Wartegrenze ``warte_max``."""
    beginn = time.monotonic()
    frist = None if (warte_max is None or math.isinf(warte_max)) else beginn + warte_max
    vorrang = art in VORRANG_ARTEN
    eingang = basis / (_EINGANG_VORRANG if vorrang else _EINGANG)
    vorrang_datei = basis / _EINGANG_VORRANG

    def _versuch() -> tuple[contextlib.ExitStack | None, list[int], str]:
        if not vorrang:
            # Nicht-blockierende Prüfung: nie über sleep() halten → azyklische Sperrfolge, kein Deadlock.
            with sperre.halte(vorrang_datei) as kein_gate:
                if not kein_gate:
                    return None, [], "Gate wartet am Eingang"
                halter, nummern, belegt = _sammeln(basis, gesamt, noetig)
                return halter, nummern, f"{belegt}/{gesamt} belegt"
        halter, nummern, belegt = _sammeln(basis, gesamt, noetig)
        return halter, nummern, f"{belegt}/{gesamt} belegt"

    def _abbruch() -> NoReturn:
        assert warte_max is not None
        raise ParkhausVollError(art, noetig, warte_max, stand())

    def _rest() -> float:
        return math.inf if frist is None else max(0.0, frist - time.monotonic())

    # 1. Sofortiger Versuch: ist der eigene Eingang frei, direkt weiterhalten (keine Lücke).
    # ponytail: normale Wartende per Polling, keine strenge FIFO-Reihenfolge untereinander;
    # Gate hat über eingang-gate.lock Vorrang vor normalen Wartenden (#1038).
    abgelaufen = False
    with sperre.halte(eingang) as vorn:
        if vorn:
            halter, nummern, lage = _versuch()
            if halter is not None:
                return halter, nummern, False, beginn
            if _rest() <= 0:
                abgelaufen = True
            else:
                log.info("wartet auf Platz %s (%d Einheiten), %s", art, noetig, lage)
                while True:
                    rest = _rest()
                    if rest <= 0:
                        abgelaufen = True
                        break
                    time.sleep(min(WARTE_TAKT_S, rest))
                    halter, nummern, _ = _versuch()
                    if halter is not None:
                        return halter, nummern, True, beginn
    if abgelaufen:
        _abbruch()

    # 2. Eingang war belegt: anstehen bis frei oder Frist abgelaufen.
    if _rest() <= 0:
        _abbruch()
    lage = "Eingang belegt" if vorrang else "Eingang belegt, andere warten schon"
    log.info("wartet auf Platz %s (%d Einheiten), %s", art, noetig, lage)
    with sperre.halte(eingang, warten=_rest()) as vorn:
        if vorn:
            while True:
                halter, nummern, _ = _versuch()
                if halter is not None:
                    return halter, nummern, True, beginn
                rest = _rest()
                if rest <= 0:
                    break
                time.sleep(min(WARTE_TAKT_S, rest))
    # Erst nach Freigabe der Eingangs-Sperre den Stand lesen (damit gate_wartet nicht sich selbst zählt).
    _abbruch()


@contextlib.contextmanager
def platz(art: str, *, warte_max: float | None = None) -> Iterator[None]:
    """Hält Plätze für einen Lauf der Art ``art`` bis zum Block-Ende; wartet, bis sie frei sind.

    Unbekannte Art oder ungültiges ``warte_max`` ⇒ ``ValueError``. Hält dieser Prozess oder ein
    echter Vorfahr bereits einen Platz (:func:`haelt_platz`) ⇒ No-Op. Mit ``warte_max`` (Sekunden)
    bricht der Aufruf nach Frist mit :class:`ParkhausVollError` (Unterklasse von ``TimeoutError``) ab.
    """
    _pruefe_art(art)
    grenze = _pruefe_warte_max(warte_max)
    if haelt_platz():
        yield
        return
    basis = ordner()
    gesamt = kapazitaet()
    noetig = gewicht(art)
    halter, nummern, gemeldet, beginn = _belegen(basis, art, gesamt, noetig, grenze)
    alt_art = os.environ.get(HAELT_VARIABLE)
    alt_pid = os.environ.get(HAELT_PID_VARIABLE)
    try:
        with halter:
            if gemeldet:
                log.info("Platz %s bekommen nach %.1f s", art, time.monotonic() - beginn)
            _meta_schreiben(basis, nummern, art)
            os.environ[HAELT_VARIABLE] = art
            os.environ[HAELT_PID_VARIABLE] = str(os.getpid())
            try:
                yield
            finally:
                _meta_entfernen(basis, nummern)
    finally:
        if alt_art is None:
            os.environ.pop(HAELT_VARIABLE, None)
        else:
            os.environ[HAELT_VARIABLE] = alt_art
        if alt_pid is None:
            os.environ.pop(HAELT_PID_VARIABLE, None)
        else:
            os.environ[HAELT_PID_VARIABLE] = alt_pid


class _Speicherzaehler(ctypes.Structure):
    """``PROCESS_MEMORY_COUNTERS`` aus psapi."""

    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


@functools.cache
def _kernel32() -> Any:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    zeiger = ctypes.c_void_p
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong], zeiger
    kernel.CloseHandle.argtypes = [zeiger]
    kernel.K32GetProcessMemoryInfo.argtypes = [zeiger, ctypes.POINTER(_Speicherzaehler), ctypes.c_ulong]
    kernel.K32GetProcessMemoryInfo.restype = ctypes.c_int
    return kernel


def _rss_bytes(pid: int) -> int:
    """Resident Set (Linux ``VmRSS``) bzw. Working Set (Windows) eines Prozesses; 0 = nicht lesbar."""
    if sys.platform == "win32":
        kernel = _kernel32()
        griff = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not griff:
            return 0
        try:
            zaehler = _Speicherzaehler()
            zaehler.cb = ctypes.sizeof(zaehler)
            if not kernel.K32GetProcessMemoryInfo(griff, ctypes.byref(zaehler), zaehler.cb):
                return 0
            return int(zaehler.WorkingSetSize)
        finally:
            kernel.CloseHandle(griff)
    try:
        for zeile in Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines():
            if zeile.startswith("VmRSS:"):
                return int(zeile.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def baum_rss_mib(pid: int) -> int:
    """Summe RSS von ``pid`` und allen Nachfahren in MiB (aufgerundet); Unlesbares zählt 0."""
    try:
        pids = prozessbaum.baum(pid)
    except OSError:
        pids = [pid]
    return math.ceil(sum(_rss_bytes(p) for p in pids) / (1024 * 1024))


def ausfuehren(art: str, befehl: Sequence[str], *, warte_max: float | None = None) -> int:
    """Führt ``befehl`` innerhalb von :func:`platz` aus und gibt dessen Exit-Code zurück.

    Misst alle :data:`MESS_TAKT_S` die RSS-Summe des Prozessbaums und merkt die Spitze per
    :func:`bedarf_merken`. Nicht startbar ⇒ :data:`NICHT_STARTBAR_EXIT`; Wartegrenze
    ``warte_max`` abgelaufen ⇒ :data:`VOLL_EXIT`; Strg+C ⇒ Kind-Baum beenden, 130.
    Unbekannte Art, ungültiges ``warte_max`` oder leerer Befehl ⇒ ``ValueError``.
    """
    _pruefe_art(art)
    grenze = _pruefe_warte_max(warte_max)
    if not befehl:
        raise ValueError("Befehl fehlt: platz <art> -- <befehl…>")
    spitze = 0
    try:
        with platz(art, warte_max=grenze):
            try:
                kind = starter.starte(list(befehl), notnagel=None)
            except OSError as fehler:
                log.error("Befehl nicht startbar: %s (%s)", befehl[0], fehler)
                return NICHT_STARTBAR_EXIT
            try:
                while True:
                    spitze = max(spitze, baum_rss_mib(kind.pid))
                    try:
                        code = kind.wait(timeout=MESS_TAKT_S)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            except KeyboardInterrupt:
                prozessbaum.baum_beenden(kind.pid)
                return 130
            except BaseException:
                prozessbaum.baum_beenden(kind.pid)
                raise
    except ParkhausVollError as fehler:
        log.error("%s", fehler)
        return VOLL_EXIT
    if spitze > 0:
        bedarf_merken(art, spitze)
    return code
