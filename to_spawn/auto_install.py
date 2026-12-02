"""Auto-Install im Hausmeister (#1018): neuen ``main``-Stand selbst installieren,
sobald CI grün ist, keine Läufe aktiv sind und der Klon sauber nachziehbar ist.

Läuft plattformgleich auf Linux (Bau-Server, Aufpasser-Cron → Hausmeister) und Windows
(PC, geplante Aufgabe 03:30 → Hausmeister), immer unter der Hausmeister-Sperre:

1. Ist die installierte Kopie bereits auf dem Stand von ``origin/main`` (oder läuft der
   Hausmeister direkt aus einem Git-Klon), passiert nichts (kein Log-Rauschen).
2. Keine aktiven Läufe: prüft dieselbe Erkennung wie die laufenden Werkzeuge —
   Prozessliste (:func:`prozessbaum.prozesse`, :func:`prozessbaum.ticket_bau_prozesse`,
   :data:`speicher._BAU_SKRIPT_RE`, ``wache.py``/``capo.py``/``leitstand*.py``) sowie
   tmux-Sitzungen (:func:`hausmeister._tmux_sitzungen`, :func:`tmux_aufruf.spec_aus_sitzung`).
3. Sauberer Klon auf ``main`` und ``git pull --ff-only origin main`` klappt.
4. CI auf dem ``main``-Kopf ist grün über die bestehende Installations-Sperre
   (:func:`install_pruefung.entscheiden`).
5. Installation über ``install.sh`` (:func:`bash_wahl.lauf`) bzw. ``install.ps1``
   (``pwsh``/``powershell`` mit :func:`prozessbaum.fensterlos`), aktualisiert ``STAND.json``.

Fehlt eine Bedingung: nicht installieren, genau eine Zeile ins Hausmeister-Log
(„Install verschoben: …“), nächster Versuch beim nächsten Lauf. Wirft nie.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from to_spawn import (
    bash_wahl,
    config,
    install_pruefung,
    konsole,
    prozessbaum,
    skill_stand,
    speicher,
    tmux_aufruf,
)

log = logging.getLogger("to_spawn.auto_install")

Ausgang = Literal["installiert", "verschoben", "aktuell", "kein_install", "fehler"]

#: Zeitlimit (Sekunden) für ``git pull --ff-only``.
PULL_ZEITLIMIT_S: float = 60.0
#: Zeitlimit (Sekunden) für ``install.sh`` / ``install.ps1``.
INSTALL_ZEITLIMIT_S: float = 300.0

#: Laufende Steuer-/Session-Skripte (ergänzt ``speicher._BAU_SKRIPT_RE`` und ``prozessbaum.ticket_bau_prozesse``).
_AKTIV_SKRIPT_RE = re.compile(
    r"(?:^|[\s\"'\\/])(?:wache|capo|leitstand|leitstand_fenster)\.py(?:[\"'\s]|$)"
    r"|(?:^|[\s\"'\\/])to_spawn\.py[\"']?\s+(?:bau|wache|aufseher|capo|leitstand)(?:[\s\"']|$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class InstallErgebnis:
    """Ergebnis eines Auto-Install-Durchgangs."""

    ausgang: Ausgang
    grund: str
    alt_sha: str = ""
    neu_sha: str = ""


def aktive_laeufe(
    *,
    prozesse: Mapping[int, tuple[int, str, int]] | None = None,
    tmux_sitzungen: Sequence[str] | None = None,
    eigene_pids: Collection[int] | None = None,
) -> list[str]:
    """Liste aktiver Bau-/Aufseher-/Capo-/Leitstand-Läufe und ``spec-*``-tmux-Sitzungen.

    Nutzt dieselbe Prozess- und tmux-Erkennung wie ``prozessbaum``, ``speicher``,
    ``tmux_aufruf`` und ``hausmeister`` (plattformgleich Linux + Windows).
    Fail-closed: ist die Prozessliste oder tmux nicht lesbar, gilt ein Sperrgrund.
    """
    from to_spawn import hausmeister  # spät: hausmeister ruft dieses Modul

    funde: list[str] = []
    liste = prozessbaum.prozesse() if prozesse is None else prozesse
    if not liste:
        funde.append("Prozessliste nicht lesbar")
    else:
        gesperrt = set(prozessbaum.eigene_pids() if eigene_pids is None else eigene_pids)
        gruppen = prozessbaum.ticket_bau_prozesse(liste, ausschliessen=gesperrt)
        for ticket in sorted(gruppen):
            funde.append(f"bau #{ticket}")
        bau_pids = {pid for gruppe in gruppen.values() for pid in gruppe.alle_pids}
        for pid, (_eltern, zeile, _start) in sorted(liste.items()):
            if pid in gesperrt or pid in bau_pids or not zeile:
                continue
            if speicher._BAU_SKRIPT_RE.search(zeile):
                funde.append(f"bau-Prozess (PID {pid})")
            elif _AKTIV_SKRIPT_RE.search(zeile):
                funde.append(f"Lauf-Prozess (PID {pid})")

    if tmux_sitzungen is None:
        try:
            sitzungen: Sequence[str] = hausmeister._tmux_sitzungen()
        except hausmeister._Bleibt as sperre:
            funde.append(f"tmux nicht abfragbar ({sperre.grund})")
            sitzungen = ()
    else:
        sitzungen = tmux_sitzungen

    for name in sitzungen:
        sauber = name.strip()
        if not sauber:
            continue
        if tmux_aufruf.spec_aus_sitzung(sauber) is not None or sauber.startswith(("spec-", "ticket-")):
            funde.append(f"tmux-Sitzung {sauber}")

    return funde


def _skill_klon(skill: Path) -> Path | None:
    """Dauerhafter Skill-Klon nach #707-Reihenfolge: Maschinen-Liste vor ``STAND.json``."""
    try:
        repos = config.maschine_laden().get("repos", [])
    except (OSError, ValueError):
        repos = []
    if isinstance(repos, list):
        for eintrag in repos:
            if not isinstance(eintrag, Mapping):
                continue
            if not config.ist_skill_slug(str(eintrag.get("slug") or "")):
                continue
            pfad = config.repo_klon_pfad(eintrag, skill=skill)
            if pfad is not None and pfad.is_dir():
                return pfad
    return skill_stand.klon_ordner(skill)


def _git_pull_ff_only(klon: Path) -> tuple[bool, str]:
    """Führt ``git pull --ff-only origin main`` in ``klon`` aus (nicht-interaktiv, fensterlos)."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=5")
    try:
        fertig = subprocess.run(
            ["git", "pull", "--ff-only", "origin", skill_stand.ZWEIG],
            cwd=klon,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=PULL_ZEITLIMIT_S,
            **konsole.UNTERPROZESS_TEXT,
            **prozessbaum.fensterlos(),
        )
    except (OSError, subprocess.TimeoutExpired) as fehler:
        return False, str(fehler)
    if fertig.returncode != 0:
        detail = (fertig.stderr or fertig.stdout or f"Exit {fertig.returncode}").strip()
        return False, detail.splitlines()[0][:200]
    return True, ""


def _installer_ausfuehren(
    klon: Path,
    *,
    skill: Path,
    profil: Path | None = None,
) -> tuple[bool, str]:
    """Startet ``install.sh`` (Linux/macOS) bzw. ``install.ps1`` (Windows) gegen ``skill``."""
    skills_ordner = skill.parent
    claude_md = skills_ordner.parent / "CLAUDE.md"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["TO_SPAWN_PY"] = sys.executable

    if os.name != "nt":
        skript = klon / "install.sh"
        if not skript.is_file():
            return False, f"install.sh fehlt in {klon}"
        try:
            fertig = bash_wahl.lauf(
                [str(skript), "--skills", str(skills_ordner), "--claude-md", str(claude_md)],
                env=env,
                zeitgrenze_s=INSTALL_ZEITLIMIT_S,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **konsole.UNTERPROZESS_TEXT,
            )
        except (OSError, subprocess.TimeoutExpired) as fehler:
            return False, str(fehler)
        if fertig.returncode != 0:
            detail = (fertig.stderr or fertig.stdout or f"Exit {fertig.returncode}").strip()
            return False, f"install.sh Exit {fertig.returncode}: {detail.splitlines()[-1][:200]}"
        return True, ""

    skript = klon / "install.ps1"
    if not skript.is_file():
        return False, f"install.ps1 fehlt in {klon}"
    return _installer_windows(skript, skills_ordner=skills_ordner, claude_md=claude_md, profil=profil, env=env)


def _installer_windows(
    skript: Path,
    *,
    skills_ordner: Path,
    claude_md: Path,
    profil: Path | None,
    env: dict[str, str],
) -> tuple[bool, str]:
    """Führt ``install.ps1`` fensterlos über ``pwsh`` (Rückfall ``powershell``) aus."""
    lauf_kw = {
        "env": env,
        "stdin": subprocess.DEVNULL,
        "capture_output": True,
        "timeout": INSTALL_ZEITLIMIT_S,
        **konsole.UNTERPROZESS_TEXT,
    }
    try:
        try:
            if profil is not None:
                fertig = subprocess.run(
                    [
                        "pwsh",
                        "-NoProfile",
                        "-File",
                        str(skript),
                        "-Skills",
                        str(skills_ordner),
                        "-ClaudeMd",
                        str(claude_md),
                        "-Profil",
                        str(profil),
                    ],
                    check=False,
                    **lauf_kw,
                    **prozessbaum.fensterlos(),
                )
            else:
                fertig = subprocess.run(
                    [
                        "pwsh",
                        "-NoProfile",
                        "-File",
                        str(skript),
                        "-Skills",
                        str(skills_ordner),
                        "-ClaudeMd",
                        str(claude_md),
                    ],
                    check=False,
                    **lauf_kw,
                    **prozessbaum.fensterlos(),
                )
        except FileNotFoundError:
            if profil is not None:
                fertig = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-File",
                        str(skript),
                        "-Skills",
                        str(skills_ordner),
                        "-ClaudeMd",
                        str(claude_md),
                        "-Profil",
                        str(profil),
                    ],
                    check=False,
                    **lauf_kw,
                    **prozessbaum.fensterlos(),
                )
            else:
                fertig = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-File",
                        str(skript),
                        "-Skills",
                        str(skills_ordner),
                        "-ClaudeMd",
                        str(claude_md),
                    ],
                    check=False,
                    **lauf_kw,
                    **prozessbaum.fensterlos(),
                )
    except (OSError, subprocess.TimeoutExpired) as fehler:
        return False, str(fehler)
    if fertig.returncode != 0:
        detail = (fertig.stderr or fertig.stdout or f"Exit {fertig.returncode}").strip()
        return False, f"install.ps1 Exit {fertig.returncode}: {detail.splitlines()[-1][:200]}"
    return True, ""


def _log_eintrag(
    *,
    ergebnis: str,
    meldung: str,
    grund: str,
    alt_sha: str,
    neu_sha: str,
    log_datei: Path | None,
) -> None:
    """Schreibt genau eine JSONL-Zeile ins Hausmeister-Log und meldet per Logging."""
    from to_spawn import hausmeister  # spät: hausmeister ruft dieses Modul

    log.info("%s", meldung)
    hausmeister._log_zeile(
        {
            "zeit": datetime.now().astimezone().isoformat(timespec="seconds"),
            "art": "auto_install",
            "ergebnis": ergebnis,
            "meldung": meldung,
            "grund": grund,
            "alt": alt_sha[: skill_stand.KURZ],
            "neu": neu_sha[: skill_stand.KURZ],
        },
        datei=log_datei,
    )


def _verschieben(
    grund: str,
    *,
    alt_sha: str = "",
    neu_sha: str = "",
    log_datei: Path | None = None,
) -> InstallErgebnis:
    _log_eintrag(
        ergebnis="verschoben",
        meldung=f"Install verschoben: {grund}",
        grund=grund,
        alt_sha=alt_sha,
        neu_sha=neu_sha,
        log_datei=log_datei,
    )
    return InstallErgebnis("verschoben", grund, alt_sha, neu_sha)


def pruefen_und_installieren(
    *,
    skill: Path | None = None,
    klon: Path | None = None,
    log_datei: Path | None = None,
    profil: Path | None = None,
    prozesse: Mapping[int, tuple[int, str, int]] | None = None,
    tmux_sitzungen: Sequence[str] | None = None,
    eigene_pids: Collection[int] | None = None,
) -> InstallErgebnis:
    """Prüft alle Bedingungen und installiert ggf. den neuen ``main``-Stand; wirft nie."""
    try:
        return _pruefen_und_installieren(
            skill=skill_stand.SKILL if skill is None else skill,
            klon=klon,
            log_datei=log_datei,
            profil=profil,
            prozesse=prozesse,
            tmux_sitzungen=tmux_sitzungen,
            eigene_pids=eigene_pids,
        )
    except Exception as fehler:  # Vertrag: Hausmeister-Schritt wirft nie
        log.exception("Auto-Install: unerwarteter Fehler")
        return _verschieben(f"unerwarteter Fehler ({type(fehler).__name__}: {fehler})", log_datei=log_datei)


def _pruefen_und_installieren(
    *,
    skill: Path,
    klon: Path | None,
    log_datei: Path | None,
    profil: Path | None,
    prozesse: Mapping[int, tuple[int, str, int]] | None,
    tmux_sitzungen: Sequence[str] | None,
    eigene_pids: Collection[int] | None,
) -> InstallErgebnis:
    if skill_stand._ist_klon(skill):
        return InstallErgebnis("kein_install", "läuft direkt aus Git-Klon")

    stempel = skill_stand._lies_stempel(skill)
    alt_sha = stempel.get("commit", "").strip()
    if not alt_sha:
        return InstallErgebnis("kein_install", f"kein {skill_stand.STEMPEL} mit Commit")

    klon_ordner = klon if klon is not None else _skill_klon(skill)
    if klon_ordner is None or not (klon_ordner / ".git").exists():
        return _verschieben("Skill-Klon nicht gefunden", alt_sha=alt_sha, log_datei=log_datei)

    antwort = skill_stand._git(klon_ordner, "ls-remote", "origin", f"refs/heads/{skill_stand.ZWEIG}")
    if not antwort:
        return _verschieben(f"origin/{skill_stand.ZWEIG} nicht erreichbar", alt_sha=alt_sha, log_datei=log_datei)
    remote_sha = antwort.split()[0]

    if remote_sha == alt_sha and stempel.get("dirty") != "ja":
        return InstallErgebnis("aktuell", f"{alt_sha[: skill_stand.KURZ]} = {skill_stand.ZWEIG}", alt_sha, remote_sha)

    # 1) Keine aktiven Läufe (Prozesse + tmux-Sitzungen)
    funde = aktive_laeufe(prozesse=prozesse, tmux_sitzungen=tmux_sitzungen, eigene_pids=eigene_pids)
    if funde:
        vorschau = ", ".join(funde[:3])
        if len(funde) > 3:
            vorschau += f" (+{len(funde) - 3} weitere)"
        return _verschieben(
            f"aktive Läufe ({vorschau})",
            alt_sha=alt_sha,
            neu_sha=remote_sha,
            log_datei=log_datei,
        )

    # 2) Klon sauber und auf main, danach git pull --ff-only
    status = skill_stand._git(klon_ordner, "status", "--porcelain")
    if status is None:
        return _verschieben("git status fehlgeschlagen", alt_sha=alt_sha, neu_sha=remote_sha, log_datei=log_datei)
    if status:
        return _verschieben(
            "Skill-Klon nicht sauber (ungespeicherte Änderungen)",
            alt_sha=alt_sha,
            neu_sha=remote_sha,
            log_datei=log_datei,
        )

    zweig = skill_stand._git(klon_ordner, "symbolic-ref", "--short", "-q", "HEAD")
    if zweig != skill_stand.ZWEIG:
        return _verschieben(
            f"Skill-Klon steht auf Zweig {zweig or '(detached)'} statt {skill_stand.ZWEIG}",
            alt_sha=alt_sha,
            neu_sha=remote_sha,
            log_datei=log_datei,
        )

    pull_ok, pull_fehler = _git_pull_ff_only(klon_ordner)
    if not pull_ok:
        return _verschieben(
            f"git pull --ff-only fehlgeschlagen ({pull_fehler})",
            alt_sha=alt_sha,
            neu_sha=remote_sha,
            log_datei=log_datei,
        )

    neu_sha = install_pruefung.klon_sha(klon_ordner) or remote_sha

    # 3) CI auf dem main-Kopf grün (bestehende Sperre install_pruefung.entscheiden)
    entscheidung = install_pruefung.entscheiden(klon_ordner)
    if not entscheidung.erlaubt:
        return _verschieben(entscheidung.grund, alt_sha=alt_sha, neu_sha=neu_sha, log_datei=log_datei)

    # 4) Installieren (install.sh / install.ps1)
    ok, inst_fehler = _installer_ausfuehren(klon_ordner, skill=skill, profil=profil)
    if not ok:
        return _verschieben(
            f"Installer fehlgeschlagen ({inst_fehler})",
            alt_sha=alt_sha,
            neu_sha=neu_sha,
            log_datei=log_datei,
        )

    alt_kurz = alt_sha[: skill_stand.KURZ]
    neu_kurz = neu_sha[: skill_stand.KURZ]
    _log_eintrag(
        ergebnis="installiert",
        meldung=f"Install erfolgreich: {alt_kurz} → {neu_kurz}",
        grund=entscheidung.grund,
        alt_sha=alt_sha,
        neu_sha=neu_sha,
        log_datei=log_datei,
    )
    return InstallErgebnis("installiert", entscheidung.grund, alt_sha, neu_sha)
