"""Prozessbaum ermitteln, prüfen und beenden — an genau einer Stelle.

respawn (alte Session ablösen) und aufpasser (Fenster schließen/fortsetzen) beenden
beide den ganzen Prozessbaum eines tmux-Panes. Der Staffel-Hook findet die eigene
Claude-Session in der Vorfahren-Kette und beendet sie: ``session_vorfahr`` und
``session_beenden``. Unter Windows laufen außerdem ``lebt``, ``prozesse``, ``baum``,
``senden`` und ``beenden`` (#501, #92, #68): sie wählen selbst zwischen ``/proc`` und der
Kernel-Prozessliste (ctypes, kein Prozess-Start, #154). Wie der Baum gelesen wird, was
„lebt“ heißt, wie eine Claude-Session erkannt wird und wie Signale stufenweise eskalieren,
steht nur hier. Die Aufrufer wählen nur Stufen (Signal + Wartezeit), Reihenfolge der PIDs und worauf gewartet wird.

Windows: jedes Signal wird zu ``TerminateProcess`` (so macht es ``os.kill``) — die erste
Stufe beendet also schon hart, ``SIGTERM`` lässt sich nicht abfangen. ``ist_claude`` liest
unter Windows die Kommandozeile aus dem Kernel statt ``/proc`` (#602).
"""

from __future__ import annotations

import ctypes
import functools
import itertools
import logging
import ntpath
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, NamedTuple

try:
    from to_spawn import sitzungsjob
except ImportError:  # Direktaufruf als Skript: ``python to_spawn/prozessbaum.py --nachlauf``
    import sitzungsjob  # type: ignore[import-not-found,no-redef]

log = logging.getLogger(__name__)

_PROC = Path("/proc")

Stufe = tuple[signal.Signals, float]
"""Ein Signal und wie lange danach höchstens gewartet wird (Sekunden)."""


def _kinder() -> dict[int, list[int]]:
    """Eltern-PID → Kind-PIDs; Prozessliste unlesbar = Fehler (``OSError``).

    Linux aus ``/proc/*/stat``, Windows aus der Kernel-Prozessliste (ohne
    Kommandozeilen). Windows trägt die Eltern-PID nur bei der Geburt ein und vergibt
    PIDs neu: ein Kind, dessen Eltern-PID fehlt (Elternteil tot) oder einem später
    gestarteten Prozess gehört, hängt an keinem Baum — sonst beendete ``beenden`` Fremde
    mit. Unbekannte Startzeit (0) zählt als echt.
    """
    kinder: dict[int, list[int]] = {}
    if _WINDOWS:
        liste = _momentaufnahme_windows()
        if not liste:  # „keine Prozesse“ gibt es nicht — leer heißt: Liste nicht lesbar
            raise OSError("Windows-Prozessliste nicht lesbar")
        for pid, (eltern, start) in liste.items():
            vorfahr = liste.get(eltern)
            # Recycelte PID: ein „Eltern“-Prozess, der nach dem Kind startete, ist ein Fremder.
            if pid != eltern and vorfahr is not None and not (vorfahr[1] and start and vorfahr[1] > start):
                kinder.setdefault(eltern, []).append(pid)
        return kinder
    for eintrag in _PROC.iterdir():
        if not eintrag.name.isdigit():
            continue
        try:
            stat = (eintrag / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # ``pid (comm) zustand ppid …`` — comm darf Leerzeichen und Klammern enthalten.
        rest = stat[stat.rfind(")") + 2 :].split()
        if len(rest) < 2:
            continue
        kinder.setdefault(int(rest[1]), []).append(int(eintrag.name))
    return kinder


def baum(pid: int) -> list[int]:
    """``pid`` selbst und alle Nachfahren (Breite zuerst, ``pid`` vorn)."""
    kinder = _kinder()
    raus, warteschlange = [], [pid]
    while warteschlange:
        p = warteschlange.pop(0)
        raus.append(p)
        warteschlange.extend(kinder.get(p, []))
    return raus


def lebt(pid: int) -> bool:
    """Prozess existiert noch (Linux: ``/proc/<pid>`` vorhanden, auch Zombies; Windows: noch aktiv)."""
    return _lebt_windows(pid) if _WINDOWS else (_PROC / str(pid)).exists()


def _startzeit_windows(pid: int) -> int | None:
    """Startzeit von ``pid`` als Windows-FILETIME (100-ns-Takte ab 1601 UTC); tot/weg = ``None``.

    Fragt zuerst ``GetProcessTimes`` (ein Aufruf); bei ``ERROR_ACCESS_DENIED`` (z. B. fremdes
    Konto) liefert die Kernel-Momentaufnahme die Startzeit trotzdem.
    """
    kernel, _ = _win32()
    ctypes.set_last_error(0)
    griff = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if griff:
        try:
            code = ctypes.c_ulong(0)
            if kernel.GetExitCodeProcess(griff, ctypes.byref(code)) and code.value != _STILL_ACTIVE:
                return None
            erstellt = ctypes.c_ulonglong(0)
            ende = ctypes.c_ulonglong(0)
            kern = ctypes.c_ulonglong(0)
            nutzer = ctypes.c_ulonglong(0)
            if kernel.GetProcessTimes(
                griff, ctypes.byref(erstellt), ctypes.byref(ende), ctypes.byref(kern), ctypes.byref(nutzer)
            ):
                return erstellt.value or None
            return None
        finally:
            kernel.CloseHandle(griff)
    if ctypes.get_last_error() == _FEHLER_ZUGRIFF_VERWEIGERT:
        eintrag = _momentaufnahme_windows().get(pid)
        return eintrag[1] if eintrag and eintrag[1] else None
    return None


def alter_s(pid: int) -> float | None:
    """Laufzeit von ``pid`` in Sekunden; Prozess weg oder unlesbar = ``None`` (#257)."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if _WINDOWS:
        if pid >= 2**31:
            return None
        try:
            start = _startzeit_windows(pid)
        except OSError:
            return None
        if not start or start < _FILETIME_EPOCH_100NS:
            return None
        return max(0.0, time.time() - (start - _FILETIME_EPOCH_100NS) / 10_000_000.0)
    try:
        stat = _proc(pid, "stat").decode("utf-8", errors="replace")
        uptime = float((_PROC / "uptime").read_text(encoding="utf-8").split()[0])
        takt = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, AttributeError):
        return None
    rest = stat[stat.rfind(")") + 2 :].split()
    if len(rest) < 20 or takt <= 0:
        return None
    try:
        start_s = int(rest[19]) / takt
    except ValueError:
        return None
    return max(0.0, uptime - start_s)


def _stat_linux(pid: int) -> tuple[str, int] | None:
    """(Zustand, Startzeit) aus ``/proc/<pid>/stat``; außerhalb von Linux oder unlesbar ``None``."""
    if _WINDOWS or sys.platform != "linux":
        return None
    try:
        stat = (_PROC / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    rest = stat[stat.rfind(")") + 2 :].split()  # Felder ab 3 (Zustand); 22 = starttime
    if len(rest) < 20 or not rest[19].isdigit():
        return None
    return rest[0], int(rest[19])


def startzeit(pid: int) -> int | None:
    """Startzeit von ``pid`` (Linux: Ticks seit Boot, Windows: FILETIME); sonst ``None``."""
    if _WINDOWS:
        try:
            return _startzeit_windows(pid)
        except OSError:
            return None
    info = _stat_linux(pid)
    return info[1] if info is not None else None


def aktiv(pid: int, *, erwartet_start: int | None = None) -> bool:
    """Läuft ``pid`` noch aktiv — kein Zombie (``Z``/``X``) und keine recycelte PID?

    Baut auf :func:`lebt` auf und prüft zusätzlich Zustand (Linux: kein Zombie) und Startzeit
    (Linux aus ``/proc/<pid>/stat``, Windows aus ``GetProcessTimes``).
    """
    if pid <= 0 or not lebt(pid):
        return False
    if _WINDOWS:
        if erwartet_start is not None:
            aktuell_start = startzeit(pid)
            if aktuell_start is not None and aktuell_start != erwartet_start:
                return False
        return True
    info = _stat_linux(pid)
    if info is not None:
        zustand, aktuell_start = info
        if zustand in ("Z", "X"):  # Zombie oder tot: Prozess läuft nicht mehr
            return False
        if erwartet_start is not None and aktuell_start != erwartet_start:
            return False
    return True


def prozesse() -> dict[int, tuple[int, str, int]]:
    """PID → (Eltern-PID, Kommandozeile, Startzeit) aller Prozesse; unlesbar = leer.

    Die Startzeit taugt nur zum Vergleich untereinander (Linux: Ticks seit Boot,
    Windows: FILETIME; 0 = unbekannt). Liest jede Kommandozeile — wer nur den Baum
    braucht, nimmt ``baum`` (unter Windows ohne Kommandozeilen, deutlich billiger).
    """
    if _WINDOWS:
        return _prozesse_windows()
    liste: dict[int, tuple[int, str, int]] = {}
    try:
        eintraege = list(_PROC.iterdir())
    except OSError as fehler:
        log.warning("%s nicht lesbar: %s", _PROC, fehler)
        return liste
    for eintrag in eintraege:
        if not eintrag.name.isdigit():
            continue
        try:
            stat = (eintrag / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rest = stat[stat.rfind(")") + 2 :].split()  # Felder ab 3 (Zustand); 4 = ppid, 22 = starttime
        if len(rest) < 20:
            continue
        liste[int(eintrag.name)] = (int(rest[1]), _cmdline_linux(int(eintrag.name)).strip(), int(rest[19]))
    return liste


class _KeinProc(FileNotFoundError):
    """Das System hat gar kein ``/proc`` (Windows) — nicht „Prozess weg“."""


def _proc(pid: int, datei: str) -> bytes:
    """Rohinhalt von ``/proc/<pid>/<datei>`` (Naht für Tests); fehlt ``/proc`` ganz: :class:`_KeinProc`."""
    try:
        return (_PROC / str(pid) / datei).read_bytes()
    except FileNotFoundError:
        if not _PROC.is_dir():
            raise _KeinProc(f"{_PROC} fehlt") from None
        raise


def ist_claude(pid: int) -> bool:
    """Ist ``pid`` eine Claude-Session — nativ (``claude``) oder per npm (``node … claude``)?

    Prozess weg (``FileNotFoundError``/``ProcessLookupError``) heißt „kein Claude“.
    Unlesbar aus anderem Grund zählt als Claude: lieber warten als eine lebende
    Session für beendet halten. Quelle ist ``/proc``, wo es eins gibt (auch ein von Tests
    eingespeistes); fehlt es unter Windows, die Kommandozeile aus dem Kernel, geprüft wie
    beim Staffel-Hook (:func:`ist_session_zeile`).
    """
    try:
        name = _proc(pid, "comm").decode(errors="replace").strip()
        argv = [teil.decode(errors="replace") for teil in _proc(pid, "cmdline").split(b"\0")]
    except _KeinProc:
        return _ist_claude_windows(pid) if _WINDOWS else False
    except (FileNotFoundError, ProcessLookupError):
        return False
    except OSError as fehler:
        log.warning("/proc/%s nicht lesbar (%s) — zählt als Claude.", pid, fehler)
        return True
    argv0 = argv[0] if argv else ""
    if name == "claude" or Path(argv0).name == "claude":
        return True
    if name != "node" and Path(argv0).name != "node":
        return False
    skript = argv[1] if len(argv) > 1 else ""
    return Path(skript).name == "claude" or skript.endswith("claude-code/cli.js")


def _ist_claude_windows(pid: int) -> bool:
    """``ist_claude`` unter Windows: leere Kommandozeile heißt weg oder unlesbar — ``lebt`` entscheidet."""
    try:
        zeile = _kommandozeile_windows(pid)
    except OSError as fehler:
        log.warning("Kommandozeile von %s nicht lesbar (%s) — zählt als Claude.", pid, fehler)
        return True
    if zeile:
        return ist_session_zeile(zeile, windows=True)
    if not _lebt_windows(pid):
        return False
    log.warning("Kommandozeile von %s nicht lesbar — zählt als Claude.", pid)
    return True


def senden(pids: Sequence[int], sig: signal.Signals) -> None:
    """Schickt ``sig`` an jede PID in Listenfolge; schon beendete zählen nicht als Fehler.

    Windows meldet einen beendeten Prozess nicht als ``ProcessLookupError``, sondern als
    ``OSError`` (ungültiger Parameter bzw. Zugriff verweigert, solange noch ein Handle offen
    ist) — dort zählt nur ein Fehler an einem noch lebenden Prozess, und der landet im Log.
    """
    for pid in pids:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            continue
        except OSError as fehler:
            if not _WINDOWS:
                raise
            if lebt(pid):
                log.warning("Signal %s an PID %d fehlgeschlagen: %s", sig, pid, fehler)


def _warte_tot(
    pids: Sequence[int],
    warte_s: float,
    takt_s: float,
    schlafen: Callable[[float], None],
) -> bool:
    """True, sobald keiner der ``pids`` mehr lebt; höchstens ``warte_s / takt_s`` Takte."""
    for _ in range(round(warte_s / takt_s)):
        if not any(lebt(pid) for pid in pids):
            return True
        schlafen(takt_s)
    return False


def beenden(
    pids: Sequence[int],
    stufen: Sequence[Stufe],
    *,
    warten_auf: Sequence[int] | None = None,
    takt_s: float = 0.1,
    schlafen: Callable[[float], None] | None = None,
    eskalation: Callable[[signal.Signals, list[int]], None] | None = None,
) -> bool:
    """Beendet ``pids`` stufenweise (z. B. SIGTERM, dann SIGKILL).

    Je Stufe bekommen die noch lebenden ``pids`` das Signal — in der Reihenfolge der
    Liste —, dann wird bis zur Wartezeit der Stufe im Takt ``takt_s`` gewartet, bis
    keiner aus ``warten_auf`` (Vorgabe: alle ``pids``) mehr lebt. ``eskalation`` hört
    vor jeder Folgestufe, welches Signal an welche Überlebenden geht (für Logzeilen).
    ``schlafen`` (Vorgabe: ``time.sleep``) ist die Uhr-Naht für Tests.
    Ergebnis: True, wenn am Ende keiner aus ``warten_auf`` mehr lebt.
    """
    schlafen = schlafen or time.sleep
    ziel = list(pids) if warten_auf is None else list(warten_auf)
    for nr, (sig, warte_s) in enumerate(stufen):
        lebende = [pid for pid in pids if lebt(pid)]
        if not lebende:
            return True
        if nr and eskalation is not None:
            eskalation(sig, lebende)
        senden(lebende, sig)
        if _warte_tot(ziel, warte_s, takt_s, schlafen):
            return True
    return not any(lebt(pid) for pid in ziel)


#: Wartezeit (Sekunden) beim harten Beenden eines Prozessbaums in :func:`gruppe_beenden`.
_GRUPPE_WARTE_S = 2.0


@contextmanager
def gruppe_gebunden(prozess: Any) -> Iterator[sitzungsjob.Job]:
    """Bindet ``prozess`` samt Nachkommen an ein Windows-Job-Objekt (Linux: ohne Wirkung, #645).

    Schließt die Start-Lücke unter Windows: Kinder, die zwischen ``Popen`` und der
    Job-Aufnahme schon entstanden (z. B. ``usr\\bin\\bash.exe`` unter ``bin\\bash.exe``),
    werden direkt danach über :func:`baum` mit aufgenommen.
    """
    with sitzungsjob.gebunden(prozess) as job:
        if _WINDOWS and job.aktiv:
            try:
                nachfahren = baum(int(prozess.pid))[1:]
            except OSError:
                nachfahren = []
            for kind in nachfahren:
                job.aufnehmen(kind)
        yield job


def gruppe_beenden(
    prozess: subprocess.Popen[Any],
    *,
    job: sitzungsjob.Job | None = None,
) -> None:
    """Beendet ``prozess`` samt ganzer Prozessgruppe / ganzem Prozessbaum hart (#645).

    Einzige Stelle dafür:
    - Windows: beendet zuerst den gebundenen Job (:meth:`sitzungsjob.Job.beenden`, trifft auch
      Git-Bash-/MSYS-Enkel ohne lebenden Windows-Elternteil), räumt danach den noch sichtbaren
      :func:`baum` über :func:`beenden` ab (Kinder vor Wurzel) und nutzt ``prozess.kill()``
      als letztes Netz.
    - Linux/macOS: ``SIGKILL`` an die eigene Prozessgruppe (``os.killpg``); scheitert das
      (z. B. fehlende Rechte), fällt es auf :func:`beenden` über :func:`baum` und
      ``prozess.kill()`` zurück.
    """
    if _WINDOWS:
        if job is not None:
            job.beenden()
        try:
            pids = baum(prozess.pid)
        except OSError as fehler:
            log.warning("Prozessbaum von PID %d nicht lesbar: %s", prozess.pid, fehler)
            pids = [prozess.pid]
        beenden(list(reversed(pids)), ((signal.SIGTERM, _GRUPPE_WARTE_S),))
        if prozess.poll() is None:
            try:
                prozess.kill()
            except OSError:
                pass
        return
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    try:
        os.killpg(prozess.pid, sigkill)
    except ProcessLookupError:
        pass
    except OSError as fehler:
        log.warning("Prozessgruppe %d nicht beendet: %s — Rückfall auf Prozessbaum", prozess.pid, fehler)
        try:
            pids = baum(prozess.pid)
        except OSError:
            pids = [prozess.pid]
        beenden(list(reversed(pids)), ((sigkill, _GRUPPE_WARTE_S),))
        if prozess.poll() is None:
            try:
                prozess.kill()
            except OSError:
                pass


def eigene_pids() -> set[int]:
    """Eigene PID samt Vorfahren — damit Aufräumfunktionen nie sich selbst oder die Eltern-Shell treffen."""
    if _WINDOWS:
        try:
            return _eigene_kette_windows(_momentaufnahme_windows())
        except OSError:
            return {os.getpid()}
    return {os.getpid(), *(p for p, _ in _vorfahren_linux(os.getpid()) if p > 0)}


def _warte_inaktiv(
    pids: Sequence[int],
    warte_s: float,
    takt_s: float,
    schlafen: Callable[[float], None],
) -> bool:
    """True, sobald keiner der ``pids`` mehr aktiv läuft (Zombies zählen als beendet)."""
    schritte = max(1, round(warte_s / takt_s)) if warte_s > 0 else 1
    for _ in range(schritte):
        if not any(aktiv(pid) for pid in pids):
            return True
        if warte_s > 0:
            schlafen(takt_s)
    return not any(aktiv(pid) for pid in pids)


def baum_beenden(
    pid: int,
    *,
    frist_s: float = 5.0,
    hart_s: float = 2.0,
    takt_s: float = 0.1,
    nur_kinder: bool = False,
    bekannte_kinder: Sequence[int | tuple[int, int | None]] = (),
    job: sitzungsjob.Job | None = None,
    schlafen: Callable[[float], None] | None = None,
) -> bool:
    """Beendet ``pid`` samt vollständigem Kind-Prozessbaum (Linux + Windows, #997).

    Einzige plattformübergreifende Stelle für sauberes Baum-Beenden:
    - Eigene PID und Vorfahren (:func:`eigene_pids`) werden immer geschützt.
    - ``bekannte_kinder`` nimmt vorab beobachtete Nachkommen (als ``pid`` oder ``(pid, startzeit)``)
      mit, damit auch verwaiste Kinder (z. B. MCP-Server nach Selbstende) sicher abgeräumt werden.
    - Windows: beendet zuerst einen gebundenen ``job``, führt für die Wurzel ``taskkill /T /F``
      fensterlos (:func:`ohne_fenster`) aus und räumt überlebende Nachkommen über :func:`senden` ab.
    - Linux/POSIX: beendet Blätter vor Eltern stufenweise (``SIGTERM`` → ``SIGKILL``) und zählt
      Zombies über :func:`aktiv` sofort als beendet.
    """
    warte_fn = schlafen or time.sleep
    geschuetzt = eigene_pids()
    try:
        teilbaum = baum(pid)
    except OSError:
        teilbaum = [pid] if aktiv(pid) else []

    ziele: list[int] = []
    gesehen: set[int] = set()
    for p in teilbaum:
        if p > 0 and p not in geschuetzt and p not in gesehen:
            gesehen.add(p)
            ziele.append(p)
    for eintrag in bekannte_kinder:
        if isinstance(eintrag, tuple):
            k_pid, k_start = eintrag
        else:
            k_pid, k_start = eintrag, None
        if k_pid <= 0 or k_pid in geschuetzt or k_pid in gesehen:
            continue
        if aktiv(k_pid, erwartet_start=k_start):
            gesehen.add(k_pid)
            ziele.append(k_pid)
    if nur_kinder:
        ziele = [p for p in ziele if p != pid]

    if not ziele:
        if job is not None:
            job.beenden()
        return True

    if _WINDOWS:
        if job is not None:
            job.beenden()
        if not nur_kinder and pid > 0 and pid not in geschuetzt and aktiv(pid):
            erg = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                **ohne_fenster(),
            )
            log.info("taskkill /T /F %d → Exit %d %s", pid, erg.returncode, (erg.stderr or "").strip()[:160])
        reste = [p for p in reversed(ziele) if aktiv(p)]
        if reste:
            senden(reste, signal.SIGTERM)
            _warte_inaktiv(ziele, hart_s, takt_s, warte_fn)
        return not any(aktiv(p) for p in ziele)

    stufen: list[Stufe] = []
    if frist_s > 0 and hasattr(signal, "SIGTERM"):
        stufen.append((signal.SIGTERM, frist_s))
    sigkill = getattr(signal, "SIGKILL", signal.SIGTERM)
    stufen.append((sigkill, hart_s))

    reihenfolge = list(reversed(ziele))
    for sig, warte_s in stufen:
        lebende = [p for p in reihenfolge if aktiv(p)]
        if not lebende:
            return True
        senden(lebende, sig)
        if _warte_inaktiv(ziele, warte_s, takt_s, warte_fn):
            return True
    return not any(aktiv(p) for p in ziele)


#: Shell-Programme, die lediglich ``bau.py``/``wache.py`` bzw. einen Tab umschließen.
SHELL_WRAPPER_NAMEN = frozenset({"pwsh", "powershell", "cmd", *("sh", "bash", "dash", "zsh", "env")})
#: Tab-Shells unter Windows, die einen eigenen ``bau <N>``- oder ``wache <S>``-Tab tragen können.
TAB_SHELL_NAMEN = frozenset({"pwsh", "powershell"})
#: Prozesse, die ein Windows-Tab-``pwsh`` neben ``bau.py``/``wache.py`` tragen darf (#782).
TAB_BEIWERK = ("conhost.exe", "openconsole.exe")
_BAU_SKRIPT_TICKET_RE = re.compile(
    r"(?:^|[\s\"'/\\])bau\.py[\"']?\s+(?:--repo(?:=(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+)|\s+(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+))\s+)?(\d+)(?:[\s\"']|$)",
    re.IGNORECASE,
)
_TICKET_TAB_RE = re.compile(
    r"(?:bau\.py[\"']?|(?:^|[\s\"'])bau)\s+(?:--repo(?:=(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+)|\s+(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+))\s+)?(\d+)(?:[\s\"']|$)",
    re.IGNORECASE,
)
_WIN_ABSOLUT_PFAD_RE = re.compile(r"^(?:[A-Za-z]:(?:[\\/]|$)|\\\\)")
_LAUNCHER_SKRIPT_NAMEN = frozenset({"bau.py", "wache.py", "leitstand.py"})
_REPO_WEITERLEITUNG_NAMEN = frozenset({"bau.py", "wache.py"})
_LAUNCHER_WERT_FLAGS = frozenset(
    {"--model", "--runner", "--takt", "--staffel-max", "--resume", "--umzug", "--auftrag", "--abloesen"}
)


def _strip_win_langpfad(text: str) -> str:
    """Entfernt Windows-Langpfad-Vorsätze (``\\\\?\\`` bzw. ``\\\\?\\UNC\\``)."""
    if text[:8].lower() in ("\\\\?\\unc\\", "//?/unc/"):
        return "\\\\" + text[8:]
    if text.startswith(("\\\\?\\", "//?/")):
        return text[4:]
    return text


def _ist_windows_pfad_text(text: str) -> bool:
    """True für Windows-Laufwerks- oder UNC-Pfade (plattformunabhängig für Tests unter Linux)."""
    return _WIN_ABSOLUT_PFAD_RE.match(text) is not None


def pfad_schluessel(pfad: Path | str) -> str:
    """Kanonischer Vergleichsschlüssel (``resolve``, ``normcase``, ``\\\\?\\``-Strip, ``/`` vs ``\\``)."""
    text = _strip_win_langpfad(str(pfad).strip())
    if not text:
        return ""
    if _ist_windows_pfad_text(text):
        if _WINDOWS:
            try:
                text = _strip_win_langpfad(str(Path(text).resolve()))
            except OSError:
                pass
        norm = ntpath.normpath(text.replace("/", "\\"))
        if len(norm) > 3:
            norm = norm.rstrip("\\")
        return norm.casefold()
    try:
        aufgeloest = _strip_win_langpfad(str(Path(text).expanduser().resolve()))
    except OSError:
        aufgeloest = text
    if _ist_windows_pfad_text(aufgeloest):
        norm = ntpath.normpath(aufgeloest.replace("/", "\\"))
        if len(norm) > 3:
            norm = norm.rstrip("\\")
        return norm.casefold()
    return os.path.normcase(os.path.normpath(aufgeloest))


def _git_hauptrepo(pfad: Path) -> Path | None:
    """Haupt-Repo-Wurzel eines realen Ordners (löst Git-Worktrees über ``.git``-Datei auf); sonst ``None``."""
    text = str(pfad)
    if not _WINDOWS and _ist_windows_pfad_text(text):
        return None
    try:
        start = pfad.expanduser().resolve()
        if not start.exists():
            return None
        if start.is_file():
            start = start.parent
    except OSError:
        return None
    for kandidat in (start, *start.parents):
        git_eintrag = kandidat / ".git"
        try:
            if git_eintrag.is_dir():
                return kandidat
            if not git_eintrag.is_file():
                continue
            zeile = git_eintrag.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return kandidat
        if zeile.lower().startswith("gitdir:"):
            roh = zeile.split(":", 1)[1].strip()
            gitdir = Path(roh)
            if not gitdir.is_absolute():
                gitdir = kandidat / gitdir
            try:
                gitdir = gitdir.resolve()
            except OSError:
                return kandidat
            commondir_datei = gitdir / "commondir"
            try:
                if commondir_datei.is_file():
                    common_roh = commondir_datei.read_text(encoding="utf-8", errors="replace").strip()
                    common = Path(common_roh)
                    if not common.is_absolute():
                        common = gitdir / common
                    common = common.resolve()
                    if common.name.lower() == ".git":
                        return common.parent
            except OSError:
                pass
            if gitdir.parent.name.lower() == "worktrees" and gitdir.parent.parent.name.lower() == ".git":
                return gitdir.parent.parent.parent
        return kandidat
    return None


def gehoert_zu_repo(ermittelt: Path | None, ziel_repo: Path) -> bool:
    """True, wenn ``ermittelt`` kanonisch oder als Git-Worktree zu ``ziel_repo`` gehört."""
    if ermittelt is None:
        return False
    ziel_key = pfad_schluessel(ziel_repo)
    if not ziel_key:
        return False
    if pfad_schluessel(ermittelt) == ziel_key:
        return True
    haupt_erm = _git_hauptrepo(ermittelt)
    if haupt_erm is None:
        return False
    haupt_erm_key = pfad_schluessel(haupt_erm)
    if haupt_erm_key == ziel_key:
        return True
    try:
        ziel_hat_git = (ziel_repo / ".git").exists()
    except OSError:
        ziel_hat_git = False
    if ziel_hat_git:
        haupt_ziel = _git_hauptrepo(ziel_repo)
        if haupt_ziel is not None and pfad_schluessel(haupt_ziel) == haupt_erm_key:
            return True
    return False


def passt_zu_ziel_repo(
    ermittelt: Path | None,
    ziel_repo: Path | None,
    *,
    unbekannt_zulassen: bool = True,
) -> bool:
    """Filterregel für Multi-Repo-Schutz: ohne Ziel durch; fremdes Repo raus; unbekannt nach Vorgabe."""
    if ziel_repo is None:
        return True
    if ermittelt is None:
        return unbekannt_zulassen
    return gehoert_zu_repo(ermittelt, ziel_repo)


def _entpacke_wrapper_text(text: str) -> str:
    """Entfernt eine umschließende äußere Anführung (``"…"`` / ``'…'``), sofern sie den ganzen Text trägt."""
    sauber = text.strip()
    if len(sauber) < 2 or sauber[0] not in ('"', "'") or sauber[-1] != sauber[0]:
        return sauber
    zitat = sauber[0]
    i = 1
    n = len(sauber)
    while i < n:
        ch = sauber[i]
        if zitat == '"' and ch == "\\" and i + 1 < n and sauber[i + 1] == '"':
            i += 2
            continue
        if ch == zitat:
            if i == n - 1:
                innen = sauber[1:-1]
                return innen.replace('\\"', '"').strip() if zitat == '"' else innen.strip()
            return sauber
        i += 1
    return sauber


def _shell_segmente(text: str, *, ps_quotes: bool) -> list[str]:
    """Zerlegt eine Shell-Befehlskette an unquotierten ``&&``, ``||`` oder ``;``."""
    segmente: list[str] = []
    puffer: list[str] = []
    n = len(text)
    i = 0
    zitat = ""
    nach_zitat = False
    while i < n:
        ch = text[i]
        if zitat:
            if zitat == "'" and ps_quotes and ch == "'" and i + 1 < n and text[i + 1] == "'":
                puffer.append("''")
                i += 2
                continue
            if zitat == '"' and ch == "\\" and i + 1 < n and text[i + 1] == '"':
                puffer.append('\\"')
                i += 2
                continue
            if ch == zitat:
                zitat = ""
                nach_zitat = True
            puffer.append(ch)
            i += 1
            continue
        if ch == '"' or (
            ch == "'" and (i == 0 or nach_zitat or text[i - 1].isspace() or text[i - 1] in ("=", ";", "&", "|", ":"))
        ):
            zitat = ch
            nach_zitat = False
            puffer.append(ch)
            i += 1
            continue
        nach_zitat = False
        if ch == ";":
            teil = "".join(puffer).strip()
            if teil:
                segmente.append(teil)
            puffer.clear()
            i += 1
            continue
        if ch in ("&", "|") and i + 1 < n and text[i + 1] == ch:
            teil = "".join(puffer).strip()
            if teil:
                segmente.append(teil)
            puffer.clear()
            i += 2
            continue
        puffer.append(ch)
        i += 1
    rest = "".join(puffer).strip()
    if rest:
        segmente.append(rest)
    return segmente


def _segment_tokens(segment: str, *, ps_quotes: bool) -> list[str]:
    """Zerlegt ein Shell-Segment in Tokens; unterstützt PowerShell-``''``-Escapes und ``&``-Aufrufoperator."""
    if not ps_quotes:
        return [tok for tok, _, _ in _tokens_mit_spannen(segment, windows_erst_pfad=True)]
    tokens: list[str] = []
    n = len(segment)
    i = 0
    while i < n:
        while i < n and segment[i].isspace():
            i += 1
        if i >= n:
            break
        start = i
        puffer: list[str] = []
        nach_zitat = False
        while i < n and not segment[i].isspace():
            ch = segment[i]
            if ch == "'" and (i == start or nach_zitat or (puffer and puffer[-1] in ("=", ":"))):
                i += 1
                while i < n:
                    if segment[i] == "'":
                        if i + 1 < n and segment[i + 1] == "'":
                            puffer.append("'")
                            i += 2
                            continue
                        i += 1
                        break
                    puffer.append(segment[i])
                    i += 1
                nach_zitat = True
                continue
            if ch == '"':
                i += 1
                while i < n:
                    if segment[i] == "\\" and i + 1 < n and segment[i + 1] == '"':
                        puffer.append('"')
                        i += 2
                        continue
                    if segment[i] == '"':
                        i += 1
                        break
                    puffer.append(segment[i])
                    i += 1
                nach_zitat = True
                continue
            puffer.append(ch)
            nach_zitat = False
            i += 1
        tokens.append("".join(puffer))
    if len(tokens) >= 2 and tokens[0] == "&":
        return tokens[1:]
    return tokens


def _repo_flag_aus_tokens(tokens: Sequence[str], *, start_index: int = 0) -> Path | None:
    """Liest ``--repo <pfad>`` oder ``--repo=<pfad>`` aus bereits zerlegten Launcher-Argumenten."""
    i = start_index
    anzahl = len(tokens)
    while i < anzahl:
        tok = tokens[i]
        if tok == "--":
            break
        if tok == "--repo":
            if i + 1 < anzahl and tokens[i + 1].strip():
                return Path(tokens[i + 1].strip())
            return None
        if tok.startswith("--repo="):
            wert = tok.split("=", 1)[1].strip()
            return Path(wert) if wert else None
        if tok in _LAUNCHER_WERT_FLAGS:
            i += 2
            continue
        i += 1
    return None


def _skript_repo(skript_pfad: str) -> Path | None:
    """Ermittelt das Repo aus einem absoluten Weiterleitungs-Pfad unter ``<repo>/scripts/`` (nie ``skripte/``)."""
    sauber = _strip_win_langpfad(skript_pfad.strip())
    if not sauber:
        return None
    if _ist_windows_pfad_text(sauber):
        pfad: PureWindowsPath | PurePosixPath = PureWindowsPath(sauber)
    elif sauber.startswith("/"):
        pfad = PurePosixPath(sauber)
    else:
        return None
    if len(pfad.parts) < 4:
        return None
    if pfad.name.lower() not in _REPO_WEITERLEITUNG_NAMEN:
        return None
    if pfad.parent.name.lower() != "scripts":
        return None
    return Path(str(pfad.parent.parent))


_ENV_ZUWEISUNG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _env_tokens_nach_flags(tokens: Sequence[str], start_index: int) -> Path | None:
    """Liest ``TO_SPAWN_REPO`` aus führenden ``NAME=WERT``-Zuweisungen eines ``env``-Aufrufs (stoppt am Befehlswort)."""
    strom: Iterator[str] = iter(tokens[start_index:])
    flags_ende = False
    split_rest = 4
    gefunden: Path | None = None
    while True:
        tok = next(strom, None)
        if tok is None:
            return gefunden
        if not flags_ende:
            if tok == "--":
                flags_ende = True
                continue
            if tok in _ENV_SPLIT_FLAGS:
                wert = next(strom, None)
                if wert is None or split_rest <= 0:
                    return gefunden
                strom = itertools.chain((t for t, _, _ in _tokens_mit_spannen(wert)), strom)
                split_rest -= 1
                continue
            if tok.startswith("--split-string="):
                if split_rest <= 0:
                    return gefunden
                strom = itertools.chain((t for t, _, _ in _tokens_mit_spannen(tok.split("=", 1)[1])), strom)
                split_rest -= 1
                continue
            if tok in _ENV_WERT_FLAGS:
                if next(strom, None) is None:
                    return gefunden
                continue
            if tok.startswith("--"):
                continue
            if tok.startswith("-"):
                rest = tok[1:]
                for idx, ch in enumerate(rest):
                    if ch == "S":
                        if split_rest <= 0:
                            return gefunden
                        if idx == len(rest) - 1:
                            wert = next(strom, None)
                            if wert is None:
                                return gefunden
                            wert_text = wert
                        else:
                            wert_text = rest[idx + 1 :]
                        strom = itertools.chain((t for t, _, _ in _tokens_mit_spannen(wert_text)), strom)
                        split_rest -= 1
                        break
                    if ch in ("u", "C", "a"):
                        if idx == len(rest) - 1 and next(strom, None) is None:
                            return gefunden
                        break
                continue
        if _ENV_ZUWEISUNG_RE.match(tok):
            flags_ende = True
            if tok.startswith("TO_SPAWN_REPO="):
                wert = tok.split("=", 1)[1].strip()
                gefunden = Path(wert) if wert else None
            continue
        return gefunden


def _env_repo_aus_tokens(tokens: Sequence[str]) -> Path | None:
    """Liest ``TO_SPAWN_REPO`` aus ``Set-Item Env:TO_SPAWN_REPO …``, ``$env:TO_SPAWN_REPO = …``, ``export`` oder führenden Zuweisungen."""
    if not tokens:
        return None
    erst = tokens[0].lower()
    if erst == "set-item":
        ziel_gefunden = False
        ziel_gesetzt = False
        wert: str | None = None
        naechst_rolle = ""
        for tok in tokens[1:]:
            tl = tok.lower()
            if naechst_rolle == "path":
                ziel_gefunden = tl == "env:to_spawn_repo"
                ziel_gesetzt = True
                naechst_rolle = ""
                continue
            if naechst_rolle == "value":
                wert = tok.strip()
                naechst_rolle = ""
                continue
            if tl in ("-path", "-literalpath"):
                naechst_rolle = "path"
                continue
            if tl.startswith(("-path:", "-literalpath:")):
                ziel_gefunden = tl.split(":", 1)[1].strip() == "env:to_spawn_repo"
                ziel_gesetzt = True
                continue
            if tl == "-value":
                naechst_rolle = "value"
                continue
            if tl.startswith("-value:"):
                wert = tok.split(":", 1)[1].strip()
                continue
            if tok.startswith("-"):
                continue
            if not ziel_gesetzt:
                ziel_gefunden = tl == "env:to_spawn_repo"
                ziel_gesetzt = True
                continue
            if wert is None:
                wert = tok.strip()
        return Path(wert) if ziel_gefunden and wert else None
    if erst == "$env:to_spawn_repo" and len(tokens) >= 3 and tokens[1] == "=":
        wert = tokens[2].strip()
        return Path(wert) if wert else None
    if erst.startswith("$env:to_spawn_repo="):
        wert = tokens[0].split("=", 1)[1].strip()
        return Path(wert) if wert else None
    if erst == "export":
        gefunden: Path | None = None
        for tok in tokens[1:]:
            if tok == "--" or tok.startswith("-"):
                continue
            if not _ENV_ZUWEISUNG_RE.match(tok):
                continue
            if tok.startswith("TO_SPAWN_REPO="):
                wert = tok.split("=", 1)[1].strip()
                gefunden = Path(wert) if wert else None
        return gefunden
    if programm_name(tokens[0], windows=True) == "env":
        return _env_tokens_nach_flags(tokens, 1)
    gefunden = None
    for idx, tok in enumerate(tokens):
        if not _ENV_ZUWEISUNG_RE.match(tok):
            if programm_name(tok, windows=True) == "env":
                aus_env = _env_tokens_nach_flags(tokens, idx + 1)
                if aus_env is not None:
                    return aus_env
            break
        if tok.startswith("TO_SPAWN_REPO="):
            wert = tok.split("=", 1)[1].strip()
            gefunden = Path(wert) if wert else None
    return gefunden


def _launcher_skript_index(tokens: Sequence[str], skript: str) -> int:
    """Index des Skript-Tokens in ``tokens``; Rückfall 0, falls nicht direkt gefunden."""
    if not skript:
        return 0
    ziel_name = _dateiname(skript, windows=True)
    for idx, tok in enumerate(tokens):
        if tok == skript or _dateiname(tok, windows=True) == ziel_name:
            return idx
    return 0


def _repo_aus_kommandozeile(zeile: str) -> Path | None:
    """Liest die Repo-Spur aus einer Kommandozeile (Stufe 1: ``--repo``, Stufe 2: Repo-Skript, Shell-Env)."""
    if not zeile or not zeile.strip():
        return None
    kopf = befehlskopf(zeile, windows=True)
    if not kopf.programm:
        return None
    if not kopf.ist_shell_wrapper:
        skript = kopf.skript or kopf.programm_pfad
        if _dateiname(skript, windows=True) not in _LAUNCHER_SKRIPT_NAMEN:
            return None
        tokens = [tok for tok, _, _ in _tokens_mit_spannen(zeile, windows_erst_pfad=True)]
        skript_idx = _launcher_skript_index(tokens, skript)
        aus_flag = _repo_flag_aus_tokens(tokens, start_index=skript_idx + 1)
        if aus_flag is not None:
            return aus_flag
        aus_skript = _skript_repo(skript)
        if aus_skript is not None:
            return aus_skript
        return _env_repo_aus_tokens(tokens)

    ps_quotes = kopf.programm.lower() in _PWSH_NAMEN
    innen = _entpacke_wrapper_text(kopf.wrapper_befehl)
    segmente = _shell_segmente(innen, ps_quotes=ps_quotes)
    zerlegt = [_segment_tokens(seg, ps_quotes=ps_quotes) for seg in segmente]

    # Stufe 1 im Wrapper: explizites ``--repo`` an einem Launcher-Aufruf.
    for tokens in zerlegt:
        if not tokens:
            continue
        seg_kopf = befehlskopf_aus_argv(tokens, windows=True)
        seg_skript = seg_kopf.skript or seg_kopf.programm_pfad
        if _dateiname(seg_skript, windows=True) in _LAUNCHER_SKRIPT_NAMEN:
            idx = _launcher_skript_index(tokens, seg_skript)
            aus_flag = _repo_flag_aus_tokens(tokens, start_index=idx + 1)
            if aus_flag is not None:
                return aus_flag

    # Stufe 2 im Wrapper: repo-lokaler Skript-Pfad unter ``<repo>/scripts/``.
    for tokens in zerlegt:
        if not tokens:
            continue
        seg_kopf = befehlskopf_aus_argv(tokens, windows=True)
        seg_skript = seg_kopf.skript or seg_kopf.programm_pfad
        if _dateiname(seg_skript, windows=True) in _LAUNCHER_SKRIPT_NAMEN:
            aus_skript = _skript_repo(seg_skript)
            if aus_skript is not None:
                return aus_skript

    # Stufe 3 im Wrapper: ``TO_SPAWN_REPO`` (PowerShell ``Set-Item`` / ``$env:`` / POSIX ``export``).
    for tokens in zerlegt:
        aus_env = _env_repo_aus_tokens(tokens)
        if aus_env is not None:
            return aus_env
    return None


def _normalisiere_prozess_karte(
    prozesse_quelle: Mapping[int, Any] | Sequence[Mapping[str, Any]],
) -> Mapping[int, tuple[int, str, int]]:
    """Normalisiert Prozessliste (Mapping oder Liste von Dicts) in ``PID → (ppid, cmd, start)``."""
    if isinstance(prozesse_quelle, Mapping):
        if not prozesse_quelle:
            return {}
        beispiel = next(iter(prozesse_quelle.values()))
        if isinstance(beispiel, tuple) and len(beispiel) == 3:
            return prozesse_quelle
        karte: dict[int, tuple[int, str, int]] = {}
        for k, eintrag in prozesse_quelle.items():
            if isinstance(eintrag, Mapping):
                ppid = int(eintrag.get("ppid", eintrag.get("ParentProcessId", 0)) or 0)
                cmd = str(eintrag.get("cmd") or eintrag.get("cmdline") or eintrag.get("CommandLine") or "")
                start = int(eintrag.get("start", eintrag.get("startzeit", 0)) or 0)
                karte[int(k)] = (ppid, cmd, start)
            elif isinstance(eintrag, tuple) and len(eintrag) >= 2:
                karte[int(k)] = (int(eintrag[0]), str(eintrag[1]), int(eintrag[2]) if len(eintrag) > 2 else 0)
        return karte
    karte = {}
    for eintrag in prozesse_quelle:
        roh_pid = eintrag.get("pid", eintrag.get("ProcessId"))
        if roh_pid is None:
            continue
        pid = int(roh_pid)
        ppid = int(eintrag.get("ppid", eintrag.get("ParentProcessId", 0)) or 0)
        cmd = str(eintrag.get("cmd") or eintrag.get("cmdline") or eintrag.get("CommandLine") or "")
        start = int(eintrag.get("start", eintrag.get("startzeit", 0)) or 0)
        karte[pid] = (ppid, cmd, start)
    return karte


def _prozess_cwd_lesen(pid: int) -> Path | None:
    """Liest das Live-Arbeitsverzeichnis eines Prozesses (Windows: PEB, Linux: ``/proc/<pid>/cwd``)."""
    if _WINDOWS:
        try:
            roh = _arbeitsordner_windows(pid)
        except OSError:
            return None
        if not roh:
            return None
        sauber = _strip_win_langpfad(roh)
        try:
            return Path(sauber).resolve()
        except OSError:
            return Path(sauber)
    try:
        return Path(os.readlink(f"/proc/{pid}/cwd")).resolve()
    except OSError:
        return None


def prozess_repo(
    pid: int,
    prozesse: Mapping[int, tuple[int, str, int]] | Sequence[Mapping[str, Any]],
    *,
    cwd_lesen: Callable[[int], Path | None] | None = None,
    echte_prozesse: bool = False,
) -> Path | None:
    """Ermittelt das zugehörige Repo von ``pid`` gestuft (ohne Fremd-Repos zu verwechseln).

    Reihenfolge:
    1. Explizites ``--repo <pfad>`` (oder ``--repo=<pfad>``) in der eigenen Kommandozeile.
    2. Absoluter repo-lokaler Weiterleitungs-Pfad unter ``<repo>/scripts/`` (nie ``skripte/``).
    3. Vorfahren-Kette über ``ppid`` (mit Zyklen- und PID-Recycling-Schutz): ``--repo``,
       ``<repo>/scripts/`` oder ``Set-Item Env:TO_SPAWN_REPO`` / ``TO_SPAWN_REPO=…``.
    4. Optionaler Live-CWD-Fallback (nur bei übergebenem ``cwd_lesen`` oder ``echte_prozesse=True``).
    """
    karte = _normalisiere_prozess_karte(prozesse)
    eintrag = karte.get(pid)
    if eintrag is not None:
        direkt = _repo_aus_kommandozeile(eintrag[1])
        if direkt is not None:
            return direkt
        aktuell = pid
        aktuell_start = eintrag[2]
        besucht = {pid}
        for _ in range(MAX_VORFAHREN):
            eltern = karte[aktuell][0]
            if eltern <= 0 or eltern in besucht or eltern not in karte:
                break
            eltern_eintrag = karte[eltern]
            eltern_start = eltern_eintrag[2]
            if aktuell_start and eltern_start and eltern_start > aktuell_start:
                break  # recycelte PID
            besucht.add(eltern)
            aus_eltern = _repo_aus_kommandozeile(eltern_eintrag[1])
            if aus_eltern is not None:
                return aus_eltern
            aktuell = eltern
            aktuell_start = eltern_start

    if cwd_lesen is not None or echte_prozesse:
        leser = cwd_lesen if cwd_lesen is not None else _prozess_cwd_lesen
        try:
            cwd = leser(pid)
        except OSError:
            return None
        if cwd is not None:
            haupt = _git_hauptrepo(cwd)
            return haupt if haupt is not None else cwd
    return None


@dataclass(frozen=True)
class TicketProzessGruppe:
    """Laufender Prozessbaum einer ``bau.py``-/Tab-Session für genau ein Ticket (#997)."""

    ticket: int
    wurzeln: tuple[int, ...]
    alle_pids: tuple[int, ...]
    bau_pids: tuple[int, ...]
    tab_pids: tuple[int, ...]


def erstes_befehlswort(zeile: str) -> str:
    """Erstes Befehls-Token einer Kommandozeile (auch bei Anführungszeichen oder unquotierten Windows-Pfaden mit Leerzeichen)."""
    sauber = zeile.lstrip()
    if not sauber:
        return ""
    if sauber[0] in ('"', "'"):
        ende = sauber.find(sauber[0], 1)
        if ende > 0:
            return sauber[1:ende]
    win_pfad = _unquotierter_windows_pfad_token(sauber)
    if win_pfad is not None:
        return win_pfad[0]
    return sauber.split(None, 1)[0]


def bau_ticket_aus_zeile(zeile: str) -> int | None:
    """Ticket-Nummer aus einer ``bau.py <N>``-Kommandozeile; ``None`` für Shells/Wrapper oder andere Skripte."""
    if not zeile or not zeile.strip() or ist_wrapper_zeile(zeile):
        return None
    erstes = erstes_befehlswort(zeile)
    if programm_name(erstes, windows=True) in SHELL_WRAPPER_NAMEN:
        return None
    if not _ist_direktes_bau_ziel(befehlskopf(zeile, windows=True), windows=True):
        return None
    treffer = _BAU_SKRIPT_TICKET_RE.search(zeile)
    return int(treffer.group(1)) if treffer else None


def ticket_tab_aus_zeile(zeile: str) -> int | None:
    """Ticket-Nummer eines eigenen ``bau <N>``-Tab-``pwsh``/``powershell``; sonst ``None`` (#782, #997)."""
    if not zeile or not zeile.strip():
        return None
    erstes = erstes_befehlswort(zeile)
    if programm_name(erstes, windows=True) not in TAB_SHELL_NAMEN:
        return None
    treffer = _TICKET_TAB_RE.search(zeile)
    return int(treffer.group(1)) if treffer else None


def ticket_bau_prozesse(
    prozesse_liste: Mapping[int, tuple[int, str, int]],
    *,
    tickets: Iterable[int] | None = None,
    ausschliessen: Collection[int] = (),
    repo: Path | None = None,
    echte_prozesse: bool = False,
    unbekannt_zulassen: bool = True,
) -> dict[int, TicketProzessGruppe]:
    """Ordnet laufende ``bau.py``-/``agy``-/``claude``-/Tab-Prozesse gezielt ihrem Ticket zu (#997).

    Reine Logik über eine Prozessliste ``PID → (Eltern-PID, Kommandozeile, Startzeit)`` (Linux +
    Windows gleich). Schützt geteilte Shells, fremde Tickets, fremde Repos (wenn ``repo`` gesetzt),
    Aufseher/Leitstand und ``ausschliessen``.
    """
    gesperrt = set(ausschliessen)
    erlaubt = {int(t) for t in tickets} if tickets is not None else None

    kinder: dict[int, list[int]] = {}
    for pid, (eltern, _zeile, start) in prozesse_liste.items():
        if pid == eltern or eltern not in prozesse_liste:
            continue
        eltern_start = prozesse_liste[eltern][2]
        if start and eltern_start and eltern_start > start:
            continue  # recycelte PID
        kinder.setdefault(eltern, []).append(pid)

    def _ist_beiwerk(k_pid: int) -> bool:
        zeile = prozesse_liste.get(k_pid, (0, "", 0))[1].lower()
        return any(b in zeile for b in TAB_BEIWERK)

    def _nachkommen_mit_wurzel(wurzel: int) -> list[int]:
        raus: list[int] = []
        offen = [wurzel]
        gesehen_lokal: set[int] = set()
        while offen:
            aktuell = offen.pop(0)
            if aktuell in gesehen_lokal or aktuell in gesperrt:
                continue
            gesehen_lokal.add(aktuell)
            raus.append(aktuell)
            offen.extend(sorted(kinder.get(aktuell, [])))
        return raus

    def _passt_repo(pid: int) -> bool:
        if repo is None:
            return True
        return passt_zu_ziel_repo(
            prozess_repo(pid, prozesse_liste, echte_prozesse=echte_prozesse),
            repo,
            unbekannt_zulassen=unbekannt_zulassen,
        )

    bau_je_ticket: dict[int, set[int]] = {}
    for pid, (_eltern, zeile, _start) in prozesse_liste.items():
        if pid in gesperrt:
            continue
        nr = bau_ticket_aus_zeile(zeile)
        if nr is None or (erlaubt is not None and nr not in erlaubt):
            continue
        if not _passt_repo(pid):
            continue
        bau_je_ticket.setdefault(nr, set()).add(pid)

    tabs_je_ticket: dict[int, set[int]] = {}
    for pid, (_eltern, zeile, _start) in prozesse_liste.items():
        if pid in gesperrt:
            continue
        nr = ticket_tab_aus_zeile(zeile)
        if nr is None or (erlaubt is not None and nr not in erlaubt):
            continue
        if not _passt_repo(pid):
            continue
        tabs_je_ticket.setdefault(nr, set()).add(pid)

    alle_tickets = sorted(set(bau_je_ticket) | set(tabs_je_ticket))
    ergebnis: dict[int, TicketProzessGruppe] = {}
    for nr in alle_tickets:
        bau_menge = bau_je_ticket.get(nr, set())
        # Äußerste bau.py-Wurzeln behalten (z. B. Windows-venv-Starter über realem python.exe).
        aussen_bau: list[int] = []
        for b_pid in sorted(bau_menge):
            hat_bau_vorfahr = False
            aktuell = b_pid
            besucht = {b_pid}
            while aktuell in prozesse_liste:
                eltern = prozesse_liste[aktuell][0]
                if eltern in besucht or eltern not in prozesse_liste:
                    break
                besucht.add(eltern)
                if eltern in bau_menge:
                    hat_bau_vorfahr = True
                    break
                aktuell = eltern
            if not hat_bau_vorfahr:
                aussen_bau.append(b_pid)

        wurzeln: list[int] = []
        tab_pids: list[int] = []
        verwendete_tabs: set[int] = set()
        for b_pid in aussen_bau:
            eltern = prozesse_liste[b_pid][0]
            if (
                eltern in prozesse_liste
                and eltern not in gesperrt
                and b_pid in kinder.get(eltern, [])
                and ticket_tab_aus_zeile(prozesse_liste[eltern][1]) == nr
                and _passt_repo(eltern)
            ):
                neben = [k for k in kinder.get(eltern, []) if k != b_pid and not _ist_beiwerk(k)]
                if not neben:
                    if eltern not in wurzeln:
                        wurzeln.append(eltern)
                    if eltern not in tab_pids:
                        tab_pids.append(eltern)
                    verwendete_tabs.add(eltern)
                    continue
            if b_pid not in wurzeln:
                wurzeln.append(b_pid)

        # Übrig gebliebene leere bau-<N>-Tabs (ohne bau.py-Kind und ohne fremde Kinder).
        for t_pid in sorted(tabs_je_ticket.get(nr, set()) - verwendete_tabs):
            fremde_kinder = [k for k in kinder.get(t_pid, []) if not _ist_beiwerk(k)]
            if not fremde_kinder:
                if t_pid not in wurzeln:
                    wurzeln.append(t_pid)
                if t_pid not in tab_pids:
                    tab_pids.append(t_pid)

        if not wurzeln:
            continue
        alle_pids: list[int] = []
        gesehen_pids: set[int] = set()
        for wurzel in wurzeln:
            for p in _nachkommen_mit_wurzel(wurzel):
                if p not in gesehen_pids:
                    gesehen_pids.add(p)
                    alle_pids.append(p)
        ergebnis[nr] = TicketProzessGruppe(
            ticket=nr,
            wurzeln=tuple(wurzeln),
            alle_pids=tuple(alle_pids),
            bau_pids=tuple(sorted(bau_menge)),
            tab_pids=tuple(tab_pids),
        )
    return ergebnis


# --- Session der Staffel finden und beenden (Linux + Windows, #501) ----------------------

#: Höchstens so viele Vorfahren werden nach der Session abgesucht.
MAX_VORFAHREN = 12
#: Frist, die eine Session zum geordneten Beenden bekommt, bevor SIGKILL folgt (Linux).
NACHLAUF_SEKUNDEN = 20.0
#: Programme, die nur Befehle weiterreichen (``sh -c <hook>``) — nie die Session.
WRAPPER_NAMEN = ("sh", "bash", "dash", "zsh", "env")
#: Kommandozeilen, die nie die Session sind (Launcher, Hook selbst).
NIE_SESSION = ("bau.py", "staffel_stop.py")
_WINDOWS = sys.platform == "win32"
#: Endungen, die unter Windows nicht zum Programmnamen gehören (``ssh.exe``, ``claude.cmd``).
_WINDOWS_ENDUNGEN = (".exe", ".cmd", ".bat")


def programm_name(arg: str, *, windows: bool = _WINDOWS) -> str:
    """Programmname aus ``argv[0]`` (oder einem Befehlswort) — einzige Stelle dafür.

    Jeder Vergleich gegen einen festen Namen (``ssh``, ``bash``, ``claude``, ``pytest`` …)
    geht hierüber, damit er unter Windows genauso greift wie unter Linux.
    Linux: Basisname, sonst nichts (``/usr/bin/ssh`` → ``ssh``; Groß/Klein und Endungen
    bleiben). Windows: Anführung weg, Basisname nach Windows-Regeln (``\\`` und ``/``),
    klein geschrieben, ``.exe``/``.cmd``/``.bat`` ab — ``C:\\Windows\\System32\\OpenSSH\\ssh.exe``,
    ``SSH.EXE`` und ``ssh`` heißen alle ``ssh``. ``windows`` wählt die Form; Standard ist
    das laufende System.
    """
    if not windows:
        return Path(arg).name
    name = PureWindowsPath(arg.strip('"')).name.lower()
    for endung in _WINDOWS_ENDUNGEN:
        if name.endswith(endung):
            return name[: -len(endung)]
    return name


def ohne_fenster() -> dict[str, Any]:
    """Popen-Optionen für Hilfsprozesse: unter Windows ohne sichtbares Fenster.

    Nie ``DETACHED_PROCESS``: ohne Konsole bekäme jedes Kind eine eigene, und Windows
    Terminal reißt dafür je ein Fenster nach vorn (Befund 27.09.2026).
    """
    if _WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {}


def fensterlos() -> dict[str, Any]:
    """Popen-Optionen für jeden Unterprozess-Start (git, gh, powershell …): Pflicht an jeder
    ``subprocess``-Stelle, ``tests/test_fensterlos_658.py`` bricht sonst den Build.

    Hat dieser Prozess unter Windows keine Konsole (``pythonw.exe`` aus der geplanten Aufgabe
    „to-spawn Hausmeister“), bekäme jedes Konsolen-Kind eine eigene, und Windows Terminal macht
    daraus je ein sichtbares Fenster (#658, ~300 Fenster) → dann ``ohne_fenster()``. Mit Konsole
    erbt das Kind sie wie bisher: Durchreich-Starts (Kind schreibt ins Terminal, liest Eingabe)
    bleiben unverändert. Linux/macOS: ``{}``.
    """
    windll = getattr(ctypes, "windll", None)
    if not _WINDOWS or windll is None or windll.kernel32.GetConsoleWindow():
        return {}
    return ohne_fenster()


_POSIX_SHELL_NAMEN = frozenset({"sh", "bash", "dash", "zsh"})
_POSIX_SHELL_WERT_FLAGS = frozenset({"--rcfile", "--init-file"})
_PWSH_NAMEN = frozenset({"pwsh", "powershell"})
_NODE_NAMEN = frozenset({"node", "nodejs"})
_PYTHON_LAUFZEIT_RE = re.compile(r"^(?:pythonw?(?:\d+(?:\.\d+)*)?|pyw?)$")
_PY_VERSION_FLAG_RE = re.compile(r"^-\d+(?:\.\d+)*(?:-\d+)?$")
_PYTHON_WERT_FLAGS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
_NODE_STOPP_FLAGS = frozenset({"-e", "--eval", "-p", "--print", "-c", "--check", "--test", "-"})
_NODE_WERT_FLAGS = frozenset(
    {
        "-r",
        "--require",
        "--import",
        "--loader",
        "--experimental-loader",
        "--env-file",
        "--env-file-if-exists",
        "-C",
        "--conditions",
        "--input-type",
        "--redirect-warnings",
        "--title",
        "--icu-data-dir",
        "--openssl-config",
    }
)
_BUN_STOPP_FLAGS = frozenset({"-e", "--eval", "-p", "--print"})
_BUN_WERT_FLAGS = frozenset({"-r", "--preload", "--env-file", "--cwd", "-c", "--config"})
_BUN_STOPP_UNTERBEFEHLE = frozenset(
    {"test", "install", "add", "remove", "build", "init", "x", "pm", "upgrade", "completions", "repl"}
)
_DENO_WERT_FLAGS = frozenset(
    {"-c", "--config", "--import-map", "--env-file", "--lock", "--location", "--seed", "--v8-flags"}
)
_DENO_STOPP_UNTERBEFEHLE = frozenset(
    {
        "eval",
        "test",
        "fmt",
        "lint",
        "check",
        "compile",
        "doc",
        "info",
        "repl",
        "bench",
        "task",
        "add",
        "install",
        "uninstall",
        "upgrade",
    }
)
_ENV_WERT_FLAGS = frozenset({"-u", "--unset", "-C", "--chdir", "-a", "--argv0"})
_ENV_SPLIT_FLAGS = frozenset({"-S", "--split-string"})
_SYSTEMD_RUN_WERT_FLAGS = frozenset(
    {
        "-p",
        "--property",
        "-u",
        "--unit",
        "--slice",
        "-E",
        "--setenv",
        "--working-directory",
        "--description",
        "--uid",
        "--gid",
        "-H",
        "--host",
        "-M",
        "--machine",
        "--service-type",
        "--timer-property",
        "--nice",
        "--on-active",
        "--on-boot",
        "--on-startup",
        "--on-unit-active",
        "--on-unit-inactive",
        "--on-calendar",
    }
)
_CHOOM_WERT_FLAGS = frozenset({"-n", "--adjust"})
_CHOOM_ABBRUCH_FLAGS = frozenset({"-p", "--pid"})
_SRT_WERT_FLAGS = frozenset({"-s", "--settings", "--config"})
_PRAEFIX_WERKZEUGE = frozenset({"env", "systemd-run", "choom", "srt"})
_WIN_PFAD_START_RE = re.compile(r"^(?:[A-Za-z]:\\|\\\\)")
_WIN_EXE_ENDE_RE = re.compile(r"\.(?:exe|cmd|bat)(?=$|[ \t])", re.IGNORECASE)
_WIN_SKRIPT_ENDUNGEN = (".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".sh")
_PWSH_COMMAND_FLAGS = frozenset({"-c", "-cmd", "-command", "-e", "-ec", "-enc", "-encodedcommand"})
_PWSH_WERT_FLAGS = frozenset(
    {
        "-executionpolicy",
        "-ep",
        "-workingdirectory",
        "-wd",
        "-configurationname",
        "-inputformat",
        "-outputformat",
        "-windowstyle",
        "-custompipename",
        "-settingsfile",
    }
)
_PWSH_FILE_FLAGS = frozenset({"-f", "-file"})
_BAU_WRAPPER_RE = re.compile(r"(?:^|[\s\"'`/\\=(])bau\.py(?:$|[\s\"'`;|&)])", re.IGNORECASE)


@dataclass(frozen=True)
class BefehlsKopf:
    """Ausgeführter Kopf einer Prozess-Kommandozeile (nur Programm + erstes Ziel-Skript, nie Prompt).

    Trennt den Ausführungs-Kopf von Prompt- oder Daten-Argumenten dahinter, damit Begriffe wie
    ``bau.py``, ``staffel_stop.py`` oder ``claude`` im Startprompt einer Session nie die
    Prozess-Erkennung verfälschen.
    """

    programm: str
    programm_pfad: str
    skript: str = ""
    ist_shell_wrapper: bool = False
    wrapper_befehl: str = ""


_LEERER_KOPF = BefehlsKopf(programm="", programm_pfad="")


def _unquotierter_windows_pfad_token(zeile: str) -> tuple[str, int, int] | None:
    """Erkennt unquotierte Windows-Programmpfade mit Leerzeichen (z. B. ``C:\\Program Files\\...\\node.exe``)."""
    n = len(zeile)
    start = 0
    while start < n and zeile[start].isspace():
        start += 1
    if start >= n or zeile[start] in ('"', "'"):
        return None
    rest = zeile[start:]
    if not _WIN_PFAD_START_RE.match(rest):
        return None
    erst_ws = 0
    while erst_ws < len(rest) and not rest[erst_ws].isspace():
        erst_ws += 1
    erst_tok = rest[:erst_ws]
    if '"' in erst_tok or "'" in erst_tok:
        return None
    erst_low = erst_tok.lower()
    if erst_low.endswith(_WINDOWS_ENDUNGEN) or erst_low.endswith(_WIN_SKRIPT_ENDUNGEN):
        return None
    grenze = len(rest)
    for idx, ch in enumerate(rest):
        if ch in ('"', "'", "\r", "\n", "|", "<", ">", "*", "?", "/") or (ch == ":" and idx >= 2):
            grenze = idx
            break
    bereich = rest[:grenze]
    doppel_minus = re.search(r"[ \t]--", bereich)
    if doppel_minus is not None:
        bereich = bereich[: doppel_minus.start()]
    treffer = _WIN_EXE_ENDE_RE.search(bereich)
    if treffer is None:
        return None
    ende = start + treffer.end()
    return zeile[start:ende], start, ende


def _tokens_mit_spannen(zeile: str, *, windows_erst_pfad: bool = False) -> Iterator[tuple[str, int, int]]:
    """Liefert ``(token, start, ende)`` links-nach-rechts mit Respekt für Anführungszeichen.

    Liest nur so weit wie der Aufrufer braucht (ein langer Prompt hinter ``claude`` wird nie
    gescannt), läuft streng linear O(n) auch bei langen Backslash-Folgen und bricht bei
    unausgeglichenen Anführungszeichen (z. B. Apostroph im Prompt unter Linux ``/proc/cmdline``)
    nie ab.
    """
    n = len(zeile)
    i = 0
    if windows_erst_pfad:
        win_pfad = _unquotierter_windows_pfad_token(zeile)
        if win_pfad is not None:
            yield win_pfad
            i = win_pfad[2]
    while i < n:
        while i < n and zeile[i].isspace():
            i += 1
        if i >= n:
            return
        start = i
        puffer: list[str] = []
        nach_zitat = False
        while i < n and not zeile[i].isspace():
            ch = zeile[i]
            if ch == '"' or (ch == "'" and (i == start or nach_zitat or (puffer and puffer[-1].endswith("=")))):
                zitat = ch
                i += 1
                while i < n:
                    c = zeile[i]
                    if c == "\\" and zitat == '"':
                        k = i
                        while k < n and zeile[k] == "\\":
                            k += 1
                        if k < n and zeile[k] == '"':
                            anzahl = k - i
                            puffer.append("\\" * (anzahl // 2))
                            if anzahl % 2 == 1:
                                puffer.append('"')
                                i = k + 1
                                continue
                            i = k + 1
                            break
                        puffer.append(zeile[i:k])
                        i = k
                        continue
                    if c == zitat:
                        i += 1
                        break
                    puffer.append(c)
                    i += 1
                nach_zitat = True
                continue
            puffer.append(ch)
            nach_zitat = False
            i += 1
        yield "".join(puffer), start, i


def _cmd_aussenzitate_abstreifen(innen_zeile: str, *, hat_s: bool) -> str:
    """Streift äußere ``cmd /c``- bzw. ``cmd /d /s /c``-Hüll-Anführungszeichen sauber ab.

    Behält normale ``"Pfad mit Leerzeichen" arg "prompt"``-Aufrufe unverändert, entpackt aber
    sowohl doppelt gequotete ``""Pfad" arg "prompt""`` als auch einfach umhüllte
    ``"Pfad --flag "wert" "prompt""``-Hüllen, bei denen das erste innere ``"`` erst nach
    Whitespace / ``=`` / Operator ein Argument öffnet.
    """
    if len(innen_zeile) < 2 or not (innen_zeile.startswith('"') and innen_zeile.endswith('"')):
        return innen_zeile
    mitte = innen_zeile[1:-1]
    if len(innen_zeile) >= 4 and innen_zeile.startswith('""') and not innen_zeile[2:3].isspace():
        return mitte.strip()
    pos_innen = mitte.find('"')
    if pos_innen < 0:
        return innen_zeile
    if pos_innen == 0 or mitte[pos_innen - 1].isspace() or mitte[pos_innen - 1] in ("=", "&", "|", "("):
        return mitte.strip()
    if hat_s and mitte.endswith('"') and mitte.count('"') % 2 == 0 and pos_innen < len(mitte) - 1:
        nach_innen = mitte[pos_innen + 1]
        if not nach_innen.isspace():
            return mitte.strip()
    return innen_zeile


def _hat_unquotierte_cmd_operatoren(zeile: str) -> bool:
    """True, wenn ``zeile`` unquotierte ``cmd``-Verkettungsoperatoren (``&&``, ``||``, ``&``, ``|``) enthält."""
    n = len(zeile)
    i = 0
    in_zitat = False
    while i < n:
        ch = zeile[i]
        if in_zitat:
            if ch == "\\":
                k = i
                while k < n and zeile[k] == "\\":
                    k += 1
                if k < n and zeile[k] == '"':
                    if (k - i) % 2 == 0:
                        in_zitat = False
                    i = k + 1
                    continue
                i = k
                continue
            if ch == '"':
                in_zitat = False
            i += 1
            continue
        if ch == "^" and i + 1 < n:
            i += 2
            continue
        if ch == '"':
            in_zitat = True
            i += 1
            continue
        if ch == "|" or (ch == "&" and (i == 0 or zeile[i - 1] != ">")):
            return True
        i += 1
    return False


def _posix_shell_c_ende(strom: Iterator[tuple[str, int, int]]) -> int | None:
    """End-Position des ``-c``-Flags einer POSIX-Shell (``sh``/``bash``/``dash``/``zsh``), sonst ``None``."""
    for teil, _, ende in strom:
        if teil in ("--", "-", "+") or not teil.startswith(("-", "+")):
            return None
        if teil in _POSIX_SHELL_WERT_FLAGS:
            if next(strom, None) is None:
                return None
            continue
        if teil.startswith("--"):
            continue
        rest = teil[1:]
        hat_o = "o" in rest
        hat_c = teil.startswith("-") and "c" in rest
        if hat_o:
            opt = next(strom, None)
            if opt is None:
                return None
            ende = opt[2]
        if hat_c:
            return ende
    return None


def _env_ziel(
    strom: Iterator[tuple[str, int, int]],
    *,
    split_rest: int,
) -> tuple[str | None, Iterator[tuple[str, int, int]], bool, int]:
    """Überspringt ``env``-Flags (inkl. ``-S``/``--split-string`` und gebündelter Kurzflags) und ``KEY=VAL``."""
    flags_ende = False
    gesplittet = False
    while True:
        eintrag = next(strom, None)
        if eintrag is None:
            return None, strom, gesplittet, split_rest
        teil, _, _ = eintrag
        if not flags_ende:
            if teil == "--":
                flags_ende = True
                continue
            if teil in _ENV_SPLIT_FLAGS:
                wert = next(strom, None)
                if wert is None or split_rest <= 0:
                    return None, strom, gesplittet, split_rest
                strom = itertools.chain(_tokens_mit_spannen(wert[0]), strom)
                gesplittet = True
                split_rest -= 1
                continue
            if teil.startswith("--split-string="):
                if split_rest <= 0:
                    return None, strom, gesplittet, split_rest
                strom = itertools.chain(_tokens_mit_spannen(teil.split("=", 1)[1]), strom)
                gesplittet = True
                split_rest -= 1
                continue
            if teil in _ENV_WERT_FLAGS:
                if next(strom, None) is None:
                    return None, strom, gesplittet, split_rest
                continue
            if teil.startswith("--"):
                continue
            if teil.startswith("-"):
                rest = teil[1:]
                for idx, ch in enumerate(rest):
                    if ch == "S":
                        if split_rest <= 0:
                            return None, strom, gesplittet, split_rest
                        if idx == len(rest) - 1:
                            wert = next(strom, None)
                            if wert is None:
                                return None, strom, gesplittet, split_rest
                            wert_text = wert[0]
                        else:
                            wert_text = rest[idx + 1 :]
                        strom = itertools.chain(_tokens_mit_spannen(wert_text), strom)
                        gesplittet = True
                        split_rest -= 1
                        break
                    if ch in ("u", "C", "a"):
                        if idx == len(rest) - 1 and next(strom, None) is None:
                            return None, strom, gesplittet, split_rest
                        break
                continue
        if "=" in teil and not teil.startswith((".", "/", "\\")):
            continue
        return teil, strom, gesplittet, split_rest


def _praefix_ziel(
    strom: Iterator[tuple[str, int, int]],
    *,
    wert_flags: frozenset[str],
    kurz_wert_flags: str = "",
    abbrechen_flags: frozenset[str] = frozenset(),
    abbrechen_kurz: str = "",
) -> str | None:
    """Überspringt Flags eines Start-Präfixes (``systemd-run``, ``choom``, ``srt``) bis zum Ziel-Programm."""
    for teil, _, _ in strom:
        if teil == "--":
            naechstes = next(strom, None)
            return naechstes[0] if naechstes is not None else None
        if teil in abbrechen_flags or any(teil.startswith(f"{f}=") for f in abbrechen_flags if f.startswith("--")):
            return None
        if teil in wert_flags:
            if next(strom, None) is None:
                return None
            continue
        if teil.startswith("--"):
            continue
        if teil.startswith("-") and len(teil) > 1:
            rest = teil[1:]
            for idx, ch in enumerate(rest):
                if ch in abbrechen_kurz:
                    return None
                if ch in kurz_wert_flags:
                    if idx == len(rest) - 1 and next(strom, None) is None:
                        return None
                    break
            continue
        return teil
    return None


def _ist_kommandostring_statt_pfad(token: str, *, windows: bool) -> bool:
    """True, wenn ein einzelnes gequotetes ``cmd /c``-Token ein Befehl mit Argumenten ist."""
    if not any(ch.isspace() for ch in token):
        return False
    pfad_art = PureWindowsPath if windows else Path
    pfad = pfad_art(token)
    if any(ch.isspace() for ch in pfad.name):
        return True
    return not (pfad.is_absolute() or token.startswith((".\\", "..\\", "./", "../")))


def _rest_text(zeile: str | None, argv: Sequence[str] | None, pos: int) -> str:
    if zeile is not None:
        return zeile[pos:].strip()
    assert argv is not None
    return " ".join(argv[pos:]).strip()


def _dateiname(pfad_text: str, *, windows: bool) -> str:
    if not pfad_text:
        return ""
    return PureWindowsPath(pfad_text).name.lower() if windows else Path(pfad_text).name


def ist_direktes_skript_ziel(zeile: str, skript_name: str, *, windows: bool = True) -> bool:
    """``True``, wenn der Ausführungs-Kopf von ``zeile`` direkt ``skript_name`` ausführt (kein Wrapper/Prompt)."""
    kopf = befehlskopf(zeile, windows=windows)
    if kopf.ist_shell_wrapper:
        return False
    ziel = skript_name.lower() if windows else skript_name
    return _dateiname(kopf.programm_pfad, windows=windows) == ziel or _dateiname(kopf.skript, windows=windows) == ziel


_WACHE_NICHT_LAUF_FLAGS = frozenset({"-h", "--help", "--version", "--dry-run", "--print-prompt", "--abloesen"})
_WACHE_WERT_FLAGS = frozenset({"--repo", "--model", "--takt", "--resume"})
_LEITSTAND_NICHT_LAUF_FLAGS = frozenset({"-h", "--help", "--version", "--probe"})
_LEITSTAND_WERT_FLAGS = frozenset({"--repo"})


def _spec_aus_skript_tokens(tokens: Sequence[str], skript: str) -> int | None:
    """Liest die Spec-Nummer aus zerlegten Argumenten eines direkten ``wache.py``-/``leitstand.py``-Tab-Laufs."""
    if not tokens:
        return None
    if programm_name(tokens[0], windows=True) in SHELL_WRAPPER_NAMEN:
        return None
    kopf = befehlskopf_aus_argv(tokens, windows=True)
    if kopf.ist_shell_wrapper:
        return None
    ziel = skript.lower()
    if _dateiname(kopf.programm_pfad, windows=True) != ziel and _dateiname(kopf.skript, windows=True) != ziel:
        return None
    skript_ziel = kopf.skript or kopf.programm_pfad
    idx = _launcher_skript_index(tokens, skript_ziel)
    args = tokens[idx + 1 :]
    if ziel == "wache.py":
        nicht_lauf, wert_flags = _WACHE_NICHT_LAUF_FLAGS, _WACHE_WERT_FLAGS
    else:
        nicht_lauf, wert_flags = _LEITSTAND_NICHT_LAUF_FLAGS, _LEITSTAND_WERT_FLAGS
    positionen: list[str] = []
    i = 0
    ende_optionen = False
    while i < len(args):
        tok = args[i]
        if not ende_optionen:
            if tok == "--":
                ende_optionen = True
                i += 1
                continue
            low = tok.lower()
            basis = low.split("=", 1)[0]
            if basis in nicht_lauf:
                return None
            if low in wert_flags:
                i += 2
                continue
            if "=" in low and basis in wert_flags:
                i += 1
                continue
            if tok.startswith("-"):
                i += 1
                continue
        positionen.append(tok)
        i += 1
    if not positionen or not (positionen[0].isascii() and positionen[0].isdigit()):
        return None
    if ziel == "leitstand.py" and (len(positionen) < 2 or positionen[1].lower() != "sitzung"):
        return None
    return int(positionen[0])


def spec_skript_nummer(zeile: str, skript: str) -> int | None:
    """Spec-Nummer aus direktem ``wache.py``-/``leitstand.py``-Tab-Ausführungskopf; sonst ``None``."""
    if not zeile or not zeile.strip() or ist_wrapper_zeile(zeile):
        return None
    if not ist_direktes_skript_ziel(zeile, skript, windows=True):
        return None
    tokens = [tok for tok, _, _ in _tokens_mit_spannen(zeile, windows_erst_pfad=True)]
    return _spec_aus_skript_tokens(tokens, skript)


def tab_shell_passt_zu_spec(zeile: str, skript: str, spec: int) -> bool:
    """True, wenn ``zeile`` eine Windows-Tab-Shell (``pwsh``/``powershell``) genau dieses Spec-Skripts ist."""
    if not zeile or not zeile.strip():
        return False
    kopf = befehlskopf(zeile, windows=True)
    if not kopf.ist_shell_wrapper or kopf.programm.lower() not in TAB_SHELL_NAMEN:
        return False
    innen = _entpacke_wrapper_text(kopf.wrapper_befehl)
    for seg in _shell_segmente(innen, ps_quotes=True):
        tokens = _segment_tokens(seg, ps_quotes=True)
        if _spec_aus_skript_tokens(tokens, skript) == spec:
            return True
    return False


def _ist_direktes_bau_ziel(kopf: BefehlsKopf, *, windows: bool) -> bool:
    if kopf.ist_shell_wrapper:
        return False
    return (
        _dateiname(kopf.programm_pfad, windows=windows) == "bau.py"
        or _dateiname(kopf.skript, windows=windows) == "bau.py"
    )


def _ist_cmd_durchreich_ziel(kopf: BefehlsKopf, *, windows: bool) -> bool:
    """Entscheidet, ob ``cmd /c <inner>`` direkt als sein inneres Ziel zählt statt als generischer Wrapper."""
    if not kopf.programm or kopf.ist_shell_wrapper:
        return False
    if kopf.skript:
        return True
    prog_low = kopf.programm.lower()
    if prog_low.startswith("claude") or prog_low == "agy":
        return True
    return _dateiname(kopf.programm_pfad, windows=windows) in NIE_SESSION


def _python_skript(strom: Iterator[tuple[str, int, int]]) -> str:
    for teil, _, _ in strom:
        if teil == "-":
            return ""
        if teil in _PYTHON_WERT_FLAGS:
            next(strom, None)
            continue
        if teil.startswith(("-W", "-X", "--")) or _PY_VERSION_FLAG_RE.match(teil):
            continue
        if teil.startswith("-"):
            rest = teil[1:]
            for idx, ch in enumerate(rest):
                if ch in ("c", "m"):
                    return ""
                if ch in ("W", "X"):
                    if idx == len(rest) - 1:
                        next(strom, None)
                    break
            continue
        return teil
    return ""


def _node_skript(strom: Iterator[tuple[str, int, int]]) -> str:
    for teil, _, _ in strom:
        if teil == "--":
            naechstes = next(strom, None)
            return naechstes[0] if naechstes is not None else ""
        if teil in _NODE_STOPP_FLAGS or teil.startswith(("--eval=", "--print=")):
            return ""
        if teil in _NODE_WERT_FLAGS:
            next(strom, None)
            continue
        if teil.startswith("-"):
            if not teil.startswith("--") and any(ch in "epc" for ch in teil[1:]):
                return ""
            continue
        return teil
    return ""


def _bun_skript(strom: Iterator[tuple[str, int, int]]) -> str:
    erwarte_skript = False
    for teil, _, _ in strom:
        if teil == "--":
            naechstes = next(strom, None)
            return naechstes[0] if naechstes is not None else ""
        if teil in _BUN_STOPP_FLAGS or teil.startswith(("--eval=", "--print=")):
            return ""
        if teil in _BUN_WERT_FLAGS:
            next(strom, None)
            continue
        if teil.startswith("-"):
            continue
        if not erwarte_skript:
            if teil == "run":
                erwarte_skript = True
                continue
            if teil in _BUN_STOPP_UNTERBEFEHLE:
                return ""
        return teil
    return ""


def _deno_skript(strom: Iterator[tuple[str, int, int]]) -> str:
    erwarte_skript = False
    for teil, _, _ in strom:
        if teil == "--":
            naechstes = next(strom, None)
            return naechstes[0] if naechstes is not None else ""
        if teil in _DENO_WERT_FLAGS:
            next(strom, None)
            continue
        if teil.startswith("-"):
            continue
        if not erwarte_skript:
            if teil == "run":
                erwarte_skript = True
                continue
            if teil in _DENO_STOPP_UNTERBEFEHLE:
                return ""
        return teil
    return ""


def _befehlskopf_impl(
    zeile: str | None,
    argv: Sequence[str] | None,
    *,
    windows: bool,
    tiefe: int = 0,
) -> BefehlsKopf:
    strom: Iterator[tuple[str, int, int]] = (
        _tokens_mit_spannen(zeile, windows_erst_pfad=windows)
        if zeile is not None
        else ((tok, idx, idx + 1) for idx, tok in enumerate(argv or ()))
    )
    erstes = next(strom, None)
    if erstes is None:
        return _LEERER_KOPF
    prog_pfad, _, _ = erstes
    prog = programm_name(prog_pfad, windows=windows)
    prog_low = prog.lower()

    # Start-Präfixe (``env``, ``systemd-run``, ``choom``, ``srt``) in gemeinsamer Schleife entpacken.
    runden = 0
    split_rest = 4
    strom_synthetisch = False
    while prog_low in _PRAEFIX_WERKZEUGE and runden < 8:
        runden += 1
        if prog_low == "env":
            ziel, strom, gesplittet, split_rest = _env_ziel(strom, split_rest=split_rest)
            if gesplittet:
                strom_synthetisch = True
        elif prog_low == "systemd-run":
            ziel = _praefix_ziel(strom, wert_flags=_SYSTEMD_RUN_WERT_FLAGS, kurz_wert_flags="puEHM")
        elif prog_low == "choom":
            ziel = _praefix_ziel(
                strom,
                wert_flags=_CHOOM_WERT_FLAGS,
                kurz_wert_flags="n",
                abbrechen_flags=_CHOOM_ABBRUCH_FLAGS,
                abbrechen_kurz="p",
            )
        else:
            ziel = _praefix_ziel(strom, wert_flags=_SRT_WERT_FLAGS, kurz_wert_flags="s")
        if ziel is None:
            return BefehlsKopf(programm=prog, programm_pfad=prog_pfad)
        prog_pfad = ziel
        prog = programm_name(prog_pfad, windows=windows)
        prog_low = prog.lower()

    if prog_low in _POSIX_SHELL_NAMEN:
        c_ende = _posix_shell_c_ende(strom)
        if c_ende is not None:
            wrapper = (
                " ".join(tok for tok, _, _ in strom).strip() if strom_synthetisch else _rest_text(zeile, argv, c_ende)
            )
            return BefehlsKopf(
                programm=prog,
                programm_pfad=prog_pfad,
                ist_shell_wrapper=True,
                wrapper_befehl=wrapper,
            )
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad)

    if prog_low in _PWSH_NAMEN:
        for teil, start, ende in strom:
            tl = teil.lower()
            if tl in _PWSH_COMMAND_FLAGS:
                wrapper = (
                    " ".join(tok for tok, _, _ in strom).strip() if strom_synthetisch else _rest_text(zeile, argv, ende)
                )
                return BefehlsKopf(
                    programm=prog,
                    programm_pfad=prog_pfad,
                    ist_shell_wrapper=True,
                    wrapper_befehl=wrapper,
                )
            if tl in _PWSH_WERT_FLAGS:
                next(strom, None)
                continue
            if tl in _PWSH_FILE_FLAGS:
                naechstes = next(strom, None)
                return BefehlsKopf(
                    programm=prog,
                    programm_pfad=prog_pfad,
                    skript=naechstes[0] if naechstes is not None else "",
                )
            if teil.startswith("-"):
                continue
            wrapper = (
                " ".join((teil, *(tok for tok, _, _ in strom))).strip()
                if strom_synthetisch
                else _rest_text(zeile, argv, start)
            )
            return BefehlsKopf(
                programm=prog,
                programm_pfad=prog_pfad,
                ist_shell_wrapper=True,
                wrapper_befehl=wrapper,
            )
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad)

    if prog_low == "cmd":
        hat_s = False
        for teil, start, ende in strom:
            tl = teil.lower()
            if tl == "/s":
                hat_s = True
                continue
            zeile_direkt = zeile is not None and not strom_synthetisch
            angeklebt = (
                zeile_direkt and zeile[start : start + 2].lower() in ("/c", "/k", "/r") and ende > start + 2
            ) or (not zeile_direkt and tl[:2] in ("/c", "/k", "/r") and len(teil) > 2)
            if tl in ("/c", "/k", "/r") or angeklebt:
                if zeile_direkt:
                    assert zeile is not None
                    rest_pos = start + 2 if angeklebt else ende
                    rest_text = _rest_text(zeile, None, rest_pos)
                    if tiefe >= 3 or not rest_text:
                        return BefehlsKopf(
                            programm=prog,
                            programm_pfad=prog_pfad,
                            ist_shell_wrapper=True,
                            wrapper_befehl=rest_text,
                        )
                    innen_zeile = _cmd_aussenzitate_abstreifen(rest_text, hat_s=hat_s)
                    vorschau = _tokens_mit_spannen(innen_zeile, windows_erst_pfad=windows)
                    t1 = next(vorschau, None)
                    if t1 is not None and _ist_kommandostring_statt_pfad(t1[0], windows=windows):
                        innen_zeile = t1[0] + innen_zeile[t1[2] :]
                    if _hat_unquotierte_cmd_operatoren(innen_zeile):
                        return BefehlsKopf(
                            programm=prog,
                            programm_pfad=prog_pfad,
                            ist_shell_wrapper=True,
                            wrapper_befehl=rest_text,
                        )
                    innen = _befehlskopf_impl(innen_zeile, None, windows=windows, tiefe=tiefe + 1)
                else:
                    if strom_synthetisch:
                        rest_argv = ([teil[2:]] if angeklebt else []) + [tok for tok, _, _ in strom]
                    else:
                        assert argv is not None
                        rest_argv = ([teil[2:]] if angeklebt else []) + list(argv[ende:])
                    rest_text = " ".join(rest_argv).strip()
                    if tiefe >= 3 or not rest_argv:
                        return BefehlsKopf(
                            programm=prog,
                            programm_pfad=prog_pfad,
                            ist_shell_wrapper=True,
                            wrapper_befehl=rest_text,
                        )
                    if any(tok in ("&&", "||", "&", "|") for tok in rest_argv):
                        return BefehlsKopf(
                            programm=prog,
                            programm_pfad=prog_pfad,
                            ist_shell_wrapper=True,
                            wrapper_befehl=rest_text,
                        )
                    if _ist_kommandostring_statt_pfad(rest_argv[0], windows=windows):
                        if _hat_unquotierte_cmd_operatoren(rest_argv[0]):
                            return BefehlsKopf(
                                programm=prog,
                                programm_pfad=prog_pfad,
                                ist_shell_wrapper=True,
                                wrapper_befehl=rest_text,
                            )
                        if len(rest_argv) == 1:
                            innen = _befehlskopf_impl(rest_argv[0], None, windows=windows, tiefe=tiefe + 1)
                        else:
                            zerlegt = [
                                tok for tok, _, _ in _tokens_mit_spannen(rest_argv[0], windows_erst_pfad=windows)
                            ]
                            innen = _befehlskopf_impl(
                                None, [*zerlegt, *rest_argv[1:]], windows=windows, tiefe=tiefe + 1
                            )
                    else:
                        innen = _befehlskopf_impl(None, rest_argv, windows=windows, tiefe=tiefe + 1)
                if _ist_cmd_durchreich_ziel(innen, windows=windows):
                    return innen
                return BefehlsKopf(
                    programm=prog,
                    programm_pfad=prog_pfad,
                    ist_shell_wrapper=True,
                    wrapper_befehl=rest_text,
                )
            if teil.startswith("/"):
                continue
            break
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad)

    if _PYTHON_LAUFZEIT_RE.match(prog_low):
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad, skript=_python_skript(strom))
    if prog_low in _NODE_NAMEN:
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad, skript=_node_skript(strom))
    if prog_low == "bun":
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad, skript=_bun_skript(strom))
    if prog_low == "deno":
        return BefehlsKopf(programm=prog, programm_pfad=prog_pfad, skript=_deno_skript(strom))
    return BefehlsKopf(programm=prog, programm_pfad=prog_pfad)


def befehlskopf(zeile: str, *, windows: bool = _WINDOWS) -> BefehlsKopf:
    """Bestimmt den Ausführungs-Kopf (Programm + erstes Ziel-Skript) einer Kommandozeile."""
    if not zeile or not zeile.strip():
        return _LEERER_KOPF
    return _befehlskopf_impl(zeile, None, windows=windows)


def befehlskopf_aus_argv(argv: Sequence[str], *, windows: bool = _WINDOWS) -> BefehlsKopf:
    """Bestimmt den Ausführungs-Kopf aus einer bereits zerlegten ``argv``-Liste."""
    if not argv:
        return _LEERER_KOPF
    return _befehlskopf_impl(None, argv, windows=windows)


def ist_wrapper_zeile(zeile: str) -> bool:
    """Reicht diese Kommandozeile nur einen Befehl weiter (``sh -c '…'``, ``bash -lc '…'``)?

    Ein solcher Wrapper ist bloß Elternprozess des echten Programms, kein eigener Lauf:
    ein tmux-Fenster startet den Launcher als ``sh -c '… bau.py <N> …; exec bash'``, und
    eine Duplikat-Prüfung darf ihn nicht als zweiten ``bau.py`` zählen. Eine führende PID
    (Zeilenform von ``pgrep -af``) wird übersprungen.
    """
    strom = _tokens_mit_spannen(zeile)
    erstes = next(strom, None)
    if erstes is None:
        return False
    prog_tok = erstes[0]
    if prog_tok.isdigit():
        naechstes = next(strom, None)
        if naechstes is None:
            return False
        prog_tok = naechstes[0]
    if programm_name(prog_tok) not in WRAPPER_NAMEN:
        return False
    return _posix_shell_c_ende(strom) is not None


def ist_bau_launcher_zeile(zeile: str, *, windows: bool = _WINDOWS) -> bool:
    """Ist diese Kommandozeile der Bau-Launcher (``bau.py``) oder dessen Shell-Wrapper?

    Erkennt ``python3 .../bau.py 203``, ``py -3 .../bau.py 203``, ``bash -lc '... bau.py ...'``,
    ``sh -c '... bau.py ...'``, ``pwsh -Command '... bau.py ...'`` sowie ``cmd /c '... bau.py ...'`` —
    aber nie eine ``claude``- oder ``agy``-Session, deren Startprompt ``bau.py`` erwähnt.
    """
    kopf = befehlskopf(zeile, windows=windows)
    if not kopf.programm:
        return False
    if _ist_direktes_bau_ziel(kopf, windows=windows):
        return True
    return kopf.ist_shell_wrapper and _BAU_WRAPPER_RE.search(kopf.wrapper_befehl) is not None


def ist_claude_kopf(kopf: BefehlsKopf, *, windows: bool = _WINDOWS) -> bool:
    """Ist der bereits zerlegte :class:`BefehlsKopf` eine laufende Claude-Session?"""
    if not kopf.programm or kopf.ist_shell_wrapper:
        return False
    if _dateiname(kopf.programm_pfad, windows=windows) in NIE_SESSION:
        return False
    prog_vergleich = kopf.programm.lower() if windows else kopf.programm
    if prog_vergleich.startswith("claude"):
        return True
    if not kopf.skript:
        return False
    pfad_art = PureWindowsPath if windows else Path
    pfad = pfad_art(kopf.skript)
    name = pfad.name.lower() if windows else pfad.name
    if name in NIE_SESSION:
        return False
    if name.startswith("claude"):
        return True
    teile = tuple(p.lower() for p in pfad.parts) if windows else pfad.parts
    return "claude-code" in teile


def ist_session_zeile(zeile: str, *, windows: bool = _WINDOWS) -> bool:
    """Ist diese Kommandozeile die Claude-Session selbst?

    Bewertet ausschließlich den Ausführungs-Kopf (:func:`befehlskopf`), nie Prompt- oder
    Daten-Argumente dahinter: der Standard-Startprompt einer Bau-Session erwähnt wörtlich
    ``bau.py`` und ``staffel_stop.py``, darf die laufende Session aber nicht verbergen.
    Umgekehrt zählt ein Shell-Wrapper (``sh -c …``, ``bash -lc …``, ``pwsh -Command …``),
    ein Launcher/Hook (:data:`NIE_SESSION`) oder ein Testlauf (``python3 -m pytest …``)
    nie als Session. Unter Windows zählen Anführungszeichen und Endungen nicht zum Namen
    (:func:`programm_name`). ``windows`` wählt die Zeilenform; Standard ist das laufende
    System, Windows-Prozesslisten (``_prozesse_windows``) übergeben ``True`` unabhängig davon.
    """
    return ist_claude_kopf(befehlskopf(zeile, windows=windows), windows=windows)


def _ppid_linux(pid: int) -> int | None:
    try:
        zeilen = _proc(pid, "status").decode("utf-8", errors="replace")
    except OSError:
        return None
    for zeile in zeilen.splitlines():
        if zeile.startswith("PPid:"):
            try:
                return int(zeile.split()[1])
            except (IndexError, ValueError):
                return None
    return None


def _cmdline_linux(pid: int) -> str:
    try:
        rohwert = _proc(pid, "cmdline")
    except OSError:
        return ""
    return rohwert.replace(b"\x00", b" ").decode("utf-8", "replace")


def _vorfahren_linux(pid: int) -> Iterator[tuple[int, str]]:
    """``(pid, Kommandozeile)`` der Vorfahren aus ``/proc``, nächster zuerst."""
    aktuell = _ppid_linux(pid)
    while aktuell is not None:
        yield aktuell, _cmdline_linux(aktuell)
        aktuell = _ppid_linux(aktuell)


# --- Windows-Prozessliste ohne Prozess-Start (#154) ---------------------------------------
# Früher startete jede Abfrage PowerShell + WMI ``Win32_Process`` (~1,4 s). Jetzt liefert ein
# einziger Kernel-Aufruf ``NtQuerySystemInformation(SystemProcessInformation)`` PID,
# Eltern-PID und Startzeit aller Prozesse — dieselbe Quelle, aus der auch die Toolhelp-
# Momentaufnahme (``CreateToolhelp32Snapshot``) liest; Toolhelp lässt aber die Startzeit weg,
# die dann je Prozess per ``OpenProcess`` nachgeholt werden müsste (gemessen: Toolhelp
# allein ~25 ms, mit Startzeiten ~36 ms, dieser Weg ~10 ms bei ~750 Prozessen). Die
# Kommandozeile (``NtQueryInformationProcess``) wird nur gelesen, wo ein Aufrufer sie
# braucht (``prozesse``, Vorfahren-Kette); nicht zu öffnende Prozesse (geschützte
# Systemprozesse, erhöhte Prozesse fremder Konten) haben eine leere — wie WMI ohne Admin.

_SYSTEM_PROCESS_INFORMATION = 5  # SYSTEM_INFORMATION_CLASS
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_COMMAND_LINE_INFORMATION = 60  # PROCESSINFOCLASS, ab Windows 8.1
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
#: Startgröße des Puffers; wächst bei Bedarf und merkt sich nur die Größe, nie Daten.
_puffer_bytes = 2 << 20


class _UnicodeString(ctypes.Structure):
    """``UNICODE_STRING``: Länge in Bytes, Zeiger auf UTF-16."""

    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]


class _ProzessInfo(ctypes.Structure):
    """Kopf von ``SYSTEM_PROCESS_INFORMATION`` (``winternl.h``) bis zur Eltern-PID."""

    _fields_ = [
        ("NextEntryOffset", ctypes.c_ulong),
        ("NumberOfThreads", ctypes.c_ulong),
        ("WorkingSetPrivateSize", ctypes.c_longlong),
        ("HardFaultCount", ctypes.c_ulong),
        ("NumberOfThreadsHighWatermark", ctypes.c_ulong),
        ("CycleTime", ctypes.c_ulonglong),
        ("CreateTime", ctypes.c_longlong),
        ("UserTime", ctypes.c_longlong),
        ("KernelTime", ctypes.c_longlong),
        ("ImageName", _UnicodeString),
        ("BasePriority", ctypes.c_long),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
    ]


@functools.cache
def _win32() -> tuple[Any, Any]:
    """(kernel32 mit ``use_last_error``, ntdll) mit Signaturen — eigene Instanzen,
    ``ctypes.windll`` bleibt unberührt.

    Nur 64-Bit-Python: ``_ProzessInfo`` und die Zeiger-Felder sind für x64 geprüft; ein
    32-Bit-Python (unter WOW64) bekäme ohne diese Prüfung still falsche Listen.
    """
    if ctypes.sizeof(ctypes.c_void_p) != 8:
        raise OSError(
            "Windows-Prozessliste braucht 64-Bit-Python "
            f"(dieses Python hat {ctypes.sizeof(ctypes.c_void_p) * 8}-Bit-Zeiger)"
        )
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    nt = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
    zeiger, ulong = ctypes.c_void_p, ctypes.c_ulong
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [ulong, ctypes.c_int, ulong], zeiger
    kernel.CloseHandle.argtypes = [zeiger]
    kernel.GetExitCodeProcess.argtypes = [zeiger, ctypes.POINTER(ulong)]
    kernel.ReadProcessMemory.argtypes = [zeiger, zeiger, zeiger, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    nt.NtQuerySystemInformation.argtypes = [ulong, zeiger, ulong, ctypes.POINTER(ulong)]
    nt.NtQuerySystemInformation.restype = ulong
    nt.NtQueryInformationProcess.argtypes = [zeiger, ulong, zeiger, ulong, ctypes.POINTER(ulong)]
    nt.NtQueryInformationProcess.restype = ulong
    # Ordner-Kennung (siehe :func:`arbeitsordner_in_windows`), WOW64 (#259), Bildpfad (#243), Alter (#257)
    kernel.GetCurrentProcess.argtypes, kernel.GetCurrentProcess.restype = [], zeiger
    kernel.DuplicateHandle.argtypes = [zeiger, zeiger, zeiger, ctypes.POINTER(zeiger), ulong, ctypes.c_int, ulong]
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ulong, ulong, zeiger, ulong, ulong, zeiger]
    kernel.CreateFileW.restype = zeiger
    kernel.GetFinalPathNameByHandleW.argtypes = [zeiger, ctypes.c_wchar_p, ulong, ulong]
    kernel.GetFinalPathNameByHandleW.restype = ulong
    ushort_p = ctypes.POINTER(ctypes.c_ushort)
    kernel.IsWow64Process2.argtypes, kernel.IsWow64Process2.restype = [zeiger, ushort_p, ushort_p], ctypes.c_int
    kernel.QueryFullProcessImageNameW.argtypes = [zeiger, ulong, ctypes.c_wchar_p, ctypes.POINTER(ulong)]
    kernel.QueryFullProcessImageNameW.restype = ctypes.c_int
    u64_p = ctypes.POINTER(ctypes.c_ulonglong)
    kernel.GetProcessTimes.argtypes, kernel.GetProcessTimes.restype = [zeiger, u64_p, u64_p, u64_p, u64_p], ctypes.c_int
    for abfrage in (nt.NtQueryInformationFile, nt.NtQueryVolumeInformationFile):
        abfrage.argtypes, abfrage.restype = [zeiger, zeiger, zeiger, ulong, ulong], ulong
    return kernel, nt


@functools.cache
def _advapi32() -> Any:
    """advapi32 mit Signaturen für den Token-Besitzer (eigene Instanz)."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    zeiger, ulong = ctypes.c_void_p, ctypes.c_ulong
    advapi.OpenProcessToken.argtypes = [zeiger, ulong, ctypes.POINTER(zeiger)]
    advapi.GetTokenInformation.argtypes = [zeiger, ctypes.c_int, zeiger, ulong, ctypes.POINTER(ulong)]
    advapi.IsValidSid.argtypes = [zeiger]
    advapi.GetLengthSid.argtypes, advapi.GetLengthSid.restype = [zeiger], ulong
    return advapi


def _momentaufnahme_windows() -> dict[int, tuple[int, int]]:
    """PID → (Eltern-PID, Startzeit als FILETIME, 0 = unbekannt); unlesbar = ``OSError``."""
    return {pid: (eltern, start) for pid, eltern, start, _ in _kernel_eintraege_windows()}


def _programmnamen_windows() -> dict[int, str]:
    """PID → Programmname laut Kernel (``ImageName``, z. B. ``pytest.exe``; ``""`` = unbekannt).

    Auch für Prozesse fremder Konten lesbar, deren Kommandozeile verschlossen ist (#562).
    Unlesbar = ``OSError``.
    """
    return {pid: name for pid, _, _, name in _kernel_eintraege_windows()}


def _kernel_eintraege_windows() -> list[tuple[int, int, int, str]]:
    """(PID, Eltern-PID, Startzeit, Programmname) aus ``NtQuerySystemInformation``; unlesbar = ``OSError``."""
    global _puffer_bytes
    _, nt = _win32()
    noetig = ctypes.c_ulong(0)
    for _ in range(5):  # die Liste kann zwischen zwei Versuchen wachsen
        puffer = ctypes.create_string_buffer(_puffer_bytes)
        status = nt.NtQuerySystemInformation(_SYSTEM_PROCESS_INFORMATION, puffer, _puffer_bytes, ctypes.byref(noetig))
        if status != _STATUS_INFO_LENGTH_MISMATCH:
            break
        _puffer_bytes = max(_puffer_bytes * 2, noetig.value + (1 << 16))
    if status:
        raise OSError(f"NtQuerySystemInformation: Status 0x{status:08X}")
    liste: list[tuple[int, int, int, str]] = []
    versatz = 0
    while True:
        eintrag = _ProzessInfo.from_buffer(puffer, versatz)
        bild = eintrag.ImageName
        name = ctypes.wstring_at(bild.Buffer, bild.Length // 2) if bild.Buffer and bild.Length else ""
        liste.append(
            (
                eintrag.UniqueProcessId or 0,
                eintrag.InheritedFromUniqueProcessId or 0,
                max(eintrag.CreateTime, 0),
                name,
            )
        )
        if not eintrag.NextEntryOffset:
            return liste
        versatz += eintrag.NextEntryOffset


def _kommandozeile_windows(pid: int) -> str:
    """Kommandozeile von ``pid``; nicht lesbar (weg, geschützt) = ``""``."""
    kernel, nt = _win32()
    griff = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not griff:
        return ""
    try:
        laenge = ctypes.c_ulong(0)
        status = nt.NtQueryInformationProcess(griff, _PROCESS_COMMAND_LINE_INFORMATION, None, 0, ctypes.byref(laenge))
        if status != _STATUS_INFO_LENGTH_MISMATCH or laenge.value < ctypes.sizeof(_UnicodeString):
            return ""
        puffer = ctypes.create_string_buffer(laenge.value)
        if nt.NtQueryInformationProcess(griff, _PROCESS_COMMAND_LINE_INFORMATION, puffer, laenge, ctypes.byref(laenge)):
            return ""
        text = _UnicodeString.from_buffer(puffer)
        return ctypes.wstring_at(text.Buffer, text.Length // 2) if text.Buffer and text.Length else ""
    finally:
        kernel.CloseHandle(griff)


def _prozesse_windows() -> dict[int, tuple[int, str, int]]:
    """PID → (Eltern-PID, Kommandozeile, Startzeit) aller Prozesse; Fehler = leer."""
    try:
        liste = _momentaufnahme_windows()
    except OSError as fehler:
        log.warning("Windows-Prozessliste nicht lesbar: %s", fehler)
        return {}
    return {pid: (eltern, _kommandozeile_windows(pid), start) for pid, (eltern, start) in liste.items()}


# --- Windows-Arbeitsordner (cwd) aus dem PEB ----------------------------------------------
# Win32_Process kennt keine cwd. Sie steht im Prozess selbst: PEB → ProcessParameters →
# CurrentDirectory (x64-Versätze aus ``winternl.h``/``RTL_USER_PROCESS_PARAMETERS``). Nötig für
# Git-Bash-/MSYS-Prozesse: deren cwd-Griff erlaubt Umbenennen und Löschen, die
# Umbenennungs-Probe sieht sie nicht. MSYS setzt bei ``cd`` die Win32-cwd mit (gemessen).
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_VM_READ = 0x0010
_STILL_ACTIVE = 259
_FEHLER_ZUGRIFF_VERWEIGERT = 5
_FEHLER_UNGUELTIGER_PARAMETER = 87  # OpenProcess: PID gibt es nicht (mehr)
_FEHLER_PUFFER_ZU_KLEIN = 122  # QueryFullProcessImageNameW: ERROR_INSUFFICIENT_BUFFER
_PROCESS_WOW64_INFORMATION = 26
_IMAGE_FILE_MACHINE_UNKNOWN = 0
_PEB_PROCESS_PARAMETERS = 0x20
_PARAMS_CURRENT_DIRECTORY = 0x38
_PEB32_PROCESS_PARAMETERS = 0x10
_PARAMS32_CURRENT_DIRECTORY = 0x24
_MSYS_DLLS = ("msys-2.0.dll", "cygwin1.dll")
_FILETIME_EPOCH_100NS = 116_444_736_000_000_000  # 1601-01-01 → 1970-01-01 in 100-ns-Takten
#: Kurze Pausen (Sekunden) vor erneuter PEB-Griff-Prüfung bei Übergangszuständen
#: (Startphase ohne cwd-Griff, laufender cwd-Wechsel, laufendes Beenden; #654).
_GRIFF_WARTEN_S: tuple[float, ...] = (0.02, 0.05)
#: So oft wird ``CURDIR`` insgesamt gelesen, wenn ein Prozess seine cwd während der Prüfung wechselt.
_CURDIR_VERSUCHE = len(_GRIFF_WARTEN_S) + 1


class _LeereCwd(OSError):
    """PEB lesbar, cwd darin (noch) leer — Startphase: sperrt immer, auch bei fremden Prozessen."""


class _MsysZugriffVerweigert(OSError):
    """MSYS/Cygwin-Prozess mit verweigertem Zugriff (z. B. erhöht gestartet, #243): sperrt immer."""


def _bildpfad_windows(pid: int) -> str | None:
    """Vollständiger Bildpfad von ``pid`` (``QueryFullProcessImageNameW`` mit
    ``PROCESS_QUERY_LIMITED_INFORMATION`` — klappt auch bei erhöhten Prozessen, #243);
    weg, beendet oder nicht lesbar = ``None``."""
    kernel, _ = _win32()
    griff = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not griff:
        return None
    try:
        if _ist_beendet_griff(kernel, griff):
            return None
        groesse = 1024
        for _ in range(3):
            puffer = ctypes.create_unicode_buffer(groesse)
            laenge = ctypes.c_ulong(groesse)
            ctypes.set_last_error(0)
            if kernel.QueryFullProcessImageNameW(griff, 0, puffer, ctypes.byref(laenge)):
                return puffer.value or None
            if ctypes.get_last_error() != _FEHLER_PUFFER_ZU_KLEIN:
                return None
            groesse *= 2
        return None
    finally:
        kernel.CloseHandle(griff)


def _ist_msys_bildpfad(bildpfad: str | None) -> bool:
    """Liegt ``bildpfad`` neben ``msys-2.0.dll`` oder ``cygwin1.dll`` (Git Bash / MSYS / Cygwin)?

    Nur solche Programme halten ihre Win32-cwd ohne Umbenennungs-Sperre offen (#243). Ist der
    Bildordner selbst nicht lesbar (z. B. ``WindowsApps``), liefert die Prüfung ``False`` statt
    den Hausmeister mit ``PermissionError`` auf fremden oder geschützten Programmen zu sperren."""
    if not bildpfad:
        return False
    ordner = Path(bildpfad).parent
    for dll in _MSYS_DLLS:
        try:
            if (ordner / dll).is_file():
                return True
        except OSError:
            continue
    return False


def _ist_beendet_griff(kernel: Any, griff: int) -> bool:
    """True, wenn der geöffnete Prozess-Griff nachweislich schon beendet ist."""
    code = ctypes.c_ulong(0)
    return bool(kernel.GetExitCodeProcess(griff, ctypes.byref(code)) and code.value != _STILL_ACTIVE)


def arbeitsordner_windows(pid: int) -> str | None:
    """Arbeitsordner eines Windows-Prozesses aus seinem PEB; ``None`` = unlesbar.

    Öffentliche Tür für Skripte (``skripte/sessions_stand.py``), die Interna bleiben verborgen."""
    return _arbeitsordner_windows(pid)


def ist_weg_windows(pid: int) -> bool:
    """Ist der Windows-Prozess laut Kernel beendet? Öffentliche Tür zu ``_ist_weg_windows``."""
    return _ist_weg_windows(pid)


def _ist_weg_windows(pid: int) -> bool:
    """Ist ``pid`` nachweislich verschwunden oder beendet?

    Nur ``True``, wenn Windows meldet, dass es die PID nicht mehr gibt
    (``ERROR_INVALID_PARAMETER``) oder der Prozess schon einen Exit-Code
    ungleich ``STILL_ACTIVE`` hat. Bei Zugriffsverweigerung
    (``ERROR_ACCESS_DENIED``) oder anderen Fehlern immer ``False`` — die
    sichere Seite bleibt (#654).
    """
    kernel, _ = _win32()
    ctypes.set_last_error(0)
    griff = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not griff:
        return ctypes.get_last_error() == _FEHLER_UNGUELTIGER_PARAMETER
    try:
        return _ist_beendet_griff(kernel, griff)
    finally:
        kernel.CloseHandle(griff)


def _arbeitsordner_windows(pid: int) -> str | None:
    """Win32-cwd von ``pid`` (64-Bit-PEB bzw. 32-Bit-PEB bei WOW64, #259).

    ``None`` = nicht zu prüfen (weg, beendet oder ``OpenProcess`` verweigert — unter Windows
    trifft das anders als ``PermissionError`` unter ``/proc`` auch eigene erhöhte Prozesse,
    #243). Ausnahme: ein nicht zu öffnender MSYS-/Cygwin-Prozess (Bildpfad neben
    ``msys-2.0.dll``/``cygwin1.dll``) wirft :class:`_MsysZugriffVerweigert`, weil die
    Umbenennungs-Probe dessen cwd nicht sieht. Sonstiges ``OSError`` = läuft, ist offen,
    liefert aber nichts.

    Wechselt ``pid`` seine cwd während des Lesens, wird bis zu :data:`_CURDIR_VERSUCHE`-mal neu
    gelesen; bleibt die cwd unlesbar, zählt das weiter als ``OSError`` (fail-closed). Endet der
    Prozess während des Lesens, zählt er als beendet (``None``, #654).
    """
    kernel, _ = _win32()
    ctypes.set_last_error(0)
    griff = kernel.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, False, pid)
    if not griff:
        fehler = ctypes.get_last_error()
        if fehler == _FEHLER_UNGUELTIGER_PARAMETER:
            return None
        if fehler == _FEHLER_ZUGRIFF_VERWEIGERT:
            bild = _bildpfad_windows(pid)
            if _ist_msys_bildpfad(bild):
                raise _MsysZugriffVerweigert(
                    fehler, f"Prozess {pid} ({bild}): Zugriff verweigert, MSYS/Cygwin-cwd unlesbar"
                )
            return None
        if _ist_weg_windows(pid):
            return None
        raise OSError(fehler, f"OpenProcess({pid}) gescheitert")
    try:
        for _ in range(_CURDIR_VERSUCHE):
            if _ist_beendet_griff(kernel, griff):
                return None  # beendet, nur noch Griffe offen (wie Zombie unter Linux)
            try:
                bytes_lang, puffer_adresse, _, kopf = _curdir_entpacken(_curdir(griff, pid))
            except OSError:
                if _ist_beendet_griff(kernel, griff):
                    return None  # während des PEB-Lesens beendet (#654)
                raise
            if not bytes_lang or not puffer_adresse:
                if _ist_beendet_griff(kernel, griff):
                    return None
                raise _LeereCwd(f"Prozess {pid}: leere cwd im PEB")
            try:
                roh = _speicher(griff, pid, puffer_adresse, bytes_lang)
            except OSError as fehler:
                if _ist_beendet_griff(kernel, griff):
                    return None
                try:
                    jetzt = _curdir_entpacken(_curdir(griff, pid))[3]
                except OSError:
                    if _ist_beendet_griff(kernel, griff):
                        return None
                    raise fehler from None
                if jetzt != kopf:  # cwd wechselte während des Lesens → neu versuchen
                    continue
                raise
            try:
                return roh.decode("utf-16-le")
            except UnicodeDecodeError as fehler:  # kaputte cwd = nicht lesbar, nie Abbruch
                if _ist_beendet_griff(kernel, griff):
                    return None
                try:
                    if _curdir_entpacken(_curdir(griff, pid))[3] != kopf:
                        continue
                except OSError:
                    if _ist_beendet_griff(kernel, griff):
                        return None
                raise OSError(f"Prozess {pid}: cwd nicht als UTF-16 lesbar ({fehler})") from None
        raise OSError(f"Prozess {pid}: cwd wechselte während der Prüfung")
    finally:
        kernel.CloseHandle(griff)


_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1


def _benutzer_windows(pid: int) -> bytes | None:
    """SID des Benutzers, dem ``pid`` gehört (aus dem Prozess-Token); nicht lesbar = ``None``."""
    kernel, _ = _win32()
    advapi = _advapi32()
    prozess = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not prozess:
        return None
    try:
        marke = ctypes.c_void_p()
        if not advapi.OpenProcessToken(prozess, _TOKEN_QUERY, ctypes.byref(marke)):
            return None
        try:
            puffer = ctypes.create_string_buffer(256)  # TOKEN_USER: Zeiger + Attribute + SID (≤ 68 Bytes)
            laenge = ctypes.c_ulong(0)
            if not advapi.GetTokenInformation(marke, _TOKEN_USER, puffer, 256, ctypes.byref(laenge)):
                return None
            sid = ctypes.c_void_p.from_buffer(puffer).value
            if not sid or not advapi.IsValidSid(sid):
                return None
            return ctypes.string_at(sid, advapi.GetLengthSid(sid))
        finally:
            kernel.CloseHandle(marke)
    finally:
        kernel.CloseHandle(prozess)


def _ist_fremd_windows(pid: int) -> bool:
    """Gehört ``pid`` nachweislich einem anderen Benutzer (SID) als dieser Lauf? Eigener Benutzer
    ist nie fremd, auch in einer anderen Sitzung (ssh, Aufgabenplanung); nicht feststellbar
    (eine SID fehlt) = ``False`` — im Zweifel eigen, der Prozess sperrt weiter."""
    fremd, selbst = _benutzer_windows(pid), _benutzer_windows(os.getpid())
    return fremd is not None and selbst is not None and fremd != selbst


def _speicher(prozess: int, pid: int, adresse: int, anzahl: int) -> bytes:
    """``anzahl`` Bytes ab ``adresse`` aus dem Speicher von ``prozess``; unvollständig = ``OSError``."""
    kernel, _ = _win32()
    puffer = ctypes.create_string_buffer(anzahl)
    gelesen = ctypes.c_size_t(0)
    ok = kernel.ReadProcessMemory(prozess, adresse, puffer, anzahl, ctypes.byref(gelesen))
    if not ok or gelesen.value != anzahl:
        raise OSError(ctypes.get_last_error(), f"ReadProcessMemory({pid}) gescheitert")
    return puffer.raw


def _ist_wow64(prozess: int, pid: int) -> bool:
    """Läuft ``prozess`` als 32-Bit-Prozess unter WOW64 (``IsWow64Process2``)? Fehler = ``OSError``."""
    kernel, _ = _win32()
    prozess_maschine = ctypes.c_ushort(0)
    host_maschine = ctypes.c_ushort(0)
    if not kernel.IsWow64Process2(prozess, ctypes.byref(prozess_maschine), ctypes.byref(host_maschine)):
        raise OSError(ctypes.get_last_error(), f"IsWow64Process2({pid}) gescheitert")
    return prozess_maschine.value != _IMAGE_FILE_MACHINE_UNKNOWN


def _curdir_entpacken(wert: tuple[int, int, int, bytes] | bytes) -> tuple[int, int, int, bytes]:
    """Entpackt ``_curdir``-Werte (4-Tupel aus :func:`_curdir` oder 24-Byte-x64-``CURDIR`` aus Tests)."""
    if isinstance(wert, tuple):
        return wert
    return (
        int.from_bytes(wert[:2], "little"),
        int.from_bytes(wert[8:16], "little"),
        int.from_bytes(wert[16:24], "little"),
        wert,
    )


def _curdir(prozess: int, pid: int) -> tuple[int, int, int, bytes]:
    """``CURDIR`` aus dem PEB (x64 oder 32-Bit-PEB bei WOW64, #259).

    Rückgabe: ``(dospath_bytes, dospath_puffer, ordner_griff, rohbytes)``."""
    _, nt = _win32()
    laenge = ctypes.c_ulong(0)
    if _ist_wow64(prozess, pid):
        peb32 = ctypes.c_void_p(0)
        status = nt.NtQueryInformationProcess(
            prozess, _PROCESS_WOW64_INFORMATION, ctypes.byref(peb32), ctypes.sizeof(peb32), ctypes.byref(laenge)
        )
        if status or not peb32.value:
            raise OSError(f"NtQueryInformationProcess(Wow64, {pid}): Status 0x{status:08X}")
        parameter = int.from_bytes(_speicher(prozess, pid, peb32.value + _PEB32_PROCESS_PARAMETERS, 4), "little")
        if not parameter:
            raise OSError(f"Prozess {pid}: leere ProcessParameters im 32-Bit-PEB")
        roh = _speicher(prozess, pid, parameter + _PARAMS32_CURRENT_DIRECTORY, 12)
        return (
            int.from_bytes(roh[:2], "little"),
            int.from_bytes(roh[4:8], "little"),
            int.from_bytes(roh[8:12], "little"),
            roh,
        )
    basis = (ctypes.c_void_p * 6)()  # PROCESS_BASIC_INFORMATION, [1] = PebBaseAddress
    status = nt.NtQueryInformationProcess(prozess, 0, basis, ctypes.sizeof(basis), ctypes.byref(laenge))
    if status or not basis[1]:
        raise OSError(f"NtQueryInformationProcess({pid}): Status 0x{status:08X}")
    parameter = int.from_bytes(_speicher(prozess, pid, basis[1] + _PEB_PROCESS_PARAMETERS, 8), "little")
    if not parameter:
        raise OSError(f"Prozess {pid}: leere ProcessParameters im PEB")
    roh = _speicher(prozess, pid, parameter + _PARAMS_CURRENT_DIRECTORY, 24)
    return (
        int.from_bytes(roh[:2], "little"),
        int.from_bytes(roh[8:16], "little"),
        int.from_bytes(roh[16:24], "little"),
        roh,
    )


# --- Ordner-Identität statt Pfad-Text (PR 233, Fix-Runde 2) ---------------------------------
# Der cwd-TEXT im PEB sagt nur, wie der Prozess seine cwd einmal genannt hat. Wird die Junction,
# über die er hineinkam, danach entfernt oder umgebogen, oder heißt die cwd ``\\localhost\C$\…``,
# zeigt der Text woandershin als der Ordner, in dem der Prozess steht. Der Griff daneben im PEB
# (``CURDIR.Handle``) hält den echten Ordner offen: duplizieren, Kennung (Volume-Seriennummer +
# Datei-Index) lesen, mit dem Ziel vergleichen. Die Kennung ist über die Loopback-Freigabe
# dieselbe wie lokal (gemessen). Für „darunter“ liefert der Griff den echten End-Pfad; dessen
# Eltern werden geöffnet und ebenfalls per Kennung verglichen, nie per Text.
_PROCESS_DUP_HANDLE = 0x0040
_DUPLICATE_SAME_ACCESS = 0x2
_FILE_SHARE_ALLE = 0x7
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000  # nötig, um Ordner zu öffnen
_UNGUELTIGER_GRIFF = ctypes.c_void_p(-1).value
_FILE_FS_VOLUME_INFORMATION = 1
_FILE_STANDARD_INFORMATION = 5
_FILE_INTERNAL_INFORMATION = 6
_STATUS_BUFFER_OVERFLOW = 0x80000005  # Volume-Name passt nicht — fester Teil ist gefüllt


class ArbeitsordnerBefund(NamedTuple):
    """Ein Prozess in :func:`arbeitsordner_in_windows`."""

    text: str | None  #: cwd wie im PEB; ``None`` = unlesbar
    drin: bool | None  #: cwd ist der Ordner oder liegt darin (Identität); ``None`` = nicht feststellbar
    grund: str = ""  #: bei ``None``: warum


class _ArbeitsordnerEintrag(NamedTuple):
    """Zwischengespeicherter Prozess-Befund (Kennung + End-Pfad) für einen Lauf (#259)."""

    text: str | None
    kennung: tuple[int, int] | None
    endpfad: str | None
    grund: str = ""
    endpfad_fehler: OSError | None = None


#: Lauf-Zwischenspeicher für :func:`arbeitsordner_in_windows` (gesetzt über :func:`arbeitsordner_lauf_cache`).
#: ``None`` = kein Cache aktiv (jeder Aufruf liest frisch); nie über Läufe hinweg.
_ARBEITSORDNER_CACHE: ContextVar[dict[str, dict[int, _ArbeitsordnerEintrag]] | None] = ContextVar(
    "prozessbaum_arbeitsordner_cache",
    default=None,
)


@contextmanager
def arbeitsordner_lauf_cache(*, aktiv: bool = True) -> Iterator[None]:
    """Aktiviert (``aktiv=True``) oder pausiert (``aktiv=False``, z. B. für Gegenproben)
    den Lauf-Zwischenspeicher für :func:`arbeitsordner_in_windows` (#259).

    Kennung und End-Pfad je Prozess werden beim ersten Aufruf im Lauf einmal ermittelt und
    für weitere Zielordner desselben Laufs wiederverwendet. Gilt nur innerhalb des Blocks.
    """
    token = _ARBEITSORDNER_CACHE.set({} if aktiv else None)
    try:
        yield
    finally:
        _ARBEITSORDNER_CACHE.reset(token)


def _kennung(griff: int) -> tuple[int, int]:
    """(Volume-Seriennummer, Datei-Index) eines offenen Ordner-Griffs; kein Ordner, kein
    Datei-Griff oder Fehler = ``OSError``. Braucht keine Zugriffsrechte am Griff (der
    cwd-Griff hat nur ``FILE_TRAVERSE``)."""
    _, nt = _win32()
    io = (ctypes.c_byte * 16)()  # IO_STATUS_BLOCK
    puffer = ctypes.create_string_buffer(512)
    status = nt.NtQueryVolumeInformationFile(griff, io, puffer, 512, _FILE_FS_VOLUME_INFORMATION)
    if status and status != _STATUS_BUFFER_OVERFLOW:
        raise OSError(f"NtQueryVolumeInformationFile: Status 0x{status:08X}")
    serie = int.from_bytes(puffer.raw[8:12], "little")  # nach VolumeCreationTime
    standard = ctypes.create_string_buffer(24)
    status = nt.NtQueryInformationFile(griff, io, standard, 24, _FILE_STANDARD_INFORMATION)
    if status:
        raise OSError(f"NtQueryInformationFile(Standard): Status 0x{status:08X}")
    if not standard.raw[21]:  # FILE_STANDARD_INFORMATION.Directory
        raise OSError("Griff zeigt auf keinen Ordner")
    index = ctypes.create_string_buffer(8)
    status = nt.NtQueryInformationFile(griff, io, index, 8, _FILE_INTERNAL_INFORMATION)
    if status:
        raise OSError(f"NtQueryInformationFile(Index): Status 0x{status:08X}")
    return serie, int.from_bytes(index.raw, "little")


def _endpfad(griff: int) -> str:
    r"""Echter End-Pfad des Ordners hinter ``griff`` (``GetFinalPathNameByHandleW``: lange
    Namen, Junctions aufgelöst, wo der Ordner JETZT liegt), mit ``\\?\``-Vorsatz; ``OSError``."""
    kernel, _ = _win32()
    puffer = ctypes.create_unicode_buffer(1024)
    laenge = kernel.GetFinalPathNameByHandleW(griff, puffer, 1024, 0)
    if laenge >= 1024:
        puffer = ctypes.create_unicode_buffer(laenge + 1)
        laenge = kernel.GetFinalPathNameByHandleW(griff, puffer, laenge + 1, 0)
    if not laenge or laenge >= len(puffer):
        raise OSError(ctypes.get_last_error(), "GetFinalPathNameByHandleW gescheitert")
    return puffer.value


def _pfad_teile(endpfad: str) -> tuple[list[str], int]:
    r"""End-Pfad je Teil und Zahl der Wurzel-Teile: ``\\?\C:\…``/``\\?\Volume{…}\…`` = 4
    (lokal), ``\\?\UNC\srv\frei\…`` = 6 (Netz); andere Form = ``OSError``."""
    teile = endpfad.split("\\")
    if teile and not teile[-1]:
        teile.pop()  # Wurzel endet auf ``\``
    if teile[:3] != ["", "", "?"] or len(teile) < 4:
        raise OSError(f"unbekannte End-Pfad-Form: {endpfad}")
    wurzel = 6 if teile[3].upper() == "UNC" else 4
    if len(teile) < wurzel:
        raise OSError(f"unbekannte End-Pfad-Form: {endpfad}")
    return teile, wurzel


def _ordner_von(pfad: str) -> tuple[tuple[int, int], str]:
    """(Kennung, End-Pfad) des Ordners hinter ``pfad`` — per Griff, Junctions folgt Windows
    beim Öffnen; nicht zu öffnen = ``OSError``."""
    kernel, _ = _win32()
    griff = kernel.CreateFileW(pfad, 0, _FILE_SHARE_ALLE, None, _OPEN_EXISTING, _FILE_FLAG_BACKUP_SEMANTICS, None)
    if not griff or griff == _UNGUELTIGER_GRIFF:
        raise OSError(ctypes.get_last_error(), f"Ordner nicht zu öffnen: {pfad}")
    try:
        return _kennung(griff), _endpfad(griff)
    finally:
        kernel.CloseHandle(griff)


def _liegt_darin_daten(
    kennung: tuple[int, int],
    endpfad: str | None,
    ziel: tuple[tuple[int, int], str],
    kennungen: dict[str, tuple[int, int]],
    *,
    endpfad_fehler: OSError | None = None,
) -> bool:
    r"""Prüft ``(kennung, endpfad)`` eines offenen Ordner-Griffs gegen ``ziel`` (Kennung, End-Pfad).

    Gleiche Kennung ⇒ ja. Beide End-Pfade lokal ⇒ je Pfad-Teil, Groß/Klein egal
    (End-Pfade sind kanonisch; so muss kein Eltern-Ordner geöffnet werden — ``WindowsApps``
    etwa verweigert das). Sonst (Netz-Form, z. B. ``\\localhost\C$``: gleicher Ordner, anderer
    Text) werden die echten Eltern geöffnet und per Kennung verglichen. ``kennungen`` =
    Zwischenspeicher Eltern-Pfad → Kennung; Fehler = ``OSError``."""
    if kennung == ziel[0]:
        return True
    if endpfad is None:
        if endpfad_fehler is not None:
            raise endpfad_fehler
        raise OSError("End-Pfad des Arbeitsordners nicht lesbar")
    teile, wurzel = _pfad_teile(endpfad)
    ziel_teile, ziel_wurzel = _pfad_teile(ziel[1])
    if wurzel == ziel_wurzel == 4:
        return [t.casefold() for t in teile[: len(ziel_teile)]] == [t.casefold() for t in ziel_teile]
    for n in range(len(teile) - 1, wurzel - 1, -1):
        pfad = "\\".join(teile[:n]) + ("\\" if n == wurzel else "")  # Wurzel braucht den Schluss-``\``
        if pfad not in kennungen:
            kennungen[pfad] = _ordner_von(pfad)[0]
        if kennungen[pfad] == ziel[0]:
            return True
    return False


def _liegt_darin(griff: int, ziel: tuple[tuple[int, int], str], kennungen: dict[str, tuple[int, int]]) -> bool:
    r"""Ist der Ordner hinter ``griff`` das Ziel (Kennung, End-Pfad aus :func:`_ordner_von`) oder
    liegt er darin? Siehe :func:`_liegt_darin_daten`."""
    kennung = _kennung(griff)
    if kennung == ziel[0]:
        return True
    return _liegt_darin_daten(kennung, _endpfad(griff), ziel, kennungen)


def _arbeitsordner_griff_windows(pid: int) -> int | None:
    """Eigene Kopie des cwd-Griffs von ``pid`` (Aufrufer schließt); ``None`` = Prozess weg oder
    beendet; ``OSError`` = läuft, Griff aber nicht zu übernehmen (fehlt, Rechte, cwd wechselte
    wiederholt während des Lesens).

    Bei Übergangszuständen eines noch aktiven Prozesses (Startphase ohne cwd-Griff, laufender
    cwd-Wechsel oder Abbau beim Beenden) wird kurz nachgeprüft (:data:`_GRIFF_WARTEN_S`),
    bevor der Fehler durchgereicht wird (#654). Echte Zugriffsverweigerung
    (``ERROR_ACCESS_DENIED``) an einem laufenden Prozess bleibt sofort ein Fehler.
    """
    kernel, _ = _win32()
    ctypes.set_last_error(0)
    prozess = kernel.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ | _PROCESS_DUP_HANDLE, False, pid)
    if not prozess:
        fehler = ctypes.get_last_error()
        if fehler == _FEHLER_UNGUELTIGER_PARAMETER or _ist_weg_windows(pid):
            return None
        raise OSError(fehler, f"OpenProcess({pid}) zum Übernehmen des cwd-Griffs gescheitert")
    try:
        pausen: tuple[float | None, ...] = (*_GRIFF_WARTEN_S, None)
        for pause in pausen:
            if _ist_beendet_griff(kernel, prozess):
                return None
            try:
                _, _, fremd, vorher = _curdir_entpacken(_curdir(prozess, pid))
            except OSError:
                if _ist_beendet_griff(kernel, prozess):
                    return None
                if pause is None:
                    raise
                time.sleep(pause)
                continue
            if not fremd:
                if _ist_beendet_griff(kernel, prozess):
                    return None
                if pause is None:
                    raise OSError(f"Prozess {pid}: kein cwd-Griff im PEB")
                time.sleep(pause)
                continue
            kopie = ctypes.c_void_p()
            ctypes.set_last_error(0)
            if not kernel.DuplicateHandle(
                prozess, fremd, kernel.GetCurrentProcess(), ctypes.byref(kopie), 0, False, _DUPLICATE_SAME_ACCESS
            ):
                fehler = ctypes.get_last_error()
                if _ist_beendet_griff(kernel, prozess):
                    return None
                if fehler == _FEHLER_ZUGRIFF_VERWEIGERT or pause is None:
                    raise OSError(fehler, f"DuplicateHandle({pid}) gescheitert")
                time.sleep(pause)
                continue
            try:
                danach = _curdir_entpacken(_curdir(prozess, pid))[3]
            except OSError:
                kernel.CloseHandle(kopie.value)
                if _ist_beendet_griff(kernel, prozess):
                    return None
                if pause is None:
                    raise
                time.sleep(pause)
                continue
            except Exception:
                kernel.CloseHandle(kopie.value)
                raise
            if danach != vorher:  # cwd wechselte: der Griff-Wert kann schon einem anderen gehören
                kernel.CloseHandle(kopie.value)
                if _ist_beendet_griff(kernel, prozess):
                    return None
                if pause is None:
                    raise OSError(f"Prozess {pid}: cwd wechselte während der Prüfung")
                time.sleep(pause)
                continue
            return kopie.value
        raise AssertionError("unerreichbar")  # pragma: no cover
    finally:
        kernel.CloseHandle(prozess)


def _arbeitsordner_drin(
    pid: int, ziel: tuple[tuple[int, int], str], kennungen: dict[str, tuple[int, int]]
) -> bool | None:
    """Liegt die echte cwd von ``pid`` im Ziel (siehe :func:`_liegt_darin`)? ``None`` = Prozess
    weg; ``OSError`` = nicht feststellbar. Der übernommene Griff wird immer geschlossen."""
    kernel, _ = _win32()
    griff = _arbeitsordner_griff_windows(pid)
    if griff is None:
        return None
    try:
        return _liegt_darin(griff, ziel, kennungen)
    finally:
        kernel.CloseHandle(griff)


def _arbeitsordner_kennung_endpfad(pid: int) -> tuple[tuple[int, int], str | None, OSError | None] | None:
    """(Kennung, End-Pfad, End-Pfad-Fehler) der echten cwd von ``pid``; ``None`` = Prozess weg.

    Der übernommene Griff wird immer geschlossen. Scheitert nur :func:`_endpfad`, bleiben
    Kennung und Fehler erhalten: direkte Treffer erkennen den Ordner weiter, andere Ziele
    werten fail-closed aus (#259)."""
    kernel, _ = _win32()
    griff = _arbeitsordner_griff_windows(pid)
    if griff is None:
        return None
    try:
        kennung = _kennung(griff)
        try:
            return kennung, _endpfad(griff), None
        except OSError as fehler:
            return kennung, None, fehler
    finally:
        kernel.CloseHandle(griff)


def _arbeitsordner_momentaufnahme_windows() -> dict[int, _ArbeitsordnerEintrag]:
    """Liest Text, Kennung und End-Pfad der cwd aller prüfbaren Prozesse einmalig für
    :func:`arbeitsordner_lauf_cache` (#259)."""
    eintraege: dict[int, _ArbeitsordnerEintrag] = {}
    for pid in _momentaufnahme_windows():
        if pid in (0, 4):  # Leerlauf- und System-Prozess: kein Benutzer-PEB
            continue
        try:
            text = _arbeitsordner_windows(pid)
        except OSError as fehler:
            log.debug("cwd von Prozess %s unlesbar: %s", pid, fehler)
            if _ist_weg_windows(pid):
                continue  # während der Prüfung verschwunden oder beendet (#654)
            if not isinstance(fehler, (_LeereCwd, _MsysZugriffVerweigert)) and _ist_fremd_windows(pid):
                continue  # fremder Benutzer: wie nicht zu öffnen (#243, #552)
            eintraege[pid] = _ArbeitsordnerEintrag(None, None, None, f"cwd unlesbar: {fehler}")
            continue
        if text is None:
            continue  # nicht prüfbar (Grenze aus #243) oder schon beendet
        try:
            daten = _arbeitsordner_kennung_endpfad(pid)
        except OSError as fehler:
            log.debug("cwd-Ordner von Prozess %s nicht feststellbar: %s", pid, fehler)
            if _ist_weg_windows(pid):
                continue  # während der Prüfung verschwunden oder beendet (#654)
            eintraege[pid] = _ArbeitsordnerEintrag(text, None, None, f"Ordner-Identität nicht lesbar: {fehler}")
            continue
        if daten is not None:
            kennung, endpfad, endpfad_fehler = daten
            eintraege[pid] = _ArbeitsordnerEintrag(text, kennung, endpfad, "", endpfad_fehler)
    return eintraege


def _bewerte_arbeitsordner(
    eintraege: dict[int, _ArbeitsordnerEintrag],
    ziel: tuple[tuple[int, int], str],
    kennungen: dict[str, tuple[int, int]],
) -> dict[int, ArbeitsordnerBefund]:
    """Wertet zwischengespeicherte Prozess-Befunde gegen ``ziel`` aus (#259)."""
    ergebnis: dict[int, ArbeitsordnerBefund] = {}
    for pid, eintrag in eintraege.items():
        if eintrag.text is None:
            ergebnis[pid] = ArbeitsordnerBefund(None, None, eintrag.grund)
            continue
        if eintrag.kennung is None:
            ergebnis[pid] = ArbeitsordnerBefund(eintrag.text, None, eintrag.grund)
            continue
        try:
            drin = _liegt_darin_daten(
                eintrag.kennung,
                eintrag.endpfad,
                ziel,
                kennungen,
                endpfad_fehler=eintrag.endpfad_fehler,
            )
        except OSError as fehler:
            log.debug("cwd-Ordner von Prozess %s nicht feststellbar: %s", pid, fehler)
            if _ist_weg_windows(pid):
                continue  # während der Prüfung verschwunden oder beendet (#654)
            ergebnis[pid] = ArbeitsordnerBefund(eintrag.text, None, f"Ordner-Identität nicht lesbar: {fehler}")
            continue
        ergebnis[pid] = ArbeitsordnerBefund(eintrag.text, drin)
    return ergebnis


def arbeitsordner_in_windows(ordner: str | Path) -> dict[int, ArbeitsordnerBefund]:
    """Steht ein Prozess in ``ordner``? PID → :class:`ArbeitsordnerBefund` aller prüfbaren
    Prozesse. ``drin`` kommt aus der Identität des Ordners, in dem der Prozess wirklich steht
    (cwd-Griff aus dem PEB), nicht aus dem Pfad-Text — Junction danach entfernt oder umgebogen,
    ``\\\\localhost\\C$\\…``, 8.3, ``subst`` ändern daran nichts. ``text`` bleibt für Aufrufer,
    die zusätzlich per Text sperren wollen.

    Nicht prüfbar (Nicht-MSYS-Prozess fremd/geschützt: ``OpenProcess`` verweigert, siehe
    :func:`_arbeitsordner_windows`) fehlen wie bisher; ein nicht zu öffnender MSYS-/Cygwin-Prozess
    (:class:`_MsysZugriffVerweigert`, #243) sperrt hingegen fail-closed (auch bei fremdem
    Benutzer), weil die Umbenennungs-Probe dessen cwd nicht sieht. Ebenso fehlen Prozesse, die
    zwischen Auflisten und PEB-/Griff-Lesen verschwunden oder beendet sind
    (:func:`_ist_weg_windows`, #654), und offene Nicht-MSYS-Prozesse mit unlesbarer cwd, die
    nachweislich einem anderen Benutzer gehören (:func:`_ist_fremd_windows`, #552 — ein
    geschützter Dienst sperrte sonst jedes Aufräumen).
    Jeder andere Fehler eines laufenden Prozesses (insbesondere echte Zugriffsverweigerung
    beim Übernehmen des cwd-Griffs) ⇒ ``drin=None`` mit Grund (Aufrufer entscheidet fail-closed).
    ``ordner`` nicht zu öffnen oder Momentaufnahme unlesbar = ``OSError``.

    Ist :func:`arbeitsordner_lauf_cache` aktiv, werden Kennung und End-Pfad je Prozess einmal
    für diesen Lauf ermittelt und gegen jedes Ziel ausgewertet (#259).

    ponytail: unlesbarer Nicht-MSYS-Prozess eines fremden Benutzers mit cwd im Ordner bleibt
    unentdeckt (Grenze aus #243); offene Dateien fängt im echten Lauf die Umbenennungs-Probe."""
    ziel = _ordner_von(str(ordner))
    kennungen: dict[str, tuple[int, int]] = {}
    cache = _ARBEITSORDNER_CACHE.get()
    if cache is not None:
        eintraege = cache.get("eintraege")
        if eintraege is None:
            eintraege = _arbeitsordner_momentaufnahme_windows()
            cache["eintraege"] = eintraege
        return _bewerte_arbeitsordner(eintraege, ziel, kennungen)
    ergebnis: dict[int, ArbeitsordnerBefund] = {}
    for pid in _momentaufnahme_windows():
        if pid in (0, 4):  # Leerlauf- und System-Prozess: kein Benutzer-PEB
            continue
        try:
            text = _arbeitsordner_windows(pid)
        except OSError as fehler:
            log.debug("cwd von Prozess %s unlesbar: %s", pid, fehler)
            if _ist_weg_windows(pid):
                continue  # während der Prüfung verschwunden oder beendet (#654)
            if not isinstance(fehler, (_LeereCwd, _MsysZugriffVerweigert)) and _ist_fremd_windows(pid):
                continue  # fremder Benutzer: wie nicht zu öffnen (#243, #552)
            ergebnis[pid] = ArbeitsordnerBefund(None, None, f"cwd unlesbar: {fehler}")
            continue
        if text is None:
            continue  # nicht prüfbar (Grenze aus #243) oder schon beendet
        try:
            drin = _arbeitsordner_drin(pid, ziel, kennungen)
        except OSError as fehler:
            log.debug("cwd-Ordner von Prozess %s nicht feststellbar: %s", pid, fehler)
            if _ist_weg_windows(pid):
                continue  # während der Prüfung verschwunden oder beendet (#654)
            ergebnis[pid] = ArbeitsordnerBefund(text, None, f"Ordner-Identität nicht lesbar: {fehler}")
            continue
        if drin is not None:
            ergebnis[pid] = ArbeitsordnerBefund(text, drin)
    return ergebnis


def _vorfahren_windows(pid: int) -> Iterator[tuple[int, str]]:
    """Wie ``_vorfahren_linux``, aus einer Momentaufnahme (Kommandozeile nur der Vorfahren).

    Windows vergibt PIDs neu: ein „Eltern“-Prozess, der nach dem Kind gestartet wurde,
    ist ein Fremder mit recycelter Nummer — dort endet die Kette.
    """
    try:
        prozesse = _momentaufnahme_windows()
    except OSError as fehler:
        log.warning("Windows-Prozessliste nicht lesbar: %s", fehler)
        return
    kind = prozesse.get(pid)
    while kind is not None:
        eltern_pid, kind_start = kind
        eltern = prozesse.get(eltern_pid)
        if eltern is None or eltern_pid == 0 or (eltern[1] and kind_start and eltern[1] > kind_start):
            return
        yield eltern_pid, _kommandozeile_windows(eltern_pid)
        kind = eltern


def session_vorfahr(pid: int, *, grenze: int | None = None) -> int | None:
    """Erster Vorfahr von ``pid``, dessen Kommandozeile die Claude-Session ist.

    Der Launcher (``bau.py``) darf nie getroffen werden — er startet die Folge-Session:
    taucht er auf oder ist die ``grenze`` (PID des Launchers) erreicht, ist das
    Ergebnis ``None``. Oberhalb liegen fremde Sessions, dort wird nie gesucht.
    """
    vorfahren = _vorfahren_windows(pid) if _WINDOWS else _vorfahren_linux(pid)
    for _, (aktuell, zeile) in zip(range(MAX_VORFAHREN), vorfahren):
        if aktuell <= 1 or (grenze is not None and aktuell == grenze):
            return None
        if ist_bau_launcher_zeile(zeile, windows=_WINDOWS):
            return None
        if ist_session_zeile(zeile, windows=_WINDOWS):
            return aktuell
    return None


def laufende(muster: str) -> list[int]:
    """PIDs, deren Kommandozeile die Regex ``muster`` trifft — ohne den Fragenden selbst.

    Ersatz für ``pgrep -f`` (#1456 / #870, Fehlerkatalog S16/P16): das Muster steht meist
    auch in der eigenen Kommandozeile oder im Prompt der wartenden Claude-Session,
    ``pgrep -f`` trifft dann sich selbst. Ausgenommen sind deshalb die eigene PID mit
    allen Vorfahren, jede Claude-Session und jeder Shell-Wrapper (``bash -c '…'``) —
    gezählt wird nur das Programm, das tatsächlich läuft.
    """
    # ponytail: nur Linux (/proc); Windows-Sessions bräuchten _prozesse_windows als Quelle.
    if _WINDOWS:
        raise RuntimeError("laufende/warte-lauf liest /proc — nur unter Linux (Windows: nicht unterstützt)")
    regex = re.compile(muster)
    eigene = {os.getpid(), *(pid for pid, _ in _vorfahren_linux(os.getpid()))}
    raus = []
    for eintrag in _PROC.iterdir():
        if not eintrag.name.isdigit() or int(eintrag.name) in eigene:
            continue
        zeile = _cmdline_linux(int(eintrag.name)).strip()
        if zeile and regex.search(zeile) and not ist_session_zeile(zeile) and not ist_wrapper_zeile(zeile):
            raus.append(int(eintrag.name))
    return sorted(raus)


def warte_auf_lauf(
    muster: str,
    frist_s: float,
    takt_s: float = 1.0,
    schlafen: Callable[[float], None] = time.sleep,
    pids: set[int] | None = None,
) -> bool:
    """Wartet, bis die jetzt laufenden Treffer von ``laufende(muster)`` beendet sind.

    True = kein Lauf (mehr), False = nach ``frist_s`` (Uhrzeit, ``time.monotonic``)
    lebt noch einer. Später gestartete Läufe zählen nicht — gewartet wird auf das, was
    beim Aufruf lief (oder auf die übergebenen ``pids``). Ein beendeter, noch nicht
    abgeholter Prozess (Zombie, leere Kommandozeile) gilt als fertig; eine
    wiedervergebene PID zählt nur, wenn sie das Muster trifft.
    """
    ziel = set(laufende(muster)) if pids is None else set(pids)
    ende = time.monotonic() + frist_s
    while True:
        if not ziel & set(laufende(muster)):
            return True
        rest = ende - time.monotonic()
        if rest <= 0:
            return False
        schlafen(min(takt_s, rest))


def warte_lauf_befehl(muster: str, frist_s: float) -> int:
    """Befehl ``to_spawn.py warte-lauf``: gibt die Treffer-PIDs aus und wartet auf sie.

    Exit 0 = kein Lauf (mehr), 1 = Frist abgelaufen (Lauf lebt noch), 2 = Fehler
    (ungültige Regex oder kein /proc, z. B. Windows) — Meldung auf stderr. Die
    Fehler werden nur hier gefangen, damit 1 nie einen Fehler bedeutet.
    """
    try:
        pids = laufende(muster)
    except re.error as exc:
        print(f"warte-lauf: ungültige Regex {muster!r}: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"warte-lauf: nicht unterstützt: {exc}", file=sys.stderr)
        return 2
    for pid in pids:
        print(pid)
    if warte_auf_lauf(muster, frist_s, pids=set(pids)):
        log.info("warte-lauf: kein Lauf (mehr) für %r", muster)
        return 0
    log.info("warte-lauf: Frist %s s abgelaufen, läuft noch: %r", frist_s, muster)
    return 1


def session_beenden(pid: int, protokoll: Path | None = None) -> bool:
    """Beendet die Session ``pid``, ohne darauf zu warten. False = gar nicht angestoßen.

    Der Aufrufer (Stop-Hook) ist selbst ein Kind der Session und darf nicht warten:
    Claude Code läuft erst nach dem Hook weiter. Ein abgelöster Nachläufer erledigt den
    Rest und überlebt das Sterben der Session.

    Linux: SIGTERM sofort, der Nachläufer schickt SIGKILL nach ``NACHLAUF_SEKUNDEN``.
    Windows kennt kein SIGTERM: der Nachläufer wartet, bis der Aufrufer fertig ist, und
    beendet dann den ganzen Baum (``taskkill /T /F`` — auch MCP-Server und Shells).

    ``protokoll``: Datei, an die der Nachläufer eine Ergebnis-Zeile anhängt (seine eigene
    Ausgabe sieht niemand). Ein gescheitertes ``taskkill`` steht dort als ``WARNUNG``.
    """
    if _WINDOWS and not _lebt_windows(pid):
        # Ohne diese Prüfung würde der Nachläufer eine inzwischen recycelte PID samt Baum beenden.
        log.warning("PID %d lebt nicht (mehr) — nichts zu beenden", pid)
        return False
    if not _WINDOWS:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as exc:
            log.warning("SIGTERM an PID %d fehlgeschlagen: %s", pid, exc)
            return False
    befehl = [sys.executable, str(Path(__file__).resolve()), "--nachlauf", str(pid), str(os.getpid())]
    if protokoll is not None:
        befehl += ["--protokoll", str(protokoll)]
    optionen: dict[str, Any] = ohne_fenster() if _WINDOWS else {"start_new_session": True}
    try:
        subprocess.Popen(
            befehl,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **optionen,
        )
    except OSError as exc:
        log.warning("Nachläufer für PID %d nicht gestartet: %s", pid, exc)
        # Linux: SIGTERM ist raus, die Session endet trotzdem. Windows: nichts passiert.
        return not _WINDOWS
    return True


def _lebt_windows(pid: int) -> bool:
    import ctypes

    kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    griff = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not griff:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel.GetExitCodeProcess(griff, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel.CloseHandle(griff)


def _protokolliere(protokoll: Path | None, zeile: str) -> None:
    """Hängt ``zeile`` mit Zeitstempel an ``protokoll`` — Fehler beim Schreiben sind kein Abbruch."""
    if protokoll is None:
        return
    try:
        protokoll.parent.mkdir(parents=True, exist_ok=True)
        with protokoll.open("a", encoding="utf-8") as datei:
            datei.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {zeile}\n")
    except OSError as exc:
        log.warning("Nachlauf-Protokoll %s nicht schreibbar: %s", protokoll, exc)


def _nachlauf(pid: int, aufrufer: int, frist: float = NACHLAUF_SEKUNDEN, protokoll: Path | None = None) -> int:
    """Notnagel im eigenen Prozess (siehe ``session_beenden``)."""
    ende = time.monotonic() + frist
    if _WINDOWS:
        while time.monotonic() < ende and _lebt_windows(aufrufer):
            time.sleep(0.2)
        erg = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False, **ohne_fenster()
        )
        if erg.returncode == 0:
            log.info("taskkill /T /F %d → Exit 0", pid)
            _protokolliere(protokoll, f"OK taskkill /T /F {pid} → Exit 0")
        else:
            meldung = (erg.stdout or b"").decode(errors="replace").strip() + (erg.stderr or b"").decode(
                errors="replace"
            ).strip()
            log.warning("taskkill /T /F %d → Exit %d: %s", pid, erg.returncode, meldung)
            _protokolliere(protokoll, f"WARNUNG taskkill /T /F {pid} → Exit {erg.returncode}: {meldung[:200]}")
        return 0
    while time.monotonic() < ende:
        if not lebt(pid):
            _protokolliere(protokoll, f"OK Session {pid} nach SIGTERM beendet")
            return 0
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError as exc:
        _protokolliere(protokoll, f"OK Session {pid} vor SIGKILL beendet ({exc})")
        return 0
    _protokolliere(protokoll, f"OK SIGKILL an Session {pid} nach {frist:.0f} s")
    return 0


# --- Prozesse nach Muster suchen (#251) ---------------------------------------------------
# Eine Tür für „welche laufenden Prozesse passen auf dieses Muster?“. Linux fragt weiter
# ``pgrep -af`` (Verhalten und Fehlerbilder wie vor #251), Windows liest die Kernel-
# Prozessliste ohne Prozess-Start (#154) — dort gibt es kein ``pgrep``.


class ProzesslisteFehler(RuntimeError):
    """Die laufenden Prozesse ließen sich nicht abfragen (Werkzeug fehlt, Zeitgrenze, Kernel-Fehler).

    Der Text nennt das Werkzeug („pgrep nicht nutzbar …“, „Windows-Prozessliste nicht
    nutzbar …“). Aufrufer bleiben fail-closed: kein Treffer heißt nie „Abfrage gescheitert“.
    """


def passende(muster: str, *, zeitgrenze: float = 30) -> list[tuple[int, str]]:
    """``(PID, Kommandozeile)`` aller laufenden Prozesse, deren Kommandozeile auf ``muster`` passt.

    ``muster`` ist ein Regex, der in Python und als ``pgrep``-ERE gleich gilt; gesucht wird
    irgendwo in der ganzen Kommandozeile (``re.search``). Nie dabei: der eigene Prozess,
    seine Vorfahren und die Abfrage selbst. Lässt sich die Liste nicht lesen ⇒
    :class:`ProzesslisteFehler` statt einer leeren Liste. Ein ungültiges ``muster`` wirft
    ``re.error`` (Programmierfehler, kein Laufzeitfall).

    Linux: ``pgrep -af`` (Exit 1 = kein Treffer). Windows: Kernel-Prozessliste, je Prozess
    die Kommandozeile. Ist sie unlesbar (fremdes Konto, erhöhte Rechte), entscheidet der
    Programmname laut Kernel: passt er, zählt der Prozess fail-closed als Treffer mit dem
    Programmnamen als Kommandozeile (#562) — ein Deploy unter fremdem Konto heißt nie „frei“.
    Passt auch der Name nicht, bleibt der Prozess draußen.
    """
    regex = re.compile(muster)
    if _WINDOWS:
        return _passende_windows(regex)
    return _passende_linux(muster, zeitgrenze)


def ist_windows() -> bool:
    """True, wenn Prozess-Auswertung im Windows-Modus läuft."""
    return _WINDOWS


def kommandozeile(pid: int) -> str:
    """Rohe Kommandozeile von ``pid``; nicht lesbar (weg, geschützt) = ``""``.

    Windows: Kernel-Kommandozeile (:func:`_kommandozeile_windows`).
    Linux: ``/proc/<pid>/cmdline`` (NUL durch Leerzeichen getrennt).
    """
    if _WINDOWS:
        try:
            return _kommandozeile_windows(pid)
        except OSError:
            return ""
    return _cmdline_linux(pid).strip()


def argv(pid: int) -> list[str]:
    """Argumente von ``pid`` als Liste; nicht lesbar (weg, geschützt) = ``[]``.

    Linux: ``/proc/<pid>/cmdline``. Windows: Kommandozeile nach Windows-Regeln zerlegt
    (``CommandLineToArgvW``), damit Aufrufer wie unter Linux nur Programm und erste
    Argumente prüfen können.
    """
    if _WINDOWS:
        try:
            return _zerlege_windows(_kommandozeile_windows(pid))
        except OSError:
            return []
    try:
        roh = _proc(pid, "cmdline")
    except OSError:
        return []
    return [teil.decode("utf-8", "replace") for teil in roh.split(b"\0") if teil]


def _passende_linux(muster: str, zeitgrenze: float) -> list[tuple[int, str]]:
    try:
        fertig = subprocess.run(
            ["pgrep", "-af", muster],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=zeitgrenze,
            **fensterlos(),
        )
    except subprocess.TimeoutExpired:
        raise ProzesslisteFehler(f"pgrep nicht nutzbar (Zeitgrenze {zeitgrenze:g} s überschritten)") from None
    except OSError as fehler:
        # Fester Kennsatz „No such file“: der Systemtext kann übersetzt sein.
        raise ProzesslisteFehler(f"pgrep nicht nutzbar (No such file — {fehler})") from None
    if fertig.returncode != 0:
        # Exit 1 = kein Treffer; ein „No such file“ im Fehlertext ist eine Störung (Regel vor #251).
        if "No such file" in fertig.stderr:
            raise ProzesslisteFehler(f"pgrep nicht nutzbar ({fertig.stderr.strip()[:300]})")
        return []
    eigene = {os.getpid()}
    vorfahr = _ppid_linux(os.getpid())
    while vorfahr is not None and vorfahr > 0 and vorfahr not in eigene:
        eigene.add(vorfahr)
        vorfahr = _ppid_linux(vorfahr)
    treffer = []
    for zeile in fertig.stdout.splitlines():
        pid, _, kommandozeile = zeile.partition(" ")
        if pid.isdigit() and int(pid) not in eigene:
            treffer.append((int(pid), kommandozeile))
    return treffer


def _passende_windows(regex: re.Pattern[str]) -> list[tuple[int, str]]:
    try:
        liste = _momentaufnahme_windows()
    except OSError as fehler:
        raise ProzesslisteFehler(f"Windows-Prozessliste nicht nutzbar ({fehler})") from None
    eigene = _eigene_kette_windows(liste)
    namen: dict[int, str] | None = None  # erst holen, wenn eine Kommandozeile unlesbar ist
    treffer = []
    for pid in liste:
        if pid <= 4 or pid in eigene:  # 0 = Leerlauf, 4 = System: ohne Kommandozeile
            continue
        kommandozeile = _kommandozeile_windows(pid)
        if not kommandozeile:
            # ponytail: nur der Programmname — ein Skript-Deploy (bash.exe …) unter fremdem
            # Konto bleibt unsichtbar; Upgrade: Kommandozeile mit erhöhten Rechten lesen.
            if namen is None:
                try:
                    namen = _programmnamen_windows()
                except OSError as fehler:
                    raise ProzesslisteFehler(f"Windows-Prozessliste nicht nutzbar ({fehler})") from None
            kommandozeile = namen.get(pid, "")
            if kommandozeile and regex.search(kommandozeile):
                log.info("Kommandozeile von PID %s unlesbar, Programmname %s passt: Treffer", pid, kommandozeile)
                treffer.append((pid, kommandozeile))
            continue
        if regex.search(kommandozeile):
            treffer.append((pid, kommandozeile))
    return treffer


def _eigene_kette_windows(liste: dict[int, tuple[int, int]]) -> set[int]:
    """Eigene PID und Vorfahren aus einer Momentaufnahme.

    Windows vergibt PIDs neu: ein „Eltern“prozess, der jünger ist als das Kind, ist ein
    Fremder mit wiederverwendeter PID — dort endet die Kette.
    """
    pid = os.getpid()
    kette = {pid}
    while pid in liste:
        eltern, start = liste[pid]
        if eltern <= 4 or eltern in kette or eltern not in liste:
            break
        eltern_start = liste[eltern][1]
        if start and eltern_start and eltern_start > start:
            break
        kette.add(eltern)
        pid = eltern
    return kette


@functools.cache
def _shell32() -> tuple[Any, Any]:
    """(shell32, kernel32) mit Signaturen für ``CommandLineToArgvW``/``LocalFree``."""
    shell = ctypes.WinDLL("shell32")  # type: ignore[attr-defined]
    kernel = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    shell.CommandLineToArgvW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    return shell, kernel


def _zerlege_windows(kommandozeile: str) -> list[str]:
    """Windows-Kommandozeile → Argumente (Regeln der C-Laufzeit); leer bleibt leer."""
    if not kommandozeile.strip():
        return []  # CommandLineToArgvW("") liefert sonst den Pfad des eigenen Programms
    shell, kernel = _shell32()
    anzahl = ctypes.c_int(0)
    feld = shell.CommandLineToArgvW(kommandozeile, ctypes.byref(anzahl))
    if not feld:
        return kommandozeile.split()
    try:
        return [feld[i] for i in range(anzahl.value)]
    finally:
        kernel.LocalFree(ctypes.cast(feld, ctypes.c_void_p))


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--nachlauf":
        _ziel = Path(sys.argv[5]) if len(sys.argv) >= 6 and sys.argv[4] == "--protokoll" else None
        sys.exit(_nachlauf(int(sys.argv[2]), int(sys.argv[3]), protokoll=_ziel))
    sys.exit(2)
