"""Werkzeug-Schnittstelle (#660): Bau-Sessions wahlweise mit ``claude`` oder ``agy``.

Einzige Stelle für die Wahl des Werkzeugs (Konfig-Feld ``runner`` in ``.to-spawn/config.json``,
Standard ``claude``), die Modell-Auflösung je Werkzeug, den Startbefehl sowie die Erkennung,
ob eine Session im Prozessbaum bzw. tmux-Pane läuft oder still ist.

Aufrufer: Starter (``skripte/bau.py``), Prozess- und Speicher-Prüfung
(``skripte/sessions_stand.py``, ``to_spawn/speicher.py``) sowie Aufsicht
(``to_spawn/aufpasser.py``, ``to_spawn/respawn.py``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import ntpath
import os
import posixpath
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePath, PureWindowsPath
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from . import bau_log, config, prozessbaum, starter

log = logging.getLogger("to_spawn.werkzeug")
_WINDOWS = sys.platform == "win32"

#: Standard-Werkzeug, wenn ``runner`` fehlt, leer oder unbekannt ist.
STANDARD_RUNNER = "claude"
#: Unterstützte Werkzeuge für Bau-Sessions.
WERKZEUGE: tuple[str, ...] = ("claude", "agy")
#: Vorgabe-Modell für ``agy``, wenn nur ``runner: "agy"`` umgeschaltet wird.
AGY_STANDARD_MODELL = "gemini-4-neon-high"
#: Unterstützte ``agy``-Modelle für Setup-Wizard und Bau-Sessions (#660).
AGY_MODELLE: tuple[tuple[str, str], ...] = (
    ("gemini-4-neon-high", "Gemini 4 Neon (High)"),
    ("gemini-4-neon-xhigh", "Gemini 4 Neon (XHigh)"),
    ("gemini-4-neon-medium", "Gemini 4 Neon (Medium)"),
    ("gemini-4-neon-low", "Gemini 4 Neon (Low)"),
)
#: Zuordnung Effort-Stufe → ``agy``-Modellname (#845; ``agy`` kodiert Effort im Modellnamen).
AGY_EFFORT_MODELLE: dict[str, str] = {
    "low": "gemini-4-neon-low",
    "medium": "gemini-4-neon-medium",
    "high": "gemini-4-neon-high",
    "xhigh": "gemini-4-neon-xhigh",
    "max": "gemini-4-neon-xhigh",
}
#: Relativer Datenordner von Antigravity CLI unterhalb des Heimordners (#660).
AGY_DATEN_REL = Path(".gemini") / "antigravity-cli"
#: Relativer Konfigurationsordner von Antigravity CLI unterhalb des Heimordners (#1001).
AGY_CONFIG_DIR_REL = Path(".gemini") / "config"
#: Globale MCP-Konfiguration von Antigravity CLI unterhalb des Heimordners (#1001).
AGY_MCP_CONFIG_REL = AGY_CONFIG_DIR_REL / "mcp_config.json"
#: Älterer Pfad der globalen MCP-Konfiguration (Fallback-Lesequelle, #1001).
AGY_MCP_LEGACY_REL = Path(".gemini") / "antigravity" / "mcp_config.json"
#: Marker-Datei eines verwalteten temporären ``agy``-Session-Heimordners (#1001).
AGY_SESSION_HEIM_MARKER = ".to-spawn-agy-home.json"
#: Präfix eines temporären ``agy``-Session-Heimordners (#1001).
AGY_SESSION_HEIM_PRAEFIX = "agy-home-"
#: Größte akzeptierte Marker-Datei eines ``agy``-Session-Heimordners (#1001).
_AGY_SESSION_MARKER_MAX = 4096
#: Nutzer-Ordner, die per Symlink/Junction in das isolierte ``agy``-Session-Heim weitergereicht werden (#1001).
_AGY_SESSION_WEITER_ORDNER: tuple[str, ...] = (".ssh", ".config", ".local", ".claude")
#: Nutzer-Dateien, die ins isolierte ``agy``-Session-Heim weitergereicht werden (#1001).
_AGY_SESSION_WEITER_DATEIEN: tuple[str, ...] = (".gitconfig", ".git-credentials")
#: Ausdrücklicher Staffel-Übergabe-Marker im Handoff (wie ``staffel_stop.py``).
_AGY_STAFFEL_MARKER = re.compile(r"^\s*\**\s*staffel\s*\**\s*:\s*\**\s*weiter", re.IGNORECASE | re.MULTILINE)
_NANO_ZEIT = re.compile(r"(\.\d{6})\d+")

#: Normalisierte Programmnamen (ohne Endung/Pfad) laufender Session-Prozesse.
SESSION_PROZESSNAMEN: frozenset[str] = frozenset({"claude", "agy"})
#: Prozessnamen für ``sessions_stand.py`` (Windows + Linux, inkl. npm-Node-Hülle).
SESSION_NAMEN_ALLE: frozenset[str] = frozenset({"claude.exe", "node.exe", "claude", "node", "agy.exe", "agy"})

#: Pane-Marker, die eine arbeitende Session anzeigen (Claude Code und agy).
ARBEITS_MARKER: tuple[str, ...] = (
    "esc to interrupt",
    "background agent",
    "usage limit",
    "limit reset",
)
#: Pane-Marker, die eine offene Rückfrage anzeigen.
RUECKFRAGE_MARKER: tuple[str, ...] = (
    "Do you want to proceed?",
    "Do you want to",
    "Yes, and don't ask again",
    "(y/n)",
    "Trust",
    "Esc to cancel",
)
#: Aktive Spinner-Zeile einer laufenden Session (Claude Code und CLI-Spinner).
_SPINNER_ZEILE = re.compile(r"^\s*[✻✶✳✢✽⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]\s+\S", re.MULTILINE)

SessionZustand = Literal["aus", "arbeitet", "rueckfrage", "still"]


def runner_von(konfig: Mapping[str, Any] | None) -> str:
    """Werkzeug aus ``konfig["runner"]`` (``claude`` oder ``agy``); Vorgabe ``claude``.

    Fehlende, leere oder unbekannte Werte fallen mit Warnung (bei unbekanntem Wert)
    auf ``claude`` zurück — wie alle Konfig-Leser in ``to_spawn.config``.
    """
    if not isinstance(konfig, Mapping):
        return STANDARD_RUNNER
    roh = konfig.get("runner")
    if roh is None:
        return STANDARD_RUNNER
    if not isinstance(roh, str):
        log.warning("Konfig-Wert runner=%r ist kein Text — nehme %s.", roh, STANDARD_RUNNER)
        return STANDARD_RUNNER
    wert = roh.strip().lower()
    if not wert:
        return STANDARD_RUNNER
    if wert in WERKZEUGE:
        return wert
    log.warning(
        "Unbekannter runner %r in der Konfig (erlaubt: %s) — nehme %s.",
        roh,
        ", ".join(WERKZEUGE),
        STANDARD_RUNNER,
    )
    return STANDARD_RUNNER


def agy_modell_fuer_effort(effort: str | None) -> str | None:
    """Übersetzt eine Effort-Stufe (``low``…``max``) in den ``agy``-Modellnamen (#845)."""
    if not isinstance(effort, str):
        return None
    stufe = effort.strip().lower()
    if not stufe:
        return None
    modell = AGY_EFFORT_MODELLE.get(stufe)
    if modell is None:
        log.warning("Unbekannter Effort %r für agy — nehme %s.", effort, AGY_STANDARD_MODELL)
        return AGY_STANDARD_MODELL
    return modell


def modell_fuer(
    runner: str,
    konfig: Mapping[str, Any] | None = None,
    *,
    cli_modell: str | None = None,
    default_modell: str | None = None,
    effort: str | None = None,
) -> str | None:
    """Modell für ``runner`` auflösen: ``--model`` > Konfig ``modelle.ticket`` > Effort (``agy``) > Vorgabe.

    Bei ``runner == "agy"`` reicht das Umschalten von ``runner`` allein: ein aus den
    Vorgaben geerbtes Claude-Modell (``claude-*``) zählt nicht als ausdrückliche
    Modellwahl — dann wird ``effort`` in ``gemini-4-neon-<effort>`` übersetzt (#845),
    ohne ``effort`` gilt :data:`AGY_STANDARD_MODELL`. Ein ausdrückliches ``--model``
    oder ein Nicht-Claude-Modell in ``config.modelle.ticket`` gewinnt immer.
    """
    if cli_modell and cli_modell.strip():
        return cli_modell.strip()
    modelle = konfig.get("modelle") if isinstance(konfig, Mapping) else None
    konfig_modell = (str(modelle.get("ticket") or "").strip() if isinstance(modelle, Mapping) else "") or None
    if runner == "agy":
        if konfig_modell and not konfig_modell.startswith("claude-"):
            return konfig_modell
        return agy_modell_fuer_effort(effort) or AGY_STANDARD_MODELL
    return konfig_modell or default_modell


def startbefehl(
    runner: str,
    *,
    programm: str | None = None,
    modell: str | None = None,
    prompt: str | None = None,
    interaktiv: bool = True,
    effort: str | None = None,
    settings_pfad: Path | str | None = None,
    mcp_pfad: Path | str | None = None,
    agy_settings_pfad: Path | str | None = None,
    chrome: bool = False,
    probesitz: bool = False,
    probesitz_rechte: Sequence[str] = (),
    remote_control: str | None = None,
    resume: str | None = None,
    session_id: str | None = None,
) -> list[str]:
    """Startbefehl (argv-Liste) für ``claude`` oder ``agy`` bauen.

    Für ``claude`` entspricht der Aufbau exakt der bisherigen ``bau.py``-Startzeile.
    Für ``agy`` werden nur agy-Schalter gesetzt: interaktiv ``-i <prompt>``, im
    Print-/Probesitz-Modus ``-p <prompt> --output-format json``, jeweils mit ``--model``,
    optionalem ``--settings <agy_settings_pfad>`` (#1001) und
    ``--dangerously-skip-permissions`` (ohne Claude-spezifische Flags wie
    ``--mcp-config``, ``--no-chrome`` oder ``--session-id``).
    """
    if runner not in WERKZEUGE:
        raise ValueError(f"Unbekanntes Werkzeug: {runner!r} (erlaubt: {', '.join(WERKZEUGE)})")
    bin_pfad = programm or starter.finde(runner)
    druck = probesitz or not interaktiv

    if runner == "claude":
        cmd = [bin_pfad]
        if druck:
            cmd.append("-p")
            if probesitz_rechte:
                cmd += ["--allowedTools", *probesitz_rechte]
        if settings_pfad:
            cmd += ["--settings", str(settings_pfad)]
        if mcp_pfad:
            cmd += ["--mcp-config", str(mcp_pfad), "--strict-mcp-config"]
        if not chrome:
            cmd.append("--no-chrome")
        if modell:
            cmd += ["--model", modell]
        if effort:
            cmd += ["--effort", effort]
        if remote_control:
            cmd += ["--remote-control", remote_control]
        if resume:
            cmd += ["--resume", resume]
        elif session_id:
            cmd += ["--session-id", session_id]
        if prompt is not None:
            cmd.append(prompt)
        return cmd

    eff_modell = modell or agy_modell_fuer_effort(effort)
    cmd = [bin_pfad]
    if prompt is not None:
        cmd += ["-p" if druck else "-i", prompt]
    if eff_modell:
        cmd += ["--model", eff_modell]
    if agy_settings_pfad:
        cmd += ["--settings", str(agy_settings_pfad)]
    cmd.append("--dangerously-skip-permissions")
    if druck:
        cmd += ["--output-format", "json"]
    elif remote_control:
        cmd.append("--remote-control")
    if resume:
        cmd += ["--resume", resume]
    return cmd


def _programm_index(cmd: Sequence[str], runner: str) -> int:
    """Index des Werkzeug-Programms in ``cmd`` (auch hinter einem Sandbox-Präfix)."""
    for i, teil in enumerate(cmd):
        if prozessbaum.programm_name(teil) == runner:
            return i
    return 0


def prompt_setzen(
    cmd: list[str],
    runner: str,
    prompt: str,
    *,
    hat_prompt: bool,
    interaktiv: bool = True,
) -> list[str]:
    """Prompt in einem bestehenden Startbefehl ersetzen oder (nach ``--ohne-prompt``) einfügen."""
    if runner not in WERKZEUGE:
        raise ValueError(f"Unbekanntes Werkzeug: {runner!r} (erlaubt: {', '.join(WERKZEUGE)})")
    if runner == "claude":
        if hat_prompt:
            cmd[-1] = prompt
        else:
            cmd.append(prompt)
        return cmd
    for flag in ("-i", "--prompt-interactive", "-p", "--print", "--prompt"):
        if flag in cmd[:-1]:
            i = cmd.index(flag)
            cmd[i + 1] = prompt
            return cmd
    pos = _programm_index(cmd, runner) + 1
    cmd[pos:pos] = ["-i" if interaktiv else "-p", prompt]
    return cmd


def ist_session_programm(arg: str, *, windows: bool = _WINDOWS) -> bool:
    """Gehört ``arg`` (``argv[0]`` oder Pfad) zu einer unterstützten Bau-Session (``claude``/``agy``)?"""
    if not arg:
        return False
    return prozessbaum.programm_name(arg, windows=windows) in SESSION_PROZESSNAMEN


def _ist_agy_kopf(kopf: prozessbaum.BefehlsKopf, *, windows: bool = _WINDOWS) -> bool:
    """Erkennt ``agy`` anhand des Ausführungs-Kopfs (ohne Prompt- oder Daten-Argumente)."""
    if not kopf.programm or kopf.ist_shell_wrapper:
        return False
    if kopf.programm == "agy":
        return True
    if not kopf.skript:
        return False
    pfad_art = PureWindowsPath if windows else Path
    pfad = pfad_art(kopf.skript)
    name = pfad.name.lower() if windows else pfad.name
    if name in prozessbaum.NIE_SESSION:
        return False
    if prozessbaum.programm_name(kopf.skript, windows=windows) == "agy" or name in (
        "agy",
        "agy.exe",
        "agy.cmd",
        "agy.bat",
        "agy.py",
    ):
        return True
    teile = tuple(p.lower() for p in pfad.parts) if windows else pfad.parts
    return "antigravity-cli" in teile


def ist_session_zeile(zeile: str, *, windows: bool = _WINDOWS) -> bool:
    """Ist diese Kommandozeile eine laufende ``claude``- oder ``agy``-Session (kein Wrapper/Launcher)?"""
    kopf = prozessbaum.befehlskopf(zeile, windows=windows)
    return prozessbaum.ist_claude_kopf(kopf, windows=windows) or _ist_agy_kopf(kopf, windows=windows)


def ist_session_pid(pid: int) -> bool:
    """Ist ``pid`` ein laufender ``claude``- oder ``agy``-Session-Prozess?

    Prüft zuerst :func:`prozessbaum.ist_claude` (bewahrt alle Claude-Regeln inkl. npm-Node-Hülle
    und bestehende Test-Nähte) und erkennt zusätzlich ``agy`` über den Ausführungs-Kopf.
    Unter Windows wird primär die rohe Kernel-Kommandozeile (:func:`prozessbaum.kommandozeile`)
    wie in :func:`ist_session_zeile` ausgewertet; fehlt sie, folgt der Rückfall auf
    :func:`prozessbaum.argv`.
    """
    if prozessbaum.ist_claude(pid):
        return True
    ist_win = prozessbaum.ist_windows()
    if ist_win:
        zeile = prozessbaum.kommandozeile(pid)
        if zeile:
            kopf = prozessbaum.befehlskopf(zeile, windows=True)
            return prozessbaum.ist_claude_kopf(kopf, windows=True) or _ist_agy_kopf(kopf, windows=True)
    argv = prozessbaum.argv(pid)
    if not argv:
        return False
    kopf = prozessbaum.befehlskopf_aus_argv(argv, windows=ist_win)
    return (
        ist_session_programm(argv[0], windows=ist_win)
        or prozessbaum.ist_claude_kopf(kopf, windows=ist_win)
        or _ist_agy_kopf(kopf, windows=ist_win)
    )


def session_laeuft(pane_pid: int) -> bool:
    """Läuft im Prozessbaum unter ``pane_pid`` eine ``claude``- oder ``agy``-Session?"""
    return any(ist_session_pid(pid) for pid in prozessbaum.baum(pane_pid))


def session_zustand(
    pane_text: str,
    *,
    status: str | None = None,
    laeuft: bool = True,
) -> SessionZustand:
    """Zustand einer Session aus Prozess-Existenz, optionalem JSON-Status und Pane-Text.

    Rückgabe: ``aus`` (kein Session-Prozess), ``rueckfrage`` (offener Bestätigungsdialog),
    ``arbeitet`` (Status ``busy`` oder Arbeits-/Spinner-Marker im Pane), sonst ``still``.
    """
    if not laeuft:
        return "aus"
    if any(marker in pane_text for marker in RUECKFRAGE_MARKER):
        return "rueckfrage"
    if status == "busy":
        return "arbeitet"
    if any(marker in pane_text for marker in ARBEITS_MARKER) or _SPINNER_ZEILE.search(pane_text):
        return "arbeitet"
    return "still"


# --- agy-Kontext-Auswertung & Staffel-Übergabe (#660) -----------------------


def agy_daten_ordner(heim: Path | None = None) -> Path:
    """Antigravity-Datenordner unter ``~/.gemini/antigravity-cli`` (#660)."""
    basis = heim if heim is not None else config.heim_ordner()
    return basis / AGY_DATEN_REL


def agy_globale_mcp_server(heim: Path | None = None) -> dict[str, dict[str, Any]]:
    """Globale ``agy``-MCP-Server aus ``~/.gemini/config/mcp_config.json`` (+ Legacy-Fallback, #1001)."""
    basis = heim if heim is not None else config.heim_ordner()
    server: dict[str, dict[str, Any]] = {}
    for rel in (AGY_MCP_CONFIG_REL, AGY_MCP_LEGACY_REL):
        pfad = basis / rel
        if not pfad.is_file():
            continue
        try:
            roh = json.loads(pfad.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as fehler:
            log.warning("Globale agy-MCP-Konfig unlesbar (%s): %s", pfad, fehler)
            continue
        if not isinstance(roh, dict):
            continue
        eintraege = roh.get("mcpServers")
        if not isinstance(eintraege, dict):
            continue
        for name, definition in eintraege.items():
            if isinstance(definition, dict):
                server.setdefault(str(name), dict(definition))
    return server


@dataclass(frozen=True)
class AgySessionKontext:
    """Temporärer, isolierter Heim-Kontext für eine ``agy``-Bau-Session (#1001)."""

    session_heim: Path
    echtes_heim: Path
    mcp_config_pfad: Path
    umgebung: dict[str, str]


def agy_mcp_konfig_inhalt(
    erlaubte_server: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Gefilterte ``mcp_config.json`` für ein isoliertes ``agy``-Session-Heim (#1001).

    Trägt ausschließlich die fürs Ticket erlaubten MCP-Server ein (leer ``{"mcpServers": {}}``
    ohne Auswahl). Fremde globale MCP-Server werden bewusst gar nicht erst aufgenommen,
    weil ``agy`` auch Einträge mit ``"disabled": True`` beim Start als Kindprozess spawnt.
    """
    server: dict[str, dict[str, Any]] = {}
    for name, definition in erlaubte_server.items():
        server[str(name)] = {k: v for k, v in definition.items() if k != "disabled"}
    return {"mcpServers": server}


def agy_session_settings(
    erlaubte_server: Mapping[str, Mapping[str, Any]],
    *,
    globale_server: Mapping[str, Mapping[str, Any]] | None = None,
    heim: Path | None = None,
) -> dict[str, Any]:
    """Session-``--settings``-Inhalt für ``agy`` als zweite Verteidigungslinie (#1001).

    Sperrt Werkzeug-Aufrufe fremder MCP-Server zur Laufzeit zusätzlich zur Prozess-Isolation
    über das Session-Heim. Gibt ``{}`` zurück, wenn keine fremden globalen Server vorliegen.
    """
    globale = globale_server if globale_server is not None else agy_globale_mcp_server(heim=heim)
    ausgeschlossen = sorted(str(name) for name in globale if name not in erlaubte_server)
    if not ausgeschlossen:
        return {}
    if not erlaubte_server:
        return {"permissions": {"deny": ["mcp(*)"]}}
    return {"permissions": {"deny": [f"mcp({name}/*)" for name in ausgeschlossen]}}


def _ist_junction(pfad: Path) -> bool:
    """Erkennt Windows-Ordner-Junctions/Reparse-Points ohne ihnen zu folgen (#1001)."""
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(pfad):
                return True
        except OSError:
            return False
    if os.name != "nt":
        return False
    try:
        info = os.lstat(pfad)
    except OSError:
        return False
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    attrs = getattr(info, "st_file_attributes", 0)
    return bool(attrs & reparse) and not stat.S_ISLNK(info.st_mode)


def _ordner_verlinken(quelle: Path, ziel: Path, *, windows: bool = _WINDOWS) -> bool:
    """Verlinkt den Ordner ``ziel`` → ``quelle`` (POSIX: Symlink, Windows: Junction mit Symlink-Rückfall)."""
    echt_quelle = quelle.resolve()
    if windows:
        try:
            import _winapi  # type: ignore[import-not-found]

            create_junction = getattr(_winapi, "CreateJunction", None)
            if create_junction is not None:
                create_junction(str(echt_quelle), str(ziel))
                return True
        except (ImportError, OSError) as fehler:
            log.debug("Windows-Junction %s -> %s nicht möglich (%s), versuche Symlink.", ziel, echt_quelle, fehler)
    try:
        os.symlink(echt_quelle, ziel, target_is_directory=True)
        return True
    except OSError as fehler:
        log.warning("Ordner-Link %s -> %s fehlgeschlagen: %s", ziel, echt_quelle, fehler)
        return False


def _datei_verlinken_oder_kopieren(quelle: Path, ziel: Path, *, windows: bool = _WINDOWS) -> bool:
    """Reicht eine kleine Konfigurationsdatei weiter (POSIX: Symlink, Windows: Symlink oder Kopie)."""
    echt_quelle = quelle.resolve()
    try:
        os.symlink(echt_quelle, ziel)
        return True
    except OSError as fehler:
        if not windows:
            log.warning("Datei-Link %s -> %s fehlgeschlagen: %s", ziel, echt_quelle, fehler)
            return False
    try:
        shutil.copy2(echt_quelle, ziel)
        return True
    except OSError as fehler:
        log.warning("Datei-Kopie %s -> %s fehlgeschlagen: %s", ziel, echt_quelle, fehler)
        return False


def _schreibe_json_atomar(ziel: Path, inhalt: Mapping[str, Any]) -> None:
    """Schreibt JSON atomar per Nachbardatei + ``os.replace``."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(inhalt, ensure_ascii=False, indent=2) + "\n"
    tmp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=ziel.parent,
            prefix=f".{ziel.name}.",
            suffix=".tmp",
            delete=False,
        ) as strom:
            strom.write(text)
            tmp_name = strom.name
        os.replace(tmp_name, ziel)
    except OSError:
        if tmp_name is not None:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass
        raise


def agy_session_umgebung(
    session_heim: Path | PurePath | str,
    echtes_heim: Path | PurePath | str,
    *,
    basis_env: Mapping[str, str] | None = None,
    plattform: str | None = None,
    gitconfig_da: bool | None = None,
) -> dict[str, str]:
    """Umgebungs-Überschreibungen für eine isolierte ``agy``-Session (Linux + Windows, #1001).

    Lenkt ``HOME`` (und unter Windows ``USERPROFILE``/``HOME``/``HOMEDRIVE``/``HOMEPATH``) auf
    ``session_heim`` um, damit ``agy`` beim Laden von ``~/.gemini/config/mcp_config.json``
    nur die ticket-gefilterte Datei sieht. Gleichzeitig bleiben ``git``, ``gh`` und
    XDG-/AppData-Pfade über ``GIT_CONFIG_GLOBAL``, ``GH_CONFIG_DIR``, ``XDG_CONFIG_HOME`` und
    ``XDG_DATA_HOME`` auf dem echten Heimordner erhalten, ohne bereits gesetzte Variablen zu
    überschreiben.
    """
    ist_win = (plattform if plattform is not None else sys.platform) == "win32"
    env_basis = os.environ if basis_env is None else basis_env
    join = ntpath.join if ist_win else posixpath.join
    session_str = os.fspath(session_heim)
    echt_str = os.fspath(echtes_heim)

    if gitconfig_da is None:
        gitconfig_da = isinstance(echtes_heim, Path) and (echtes_heim / ".gitconfig").is_file()

    neu: dict[str, str] = {}
    if ist_win:
        neu["USERPROFILE"] = session_str
        neu["HOME"] = session_str
        laufwerk, pfad_teil = ntpath.splitdrive(session_str)
        if laufwerk and pfad_teil:
            neu["HOMEDRIVE"] = laufwerk
            neu["HOMEPATH"] = pfad_teil
        appdata = (env_basis.get("APPDATA") or "").strip()
        if not appdata:
            appdata = join(echt_str, "AppData", "Roaming")
            neu["APPDATA"] = appdata
        if not (env_basis.get("LOCALAPPDATA") or "").strip():
            neu["LOCALAPPDATA"] = join(echt_str, "AppData", "Local")
        if not (env_basis.get("GH_CONFIG_DIR") or "").strip():
            xdg_cfg_basis = (env_basis.get("XDG_CONFIG_HOME") or "").strip()
            neu["GH_CONFIG_DIR"] = join(xdg_cfg_basis, "gh") if xdg_cfg_basis else join(appdata, "GitHub CLI")
    else:
        neu["HOME"] = session_str
        if not (env_basis.get("GH_CONFIG_DIR") or "").strip():
            xdg_cfg_basis = (env_basis.get("XDG_CONFIG_HOME") or "").strip() or join(echt_str, ".config")
            neu["GH_CONFIG_DIR"] = join(xdg_cfg_basis, "gh")
        if not (env_basis.get("XDG_CACHE_HOME") or "").strip():
            neu["XDG_CACHE_HOME"] = join(echt_str, ".cache")
        if not (env_basis.get("XDG_STATE_HOME") or "").strip():
            neu["XDG_STATE_HOME"] = join(echt_str, ".local", "state")

    if gitconfig_da and not (env_basis.get("GIT_CONFIG_GLOBAL") or "").strip():
        neu["GIT_CONFIG_GLOBAL"] = join(echt_str, ".gitconfig")
    if not (env_basis.get("XDG_CONFIG_HOME") or "").strip():
        neu["XDG_CONFIG_HOME"] = join(echt_str, ".config")
    if not (env_basis.get("XDG_DATA_HOME") or "").strip():
        neu["XDG_DATA_HOME"] = join(echt_str, ".local", "share")
    return neu


def _sicher_verlinkbar(quelle: Path, session_heim: Path) -> bool:
    """Verhindert Link-Schleifen, falls ``session_heim`` innerhalb von ``quelle`` liegt."""
    try:
        return not session_heim.resolve().is_relative_to(quelle.resolve())
    except OSError:
        return False


def agy_session_heim_marker_lesen(ordner: Path) -> tuple[dict[str, Any], tuple[int, int]]:
    """Liest und prüft den gebundenen Marker eines ``agy``-Session-Heims (#1001).

    Wirft ``ValueError`` (ungültiger/fehlender Marker oder Symlink/Junction) bzw. ``OSError``.
    """
    uid = os.getuid() if hasattr(os, "getuid") else None
    info = os.lstat(ordner)
    if stat.S_ISLNK(info.st_mode) or _ist_junction(ordner) or not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"agy-Session-Heim {ordner} ist kein echter Ordner (Symlink/Junction)")
    if uid is not None and info.st_uid != uid:
        raise ValueError(f"agy-Session-Heim {ordner} hat fremden Besitzer")
    marker = ordner / AGY_SESSION_HEIM_MARKER
    try:
        m_vor = os.lstat(marker)
    except FileNotFoundError:
        raise ValueError(f"Marker {AGY_SESSION_HEIM_MARKER} fehlt in {ordner}") from None
    if stat.S_ISLNK(m_vor.st_mode) or not stat.S_ISREG(m_vor.st_mode):
        raise ValueError(f"Marker in {ordner} ist keine reguläre Datei")
    if uid is not None and m_vor.st_uid != uid:
        raise ValueError(f"Marker in {ordner} hat fremden Besitzer")
    fd = os.open(marker, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as datei:
        m = os.fstat(datei.fileno())
        if not stat.S_ISREG(m.st_mode) or (uid is not None and m.st_uid != uid):
            raise ValueError(f"Marker in {ordner} ist keine eigene reguläre Datei")
        if m.st_dev != m_vor.st_dev or m.st_ino != m_vor.st_ino or m.st_nlink != 1:
            raise ValueError(f"Marker in {ordner} verändert oder mehrfach verlinkt")
        roh = datei.read(_AGY_SESSION_MARKER_MAX + 1)
    if len(roh) > _AGY_SESSION_MARKER_MAX:
        raise ValueError(f"Marker in {ordner} zu groß")
    try:
        daten = json.loads(roh)
    except ValueError:
        raise ValueError(f"Marker in {ordner} enthält kein gültiges JSON") from None
    eintraege = daten if isinstance(daten, dict) else {}
    ordner_name = eintraege.get("ordner")
    dev = eintraege.get("dev")
    ino = eintraege.get("ino")
    pid = eintraege.get("pid")
    if (
        not isinstance(ordner_name, str)
        or ordner_name != ordner.name
        or isinstance(dev, bool)
        or not isinstance(dev, int)
        or isinstance(ino, bool)
        or not isinstance(ino, int)
        or dev != info.st_dev
        or ino != info.st_ino
        or isinstance(pid, bool)
        or not isinstance(pid, int)
        or pid <= 0
    ):
        raise ValueError(f"Marker in {ordner} passt nicht zu diesem Session-Heim")
    return eintraege, (info.st_dev, info.st_ino)


def _baum_ohne_links_entfernen(pfad: Path) -> None:
    """Entfernt ``pfad`` rekursiv; Symlinks und Windows-Junctions werden nur gelöst, NIE betreten (#1001)."""
    with os.scandir(pfad) as eintraege:
        for eintrag in eintraege:
            kind = Path(eintrag.path)
            if eintrag.is_symlink():
                os.unlink(kind)
            elif _ist_junction(kind):
                os.rmdir(kind)
            elif eintrag.is_dir(follow_symlinks=False):
                _baum_ohne_links_entfernen(kind)
            else:
                try:
                    os.unlink(kind)
                except PermissionError:
                    os.chmod(kind, stat.S_IWRITE | stat.S_IREAD)
                    os.unlink(kind)
    try:
        os.rmdir(pfad)
    except PermissionError:
        os.chmod(pfad, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
        os.rmdir(pfad)


def agy_session_heim_entfernen(
    session_heim: Path,
    *,
    erwartet: tuple[int, int] | None = None,
) -> bool:
    """Entfernt ein markiertes ``agy``-Session-Heim sicher ohne jemals Link-Ziele zu berühren (#1001).

    Gibt ``False`` zurück, wenn der Ordner bereits fehlt; wirft ``ValueError`` bei fehlendem
    oder ungültigem Marker und ``OSError`` bei TOCTOU-Abweichung oder Löschfehler.
    """
    if not os.path.lexists(session_heim):
        return False
    _, ordner_id = agy_session_heim_marker_lesen(session_heim)
    if erwartet is not None and ordner_id != erwartet:
        raise OSError(f"agy-Session-Heim {session_heim} wurde während der Prüfung ersetzt")
    _baum_ohne_links_entfernen(session_heim)
    return True


def agy_session_heim_anlegen(
    basis: Path,
    erlaubte_server: Mapping[str, Mapping[str, Any]],
    *,
    echtes_heim: Path | None = None,
    ticket: str | int | None = None,
    basis_env: Mapping[str, str] | None = None,
    plattform: str | None = None,
) -> AgySessionKontext:
    """Legt einen isolierten ``agy``-Session-Heimordner mit gefilterter ``mcp_config.json`` an (#1001).

    Aufbau:
    - ``<session_heim>/.gemini/antigravity-cli`` → Link/Junction auf den echten Datenordner
      (bewahrt Login, ``trustedWorkspaces``, Datenbank und Transkripte).
    - ``<session_heim>/.gemini/config/mcp_config.json`` → eigene Datei mit ausschließlich den
      erlaubten MCP-Servern (leer ``{"mcpServers": {}}`` oder Manifest-Auswahl; fremde globale
      Server fehlen komplett). Weitere Einträge aus ``~/.gemini/config/`` werden weitergereicht.
    - ``.ssh``, ``.config``, ``.local``, ``.claude`` sowie ``.gitconfig``/``.git-credentials``
      werden (sofern vorhanden) ohne Link-Schleife weitergereicht; zusätzlich setzt
      :func:`agy_session_umgebung` ``GIT_CONFIG_GLOBAL``, ``GH_CONFIG_DIR`` und XDG-Variablen.
    """
    ist_win = (plattform if plattform is not None else sys.platform) == "win32"
    heim = echtes_heim if echtes_heim is not None else config.heim_ordner()
    basis.mkdir(parents=True, exist_ok=True)
    praefix = (
        f"{AGY_SESSION_HEIM_PRAEFIX}{ticket}-"
        if ticket is not None and str(ticket).strip()
        else AGY_SESSION_HEIM_PRAEFIX
    )
    session_heim = Path(tempfile.mkdtemp(prefix=praefix, dir=basis))
    try:
        info = os.lstat(session_heim)
        marker_daten = {
            "ordner": session_heim.name,
            "dev": info.st_dev,
            "ino": info.st_ino,
            "pid": os.getpid(),
            "pid_start": prozessbaum.startzeit(os.getpid()),
            "angelegt": time.time(),
            "ticket": str(ticket) if ticket is not None else "",
        }
        fd = os.open(
            session_heim / AGY_SESSION_HEIM_MARKER,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "w", encoding="utf-8") as strom:
            json.dump(marker_daten, strom, ensure_ascii=False)

        # .gemini/antigravity-cli: echter Datenordner per Symlink/Junction (Auth, DB, Transkripte).
        echt_daten = heim / AGY_DATEN_REL
        echt_daten.mkdir(parents=True, exist_ok=True)
        (session_heim / ".gemini").mkdir(parents=True, exist_ok=True)
        if not _ordner_verlinken(echt_daten, session_heim / AGY_DATEN_REL, windows=ist_win):
            raise OSError(f"antigravity-cli konnte nicht ins Session-Heim verlinkt werden: {echt_daten}")

        # .gemini/config/: sonstige Konfig-Einträge weiterreichen, mcp_config.json exklusiv filtern.
        session_cfg = session_heim / AGY_CONFIG_DIR_REL
        session_cfg.mkdir(parents=True, exist_ok=True)
        echt_cfg = heim / AGY_CONFIG_DIR_REL
        if echt_cfg.is_dir():
            for eintrag in sorted(echt_cfg.iterdir(), key=lambda p: p.name):
                if eintrag.name.lower() == "mcp_config.json":
                    continue
                ziel = session_cfg / eintrag.name
                if eintrag.is_dir() and _sicher_verlinkbar(eintrag, session_heim):
                    _ordner_verlinken(eintrag, ziel, windows=ist_win)
                elif eintrag.is_file():
                    _datei_verlinken_oder_kopieren(eintrag, ziel, windows=ist_win)

        mcp_pfad = session_heim / AGY_MCP_CONFIG_REL
        _schreibe_json_atomar(mcp_pfad, agy_mcp_konfig_inhalt(erlaubte_server))

        # Standard-Konfigordner und -dateien weiterreichen (ssh, git, gh, to-spawn).
        for name in _AGY_SESSION_WEITER_ORDNER:
            quelle = heim / name
            if quelle.is_dir() and _sicher_verlinkbar(quelle, session_heim):
                _ordner_verlinken(quelle, session_heim / name, windows=ist_win)
        for name in _AGY_SESSION_WEITER_DATEIEN:
            quelle = heim / name
            if quelle.is_file():
                _datei_verlinken_oder_kopieren(quelle, session_heim / name, windows=ist_win)

        umgebung = agy_session_umgebung(
            session_heim,
            heim,
            basis_env=basis_env,
            plattform=plattform,
            gitconfig_da=(heim / ".gitconfig").is_file(),
        )
        return AgySessionKontext(
            session_heim=session_heim,
            echtes_heim=heim,
            mcp_config_pfad=mcp_pfad,
            umgebung=umgebung,
        )
    except BaseException:
        try:
            _baum_ohne_links_entfernen(session_heim)
        except OSError:
            pass
        raise


def agy_transkript_pfad(conversation_id: str, *, agy_ordner: Path | None = None) -> Path:
    """Pfad zur JSONL-Transkriptdatei einer ``agy``-Gesprächs-ID."""
    basis = agy_ordner if agy_ordner is not None else agy_daten_ordner()
    return basis / "brain" / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"


def _zahl(wert: Any) -> int:
    if isinstance(wert, bool) or wert is None:
        return 0
    try:
        return max(0, int(wert))
    except (TypeError, ValueError):
        return 0


def _parse_zeitstempel(roh: Any) -> datetime | None:
    if not isinstance(roh, str):
        return None
    text = roh.strip()
    if not text:
        return None
    # SQLite-/Go-Zeitstempel tragen teils 9 Nachkommastellen (Nanosekunden) und Leerzeichen.
    text = _NANO_ZEIT.sub(r"\1", text).replace("Z", "+00:00")
    try:
        wert = datetime.fromisoformat(text)
    except ValueError:
        return None
    return wert if wert.tzinfo else wert.replace(tzinfo=UTC)


def _token_werte_aus(eintrag: Mapping[str, Any]) -> tuple[int, int, int, int] | None:
    """``(input, cache_read, cache_creation, output)`` aus Transkript-Zeile oder JSON-Objekt."""
    quelle: Mapping[str, Any] = eintrag
    if isinstance(eintrag.get("usage"), Mapping):
        quelle = eintrag["usage"]
    elif eintrag.get("type") not in (None, "PLANNER_RESPONSE") and not any(
        k in eintrag for k in ("input_tokens", "cache_read_tokens", "output_tokens")
    ):
        return None
    inp = _zahl(quelle.get("input_tokens"))
    cr = _zahl(
        quelle.get("cache_read_tokens") if "cache_read_tokens" in quelle else quelle.get("cache_read_input_tokens")
    )
    cc = _zahl(
        quelle.get("cache_creation_tokens")
        if "cache_creation_tokens" in quelle
        else quelle.get("cache_creation_input_tokens")
    )
    out = _zahl(quelle.get("output_tokens"))
    if inp == 0 and cr == 0 and cc == 0 and out == 0:
        return None
    return inp, cr, cc, out


def _eintraege_auswerten(eintraege: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Gemeinsame Token- und Spitzen-Kontext-Auswertung für ``agy``-Transkripte und JSON-Ausgaben."""
    tokens = {"input": 0, "cache_read": 0, "cache_creation": 0, "output": 0, "gesamt": 0}
    spitze = 0
    aufrufe = 0
    modell: str | None = None
    session_id: str | None = None
    zeiten: list[datetime] = []

    for eintrag in eintraege:
        zeit = _parse_zeitstempel(eintrag.get("created_at") or eintrag.get("timestamp"))
        if zeit is not None:
            zeiten.append(zeit)
        cid = eintrag.get("conversation_id") or eintrag.get("session_id")
        if isinstance(cid, str) and cid.strip():
            session_id = cid.strip()
        werte = _token_werte_aus(eintrag)
        if werte is None:
            continue
        inp, cr, cc, out = werte
        aufrufe += 1
        spitze = max(spitze, inp + cr + cc)
        tokens["input"] += inp
        tokens["cache_read"] += cr
        tokens["cache_creation"] += cc
        tokens["output"] += out
        m = eintrag.get("model")
        if isinstance(m, str) and m.strip():
            modell = m.strip()

    if aufrufe == 0:
        return None
    tokens["gesamt"] = tokens["input"] + tokens["cache_read"] + tokens["cache_creation"] + tokens["output"]
    dauer_s = max(0, int((max(zeiten) - min(zeiten)).total_seconds())) if len(zeiten) >= 2 else 0
    ergebnis: dict[str, Any] = {
        "tokens": tokens,
        "kontext": {"spitze": spitze, "aufrufe": aufrufe},
        "spitze_k": round(spitze / 1000, 1) if spitze else None,
        "modell": modell,
        "dauer_s": dauer_s,
    }
    if session_id:
        ergebnis["session_id"] = session_id
    return ergebnis


def agy_transkript_auswerten(pfad: Path) -> dict[str, Any] | None:
    """``agy``-Transkript (``transcript.jsonl``) fehlertolerant auswerten (#660).

    Rückgabe: ``{"tokens", "kontext": {"spitze", "aufrufe"}, "spitze_k", "modell", "dauer_s"}``
    oder ``None``, wenn die Datei fehlt oder keine Token-Einträge enthält.
    """
    if not pfad or not pfad.is_file():
        return None
    eintraege: list[dict[str, Any]] = []
    try:
        zeilen = pfad.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as fehler:
        log.warning("agy-Transkript %s nicht lesbar: %s", pfad, fehler)
        return None
    for roh in zeilen:
        roh = roh.strip()
        if not roh:
            continue
        try:
            daten = json.loads(roh)
        except ValueError:
            continue
        if isinstance(daten, dict):
            eintraege.append(daten)
    return _eintraege_auswerten(eintraege)


def agy_json_auswerten(text: str) -> dict[str, Any] | None:
    """Ausgabe von ``agy -p … --output-format json`` (Objekt oder NDJSON) auswerten (#660)."""
    if not text or not text.strip():
        return None
    roh = text.strip()
    try:
        ganz = json.loads(roh)
    except ValueError:
        ganz = None
    if isinstance(ganz, dict):
        return _eintraege_auswerten([ganz])
    if isinstance(ganz, list):
        return _eintraege_auswerten([e for e in ganz if isinstance(e, dict)])
    eintraege: list[dict[str, Any]] = []
    for zeile in roh.splitlines():
        zeile = zeile.strip()
        if not zeile:
            continue
        try:
            obj = json.loads(zeile)
        except ValueError:
            continue
        if isinstance(obj, dict):
            eintraege.append(obj)
    return _eintraege_auswerten(eintraege)


_WIN_URI_LAUFWERK = re.compile(r"^/[A-Za-z]:(?:[\\/]|$)")


def _uri_passt_zu_ordner(
    uri: str,
    ziel: PurePath,
    ziel_uri: str,
    *,
    windows: bool = _WINDOWS,
) -> bool:
    if uri == ziel_uri:
        return True
    if not uri.startswith("file://"):
        return False
    geparst = urlparse(uri)
    pfad = unquote(geparst.path)
    if windows:
        netloc = unquote(geparst.netloc)
        if netloc and netloc.lower() != "localhost":
            if len(netloc) == 2 and netloc[0].isalpha() and netloc[1] == ":":
                pfad = f"{netloc}{pfad}"
            else:
                pfad = f"\\\\{netloc}{pfad.replace('/', '\\\\')}"
        elif _WIN_URI_LAUFWERK.match(pfad):
            pfad = pfad[1:]
        if not pfad:
            return False
        if isinstance(ziel, Path) and sys.platform == "win32":
            try:
                return os.path.normcase(str(Path(pfad).resolve())) == os.path.normcase(str(ziel))
            except OSError:
                return False
        return str(PureWindowsPath(pfad)).lower() == str(PureWindowsPath(ziel)).lower()
    if not pfad:
        return False
    try:
        return Path(pfad).resolve() == ziel
    except OSError:
        return False


def agy_gespraech_fuer_ordner(
    ordner: Path,
    *,
    agy_ordner: Path | None = None,
    nach: float | None = None,
) -> str | None:
    """Jüngste Haupt-Gesprächs-ID von ``agy`` für den Arbeitsordner ``ordner`` (#660).

    Liest ``conversation_summaries.db`` nur lesend (``mode=ro``), überspringt Subagenten
    (``parent_conversation_id`` gesetzt) und ältere Gespräche (``<= nach``).
    """
    basis = agy_ordner if agy_ordner is not None else agy_daten_ordner()
    db = basis / "conversation_summaries.db"
    if not db.is_file():
        return None
    try:
        ziel = ordner.expanduser().resolve()
        ziel_uri = ziel.as_uri()
        db_uri = f"{db.resolve().as_uri()}?mode=ro"
    except (OSError, ValueError):
        return None
    try:
        con = sqlite3.connect(db_uri, uri=True, timeout=1.0)
    except sqlite3.Error as fehler:
        log.debug("agy-Datenbank %s nicht lesbar: %s", db, fehler)
        return None
    try:
        zeilen = con.execute(
            "SELECT conversation_id, workspace_uris, last_modified_time, parent_conversation_id "
            "FROM conversation_summaries ORDER BY last_modified_time DESC"
        ).fetchall()
    except sqlite3.Error as fehler:
        log.debug("agy-Datenbankabfrage fehlgeschlagen (%s): %s", db, fehler)
        return None
    finally:
        con.close()

    ist_windows = sys.platform == "win32"
    for cid, uris_roh, mod_roh, parent in zeilen:
        if not isinstance(cid, str) or not cid.strip():
            continue
        if isinstance(parent, str) and parent.strip():
            continue
        try:
            uris = json.loads(uris_roh) if isinstance(uris_roh, str) else []
        except ValueError:
            continue
        if not isinstance(uris, list) or not any(
            isinstance(u, str) and _uri_passt_zu_ordner(u, ziel, ziel_uri, windows=ist_windows) for u in uris
        ):
            continue
        if nach is not None:
            zeit = _parse_zeitstempel(mod_roh)
            if zeit is not None and zeit.timestamp() <= nach:
                continue
        return cid.strip()
    return None


def agy_kontext_fuer_ordner(
    ordner: Path,
    *,
    agy_ordner: Path | None = None,
    nach: float | None = None,
) -> dict[str, Any] | None:
    """Kontext- und Token-Kennzahlen der jüngsten ``agy``-Session im Ordner ``ordner``."""
    cid = agy_gespraech_fuer_ordner(ordner, agy_ordner=agy_ordner, nach=nach)
    if cid is None:
        return None
    daten = agy_transkript_auswerten(agy_transkript_pfad(cid, agy_ordner=agy_ordner))
    if daten is None:
        return None
    return {**daten, "session_id": cid}


def agy_spitze_k(
    ordner: Path,
    *,
    agy_ordner: Path | None = None,
    nach: float | None = None,
) -> float | None:
    """Spitzen-Kontext (in k) der jüngsten ``agy``-Session für ``ordner``; ``None`` ohne Daten."""
    daten = agy_kontext_fuer_ordner(ordner, agy_ordner=agy_ordner, nach=nach)
    return daten["spitze_k"] if daten else None


def agy_bau_log_nachtragen(
    repo: Path,
    ticket: str | int,
    worktree: Path,
    *,
    start_ts: float | None = None,
    runde: int = 1,
    modell: str | None = None,
    effort: str | None = None,
    agy_ordner: Path | None = None,
) -> dict[str, Any] | None:
    """Schreibt ``session_start`` (falls neu) und ``session_ende`` für eine beendete ``agy``-Runde ins Bau-Log."""
    daten = agy_kontext_fuer_ordner(worktree, agy_ordner=agy_ordner, nach=start_ts)
    if daten is None:
        return None
    ziel = worktree if worktree.is_dir() else repo
    sid = str(daten["session_id"])
    verwendetes_modell = daten.get("modell") or modell
    dauer_s = int(daten.get("dauer_s") or 0)
    if dauer_s == 0 and start_ts is not None:
        dauer_s = max(0, int(datetime.now(UTC).timestamp() - start_ts))
    bestehende = bau_log.lese(ziel, ticket, hauptbaum=repo if ziel != repo else None)
    hat_start = any(z.get("typ") == "session_start" and z.get("session_id") == sid for z in bestehende)
    commit_wert = bau_log.git_kopf_kurz(ziel, ticket)
    if not hat_start:
        bau_log.schreibe(
            "session_start",
            repo=ziel,
            ticket=ticket,
            wer="agy",
            was=f"agy-Runde {runde} gestartet",
            session=sid,
            commit=commit_wert,
            grund=f"agy-Session Staffel {runde}",
            kontextstand=0,
            session_id=sid,
            modell=verwendetes_modell,
            effort=effort,
            staffel=runde,
            runner="agy",
        )
    spitze = daten["kontext"].get("spitze") if isinstance(daten.get("kontext"), dict) else None
    kontextstand = round(spitze / 1000, 1) if isinstance(spitze, (int, float)) and spitze > 0 else 0
    return bau_log.schreibe(
        "session_ende",
        repo=ziel,
        ticket=ticket,
        wer="agy",
        was=f"agy-Runde {runde} beendet",
        session=sid,
        commit=commit_wert,
        grund=f"agy-Session Staffel {runde} beendet",
        kontextstand=kontextstand,
        session_id=sid,
        modell=verwendetes_modell,
        tokens=daten["tokens"],
        kontext=daten["kontext"],
        dauer_s=dauer_s,
        staffel=runde,
        runner="agy",
    )


def agy_staffel_handoff(
    ordner: Sequence[Path],
    ticket: str,
    *,
    seit: float,
    schon_uebergeben: str = "",
) -> tuple[Path, str] | None:
    """Frischen Handoff mit ``Staffel: weiter`` nach einer ``agy``-Runde erkennen (#660).

    Nutzt dieselbe Namens- und Fingerabdruck-Regel wie ``staffel_stop.py`` (ohne Claude-Hook).
    Rückgabe: ``(pfad, sha256_fingerabdruck)`` oder ``None``.
    """
    muster = re.compile(rf"^HANDOFF_\d{{4}}-\d{{2}}-\d{{2}}_{re.escape(ticket)}(_[\w-]+)?\.md$")
    treffer: list[tuple[float, Path, str]] = []
    for verzeichnis in ordner:
        if not verzeichnis.is_dir():
            continue
        for datei in verzeichnis.glob(f"HANDOFF_*_{ticket}*.md"):
            if not muster.match(datei.name):
                continue
            try:
                stand = datei.stat().st_mtime
                roh = datei.read_bytes()
            except OSError:
                continue
            if stand <= seit:
                continue
            inhalt = roh.decode("utf-8", errors="replace")
            if not _AGY_STAFFEL_MARKER.search(inhalt):
                continue
            fp = hashlib.sha256(roh).hexdigest()
            if schon_uebergeben and fp == schon_uebergeben:
                continue
            treffer.append((stand, datei, fp))
    if not treffer:
        return None
    _, datei, fp = max(treffer, key=lambda eintrag: eintrag[0])
    return datei, fp
