"""Prüfen über GitHub Actions auf Abruf (#1022).

Startet einen ``workflow_dispatch``-Prüflauf auf einem eigenen Prüf-Zweig
``pruef/<sha7>`` (nie ``ticket/*``, damit die Merge-Schlange nicht anspringt),
wartet mit eigener Frist auf das Ergebnis, gibt bei Rot die letzten 80 Zeilen
aus ``gh run view --log-failed`` aus und löscht ``pruef/<sha7>`` im ``finally``
immer wieder.

Exit-Codes:
- ``0`` (:data:`EXIT_GRUEN`): GitHub-Prüflauf grün.
- ``1`` (:data:`EXIT_ROT`): echter Testfehler im GitHub-Lauf.
- ``75`` (:data:`EXIT_GATE_FEHLER`): GitHub nicht erreichbar, Login/Kontingent,
  Frist überschritten oder Werkzeug fehlt — :func:`to_spawn.pruef.leiter.eigener_befehl`
  macht daraus einen Gate-Fehler statt Rot.

Aufruf::

    python -m to_spawn.github_lauf --workflow pruef.yml [--teile K] [--frist-min N] [--intervall S]
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from to_spawn import gh, konsole, prozessbaum

log = logging.getLogger("to_spawn.github_lauf")

EXIT_GRUEN = 0
EXIT_ROT = 1
#: Eigene Exit-Nummer für Gate-Fehler (EX_TEMPFAIL: Netz, Login, Kontingent, Frist, Werkzeug).
EXIT_GATE_FEHLER = 75

STANDARD_WORKFLOW = "pruef.yml"
STANDARD_TEILE = 2
STANDARD_FRIST_MIN = 20.0
#: Abfrage-Takt für ``gh run watch --interval`` in Sekunden (gh-Standard 3 s verbraucht ~2000 API-Aufrufe/Lauf).
STANDARD_WATCH_INTERVALL_S = 30
#: Standard-Befehl für ``ort_wahl.github_befehl`` bei neu eingerichteten Python-Repos (#1022).
STANDARD_GITHUB_BEFEHL = f"python -m to_spawn.github_lauf --workflow {STANDARD_WORKFLOW}"

#: Höchstens so viele Zeilen aus ``gh run view --log-failed`` werden bei Rot ausgegeben.
LOG_ZEILEN = 80
#: Kurzes Zeitlimit für schnelle Hilfsbefehle (``git rev-parse``, ``gh workflow run``, ``gh run list``).
_KURZ_TIMEOUT_S = 60.0
#: Wartezeit zwischen zwei ``gh run list``-Abfragen beim Suchen der Lauf-ID.
_POLL_ABSTAND_S = 3.0
#: Höchstzahl Abfragen beim Suchen der Lauf-ID, bis abgebrochen wird.
_MAX_SUCH_VERSUCHE = 20
#: Puffer gegen Uhrzeit-Versatz zwischen Bau-Server und GitHub beim ``createdAt``-Abgleich.
_ZEIT_TOLERANZ = timedelta(seconds=60)

_SHA_MUSTER = re.compile(r"^[0-9a-fA-F]{7,40}$")
_GATE_MUSTER = (
    "auth login",
    "not logged in",
    "authentication",
    "spending limit",
    "quota",
    "rate limit",
    "billing",
    "payment",
    "could not resolve",
    "connection refused",
    "connection reset",
    "dial tcp",
    "tls handshake",
    "network is unreachable",
    "temporary failure in name resolution",
    "http 401",
    "http 403",
    "http 429",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
    "timeout",
    "timed out",
)

BefehlLauf = Callable[[list[str], Path, float], tuple[int, str, str]]


def pruef_zweig(sha: str) -> str:
    """Bildet den Prüf-Zweignamen ``pruef/<sha7>`` (nie ``ticket/*``)."""
    sauber = sha.strip().lower()
    if not _SHA_MUSTER.match(sauber):
        raise ValueError(f"Ungültige Commit-SHA für Prüf-Zweig: {sha!r}")
    zweig = f"pruef/{sauber[:7]}"
    if zweig.startswith("ticket/"):
        raise ValueError(f"Verbotener Prüf-Zweigname: {zweig!r}")
    return zweig


def _ist_gate_fehler(code: int, text: str) -> bool:
    """Erkennt Infrastruktur-/Login-/Kontingent-/Frist-Fehler anhand Exit-Code oder Meldung."""
    if code in (4, 124, 127):
        return True
    klein = text.lower()
    return any(merkmal in klein for merkmal in _GATE_MUSTER)


def _letzte_zeilen(text: str, anzahl: int = LOG_ZEILEN) -> str:
    zeilen = text.splitlines()
    if len(zeilen) <= anzahl:
        return "\n".join(zeilen)
    return "\n".join(zeilen[-anzahl:])


def _git_ausfuehren(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
    try:
        fertig = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=max(1.0, timeout),
            **prozessbaum.fensterlos(),
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {' '.join(args[:2])}: Zeitlimit überschritten"
    except OSError as fehler:
        return 127, "", f"git nicht ausführbar: {fehler}"
    return fertig.returncode, fertig.stdout or "", fertig.stderr or ""


def _gh_ausfuehren(args: list[str], cwd: Path, timeout: float) -> tuple[int, str, str]:
    code, text = gh.lauf(args, cwd=cwd, timeout=max(1.0, timeout), fehlertext=True)
    if code == 0:
        return 0, text, ""
    return code, "", text


def _parse_iso_utc(wert: object) -> datetime | None:
    """Parst einen ISO-8601-Zeitstempel (z. B. GitHub ``createdAt``) nach UTC."""
    if not isinstance(wert, str) or not wert.strip():
        return None
    text = wert.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        zeit = datetime.fromisoformat(text)
    except ValueError:
        return None
    if zeit.tzinfo is None:
        return zeit.replace(tzinfo=UTC)
    return zeit.astimezone(UTC)


def _liste_laeufe(
    repo: Path,
    workflow: str,
    zweig: str,
    *,
    timeout: float,
    gh_lauf: BefehlLauf,
) -> tuple[list[dict[str, Any]] | None, str]:
    """Liest ``workflow_dispatch``-Läufe für ``(workflow, zweig)`` über ``gh run list``."""
    code, stdout, stderr = gh_lauf(
        [
            "run",
            "list",
            "--workflow",
            workflow,
            "--branch",
            zweig,
            "--event",
            "workflow_dispatch",
            "--json",
            "databaseId,headSha,status,createdAt",
            "--limit",
            "20",
        ],
        repo,
        timeout,
    )
    if code != 0:
        return None, f"gh run list gescheitert (Exit {code}): {(stderr or stdout).strip()}"
    try:
        eintraege = json.loads(stdout or "[]")
    except ValueError as fehler:
        return None, f"gh run list lieferte ungültiges JSON: {fehler}"
    if not isinstance(eintraege, list):
        return [], ""
    return [e for e in eintraege if isinstance(e, dict)], ""


def _bekannte_lauf_ids(
    repo: Path,
    workflow: str,
    zweig: str,
    *,
    timeout: float,
    gh_lauf: BefehlLauf,
) -> frozenset[int]:
    """Fragt vor ``gh workflow run`` bereits vorhandene Lauf-IDs für ``(workflow, zweig)`` ab (#1022)."""
    eintraege, fehler = _liste_laeufe(repo, workflow, zweig, timeout=timeout, gh_lauf=gh_lauf)
    if eintraege is None:
        log.debug("github_lauf: Vorab-Abfrage bekannter Läufe fehlgeschlagen: %s", fehler)
        return frozenset()
    return frozenset(lauf_id for eintrag in eintraege if isinstance((lauf_id := eintrag.get("databaseId")), int))


def _suche_lauf_id(
    repo: Path,
    workflow: str,
    zweig: str,
    sha: str,
    *,
    ende: float,
    gh_lauf: BefehlLauf,
    schlafen: Callable[[float], object],
    bekannte_ids: frozenset[int] = frozenset(),
    start_utc: datetime | None = None,
) -> tuple[int | None, str]:
    """Sucht die ``databaseId`` des frisch gestarteten ``workflow_dispatch``-Laufs (ignoriert Alt-Läufe)."""
    grenze_utc = (start_utc - _ZEIT_TOLERANZ) if start_utc is not None else None
    for versuch in range(_MAX_SUCH_VERSUCHE):
        rest = ende - time.monotonic()
        if rest <= 0:
            return None, "Frist beim Suchen der GitHub-Lauf-ID überschritten"
        eintraege, fehler = _liste_laeufe(
            repo,
            workflow,
            zweig,
            timeout=min(_KURZ_TIMEOUT_S, rest),
            gh_lauf=gh_lauf,
        )
        if eintraege is None:
            return None, fehler
        for eintrag in eintraege:
            if str(eintrag.get("headSha") or "").lower() != sha.lower():
                continue
            lauf_id = eintrag.get("databaseId")
            if not isinstance(lauf_id, int) or lauf_id in bekannte_ids:
                continue
            if grenze_utc is not None:
                erstellt = _parse_iso_utc(eintrag.get("createdAt"))
                if erstellt is not None and erstellt < grenze_utc:
                    continue
            return lauf_id, ""
        if versuch + 1 < _MAX_SUCH_VERSUCHE:
            schlafen(min(_POLL_ABSTAND_S, max(0.0, ende - time.monotonic())))
    return None, f"Keinen GitHub-Actions-Lauf für {workflow} auf {zweig} ({sha[:7]}) gefunden"


def _loesche_zweig(repo: Path, zweig: str, *, git_lauf: BefehlLauf) -> None:
    from to_spawn import hausmeister  # spät: hausmeister importiert aufpasser

    code, stdout, stderr = hausmeister.pruef_zweig_loeschen(
        repo,
        zweig,
        git_lauf=git_lauf,
        timeout=_KURZ_TIMEOUT_S,
    )
    if code != 0:
        log.warning(
            "github_lauf: Prüf-Zweig %s konnte nicht gelöscht werden (Exit %s): %s",
            zweig,
            code,
            (stderr or stdout).strip(),
        )


def starten(
    repo: Path,
    *,
    workflow: str = STANDARD_WORKFLOW,
    teile: int = STANDARD_TEILE,
    frist_min: float = STANDARD_FRIST_MIN,
    watch_intervall_s: int = STANDARD_WATCH_INTERVALL_S,
    git_lauf: BefehlLauf = _git_ausfuehren,
    gh_lauf: BefehlLauf = _gh_ausfuehren,
    schlafen: Callable[[float], object] = time.sleep,
    ausgabe: TextIO = sys.stdout,
) -> int:
    """Führt einen GitHub-Actions-Prüflauf auf Abruf aus und räumt ``pruef/<sha7>`` immer auf."""
    if teile < 1:
        ausgabe.write(f"github_lauf: --teile muss >= 1 sein (erhalten: {teile})\n")
        return EXIT_GATE_FEHLER
    if frist_min <= 0:
        ausgabe.write(f"github_lauf: --frist-min muss > 0 sein (erhalten: {frist_min})\n")
        return EXIT_GATE_FEHLER
    if isinstance(watch_intervall_s, bool) or watch_intervall_s < 1:
        ausgabe.write(f"github_lauf: --intervall muss >= 1 sein (erhalten: {watch_intervall_s})\n")
        return EXIT_GATE_FEHLER

    ende = time.monotonic() + frist_min * 60.0

    code, stdout, stderr = git_lauf(["rev-parse", "HEAD"], repo, _KURZ_TIMEOUT_S)
    if code != 0:
        ausgabe.write(f"github_lauf: HEAD nicht ermittelbar (Exit {code}): {(stderr or stdout).strip()}\n")
        return EXIT_GATE_FEHLER
    try:
        sha = stdout.strip()
        zweig = pruef_zweig(sha)
    except ValueError as fehler:
        ausgabe.write(f"github_lauf: {fehler}\n")
        return EXIT_GATE_FEHLER

    code, stdout, stderr = git_lauf(["push", "--force", "origin", f"HEAD:refs/heads/{zweig}"], repo, _KURZ_TIMEOUT_S)
    if code != 0:
        ausgabe.write(f"github_lauf: Push auf {zweig} gescheitert (Exit {code}): {(stderr or stdout).strip()}\n")
        return EXIT_GATE_FEHLER

    try:
        rest = ende - time.monotonic()
        if rest <= 0:
            ausgabe.write(f"github_lauf: Frist ({frist_min:g} min) vor Start überschritten\n")
            return EXIT_GATE_FEHLER

        bekannte_ids = _bekannte_lauf_ids(
            repo,
            workflow,
            zweig,
            timeout=min(_KURZ_TIMEOUT_S, rest),
            gh_lauf=gh_lauf,
        )
        start_utc = datetime.now(UTC)

        rest = ende - time.monotonic()
        if rest <= 0:
            ausgabe.write(f"github_lauf: Frist ({frist_min:g} min) vor Start überschritten\n")
            return EXIT_GATE_FEHLER

        code, stdout, stderr = gh_lauf(
            [
                "workflow",
                "run",
                workflow,
                "--ref",
                zweig,
                "-f",
                f"sha={sha}",
                "-f",
                f"teile={teile}",
            ],
            repo,
            min(_KURZ_TIMEOUT_S, rest),
        )
        if code != 0:
            ausgabe.write(
                f"github_lauf: gh workflow run {workflow} gescheitert (Exit {code}): {(stderr or stdout).strip()}\n"
            )
            return EXIT_GATE_FEHLER

        lauf_id, fehler_text = _suche_lauf_id(
            repo,
            workflow,
            zweig,
            sha,
            ende=ende,
            gh_lauf=gh_lauf,
            schlafen=schlafen,
            bekannte_ids=bekannte_ids,
            start_utc=start_utc,
        )
        if lauf_id is None:
            ausgabe.write(f"github_lauf: {fehler_text}\n")
            return EXIT_GATE_FEHLER

        rest = ende - time.monotonic()
        if rest <= 0:
            ausgabe.write(f"github_lauf: Frist ({frist_min:g} min) überschritten (Lauf {lauf_id})\n")
            return EXIT_GATE_FEHLER

        code, stdout, stderr = gh_lauf(
            ["run", "watch", str(lauf_id), "--interval", str(watch_intervall_s), "--exit-status"],
            repo,
            rest,
        )
        if code == 0:
            ausgabe.write(f"github_lauf: Lauf {lauf_id} ({workflow}, {sha[:7]}) grün\n")
            return EXIT_GRUEN

        if code == 124 or time.monotonic() >= ende:
            gh_lauf(["run", "cancel", str(lauf_id)], repo, 15.0)
            ausgabe.write(f"github_lauf: Frist ({frist_min:g} min) überschritten (Lauf {lauf_id})\n")
            return EXIT_GATE_FEHLER

        kombi = f"{stderr}\n{stdout}"
        if _ist_gate_fehler(code, kombi):
            ausgabe.write(f"github_lauf: GitHub-Gate-Fehler bei Lauf {lauf_id} (Exit {code}): {kombi.strip()}\n")
            return EXIT_GATE_FEHLER

        v_code, v_out, v_err = gh_lauf(["run", "view", str(lauf_id), "--json", "conclusion,status"], repo, 30.0)
        conclusion = ""
        if v_code == 0:
            try:
                info = json.loads(v_out or "{}")
                if isinstance(info, dict):
                    conclusion = str(info.get("conclusion") or "").lower()
            except ValueError:
                conclusion = ""
        elif _ist_gate_fehler(v_code, f"{v_err}\n{v_out}"):
            ausgabe.write(
                f"github_lauf: Statusabfrage für Lauf {lauf_id} gescheitert (Exit {v_code}): {(v_err or v_out).strip()}\n"
            )
            return EXIT_GATE_FEHLER

        if conclusion in ("cancelled", "timed_out", "startup_failure", "action_required"):
            ausgabe.write(f"github_lauf: Lauf {lauf_id} ohne Testergebnis beendet ({conclusion})\n")
            return EXIT_GATE_FEHLER

        l_code, l_out, l_err = gh_lauf(["run", "view", str(lauf_id), "--log-failed"], repo, 60.0)
        if l_code == 0 and l_out.strip():
            ausgabe.write(_letzte_zeilen(l_out, LOG_ZEILEN) + "\n")
        else:
            hinweis = (l_err or kombi).strip()
            ausgabe.write(f"github_lauf: Lauf {lauf_id} rot (Log nicht abrufbar: {hinweis})\n")
        return EXIT_ROT
    finally:
        _loesche_zweig(repo, zweig, git_lauf=git_lauf)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m to_spawn.github_lauf",
        description="Startet einen GitHub-Actions-Prüflauf auf pruef/<sha7>, wartet mit Frist und räumt auf.",
    )
    parser.add_argument("--workflow", default=STANDARD_WORKFLOW, help=f"Workflow-Datei (Standard: {STANDARD_WORKFLOW})")
    parser.add_argument(
        "--teile", type=int, default=STANDARD_TEILE, help=f"Anzahl Matrix-Teile (Standard: {STANDARD_TEILE})"
    )
    parser.add_argument(
        "--frist-min",
        type=float,
        default=STANDARD_FRIST_MIN,
        help=f"Maximale Laufzeit in Minuten (Standard: {STANDARD_FRIST_MIN:g})",
    )
    parser.add_argument(
        "--intervall",
        type=int,
        default=STANDARD_WATCH_INTERVALL_S,
        help=f"Abfrage-Takt für gh run watch in Sekunden (Standard: {STANDARD_WATCH_INTERVALL_S})",
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Repo-Ordner (Standard: aktueller Ordner)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    konsole.utf8_ausgabe()
    args = _parser().parse_args(argv)
    return starten(
        args.repo.resolve(),
        workflow=args.workflow,
        teile=args.teile,
        frist_min=args.frist_min,
        watch_intervall_s=args.intervall,
    )


if __name__ == "__main__":
    sys.exit(main())
