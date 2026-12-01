"""Nest-Bau (#210): alles mit Logik, was ``nest/nest_server.sh`` und ``nest_push.sh`` brauchen.

Unterbefehle von ``to_spawn.py nest``:

* ``onboarding`` — ``~/.claude.json``: Erststart-Assistent überspringen, Ordner vertrauen.
* ``sandbox``    — ``<worktree>/.to-spawn/sandbox.json`` für ``srt`` (Sandbox je Worktree).
* ``secrets``    — ``.env`` aus Bitwarden Secrets Manager (``bws``), Werte nie ausgeben.
* ``werkzeuge``  — Unterbau und Werkzeuge aus ``.to-spawn/werkzeuge.json`` prüfen/installieren.
* ``rechte``     — Erlaubnis-Liste zeigen; eintragen darf nur ein Mensch im Terminal.
* ``auswahl``    — Skill-/MCP-Namen, die ``nest_push.sh`` mitschickt.
* ``einstellungen`` / ``mcp-export`` — Übertragung ohne Rechte, MCP-Schlüssel verdeckt.

Dieses Modul kennt kein bestimmtes Repo: Repo-Eigenes steht in ``.to-spawn/config.json``
und ``.to-spawn/nest_repo.sh`` des jeweiligen Repos.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from to_spawn import (
    capo,
    config,
    gh,
    hausmeister,
    inventur,
    konsole,
    prozessbaum,
    temp_ordner,
)
from to_spawn import vertrauen as vertrauen_modul

log = logging.getLogger("to_spawn.nest")

EXIT_FEHLT = 1
EXIT_FEHLER = 2
EXIT_NUR_MENSCH = 3
NUR_MENSCH = "Das darf nur ein Mensch im eigenen Terminal."

# --- gemeinsame Helfer -------------------------------------------------------------


class NestFehler(Exception):
    """Eingabe unlesbar oder Werkzeug gescheitert — nichts wurde überschrieben."""


def _lies_json_objekt(datei: Path) -> dict[str, Any]:
    """JSON-Objekt aus ``datei``; fehlt sie → leer, kaputt → ``NestFehler``."""
    if not datei.exists():
        return {}
    try:
        daten = json.loads(datei.read_text(encoding="utf-8"))
    except (OSError, ValueError) as fehler:
        raise NestFehler(f"{datei} unlesbar ({fehler}) — nichts überschrieben") from fehler
    if not isinstance(daten, dict):
        raise NestFehler(f"{datei} ist kein JSON-Objekt — nichts überschrieben")
    return daten


def _schreibe_atomar(datei: Path, text: str, modus: int | None = None) -> None:
    """Schreibt über eine Temp-Datei im selben Ordner und ``os.replace`` (nie halb)."""
    datei.parent.mkdir(parents=True, exist_ok=True)
    if modus is None:
        modus = datei.stat().st_mode & 0o777 if datei.exists() else 0o644
    griff, zwischen = tempfile.mkstemp(prefix=f".{datei.name}.", dir=str(datei.parent))
    try:
        if hasattr(os, "fchmod"):  # Windows kennt kein fchmod, dort gilt nur das Lese-Flag
            os.fchmod(griff, modus)
        with os.fdopen(griff, "w", encoding="utf-8") as strom:
            strom.write(text)
        os.replace(zwischen, datei)
    except OSError:
        Path(zwischen).unlink(missing_ok=True)
        raise


def _json_text(daten: Any) -> str:
    return json.dumps(daten, indent=2, ensure_ascii=False) + "\n"


# --- 1. onboarding -------------------------------------------------------------------


def setze_onboarding(
    claude_json: Path,
    vertrauen: Iterable[str],
    theme: str = "dark",
    kanal: str = "terminal_bell",
) -> None:
    """Erststart-Assistent aus, Vertrauensfrage je Ordner beantwortet; Rest bleibt stehen.

    ``theme``/``preferredNotifChannel`` werden nur gesetzt, wenn sie fehlen — eine
    Wahl des Menschen bleibt.
    """
    ordner_liste = [str(o) for o in vertrauen]
    daten = _lies_json_objekt(claude_json)
    daten["hasCompletedOnboarding"] = True
    daten.setdefault("theme", theme)
    daten.setdefault("preferredNotifChannel", kanal)
    projekte = daten.setdefault("projects", {})
    if not isinstance(projekte, dict):
        raise NestFehler(f"{claude_json}: `projects` ist kein Objekt — nichts überschrieben")
    for ordner in ordner_liste:
        for schluessel in vertrauen_modul.pfad_varianten(ordner, aufloesen=False):
            eintrag = projekte.setdefault(schluessel, {})
            if isinstance(eintrag, dict):
                eintrag["hasTrustDialogAccepted"] = True
    _schreibe_atomar(claude_json, _json_text(daten), 0o600)
    log.info("Onboarding gesetzt: %s (%d Ordner vertraut)", claude_json, len(ordner_liste))


# --- 2. Sandbox je Worktree ------------------------------------------------------------

#: Netz-Vorgaben für jede Session: Anthropic, GitHub, Fehlerberichte, PyPI, npm.
NETZ_VORGABE: tuple[str, ...] = (
    "api.anthropic.com",
    "*.anthropic.com",
    "claude.ai",
    "*.claude.ai",
    "platform.claude.com",
    "github.com",
    "*.github.com",
    "api.github.com",
    "*.githubusercontent.com",
    "sentry.io",
    "*.sentry.io",
    "pypi.org",
    "files.pythonhosted.org",
    "registry.npmjs.org",
    "*.npmjs.org",
)
SANDBOX_DATEI = Path(".to-spawn") / "sandbox.json"
_TICKET_ENDE = re.compile(r"-(\d+)$")


def _git(ordner: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(ordner), *args],
        capture_output=True,
        **konsole.UNTERPROZESS_PFADE,
        check=False,
        **prozessbaum.fensterlos(),
    )


def _git_common_dir(hauptrepo: Path) -> Path | None:
    ergebnis = _git(hauptrepo, "rev-parse", "--git-common-dir")
    if ergebnis.returncode != 0 or not ergebnis.stdout.strip():
        log.warning("Git-Ordner von %s nicht lesbar — fehlt in der Sandbox", hauptrepo)
        return None
    pfad = Path(ergebnis.stdout.strip())
    return (pfad if pfad.is_absolute() else hauptrepo / pfad).resolve()


def _standard_zweig(hauptrepo: Path) -> str | None:
    """``origin/<hauptzweig>`` (Konfig, origin/HEAD, main, master — eine Regel in ``gh.hauptzweig``, #257 F9)."""
    kandidat = f"origin/{gh.hauptzweig(hauptrepo)}"
    if _git(hauptrepo, "rev-parse", "--verify", "--quiet", kandidat).returncode == 0:
        return kandidat
    return None


def worktree_von(ziel: str) -> tuple[Path, str | None]:
    """Ticket-Nummer oder Pfad → (Worktree-Pfad, Ticket-Nummer oder None)."""
    if ziel.isdigit():
        return Path(config.worktree_pfad(ziel)), ziel
    pfad = Path(ziel).expanduser().absolute()
    treffer = _TICKET_ENDE.search(pfad.name)
    return pfad, treffer.group(1) if treffer else None


def _zweig_name(worktree: Path, ticket: str | None) -> str:
    """``ticket-<N>``; ohne Nummer der gesäuberte Ordnername (nur Buchstaben, Ziffern, ._-)."""
    if ticket:
        return f"ticket-{ticket}"
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", worktree.name).strip("-.")
    if not name:
        raise NestFehler(f"Aus {worktree.name!r} lässt sich kein Zweig-Name bilden")
    return name


def worktree_anlegen(worktree: Path, hauptrepo: Path, ticket: str | None) -> None:
    """Legt den Worktree an, wenn er fehlt; ein vorhandener bleibt unberührt.

    Vorher ``git fetch origin``, damit der neue Zweig auf dem frischen Stand beginnt.
    Die Bilder der alten Belege (``regularien.belege_ordner``, Vorgabe ``docs/verify-hard``)
    kommen nicht auf die Platte (#1374, E17, siehe ``_auschecken_ohne_beleg_bilder``).
    """
    if worktree.exists():
        return
    zweig = _zweig_name(worktree, ticket)
    if _git(hauptrepo, "remote", "get-url", "origin").returncode == 0:
        abruf = _git(hauptrepo, "fetch", "-q", "origin")
        if abruf.returncode != 0:
            log.warning("git fetch origin scheiterte: %s", abruf.stderr.strip()[:200])
    zweig_neu = _git(hauptrepo, "rev-parse", "--verify", "--quiet", zweig).returncode != 0
    if not zweig_neu:
        ergebnis = _git(hauptrepo, "worktree", "add", "--no-checkout", str(worktree), zweig)
    else:
        basis = _standard_zweig(hauptrepo)
        if basis is None:
            raise NestFehler(f"{hauptrepo}: kein origin/{gh.hauptzweig(hauptrepo)} (Hauptzweig laut Konfig/origin)")
        ergebnis = _git(hauptrepo, "worktree", "add", "--no-checkout", "-b", zweig, str(worktree), basis)
    if ergebnis.returncode != 0:
        raise NestFehler(f"git worktree add scheiterte: {ergebnis.stderr.strip()[:300]}")
    try:
        _auschecken_ohne_beleg_bilder(worktree, capo.belege_ordner(config.lade(hauptrepo)))
    except Exception as fehler:
        # Jeder Fehler beim Füllen (auch OSError, kaputte Konfig): halber Ordner muss weg,
        # sonst arbeitet die Session in einem leeren Ordner. Löschen kennt nur der Hausmeister (#1368).
        if not hausmeister.halb_angelegt_entfernen(hauptrepo, worktree, zweig if zweig_neu else None):
            raise NestFehler(
                f"Halber Arbeitsordner {worktree} steht noch (Hausmeister-Log prüfen), "
                f"vor dem nächsten Start von Hand entfernen: {fehler}"
            ) from fehler
        raise
    log.info("Worktree angelegt: %s (Zweig %s)", worktree, zweig)


BELEG_BILDER = (b".png", b".webp", b".jpg", b".jpeg", b".gif")
# Bilder in ``assets/``-Unterordnern sind echte Aufzeichnungen, die Tests lesen (z. B.
# docs/verify-hard/849/assets); sie bleiben auf der Platte (Probe #1374: 11 Dateien, 9,6 MB).
BELEG_FIXTUR_ORDNER = b"/assets/"


def _auschecken_ohne_beleg_bilder(worktree: Path, belege: str) -> None:
    """Füllt einen mit ``--no-checkout`` angelegten Worktree, ohne die Belegbilder zu schreiben.

    Die alten Belege sind rund 75 % eines Arbeitsordners (E17, B13) und bleiben auf
    GitHub; davon sind die Bilder (``BELEG_BILDER``) rund 87 %. Nur die Bilder bleiben
    weg: Tests lesen alte Text-Belege und Test-Videos (Probe #1374: alles ausgeblendet
    = 132 Tests rot; nur Bilder außer ``assets/`` = 0 zusätzlich rot). Bewusst kein Sparse-Checkout: dort
    weist ``git add`` neue Belege ab. Hier tragen nur die schon versionierten Bilder das
    ``skip-worktree``-Kennzeichen; Git hält sie für unverändert, statt sie als gelöscht
    zu sehen. Neue Belege sind gewöhnliche Dateien und lassen sich wie immer ablegen
    und committen.
    Grenzen: Die Ersparnis gilt nur beim Anlegen; Belege, die später per Rebase/Merge
    dazukommen oder sich auf origin ändern, landen normal auf der Platte. Eine lokale
    Änderung an einem alten (gekennzeichneten) Belegbild sieht Git nicht.
    """
    index = _git(worktree, "reset", "-q")  # --no-checkout lässt den Index leer
    if index.returncode != 0:
        raise NestFehler(f"git reset im neuen Worktree scheiterte: {index.stderr.strip()[:300]}")
    # Bytes statt Text: Belegnamen mit Umlauten dürfen an keiner Locale scheitern.
    alte = subprocess.run(
        ["git", "-C", str(worktree), "ls-files", "-z", "--", belege],
        capture_output=True,
        check=False,
        **prozessbaum.fensterlos(),
    )
    if alte.returncode != 0:
        raise NestFehler(f"git ls-files scheiterte: {alte.stderr.decode(errors='replace').strip()[:300]}")
    bilder = [n for n in alte.stdout.split(b"\0") if n.lower().endswith(BELEG_BILDER) and BELEG_FIXTUR_ORDNER not in n]
    if bilder:
        markiert = subprocess.run(
            ["git", "-C", str(worktree), "update-index", "--skip-worktree", "-z", "--stdin"],
            input=b"\0".join(bilder) + b"\0",
            capture_output=True,
            check=False,
            **prozessbaum.fensterlos(),
        )
        if markiert.returncode != 0:
            fehler = markiert.stderr.decode(errors="replace").strip()[:300]
            raise NestFehler(f"Belege ausblenden scheiterte: {fehler}")
    fuellen = _git(worktree, "checkout", "-q", "--", ".")
    if fuellen.returncode != 0:
        raise NestFehler(f"git checkout im neuen Worktree scheiterte: {fuellen.stderr.strip()[:300]}")


def sandbox_einstellungen(
    worktree: Path,
    hauptrepo: Path,
    konfig: Mapping[str, Any],
    ticket: str | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """srt-Einstellungen: Schreiben nur im Worktree + nötigen Ordnern, Netz per Liste.

    Gesperrt (auch innerhalb erlaubter Ordner): Git-Hooks und Git-Konfig des Hauptrepos,
    Claude-Einstellungen, -Hooks, -Skills, -Agenten (sonst könnte eine Session sich selbst
    Rechte geben). Nicht lesbar: ``~/.config/to-spawn`` (bws-Token).
    """
    heim = home or Path.home()
    schreiben: list[str] = [str(worktree)]
    sperre_schreiben: list[str] = []
    if ticket:
        for nachbar in sorted(worktree.parent.glob(f"*-{ticket}")):
            if nachbar.is_dir() and nachbar != worktree:
                schreiben.append(str(nachbar))
    gemeinsam = _git_common_dir(hauptrepo)
    if gemeinsam is not None:
        schreiben.append(str(gemeinsam))
        sperre_schreiben += [str(gemeinsam / "hooks"), str(gemeinsam / "config")]
    schreiben.append(str(hauptrepo / ".to-spawn"))
    for name in (".claude", ".claude.json", ".cache", ".npm"):
        schreiben.append(str(heim / name))
    schreiben.append("/tmp")
    try:  # #136: TMPDIR der Session liegt auf der Platte, nicht in /tmp
        schreiben.append(str(temp_ordner.pfad()))
    except OSError as fehler:
        log.warning("Temp-Ordner nicht anlegbar, Sandbox ohne ihn: %s", fehler)
    claude = heim / ".claude"
    for name in ("settings.json", "settings.local.json", "hooks", "skills", "agents"):
        sperre_schreiben.append(str(claude / name))
    sperre_lesen = [str(heim / ".config" / "to-spawn")]
    sandbox = konfig.get("sandbox") if isinstance(konfig.get("sandbox"), dict) else {}
    zusatz = sandbox.get("netz_zusatz") if isinstance(sandbox, dict) else None
    netz = list(NETZ_VORGABE)
    for eintrag in zusatz if isinstance(zusatz, list) else []:
        if isinstance(eintrag, str) and eintrag and eintrag not in netz:
            netz.append(eintrag)
    return {
        "network": {"allowedDomains": netz, "deniedDomains": []},
        "filesystem": {
            "denyRead": sperre_lesen,
            "allowWrite": list(dict.fromkeys(schreiben)),
            "denyWrite": sperre_schreiben,
        },
    }


#: Installer der Git-Hooks im Klon (Projekt-Repo, #1442). Welche Hooks, steht nur dort.
GIT_HOOKS_INSTALLER = Path("scripts") / "hooks" / "install_git_hooks.sh"
#: Hook-Datei, die der Installer neben sich erwartet (``dirname "$0"``) und vergleicht.
GIT_HOOKS_SPERRE = Path("scripts") / "hooks" / "pre-push-master-sperre.sh"
GIT_HOOKS_TIMEOUT_S = 60


def _relativer_git_pfad(roh: str) -> PurePosixPath | None:
    """Relativer POSIX-Pfad für ``git show <ref>:<pfad>`` (#413); ``..``/absolut/leer → ``None``."""
    normal = roh.strip().replace("\\", "/")
    if not normal or normal.startswith("/") or (len(normal) >= 2 and normal[1] == ":"):
        return None
    pfad = PurePosixPath(normal)
    if pfad.is_absolute() or not pfad.name or ".." in pfad.parts or "." in pfad.parts:
        return None
    return pfad


def _git_show_bytes(klon: Path, ref: str, datei: PurePosixPath) -> bytes | None:
    """Liest ``ref:datei`` aus dem Klon; fehlt die Datei → ``None``; Git-Fehler → wirft ``OSError``/``TimeoutExpired``."""
    gezeigt = subprocess.run(
        ["git", "-C", str(klon), "show", f"{ref}:{datei.as_posix()}"],
        capture_output=True,
        timeout=GIT_HOOKS_TIMEOUT_S,
        check=False,
        **prozessbaum.fensterlos(),
    )
    return gezeigt.stdout if gezeigt.returncode == 0 else None


def git_hooks_einrichten(klon: Path, konfig: Mapping[str, Any] | None = None) -> bool:
    """Richtet die Git-Hooks des Projekts ein (u. a. pre-push: master-Sperre, #1442/#1445/#413).

    Aufruf vor jedem Session-Start (``bau.py``, ``wache.py``, CLI ``nest sandbox``),
    unabhängig vom Sandbox-Modus. Der Installer-Pfad kommt aus ``.to-spawn/config.json``
    (``git_hooks.installer``, optional ``git_hooks.sperre``). Fehlt der Eintrag, wird
    abwärtskompatibel noch der Standard-Pfad geprüft, bei Fehlen aber still übersprungen
    (INFO statt WARNING, kein app-spezifischer Pfad im Log). Ist ein Pfad eingetragen
    und fehlt auf ``origin/<hauptzweig>`` oder scheitert der Lauf: Warnung, ``False``,
    kein Abbruch. Installer und Sperre kommen immer aus ``origin/<hauptzweig>``, nie aus
    dem Arbeitsordner (#1445 B2).
    """
    konfig_daten = konfig if konfig is not None else config.lade(klon)
    installer_cfg, sperre_cfg = config.git_hooks_konfig(konfig_daten)
    konfiguriert = bool(installer_cfg)
    if konfiguriert:
        installer_pfad = _relativer_git_pfad(installer_cfg)
        if installer_pfad is None:
            log.warning("Push-Sperre nicht eingerichtet: ungültiger Pfad %r in git_hooks.installer", installer_cfg)
            return False
        if sperre_cfg:
            sperre_pfad = _relativer_git_pfad(sperre_cfg)
            if sperre_pfad is None:
                log.warning("Push-Sperre nicht eingerichtet: ungültiger Pfad %r in git_hooks.sperre", sperre_cfg)
                return False
        else:
            sperre_pfad = installer_pfad.parent / GIT_HOOKS_SPERRE.name
    else:
        installer_pfad = PurePosixPath(GIT_HOOKS_INSTALLER.as_posix())
        sperre_pfad = PurePosixPath(GIT_HOOKS_SPERRE.as_posix())

    ref = f"origin/{gh.hauptzweig(klon)}"
    try:
        installer_inhalt = _git_show_bytes(klon, ref, installer_pfad)
    except (OSError, subprocess.TimeoutExpired) as fehler:
        log.warning("Push-Sperre nicht eingerichtet: git show %s scheiterte (%s)", ref, fehler)
        return False
    if installer_inhalt is None:
        if konfiguriert:
            log.warning(
                "Push-Sperre nicht eingerichtet: %s fehlt auf %s im Klon %s",
                installer_pfad.as_posix(),
                ref,
                klon,
            )
        else:
            log.info(
                "Push-Sperre übersprungen: kein git_hooks.installer in .to-spawn/config.json (Hook-Installer fehlt auf %s)",
                ref,
            )
        return False

    inhalte: dict[str, bytes] = {installer_pfad.name: installer_inhalt}
    if sperre_pfad != installer_pfad:
        try:
            sperre_inhalt = _git_show_bytes(klon, ref, sperre_pfad)
        except (OSError, subprocess.TimeoutExpired) as fehler:
            log.warning("Push-Sperre nicht eingerichtet: git show %s scheiterte (%s)", ref, fehler)
            return False
        if sperre_inhalt is not None:
            inhalte[sperre_pfad.name] = sperre_inhalt

    # Fehlt nur die Sperre: Installer legt den Hook trotzdem an, der warnt dann beim Push.
    # Temp-Ordner + Schreiben mit im try: Platte voll/Rechte dürfen den Start nie abbrechen.
    try:
        with tempfile.TemporaryDirectory(prefix="to-spawn-hooks-") as tmp:
            for name, inhalt in inhalte.items():
                (Path(tmp) / name).write_bytes(inhalt)
            installer = Path(tmp) / installer_pfad.name
            ergebnis = subprocess.run(
                ["sh", str(installer), str(klon)],
                capture_output=True,
                **konsole.UNTERPROZESS_TEXT,
                timeout=GIT_HOOKS_TIMEOUT_S,
                check=False,
                **prozessbaum.fensterlos(),
            )
    except (OSError, subprocess.TimeoutExpired) as fehler:
        log.warning("Push-Sperre nicht eingerichtet: Installer von %s scheiterte (%s)", ref, fehler)
        return False
    if ergebnis.returncode != 0:
        log.warning(
            "Push-Sperre nicht eingerichtet: Installer von %s endete mit %d: %s",
            ref,
            ergebnis.returncode,
            ergebnis.stderr.strip()[:300],
        )
        return False
    log.info("Git-Hooks eingerichtet (Push-Sperre) aus %s: %s", ref, klon)
    return True


def sandbox_vorbereiten(
    ziel: str,
    hauptrepo: Path,
    konfig: Mapping[str, Any] | None = None,
    home: Path | None = None,
) -> Path:
    """Worktree sicherstellen und seine ``sandbox.json`` schreiben. Rückgabe: Dateipfad."""
    hauptrepo = hauptrepo.resolve()
    worktree, ticket = worktree_von(ziel)
    worktree_anlegen(worktree, hauptrepo, ticket)
    worktree = worktree.resolve()
    einstellungen = sandbox_einstellungen(
        worktree,
        hauptrepo,
        konfig if konfig is not None else config.lade(hauptrepo),
        ticket,
        home,
    )
    datei = worktree / SANDBOX_DATEI
    _schreibe_atomar(datei, _json_text(einstellungen), 0o644)
    log.info(
        "Sandbox-Datei: %s (%d Schreib-Ordner, %d Netz-Ziele)",
        datei,
        len(einstellungen["filesystem"]["allowWrite"]),
        len(einstellungen["network"]["allowedDomains"]),
    )
    return datei


#: Hängt am srt-Präfix: Kennung „läuft in der Sandbox“ (``~/.ssh/config`` prüft sie).
SANDBOX_KENNUNG: tuple[str, ...] = ("env", "TO_SPAWN_SANDBOX=1")


def _sandbox_einstellung(konfig: Mapping[str, Any]) -> tuple[str, bool]:
    sandbox = konfig.get("sandbox")
    if not isinstance(sandbox, dict):
        return "aus", True
    return str(sandbox.get("modus", "aus")), bool(sandbox.get("pflicht", True))


def _sandbox_bauen(
    worktree: str,
    hauptrepo: Path,
    konfig: Mapping[str, Any],
    which: Callable[[str], str | None],
    trocken: bool,
) -> list[str]:
    """Präfix ``[srt, --settings, <datei>, --, env, TO_SPAWN_SANDBOX=1]``; Probleme → NestFehler.

    ``--`` ist Pflicht: ohne ihn liest srt das ``--settings`` von claude als sein eigenes.
    """
    srt, bwrap = which("srt"), which("bwrap")
    if not srt or not bwrap:
        fehlt = " und ".join(n for n, p in (("srt", srt), ("bwrap", bwrap)) if not p)
        raise NestFehler(f"Sandbox ist an, aber {fehlt} fehlt. Abhilfe: `to_spawn.py nest werkzeuge --installieren`.")
    if trocken:
        pfad, _ticket = worktree_von(worktree)
        return [srt, "--settings", str(pfad / SANDBOX_DATEI), "--", *SANDBOX_KENNUNG]
    try:
        datei = sandbox_vorbereiten(worktree, hauptrepo, konfig)
    except OSError as fehler:
        raise NestFehler(f"Sandbox nicht vorbereitet ({fehler})") from fehler
    return [srt, "--settings", str(datei), "--", *SANDBOX_KENNUNG]


def sandbox_praefix(
    konfig: Mapping[str, Any],
    worktree: str,
    hauptrepo: Path,
    which: Callable[[str], str | None] = shutil.which,
    trocken: bool = False,
) -> list[str]:
    """Präfix für eine Session — oder leer (Modus ≠ "an" oder Problem, mit Warnung)."""
    sandbox = konfig.get("sandbox")
    modus = sandbox.get("modus", "aus") if isinstance(sandbox, dict) else "aus"
    if modus != "an":
        return []
    try:
        return _sandbox_bauen(worktree, hauptrepo, konfig, which, trocken)
    except NestFehler as fehler:
        log.warning("%s — Session läuft OHNE Sandbox.", fehler)
        return []


def sandbox_start(
    konfig: Mapping[str, Any],
    worktree: str,
    hauptrepo: Path,
    which: Callable[[str], str | None] = shutil.which,
    trocken: bool = False,
) -> list[str] | None:
    """Wie ``sandbox_praefix``, aber mit ``sandbox.pflicht``: Problem → ``None`` (Abbruch).

    ``bau.py`` ruft das NACH dem Warten auf Blocker; ``None`` heißt: nicht starten.
    """
    modus, pflicht = _sandbox_einstellung(konfig)
    if modus != "an":
        return []
    try:
        return _sandbox_bauen(worktree, hauptrepo, konfig, which, trocken)
    except NestFehler as fehler:
        if pflicht:
            log.error(
                "%s — Session startet NICHT (sandbox.pflicht). Beheben oder in "
                ".to-spawn/config.json `sandbox.pflicht` auf false setzen.",
                fehler,
            )
            return None
        log.warning("%s — Session läuft OHNE Sandbox (sandbox.pflicht = false).", fehler)
        return []


# --- 3. Secrets über bws -------------------------------------------------------------

TOKEN_DATEI = Path(".config") / "to-spawn" / "bws_token"
TOKEN_FEHLT = (
    "Setup-Zeile: bws — Machine-Account-Token fehlt → Bitwarden-Web → Secrets Manager → "
    "Machine account → Access token erzeugen, dann als Datei ~/.config/to-spawn/bws_token "
    "(chmod 600) ablegen oder BWS_ACCESS_TOKEN setzen. Den Token nie in den Chat kopieren."
)
_ENV_ZEILE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=")
_SICHER = re.compile(r"^[A-Za-z0-9_./:@+,=-]*$")


def token_finden(environ: Mapping[str, str], home: Path) -> str | None:
    """Machine-Account-Token aus der Umgebung oder ``~/.config/to-spawn/bws_token``."""
    wert = environ.get("BWS_ACCESS_TOKEN", "").strip()
    if wert:
        return wert
    datei = home / TOKEN_DATEI
    if not datei.is_file():
        return None
    if datei.stat().st_mode & 0o077:
        log.warning("%s ist für andere lesbar — `chmod 600` ausführen", datei)
    return datei.read_text(encoding="utf-8").strip() or None


def _env_wert(wert: str) -> str:
    if _SICHER.match(wert):
        return wert
    # Einfache Anführungszeichen: kein $-Ersetzen, nur \\ und \' werden maskiert.
    maskiert = wert.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{maskiert}'"


def _bws_geheimnisse(bws: str, projekt: str | None, token: str, environ: Mapping[str, str]) -> dict[str, str]:
    befehl = [bws, "secret", "list", *([projekt] if projekt else []), "--output", "json"]
    umgebung = {**environ, "BWS_ACCESS_TOKEN": token}
    try:
        ergebnis = konsole.lauf_daten(befehl, env=umgebung, check=False, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as fehler:
        raise NestFehler(f"bws nicht startbar ({type(fehler).__name__})") from fehler
    if ergebnis is None:
        raise NestFehler("bws-Ausgabe nicht lesbar (kein UTF-8)")
    if ergebnis.returncode != 0:
        grund = ergebnis.stderr.strip().replace(token, "***")[:200]
        raise NestFehler(f"bws scheiterte (Exit {ergebnis.returncode}): {grund}")
    try:
        liste = json.loads(ergebnis.stdout)
    except ValueError as fehler:
        raise NestFehler("bws lieferte kein JSON") from fehler
    if not isinstance(liste, list):
        raise NestFehler("bws lieferte keine Liste")
    werte: dict[str, str] = {}
    for eintrag in liste:
        if not isinstance(eintrag, dict):
            continue
        schluessel, wert = eintrag.get("key"), eintrag.get("value")
        if isinstance(schluessel, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schluessel):
            werte[schluessel] = wert if isinstance(wert, str) else ""
        else:
            log.warning("bws-Eintrag ohne gültigen Schlüssel-Namen übersprungen")
    if not werte:
        raise NestFehler("bws lieferte 0 Schlüssel (Projekt/Zugriff des Tokens prüfen)")
    return werte


def hole_secrets(
    ziel: Path,
    projekt: str | None = None,
    environ: Mapping[str, str] | None = None,
    home: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> int:
    """``.env`` aus bws: gleiche Schlüssel überschreiben, übrige Zeilen bleiben.

    Gibt nur Anzahl und Schlüssel-NAMEN aus. Bei jedem Fehler bleibt ``ziel`` unberührt.
    """
    umgebung = dict(environ if environ is not None else os.environ)
    heim = home or Path(umgebung.get("HOME") or Path.home())
    token = token_finden(umgebung, heim)
    if token is None:
        print(TOKEN_FEHLT)
        return EXIT_FEHLT
    bws = which("bws")
    if bws is None:
        print("Setup-Zeile: bws fehlt → `nest/nest_server.sh` installiert es (GitHub-Release).")
        return EXIT_FEHLT
    try:
        werte = _bws_geheimnisse(bws, projekt, token, umgebung)
    except NestFehler as fehler:
        log.error("%s — %s bleibt unverändert.", fehler, ziel)
        return EXIT_FEHLER
    alt = ziel.read_text(encoding="utf-8").splitlines() if ziel.exists() else []
    neu: list[str] = []
    gesehen: set[str] = set()
    nur_env: list[str] = []
    for zeile in alt:
        treffer = _ENV_ZEILE.match(zeile.strip())
        if treffer and treffer.group(1) in werte:
            name = treffer.group(1)
            if name not in gesehen:
                neu.append(f"{name}={_env_wert(werte[name])}")
                gesehen.add(name)
            continue
        if treffer:
            nur_env.append(treffer.group(1))
        neu.append(zeile)
    for name, wert in werte.items():
        if name not in gesehen:
            neu.append(f"{name}={_env_wert(wert)}")
    _schreibe_atomar(ziel, "\n".join(neu) + "\n", 0o600)
    print(f"{len(werte)} Schlüssel aus bws nach {ziel}: {', '.join(sorted(werte)) or '—'}")
    if nur_env:
        print(f"Nur in .env, nicht in bws (bleiben stehen): {', '.join(sorted(set(nur_env)))}")
    return 0


# --- 4. Werkzeuge aus der Inventur ----------------------------------------------------


@dataclass(frozen=True)
class Rezept:
    """Wie ein Unterbau auf Debian/Ubuntu kommt. Erweiterbar: neue Zeile = neues Rezept.

    ``weg``: "apt" (Paket), "npm" (global) oder "skript" (macht ``nest_server.sh``).
    ``immer``: gehört zur Sandbox und wird in jedem Repo geprüft; alle anderen nur, wenn
    die ``werkzeuge.json`` des Repos sie nennt.
    """

    name: str
    befehl: str
    weg: str
    paket: str = ""
    hinweis: str = ""
    immer: bool = False


#: Neben ``inventur.UNTERBAUTEN``: gleiche Namen, hier nur der Installationsweg.
REZEPTE: tuple[Rezept, ...] = (
    Rezept("ffmpeg", "ffmpeg", "apt", "ffmpeg"),
    Rezept("adb", "adb", "apt", "adb"),
    Rezept("gh", "gh", "apt", "gh", "apt-Quelle von cli.github.com legt nest_server.sh an"),
    Rezept("codex", "codex", "npm", "@openai/codex", "Anmeldung bleibt: `codex login`"),
    Rezept("bubblewrap", "bwrap", "apt", "bubblewrap", immer=True),
    Rezept("socat", "socat", "apt", "socat", immer=True),
    Rezept("ripgrep", "rg", "apt", "ripgrep", immer=True),
    Rezept("srt", "srt", "npm", "@anthropic-ai/sandbox-runtime", immer=True),
    Rezept("bws", "bws", "skript", hinweis="nest_server.sh lädt es aus dem GitHub-Release"),
)


@dataclass(frozen=True)
class Zeile:
    name: str
    zustand: str  # da | installiert | fehlt
    abhilfe: str = ""


@dataclass
class WerkzeugBericht:
    repo: Path
    unterbau: list[Zeile] = field(default_factory=list)
    werkzeuge_da: int = 0
    werkzeuge_fehlen: list[str] = field(default_factory=list)
    hinweise: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        fehlt = any(z.zustand == "fehlt" for z in self.unterbau) or self.werkzeuge_fehlen
        return EXIT_FEHLT if fehlt else 0

    def text(self) -> str:
        zeilen = [f"Werkzeuge für {self.repo}", "", "## Unterbau"]
        for z in self.unterbau:
            ende = f" → {z.abhilfe}" if z.abhilfe and z.zustand == "fehlt" else ""
            zeilen.append(f"  {z.zustand:<11} {z.name}{ende}")
        zeilen += [
            "",
            (
                f"## Skills/Agenten/MCPs aus werkzeuge.json: {self.werkzeuge_da} da, "
                f"{len(self.werkzeuge_fehlen)} fehlen hier"
            ),
        ]
        for name in self.werkzeuge_fehlen:
            zeilen.append(f"  fehlt hier  {name} → per nest_push.sh mitschicken")
        for hinweis in self.hinweise:
            zeilen.append(f"  Hinweis: {hinweis}")
        return "\n".join(zeilen)


def _installiere_befehl(rezept: Rezept, ist_root: bool) -> list[str] | None:
    vorne = [] if ist_root else ["sudo"]
    if rezept.weg == "apt":
        return [*vorne, "apt-get", "install", "-y", "-qq", rezept.paket]
    if rezept.weg == "npm":
        return [*vorne, "npm", "install", "-g", rezept.paket]
    return None


def _abhilfe(rezept: Rezept) -> str:
    if rezept.weg == "apt":
        text = f"`sudo apt-get install {rezept.paket}`"
    elif rezept.weg == "npm":
        text = f"`sudo npm install -g {rezept.paket}`"
    else:
        text = "nest_server.sh erneut laufen lassen"
    return f"{text} ({rezept.hinweis})" if rezept.hinweis else text


def _unterbau_namen(repo: Path) -> set[str] | None:
    """Unterbau, den ``werkzeuge.json`` nennt: ``kategorien``, ``unterbau``, ``setup_zeilen``."""
    abgewaehlt, namen = _freigabe(repo)
    if namen is None:
        return None
    daten = json.loads((repo / inventur.AUSGABE_PFAD).read_text(encoding="utf-8"))
    unterbau = daten.get("unterbau") if isinstance(daten, dict) else None
    if isinstance(unterbau, list):
        namen |= {n for n in unterbau if isinstance(n, str)}
    zeilen = daten.get("setup_zeilen") if isinstance(daten, dict) else None
    for zeile in zeilen if isinstance(zeilen, list) else []:
        if isinstance(zeile, dict) and isinstance(zeile.get("name"), str):
            namen.add(zeile["name"])
    return namen - abgewaehlt


def _freigabe(repo: Path) -> tuple[set[str], set[str] | None]:
    """(abgewählt, gewünschte Werkzeug-Namen aus ``kategorien``); ohne Datei → (leer, None)."""
    datei = repo / inventur.AUSGABE_PFAD
    abgewaehlt = inventur.lies_abwahl(datei)
    if not datei.exists():
        return abgewaehlt, None
    daten = json.loads(datei.read_text(encoding="utf-8"))
    kategorien = daten.get("kategorien") if isinstance(daten, dict) else None
    namen: set[str] = set()
    for liste in kategorien.values() if isinstance(kategorien, dict) else []:
        if isinstance(liste, list):
            namen |= {n for n in liste if isinstance(n, str)}
    return abgewaehlt, namen - abgewaehlt


def ist_root() -> bool:
    """Läuft der Prozess als root? Auf Windows (kein ``os.geteuid``) nie."""
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid is not None and geteuid() == 0)


_ist_root = ist_root  # ``pruefe_werkzeuge`` hat einen gleichnamigen Parameter


def pruefe_werkzeuge(
    repo: Path,
    *,
    claude_home: Path | None = None,
    home_json: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    ausfuehren: Callable[[list[str]], int] | None = None,
    installieren: bool = False,
    ist_root: bool | None = None,
) -> WerkzeugBericht:
    """Unterbau prüfen (optional installieren) und Werkzeuge gegen diese Maschine halten."""
    heim = Path.home()
    claude_home = claude_home or heim / ".claude"
    home_json = home_json or heim / ".claude.json"
    ausfuehren = ausfuehren or inventur._fuehre_aus
    root = _ist_root() if ist_root is None else ist_root
    bericht = WerkzeugBericht(repo)
    abgewaehlt, gewuenscht = _freigabe(repo)
    genannt = _unterbau_namen(repo)

    for rezept in REZEPTE:
        if rezept.name in abgewaehlt:
            continue
        if not rezept.immer and (genannt is None or rezept.name not in genannt):
            continue
        if which(rezept.befehl):
            bericht.unterbau.append(Zeile(rezept.name, "da"))
            continue
        befehl = _installiere_befehl(rezept, root) if installieren else None
        if befehl is not None:
            code = ausfuehren(befehl)
            if code == 0 and which(rezept.befehl):
                bericht.unterbau.append(Zeile(rezept.name, "installiert"))
                continue
            log.warning("Installation von %s scheiterte (Exit %s)", rezept.name, code)
        bericht.unterbau.append(Zeile(rezept.name, "fehlt", _abhilfe(rezept)))

    if gewuenscht is None:
        bericht.hinweise.append(
            f"keine {inventur.AUSGABE_PFAD} — nur Sandbox-Unterbau geprüft "
            "(`to_spawn.py inventur --schreiben` legt sie an)"
        )
        return bericht
    katalog = inventur.lies_katalog(repo, claude_home, home_json)
    vorhanden = {w.name for w in katalog.werkzeuge}
    gewuenscht -= {r.name for r in REZEPTE}
    bericht.werkzeuge_fehlen = sorted(gewuenscht - vorhanden)
    bericht.werkzeuge_da = len(gewuenscht & vorhanden)
    return bericht


def auswahl(repo: Path, art: str, claude_home: Path, home_json: Path) -> list[str]:
    """Namen, die ``nest_push.sh`` mitschickt: Skill-Ordner bzw. MCP-Server dieser Maschine.

    Mit ``werkzeuge.json``: nur freigegebene; ohne: alle vorhandenen.
    """
    _abgewaehlt, gewuenscht = _freigabe(repo)
    if art == "skill":
        ordner = claude_home / "skills"
        kandidaten = [
            k.name
            for k in (sorted(ordner.iterdir()) if ordner.is_dir() else [])
            if k.is_dir() and not k.name.startswith("_") and (k / "SKILL.md").is_file()
        ]
    else:
        daten = _lies_json_objekt(home_json)
        server = daten.get("mcpServers")
        kandidaten = sorted(server) if isinstance(server, dict) else []
    if gewuenscht is None:
        return kandidaten
    return [n for n in kandidaten if n in gewuenscht]


# --- Übertragung: settings.json und MCP-Einträge ----------------------------------------

MCP_FELDER: tuple[str, ...] = ("type", "command", "args", "env", "url", "headers")


def uebernehme_einstellungen(quelle: Path, ziel: Path) -> None:
    """``quelle`` → ``ziel``, aber ``permissions`` kommen NIE aus der Quelle.

    Hat ``ziel`` schon ``permissions`` (vom Menschen eingetragen), bleiben sie stehen.
    """
    neu = _lies_json_objekt(quelle)
    if not quelle.exists():
        raise NestFehler(f"{quelle} fehlt")
    alt = _lies_json_objekt(ziel)
    neu.pop("permissions", None)
    if "permissions" in alt:
        neu["permissions"] = alt["permissions"]
    _schreibe_atomar(ziel, _json_text(neu))
    log.info("Einstellungen übernommen: %s (Rechte bleiben Sache des Menschen)", ziel)


def mcp_export(home_json: Path, namen: Sequence[str], ziel: Path) -> list[str]:
    """MCP-Einträge aus ``~/.claude.json`` nach ``ziel`` (chmod 600). Werte nie ausgeben.

    ``chrome-devtools`` bekommt ``--headless`` (Server ohne Bildschirm).
    """
    server = _lies_json_objekt(home_json).get("mcpServers")
    alle = server if isinstance(server, dict) else {}
    raus: dict[str, Any] = {}
    for name in namen:
        eintrag = alle.get(name)
        if not isinstance(eintrag, dict):
            log.warning("MCP %s hier nicht gefunden — nicht mitgeschickt", name)
            continue
        eintrag = {k: v for k, v in eintrag.items() if k in MCP_FELDER}
        if name == "chrome-devtools":
            argumente = list(eintrag.get("args") or [])
            if "--headless" not in argumente:
                argumente.append("--headless")
            eintrag["args"] = argumente
        raus[name] = eintrag
    _schreibe_atomar(ziel, _json_text(raus), 0o600)
    return list(raus)


def mcp_import(quelle: Path, claude_json: Path) -> list[str]:
    """MCP-Einträge aus ``quelle`` in ``claude_json`` → ``mcpServers`` mischen (atomar, 0600).

    Vorhandene Einträge bleiben unverändert (nie überschreiben); nur neue Namen kommen dazu.
    Ersetzt ``claude mcp add-json "$(cat …)"`` — Schlüssel stehen so nie in argv/ps.
    """
    neu = _lies_json_objekt(quelle)
    if not quelle.exists():
        raise NestFehler(f"{quelle} fehlt")
    daten = _lies_json_objekt(claude_json)
    server = daten.setdefault("mcpServers", {})
    if not isinstance(server, dict):
        raise NestFehler(f"{claude_json}: `mcpServers` ist kein Objekt — nichts geschrieben")
    dazu = [name for name, eintrag in neu.items() if name not in server and isinstance(eintrag, dict)]
    for name in dazu:
        server[name] = neu[name]
    _schreibe_atomar(claude_json, _json_text(daten), 0o600)
    return dazu


# --- 5. Rechte: nur ein Mensch trägt ein ----------------------------------------------

RECHTE_ERLAUBEN: tuple[str, ...] = (
    "Bash(git status:*)",
    "Bash(git diff:*)",
    "Bash(git log:*)",
    "Bash(git show:*)",
    "Bash(git add:*)",
    "Bash(git commit:*)",
    "Bash(git fetch:*)",
    "Bash(git rebase:*)",
    "Bash(git worktree:*)",
    "Bash(git branch:*)",
    "Bash(git rev-parse:*)",
    "Bash(gh issue view:*)",
    "Bash(gh issue edit:*)",
    "Bash(gh issue comment:*)",
    "Bash(gh issue list:*)",
    "Bash(gh issue close:*)",
    "Bash(gh pr view:*)",
    "Bash(git push:*)",
    "Bash(python3 */to_spawn.py eintrag:*)",
)


def rechte_vorschlag(wt_dir: Path, skill_dir: Path, temp: Path) -> dict[str, list[str]]:
    return {
        "allow": list(RECHTE_ERLAUBEN),
        "additionalDirectories": [str(wt_dir), str(skill_dir), str(temp)],
    }


def rechte_text(datei: Path, vorschlag: Mapping[str, list[str]], cli: Path) -> str:
    return "\n".join(
        [
            "Rechte-Schritt — nur ein Mensch kann das (keine Session, kein Skript).",
            f"Ziel-Datei: {datei}",
            "Vorschlag für `permissions`:",
            json.dumps({"permissions": vorschlag}, indent=2, ensure_ascii=False),
            "",
            "Selbst im eigenen Terminal eintippen (fragt nach `JA`):",
            f"  python3 {cli} nest rechte --eintragen",
        ]
    )


def rechte_eintragen(
    datei: Path,
    vorschlag: Mapping[str, list[str]],
    ist_tty: bool,
    eingabe: Callable[[str], str] = input,
) -> int:
    """Trägt den Vorschlag ein — nur mit Terminal und wörtlichem ``JA``. Sonst Exit 3."""
    if not ist_tty:
        print(NUR_MENSCH, file=sys.stderr)
        return EXIT_NUR_MENSCH
    antwort = eingabe(f"In {datei} eintragen? Wörtlich JA tippen: ").strip()
    if antwort != "JA":
        print(f"Nichts eingetragen. {NUR_MENSCH}", file=sys.stderr)
        return EXIT_NUR_MENSCH
    try:
        daten = _lies_json_objekt(datei)
    except NestFehler as fehler:
        print(str(fehler), file=sys.stderr)
        return EXIT_FEHLER
    rechte = daten.setdefault("permissions", {})
    if not isinstance(rechte, dict):
        print(f"{datei}: `permissions` ist kein Objekt — nichts geschrieben", file=sys.stderr)
        return EXIT_FEHLER
    neu = 0
    for schluessel, werte in vorschlag.items():
        liste = rechte.setdefault(schluessel, [])
        if not isinstance(liste, list):
            print(f"{datei}: `permissions.{schluessel}` ist keine Liste", file=sys.stderr)
            return EXIT_FEHLER
        for wert in werte:
            if wert not in liste:
                liste.append(wert)
                neu += 1
    _schreibe_atomar(datei, _json_text(daten))
    print(f"{neu} Einträge ergänzt in {datei}.")
    return 0


# --- CLI -------------------------------------------------------------------------------


def richte_parser_ein(unter: Any) -> None:
    """Hängt ``nest`` mit Unterbefehlen an den Parser von ``to_spawn.py``."""
    p_nest = unter.add_parser("nest", help="Nest-Bau: Server-Einrichtung, Sandbox, Secrets")
    nest_unter = p_nest.add_subparsers(dest="nest_befehl", required=True)

    p_on = nest_unter.add_parser("onboarding", help="~/.claude.json: Erststart + Vertrauen")
    p_on.add_argument("--claude-json", type=Path, default=None, help="Vorgabe: ~/.claude.json")
    p_on.add_argument("--trust", action="append", default=[], help="Ordner (mehrfach)")
    p_on.add_argument("--theme", default="dark")
    p_on.add_argument("--kanal", default="terminal_bell", help="preferredNotifChannel")

    p_sb = nest_unter.add_parser("sandbox", help="sandbox.json für einen Worktree schreiben")
    p_sb.add_argument("ziel", help="Ticket-Nummer oder Worktree-Pfad")
    p_sb.add_argument("--repo", type=Path, help="Hauptrepo (sonst Git-Wurzel hier)")

    p_se = nest_unter.add_parser("secrets", help=".env aus Bitwarden Secrets Manager")
    p_se.add_argument("--ziel", type=Path, required=True, help="Pfad der .env")
    p_se.add_argument("--projekt", help="bws-Projekt-ID (sonst nest.bws_projekt der Konfig)")

    p_wz = nest_unter.add_parser("werkzeuge", help="Unterbau + Werkzeuge prüfen")
    p_wz.add_argument("--installieren", action="store_true", help="fehlenden Unterbau holen")
    p_wz.add_argument("--repo", type=Path)

    p_re = nest_unter.add_parser("rechte", help="Erlaubnis-Liste zeigen (Mensch trägt ein)")
    p_re.add_argument("--eintragen", action="store_true", help="nur im eigenen Terminal")

    p_ei = nest_unter.add_parser("einstellungen", help="settings.json übernehmen, Rechte nie")
    p_ei.add_argument("--quelle", type=Path, required=True)
    p_ei.add_argument("--ziel", type=Path, required=True)

    p_mx = nest_unter.add_parser("mcp-export", help="MCP-Einträge für den Server (chmod 600)")
    p_mx.add_argument("--ziel", type=Path, required=True)
    p_mx.add_argument("namen", nargs="*")

    p_mi = nest_unter.add_parser("mcp-import", help="MCP-Einträge in ~/.claude.json mischen")
    p_mi.add_argument("--quelle", type=Path, required=True)
    p_mi.add_argument("--claude-json", type=Path, default=None, help="Vorgabe: ~/.claude.json")

    p_aw = nest_unter.add_parser("auswahl", help="Namen für nest_push.sh")
    p_aw.add_argument("--art", choices=["skill", "mcp"], required=True)
    p_aw.add_argument("--repo", type=Path)


def lauf(args: argparse.Namespace) -> int:
    """Führt ``to_spawn.py nest <unterbefehl>`` aus."""
    befehl = args.nest_befehl
    try:
        if befehl == "onboarding":
            datei = args.claude_json or (config.heim_ordner() / ".claude.json")
            setze_onboarding(datei, list(args.trust), args.theme, args.kanal)
            return 0
        if befehl == "einstellungen":
            uebernehme_einstellungen(args.quelle, args.ziel)
            return 0
        if befehl == "mcp-import":
            datei = args.claude_json or (config.heim_ordner() / ".claude.json")
            dazu = mcp_import(args.quelle, datei)
            print(f"MCPs neu eingetragen: {', '.join(dazu) or '—'} (vorhandene bleiben)")
            return 0
        heim = config.heim_ordner()
        if befehl == "sandbox":
            repo = (args.repo or config.repo_wurzel()).resolve()
            git_hooks_einrichten(repo)
            print(sandbox_vorbereiten(args.ziel, repo, home=heim))
            return 0
        if befehl == "secrets":
            projekt = args.projekt
            if not projekt:
                wert = config.lade(args.ziel.parent).get("nest", {}).get("bws_projekt")
                projekt = wert if isinstance(wert, str) and wert else None
            return hole_secrets(args.ziel, projekt, home=heim)
        if befehl == "werkzeuge":
            repo = (args.repo or config.repo_wurzel()).resolve()
            bericht = pruefe_werkzeuge(
                repo,
                claude_home=heim / ".claude",
                home_json=heim / ".claude.json",
                installieren=args.installieren,
            )
            print(bericht.text())
            return bericht.exit_code
        if befehl == "mcp-export":
            namen = mcp_export(heim / ".claude.json", list(args.namen), args.ziel)
            print(f"MCPs vorbereitet: {', '.join(namen) or '—'} (Schlüssel bleiben verdeckt)")
            return 0
        if befehl == "auswahl":
            repo = (args.repo or config.repo_wurzel()).resolve()
            namen = auswahl(repo, args.art, heim / ".claude", heim / ".claude.json")
            print("\n".join(namen))
            return 0
        if befehl == "rechte":
            datei = heim / ".claude" / "settings.json"
            wt_dir = Path(config.worktree_pfad("0")).parent
            skill = Path(__file__).resolve().parent.parent
            vorschlag = rechte_vorschlag(wt_dir, skill, Path(tempfile.gettempdir()))
            if args.eintragen:
                ist_tty = konsole.stdin_ist_terminal() and sys.stdout.isatty()
                return rechte_eintragen(datei, vorschlag, ist_tty)
            print(rechte_text(datei, vorschlag, skill / "to_spawn.py"))
            return 0
    except (NestFehler, inventur.WerkzeugeKaputt) as fehler:
        log.error("%s", fehler)
        return EXIT_FEHLER
    log.error("Unbekannter nest-Befehl: %s", befehl)
    return EXIT_FEHLER


__all__: Sequence[str] = (
    "NETZ_VORGABE",
    "REZEPTE",
    "auswahl",
    "git_hooks_einrichten",
    "hole_secrets",
    "mcp_export",
    "mcp_import",
    "pruefe_werkzeuge",
    "rechte_eintragen",
    "rechte_vorschlag",
    "sandbox_praefix",
    "sandbox_start",
    "sandbox_vorbereiten",
    "setze_onboarding",
    "uebernehme_einstellungen",
)
