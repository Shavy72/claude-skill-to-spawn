"""Windows-Wissen des Hausmeisters (#1373, Laptop-Ordner ``C:/dev/wt-*``).

Nur :mod:`to_spawn.hausmeister` ruft dieses Modul; die Lösch-Regeln leben allein dort.
Hier steckt, wie man unter Windows erkennt, ob ein Prozess im Ordner arbeitet
(CIM-Prozessliste, Umbenennungs-Probe), wie die Sperre gegen parallele Läufe geht
(:func:`to_spawn.sperre.halte`) und wie ``rmtree`` Nur-Lese-Dateien wegbekommt. Was einen Ordner
festhält, meldet :class:`Bleibt`; ``hausmeister`` übersetzt es in seine Regel-Sprache.

Test-Nähte: :data:`_POWERSHELL`, :data:`PS_ZEITLIMIT_S`, :data:`_umbenennen`, :data:`_msvcrt`
(gesetzt = erzwingt den msvcrt-Zweig von :mod:`to_spawn.sperre` mit diesem Modul).
"""

from __future__ import annotations

import json
import logging
import ntpath
import os
import re
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from to_spawn import prozessbaum
from to_spawn import sperre as _sperre

log = logging.getLogger("to_spawn.hausmeister.windows")

#: Zeitlimit der PowerShell-Prozessliste in Sekunden.
PS_ZEITLIMIT_S = 60
_POWERSHELL = "powershell"
_umbenennen: Callable[[str | Path, str | Path], None] = os.rename
_msvcrt: Any = None


class Bleibt(Exception):
    """Der Ordner bleibt (Grund für Menschen); ``fehler`` = unklarer Zustand statt Regel."""

    def __init__(
        self,
        grund: str,
        *,
        fuer_mensch: bool = False,
        fuer_david: bool = False,  # Übergangs-Alias (#325)
        fehler: bool = False,
    ) -> None:
        super().__init__(grund)
        self.grund = grund
        self.fuer_mensch = bool(fuer_mensch or fuer_david)  # Übergangs-Alias (#325)
        self.fehler = fehler

    @property
    def fuer_david(self) -> bool:  # Übergangs-Alias (#325)
        """Übergangs-Alias für :attr:`fuer_mensch` (#325)."""
        return self.fuer_mensch


def langpfad_text(pfad: str | Path) -> str:
    """Wandelt einen absoluten Windows-Pfad in Extended-Length-Form (``\\\\?\\…`` bzw.
    ``\\\\?\\UNC\\…``) um (#995), damit Windows-API-Aufrufe nicht an ``MAX_PATH`` (260 Zeichen,
    ``WinError 206``) scheitern.

    Bereits präfigierte Pfade (``\\\\?\\``, ``\\\\.\\``) und Nicht-Windows-Pfade (z. B. POSIX
    ``/…``) bleiben unverändert.
    """
    roh = str(pfad)
    if roh.startswith(("\\\\?\\", "\\\\.\\")):
        return roh
    if roh.startswith("/") and not roh.startswith("//"):
        return roh
    mit_backslash = roh.replace("/", "\\")
    if mit_backslash.startswith(("\\\\?\\", "\\\\.\\")):
        return mit_backslash
    if os.name == "nt" and not ntpath.isabs(mit_backslash):
        mit_backslash = os.path.abspath(mit_backslash)
    norm = ntpath.normpath(mit_backslash)
    if norm.startswith("\\\\"):
        return "\\\\?\\UNC\\" + norm[2:]
    if len(norm) >= 3 and norm[1] == ":" and norm[2] == "\\" and norm[0].isalpha():
        return "\\\\?\\" + norm
    return roh


def langpfad(pfad: str | Path) -> str:
    """Liefert unter Windows die Extended-Length-Form (:func:`langpfad_text`), sonst ``str(pfad)``."""
    if os.name == "nt":
        return langpfad_text(pfad)
    return str(pfad)


def langpfad_entfernen(pfad: str | Path) -> str:
    """Entfernt den Windows-Extended-Length-Vorsatz (``\\\\?\\`` bzw. ``\\\\?\\UNC\\`` → ``\\\\``) (#995)."""
    text = str(pfad)
    if text.startswith("\\\\?\\"):
        rest = text[4:]
        if rest[:4].lower() == "unc\\":
            return "\\\\" + rest[4:]
        return rest
    if text.startswith("//?/"):
        rest = text[4:]
        if rest[:4].lower() == "unc/":
            return "//" + rest[4:]
        return rest
    return text


def pfad_norm(pfad: str | Path) -> str:
    """Text-Vergleichsform für Windows-Pfade: ``/`` statt Backslash, klein, ohne
    ``\\\\?\\``-Vorsatz und Schluss-``/``. Löst nichts auf (siehe :func:`pfad_echt`)."""
    text = langpfad_entfernen(str(pfad).replace("\\", "/"))
    return text.rstrip("/").lower()


def pfad_echt(pfad: str | Path) -> tuple[str, bool]:
    """Kanonische Vergleichsform: ``realpath`` (lange statt 8.3-Namen, Junctions/Symlinks
    aufgelöst), dann :func:`pfad_norm`. Zweiter Wert ``False`` = nicht ganz auflösbar
    (Pfad weg, Fehler); dann steht hier die Teil-Auflösung (existierender Anfang aufgelöst)
    bzw. die Text-Form — der Aufrufer darf daraus nie „frei“ folgern, wenn sie trifft."""
    try:
        return pfad_norm(os.path.realpath(pfad, strict=True)), True
    except (OSError, ValueError):
        pass
    try:
        return pfad_norm(os.path.realpath(pfad)), False
    except (OSError, ValueError):
        return pfad_norm(pfad), False


def _liegt_in(pfad: str, ordner: str) -> bool:
    """``pfad`` ist ``ordner`` oder liegt darin (beide :func:`pfad_norm`-Form), Vergleich
    je Pfad-Teil: ``wt-12`` trifft nicht ``wt-123``."""
    teile = ordner.split("/")
    return pfad.split("/")[: len(teile)] == teile


#: Lauf-Zwischenspeicher für die CIM-Prozessliste (gesetzt über :func:`prozess_lauf_cache`).
#: ``None`` = kein Cache aktiv (jeder Aufruf liest frisch); nie über Läufe hinweg (#781).
_PROZESSE_CACHE: ContextVar[dict[str, list[tuple[int | None, str | None, str | None]] | Bleibt] | None] = ContextVar(
    "hausmeister_windows_prozesse_cache",
    default=None,
)
#: Optionale monotone Frist (``time.monotonic()``-Zielzeit) für :func:`_prozesse` (#1003).
_PROZESSE_FRIST: ContextVar[float | None] = ContextVar(
    "hausmeister_windows_prozesse_frist",
    default=None,
)


@contextmanager
def prozess_lauf_cache(*, aktiv: bool = True, frist: float | None = None) -> Iterator[None]:
    """Aktiviert (``aktiv=True``) oder pausiert (``aktiv=False``, z. B. für Gegenproben vor dem
    Löschen) den Lauf-Zwischenspeicher für :func:`_prozesse` (#781).

    Die CIM-Prozessliste wird beim ersten Aufruf im Lauf einmal ermittelt und für weitere
    Zielordner desselben Laufs wiederverwendet. Gilt nur innerhalb des Blocks. Mit ``frist``
    (``time.monotonic()``-Zielzeit, #1003) wird das PowerShell-Zeitlimit zusätzlich auf die
    verbleibende Restzeit begrenzt.
    """
    token = _PROZESSE_CACHE.set({} if aktiv else None)
    frist_token = _PROZESSE_FRIST.set(frist) if frist is not None else None
    try:
        yield
    finally:
        if frist_token is not None:
            _PROZESSE_FRIST.reset(frist_token)
        _PROZESSE_CACHE.reset(token)


def _prozesse_gecacht() -> list[tuple[int | None, str | None, str | None]]:
    """CIM-Prozessliste aus :func:`prozess_lauf_cache` oder frisch über :func:`_prozesse`."""
    cache = _PROZESSE_CACHE.get()
    if cache is None:
        return _prozesse()
    if "wert" not in cache:
        try:
            cache["wert"] = _prozesse()
        except Bleibt as fehler:
            cache["wert"] = fehler
            raise
    wert = cache["wert"]
    if isinstance(wert, Bleibt):
        raise wert
    return wert


def kein_prozess(ordner: Path) -> None:
    """Prozessliste per CIM: :class:`Bleibt`, wenn ``ExecutablePath`` im Ordner liegt oder
    ``CommandLine`` den Ordnerpfad enthält (Groß/Klein egal, ``/`` = Backslash; ``wt-13``
    trifft nicht ``wt-130``). Die cwd steht dort nicht — sie kommt aus dem PEB jedes
    Prozesses (:func:`_kein_arbeitsordner_drin`, auch trocken; fängt Git-Bash/MSYS, die die
    Umbenennungs-Probe nicht sperren). Offene Dateien zeigt nur :func:`umbenennen_probe`
    (nur im echten Lauf, sie fasst den Ordner an)."""
    o = pfad_norm(ordner)
    im_text = re.compile(re.escape(o) + r"(?![^/\s\"'])")
    for pid, befehl, exe in _prozesse_gecacht():
        if pid == os.getpid():
            continue  # dieser Lauf selbst (z. B. Ordner als CLI-Argument)
        exe_n = pfad_norm(exe) if exe else ""
        if exe_n == o or exe_n.startswith(o + "/") or (befehl and im_text.search(pfad_norm(befehl))):
            raise Bleibt(f"Prozess {pid} arbeitet im Ordner oder hat Dateien offen")
    if sys.platform == "win32":  # PEB gibt es nur auf echtem Windows (Tests simulieren win32)
        _kein_arbeitsordner_drin(ordner)


def _kein_arbeitsordner_drin(ordner: Path) -> None:
    """:class:`Bleibt`, wenn ein Prozess in ``ordner`` steht (cwd ist der Ordner oder darin).

    Entscheidend ist die Identität des Ordners, in dem der Prozess wirklich steht
    (:func:`to_spawn.prozessbaum.arbeitsordner_in_windows`, cwd-Griff aus dem PEB): eine danach
    entfernte oder umgebogene Junction oder eine cwd ``\\\\localhost\\C$\\…`` ändern daran nichts,
    und ein veralteter cwd-Text nach Umbenennen hält kein neues leeres Ziel mehr unnötig fest
    (#259). Nicht feststellbar (Griff nicht zu übernehmen, Kennung unlesbar, cwd unlesbar) ⇒ bleibt
    mit Fehler. Nicht-MSYS-Prozesse, die sich nicht öffnen lassen (fremd, erhöht), fehlen schon in
    der Liste, ebenso unlesbare Nicht-MSYS-Prozesse fremder Benutzer (#552); nicht zu öffnende
    MSYS-/Cygwin-Prozesse stehen dagegen mit ``text=None, drin=None`` in der Liste und sperren
    fail-closed (#243)."""
    try:
        befunde = prozessbaum.arbeitsordner_in_windows(ordner)
    except OSError as fehler:
        raise Bleibt(f"Prozessliste nicht lesbar ({fehler})", fehler=True) from None
    for pid, befund in befunde.items():
        if pid == os.getpid():
            continue  # dieser Lauf selbst
        if befund.text is None:
            zusatz = f" ({befund.grund})" if befund.grund else ""
            raise Bleibt(f"Prozess {pid}: Arbeitsordner nicht lesbar{zusatz}", fehler=True)
        if befund.drin:
            raise Bleibt(f"Prozess {pid} arbeitet im Ordner oder hat Dateien offen")
        if befund.drin is None:
            raise Bleibt(f"Prozess {pid}: Arbeitsordner nicht prüfbar ({befund.grund})", fehler=True)


def _prozesse() -> list[tuple[int | None, str | None, str | None]]:
    """``(ProcessId, CommandLine, ExecutablePath)`` aller Prozesse; :class:`Bleibt` mit
    Fehler, wenn PowerShell fehlt, hängt oder Unlesbares liefert."""
    zeitlimit: float = float(PS_ZEITLIMIT_S)
    frist = _PROZESSE_FRIST.get()
    if frist is not None:
        rest = frist - time.monotonic()
        if rest <= 0:
            raise Bleibt("Prozessliste abgebrochen (Zeitgrenze überschritten)", fehler=True)
        zeitlimit = min(zeitlimit, rest)
    # Ausgabe fest auf UTF-8 (#1496): Windows PowerShell 5.1 schreibt sonst in der
    # Konsolen-Codepage und macht aus „…“ in einer CommandLine nacktes " — kaputtes JSON.
    befehl = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine,ExecutablePath | ConvertTo-Json -Compress"
    )
    try:
        lauf = subprocess.run(
            [_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", befehl],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=zeitlimit,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as fehler:
        raise Bleibt(f"Prozessliste nicht lesbar (PowerShell: {fehler})", fehler=True) from None
    if lauf.returncode != 0:
        raise Bleibt(
            f"Prozessliste nicht lesbar (PowerShell Exit {lauf.returncode})",
            fehler=True,
        )
    kaputt = Bleibt("Prozessliste nicht lesbar (PowerShell-JSON)", fehler=True)
    try:
        daten = json.loads(lauf.stdout)
    except ValueError:
        raise kaputt from None
    if isinstance(daten, dict):
        daten = [daten]  # ConvertTo-Json: ein Prozess ⇒ Objekt statt Liste
    if not isinstance(daten, list) or not all(isinstance(e, dict) for e in daten):
        raise kaputt
    return [
        (
            e["ProcessId"] if isinstance(e.get("ProcessId"), int) else None,
            e["CommandLine"] if isinstance(e.get("CommandLine"), str) else None,
            e["ExecutablePath"] if isinstance(e.get("ExecutablePath"), str) else None,
        )
        for e in daten
    ]


def umbenennen_probe(ordner: Path) -> None:
    """Ordner kurz auf ``<name>.hausmeister-probe`` und zurück. Windows verweigert das
    Umbenennen, solange ein Prozess darin arbeitet oder eine Datei offen hat ⇒ bleibt."""
    probe = ordner.with_name(ordner.name + ".hausmeister-probe")
    ordner_os: str | Path = langpfad(ordner) if os.name == "nt" else ordner
    probe_os: str | Path = langpfad(probe) if os.name == "nt" else probe
    if os.path.lexists(probe_os):
        raise Bleibt(f"Probe-Ziel {probe} existiert schon", fehler=True)
    try:
        _umbenennen(ordner_os, probe_os)
    except PermissionError:
        raise Bleibt("Ordner in Benutzung (Windows verweigert das Umbenennen)") from None
    except OSError as fehler:
        raise Bleibt(f"Umbenennungs-Probe gescheitert: {fehler}", fehler=True) from None
    try:
        _umbenennen(probe_os, ordner_os)
    except OSError as fehler:
        log.error(
            "Hausmeister: Rückbenennen gescheitert — Ordner liegt jetzt unter %s "
            "statt %s (%s); bitte von Hand zurückbenennen",
            probe,
            ordner,
            fehler,
        )
        raise Bleibt(
            f"Rückbenennen gescheitert, Ordner liegt unter {probe}",
            fuer_mensch=True,
            fehler=True,
        ) from None


def sperre_nehmen(datei: Path) -> ExitStack | bool:
    """Nicht blockierende Sperre über :func:`to_spawn.sperre.halte`: Stapel = gehalten
    (``close()`` gibt frei), ``False`` = anderer Lauf hält sie."""
    stapel = ExitStack()
    if not stapel.enter_context(_sperre.halte(datei, msvcrt=_msvcrt)):
        stapel.close()
        return False
    return stapel


def schreibschutz_weg(funktion: Callable[[str], object], pfad: str, _: object) -> None:
    """rmtree-Handler: Schreibschutz von Elternordner und Eintrag nehmen (Windows:
    Nur-Lese-Dateien in ``.git/objects``), dann erneut; scheitert das, fliegt es."""
    pfad_os = langpfad(pfad)
    for ziel in (os.path.dirname(pfad_os), pfad_os):
        if ziel and os.path.lexists(ziel) and not os.path.islink(ziel):
            os.chmod(ziel, os.stat(ziel).st_mode | stat.S_IWRITE)
    funktion(pfad_os)
