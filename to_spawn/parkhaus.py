"""Parkhaus für teure Aktionen (#1035): begrenzt, wie viele schwere Läufe je Maschine gleichzeitig laufen.

Eine Tür: ``with parkhaus.platz("voll"|"gate"|"browser"):`` wartet, bis genug Plätze frei
sind, und hält sie bis zum Block-Ende. Wer im Block weitere Prozesse startet, vererbt die
Umgebungs-Variable :data:`HAELT_VARIABLE`; ein Kind, das selbst ``platz`` aufruft, nimmt
dann keinen zweiten Platz (kein Verklemmen). Gemessener Bedarf einer Art fließt über
:func:`bedarf_merken` ins Gewicht späterer Läufe.

Versteckt wird hier:
- die Rechnung: 1 Einheit = 1 GiB RAM und ½ Kern, ⅓ Puffer (für Claude-Sessions & Co.),
  mindestens 1 Einheit (:func:`einheiten`);
- die Arten mit vorsichtigen Startwerten und das Gewicht = Maximum der letzten 5 Messungen
  (:func:`gewicht`), gekappt auf ``[1, einheiten]``;
- die Mechanik: je Einheit eine Sperrdatei ``platz-NN.lock`` im Parkhaus-Ordner, gesperrt
  nur über :func:`to_spawn.sperre.halte` — ein toter Halter gibt seine Plätze mit dem
  Prozess frei. Belegen ist alles oder nichts; die Eingangs-Sperre ``eingang.lock`` lässt nur
  den vordersten Wartenden sammeln, kleine Arten überholen keinen wartenden großen.

Wartende schreiben genau eine Log-Zeile beim Warte-Beginn und eine beim Bekommen.
Parkhaus-Ordner: ``TO_SPAWN_PARKHAUS_ORDNER``, sonst neben dem Platz-Zettel von
:mod:`to_spawn.speicher` (``$XDG_CACHE_HOME`` bzw. ``~/.cache``) unter ``to-spawn/parkhaus``.
Test-Nähte: :data:`WARTE_TAKT_S`, Hardware über die Test-Türen von :mod:`to_spawn.speicher`.

CLI-Tür :func:`ausfuehren` (``to_spawn.py platz <art> -- <befehl…>``): derselbe Platz um einen
Befehl, misst dabei die Spitze des Arbeitsspeichers (RSS) im Prozessbaum und merkt sie als Bedarf.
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
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from to_spawn import config, prozessbaum, speicher, sperre

log = logging.getLogger("to_spawn.parkhaus")

#: RAM einer Einheit.
EINHEIT_MIB = 1024
#: Einheiten je CPU-Kern (eine Einheit = ½ Kern).
EINHEITEN_JE_KERN = 2
#: Anteil, der als Puffer frei bleibt (Teiler: roh // 3).
PUFFER_TEILER = 3
#: Vorsichtiger Bedarf je Art ohne Messung (MiB).
ARTEN: dict[str, int] = {"voll": 4096, "gate": 4096, "browser": 2048}
#: So viele letzte Messungen zählen fürs Gewicht.
LETZTE_MESSUNGEN = 5
#: Abstand zwischen zwei Sammel-Versuchen des vordersten Wartenden.
WARTE_TAKT_S = 0.5
#: Abstand zwischen zwei RSS-Messungen des Prozessbaums in :func:`ausfuehren`.
MESS_TAKT_S = 2.0
#: Exit-Code, wenn der Befehl gar nicht startet (wie die Shell).
NICHT_STARTBAR_EXIT = 127
#: Von einem Halter für seine Kinder gesetzt: Kinder nehmen keinen eigenen Platz.
HAELT_VARIABLE = "TO_SPAWN_PARKHAUS_HAELT"
ORDNER_VARIABLE = "TO_SPAWN_PARKHAUS_ORDNER"

_EINGANG = "eingang.lock"
_BEDARF = "bedarf.json"
_BEDARF_SPERRE = "bedarf.lock"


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


def _maschine() -> int:
    _, gesamt = speicher.system_speicher_mib()
    return einheiten(gesamt, speicher.cpu_kerne())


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
    return min(max(1, math.ceil(bedarf / EINHEIT_MIB)), _maschine())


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
        zwischen = datei.with_name(f"{_BEDARF}.{os.getpid()}.tmp")
        zwischen.write_text(json.dumps(daten, ensure_ascii=False), encoding="utf-8")
        os.replace(zwischen, datei)


def _sammeln(basis: Path, gesamt: int, noetig: int) -> tuple[contextlib.ExitStack | None, int]:
    """Ein Versuch, ``noetig`` Plätze zu halten: (Halter, 0) oder (None, Zahl belegter Plätze)."""
    gehalten = contextlib.ExitStack()
    frei = 0
    try:
        for nr in range(gesamt):
            einzel = contextlib.ExitStack()
            if einzel.enter_context(sperre.halte(basis / f"platz-{nr:02d}.lock")):
                gehalten.push(einzel)
                frei += 1
                if frei == noetig:
                    return gehalten.pop_all(), 0
            else:
                einzel.close()
    finally:
        gehalten.close()
    return None, gesamt - frei


@contextlib.contextmanager
def platz(art: str) -> Iterator[None]:
    """Hält Plätze für einen Lauf der Art ``art`` bis zum Block-Ende; wartet, bis sie frei sind.

    Unbekannte Art ⇒ ``ValueError``. Schon in einem Halter (Env :data:`HAELT_VARIABLE`) ⇒ nichts.
    """
    _pruefe_art(art)
    if os.environ.get(HAELT_VARIABLE):
        yield
        return
    basis = ordner()
    gesamt = _maschine()
    noetig = gewicht(art)
    beginn = time.monotonic()
    gemeldet = False
    halter: contextlib.ExitStack | None = None
    eingang = basis / _EINGANG
    # ponytail: Eingang per Polling, keine strenge FIFO-Reihenfolge unter mehreren Wartenden;
    # Ticket-Nummern im Ordner, falls Reihenfolge je zählt.
    lage = "Eingang belegt, andere warten schon"
    with sperre.halte(eingang) as vorn:
        if vorn:
            halter, belegt = _sammeln(basis, gesamt, noetig)
            lage = f"{belegt}/{gesamt} belegt"
    if halter is None:
        log.info("wartet auf Platz %s (%d Einheiten), %s", art, noetig, lage)
        gemeldet = True
        with sperre.halte(eingang, warten=math.inf):
            while True:
                halter, _ = _sammeln(basis, gesamt, noetig)
                if halter is not None:
                    break
                time.sleep(WARTE_TAKT_S)
    if gemeldet:
        log.info("Platz %s bekommen nach %.1f s", art, time.monotonic() - beginn)
    alt = os.environ.get(HAELT_VARIABLE)
    os.environ[HAELT_VARIABLE] = art
    try:
        with halter:
            yield
    finally:
        if alt is None:
            os.environ.pop(HAELT_VARIABLE, None)
        else:
            os.environ[HAELT_VARIABLE] = alt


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


def ausfuehren(art: str, befehl: Sequence[str]) -> int:
    """Führt ``befehl`` innerhalb von :func:`platz` aus und gibt dessen Exit-Code zurück.

    Misst alle :data:`MESS_TAKT_S` die RSS-Summe des Prozessbaums und merkt die Spitze per
    :func:`bedarf_merken`. Nicht startbar ⇒ :data:`NICHT_STARTBAR_EXIT`; Strg+C ⇒ Kind-Baum
    beenden, 130. Unbekannte Art oder leerer Befehl ⇒ ``ValueError``.
    """
    _pruefe_art(art)
    if not befehl:
        raise ValueError("Befehl fehlt: platz <art> -- <befehl…>")
    spitze = 0
    with platz(art):
        try:
            kind = subprocess.Popen(list(befehl), **prozessbaum.fensterlos())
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
    if spitze > 0:
        bedarf_merken(art, spitze)
    return code
