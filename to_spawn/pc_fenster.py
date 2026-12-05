"""Bau-Sessions am PC (Windows): finden, still-Zeit lesen, beenden, im neuen Tab starten (#501, E10).

Am PC gibt es kein tmux. Jede Bau-Session läuft in einem Windows-Terminal-Tab ``bau <N>``
(``pwsh`` → ``bau.py <N>`` → ``claude``). In ein Fenster tippen oder seinen Bildschirm
lesen geht hier nicht — deshalb kennt der PC kein Anstupsen: Ablösung heißt alte Session
samt ``bau.py`` beenden und einen neuen Tab mit dem Handoff-Auftrag öffnen.

Einzige Stelle der Plattform-Weiche ist :func:`am_pc` (für das Werkzeug:
:func:`werkzeug` hinter ``respawn.werkzeug_fuer_rechner``); ``leiter`` fragt :func:`kann_tippen`. Die Ablösung am
PC ist :func:`abloesen`, die Tür ``respawn.abloesen`` fängt ihre Fehler. Alles Windows-Wissen (Prozessliste,
``taskkill``, ``wt``-Befehl, Transkript-Zeit) steht hier.
"""

from __future__ import annotations

import inspect
import logging
import os
import re
import shutil
import subprocess as _subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple, Protocol, TypeVar

from to_spawn import config, konsole, prozessbaum, sessions_datei, starter
from to_spawn import werkzeug as _werkzeug

if TYPE_CHECKING:
    from to_spawn.respawn import Auftrag, Ergebnis

log = logging.getLogger(__name__)


class _SubprocessModul:
    """Modul-lokale Naht auf ``subprocess``, damit Test-Patches auf ``pc_fenster.subprocess.run``
    isoliert bleiben und keine fremden ``git``-/``gh``-Subprozesse abfangen (#907)."""

    _RUN_ATTR = "run"

    def __getattr__(self, name: str) -> Any:
        return getattr(_subprocess, name)

    def _ersatz_run(self) -> Any | None:
        """Liefert den gepatchten ``run``-Ersatz, falls in Tests gesetzt; sonst ``None``."""
        if self._RUN_ATTR not in self.__dict__:
            return None
        wert = self.__dict__[self._RUN_ATTR]
        return None if wert is getattr(_subprocess, self._RUN_ATTR) else wert


subprocess: Any = _SubprocessModul()

#: Höchste Wartezeit, bis ein beendeter Prozessbaum wirklich weg ist.
BEENDEN_MAX_S = 15.0
_TAKT_S = 0.3
#: Takt, in dem die Ablösung in der Prozessliste nach der neuen Session sucht.
BELEG_TAKT_S = 3.0
#: Höchstens so lange (nie länger als ``--warte-max``) wartet die Ablösung auf die neue
#: Session — ``wt`` meldet einen nicht geöffneten Tab nicht (Befund 04.10.2026).
BELEG_MAX_S = 300.0


def am_pc() -> bool:
    """Läuft der Skill am PC (Windows, kein tmux)? Die eine Plattform-Weiche."""
    return sys.platform == "win32"


def wt_verfuegbar() -> bool:
    """Ist Windows Terminal (``wt``) auf diesem Rechner (oder im Test-Attrappen-Ordner) vorhanden?"""
    if starter.unter_test():
        test_bin = os.environ.get(starter.TEST_BIN_ENV, "").strip()
        if test_bin:
            ordner = Path(test_bin)
            if any((ordner / name).is_file() for name in ("wt", "wt.exe", "wt.cmd", "wt.bat")):
                return True
        return False
    return shutil.which("wt") is not None


class Alte(NamedTuple):
    """Laufende Bau-Session eines Tickets am PC (``None`` = nicht gefunden)."""

    bau_pid: int | None  # ``bau.py <N>`` — wird mitbeendet, sonst startet es eine Folge-Runde
    session_pid: int | None  # ``claude`` unter ``bau.py`` (oder verwaist ohne ``bau.py``)


def alte_session(repo: Path, spec: int, ticket: int) -> Alte:
    """``bau.py`` + Claude-Session von ``ticket`` aus der Prozessliste (wie ``sessions <S>``)."""
    from to_spawn import spawn  # spät: spawn zieht capo/probesitz nach

    os.environ["TO_SPAWN_REPO"] = str(repo)
    eintrag = spawn.ticket_eintrag(spec, ticket)
    return Alte(_pid(eintrag.pid), _pid(eintrag.session_pid))


def _pid(wert: object) -> int | None:
    try:
        return int(wert) if wert else None  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None


def baum_beenden(pid: int) -> bool:
    """Beendet ``pid`` mit allen Kindern (``taskkill /T /F``) und wartet, bis er weg ist.

    True = weg (auch: war schon weg). Ohne Fenster gestartet (CREATE_NO_WINDOW).
    """
    if not prozessbaum.lebt(pid):
        return True
    erg = subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        **konsole.UNTERPROZESS_TEXT,
        check=False,
        **prozessbaum.ohne_fenster(),
    )
    log.info("taskkill /T /F %d → Exit %d %s", pid, erg.returncode, (erg.stderr or "").strip())
    ende = time.monotonic() + BEENDEN_MAX_S
    while time.monotonic() < ende:
        if not prozessbaum.lebt(pid):
            return True
        time.sleep(_TAKT_S)
    return False


def tab_befehl(repo: Path, ticket: int, auftrag: str) -> list[str]:
    """argv für einen neuen Tab ``bau <N>`` wie ``neustart`` am PC, mit Remote Control."""
    from to_spawn import spawn

    return spawn.wt_tab_befehl(repo, ticket, auftrag, "--remote-control")


def tab_starten(repo: Path, ticket: int, auftrag: str) -> None:
    """Öffnet den Tab ``bau <N>`` (der Tab ist gewollt sichtbar, ``wt`` selbst ohne Konsole).

    :class:`OSError`, wenn ``wt`` fehlt oder mit Exit ≠ 0 endet.
    """
    befehl = tab_befehl(repo, ticket, auftrag)
    log.info("Neuer Tab: %s", befehl)
    ersatz = subprocess._ersatz_run()
    if ersatz is not None:
        argv = [str(teil) for teil in befehl]
        if starter.unter_test():
            argv = starter._nur_attrappe(argv)
        erg = ersatz(
            argv,
            cwd=str(repo),
            capture_output=True,
            **konsole.UNTERPROZESS_TEXT,
            check=False,
            **{**prozessbaum.fensterlos(), **prozessbaum.ohne_fenster()},
        )
    else:
        erg = starter.starte(
            befehl,
            cwd=repo,
            capture_output=True,
            **konsole.UNTERPROZESS_TEXT,
            check=False,
            warten=True,
            **prozessbaum.ohne_fenster(),
        )
    if erg.returncode != 0:
        raise OSError(f"wt Exit {erg.returncode}: {(erg.stderr or '').strip() or 'ohne Meldung'}")


#: Nachkommen der Session, die so lange nach ihr starten, sind Werkzeug-Arbeit (Gate, pytest,
#: Subagent-Shell). MCP-Server starten mit der Session und zählen nicht.
WERKZEUG_NACH_S = 60.0
_FILETIME_ZU_UNIX = 11644473600.0
#: Prozesse, die ein Tab neben ``bau.py`` tragen darf und die mit ihm gehen.
_TAB_BEIWERK = ("conhost.exe", "openconsole.exe")


class Lauf(NamedTuple):
    """Momentaufnahme von ``bau <N>`` am PC (``None`` = nicht gefunden)."""

    tab_pid: int | None  # ``pwsh`` des Tabs, nur wenn er allein diese Session trägt
    bau_pid: int | None
    session_pid: int | None
    start: float | None  # Startzeit der Claude-Session (Unix-Sekunden)
    werkzeug_arbeitet: bool  # ein Nachkomme läuft, der ≥ WERKZEUG_NACH_S nach ihr startete


def _unix(filetime: int) -> float | None:
    return filetime / 1e7 - _FILETIME_ZU_UNIX if filetime else None


def _kinder_karte(prozesse: Mapping[int, tuple[int, str, int]]) -> dict[int, list[int]]:
    """Eltern-PID → echte Kinder (recycelte PIDs mit Start vor dem Eltern entfallen)."""
    kinder: dict[int, list[int]] = {}
    for pid, (eltern, _, start) in prozesse.items():
        if pid != eltern and eltern in prozesse and not (start and prozesse[eltern][2] > start):
            kinder.setdefault(eltern, []).append(pid)
    return kinder


def _ist_ticket_tab(zeile: str, ticket: int) -> bool:
    """True für einen eigenen ``bau <N>``-Tab (``wt_tab_befehl`` oder ``spawn_local.ps1``, #782)."""
    return prozessbaum.ticket_tab_aus_zeile(zeile) == ticket


def _tab_pid_fuer(
    prozesse: dict[int, tuple[int, str, int]],
    kinder: dict[int, list[int]],
    bau_pid: int,
    ticket: int,
) -> int | None:
    """Eltern-``pwsh``-PID eines ``bau <N>``-Tabs, wenn er allein ``bau_pid`` (plus Konsole) trägt."""
    if bau_pid not in prozesse:
        return None
    eltern = prozesse[bau_pid][0]
    if eltern not in prozesse or bau_pid not in kinder.get(eltern, []):
        return None
    neben = [
        k
        for k in kinder.get(eltern, [])
        # Kommandozeile wie ``\??\C:\…\conhost.exe 0x4``: Programmname zählt, nicht das Zeilenende.
        if k != bau_pid and not any(b in prozesse[k][1].lower() for b in _TAB_BEIWERK)
    ]
    return eltern if _ist_ticket_tab(prozesse[eltern][1], ticket) and not neben else None


def tab_pid_aus(prozesse: dict[int, tuple[int, str, int]], ticket: int, bau_pid: int) -> int | None:
    """Alleiniger Tab-``pwsh`` über ``bau_pid`` aus einer Prozessliste (reine Logik, #782)."""
    return _tab_pid_fuer(prozesse, _kinder_karte(prozesse), bau_pid, ticket)


def tab_pid(ticket: int, bau_pid: int) -> int | None:
    """:func:`tab_pid_aus` über die echte Prozessliste."""
    return tab_pid_aus(prozessbaum.prozesse(), ticket, bau_pid)


def lauf_aus(
    prozesse: dict[int, tuple[int, str, int]],
    ticket: int,
    *,
    repo: Path | None = None,
    echte_prozesse: bool = False,
) -> Lauf:
    """:class:`Lauf` aus einer Prozessliste (PID → Eltern-PID, Kommandozeile, FILETIME-Start).

    Reine Logik; Kinder, die vor ihrem Eltern starteten, sind recycelte PIDs und zählen nicht.
    Ist ``repo`` gesetzt, werden ``bau.py``-Prozesse fremder Repos strikt übersprungen.
    """
    kinder = _kinder_karte(prozesse)

    def nachkommen(pid: int) -> list[int]:
        alle, offen = [], list(kinder.get(pid, []))
        while offen:
            k = offen.pop()
            alle.append(k)
            offen.extend(kinder.get(k, []))
        return alle

    muster = re.compile(
        rf"bau\.py[\"']?\s+(?:--repo(?:=(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+)|\s+(?:'(?:[^']|'')*'|\"[^\"]*\"|\S+))\s+)?{ticket}(\s|$)"
    )
    treffer = {p for p, (_, zeile, _) in prozesse.items() if muster.search(zeile) and "python" in zeile.lower()}
    # Die Tab-Zeile ``pwsh -Command "python '…bau.py' <N>"`` trifft das Muster auch; ``bau.py``
    # ist der Treffer ohne Treffer-Kind (sonst hinge es an der Reihenfolge der Prozessliste).
    for bau in (p for p in treffer if not treffer.intersection(kinder.get(p, []))):
        if repo is not None and not prozessbaum.passt_zu_ziel_repo(
            prozessbaum.prozess_repo(bau, prozesse, echte_prozesse=echte_prozesse),
            repo,
        ):
            continue
        for pid in nachkommen(bau):
            # Die Liste hat immer Windows-Form (``prozesse()`` unter Windows), egal wo die Logik läuft.
            if not _werkzeug.ist_session_zeile(prozesse[pid][1], windows=True):
                continue
            start = _unix(prozesse[pid][2])
            arbeitet = start is not None and any(
                (t := _unix(prozesse[k][2])) is not None and t - start >= WERKZEUG_NACH_S for k in nachkommen(pid)
            )
            tab = _tab_pid_fuer(prozesse, kinder, bau, ticket)
            if (
                tab is not None
                and repo is not None
                and not prozessbaum.passt_zu_ziel_repo(
                    prozessbaum.prozess_repo(tab, prozesse, echte_prozesse=echte_prozesse),
                    repo,
                )
            ):
                tab = None
            return Lauf(tab, bau, pid, start, arbeitet)
    return Lauf(None, None, None, None, False)


def lauf(ticket: int, *, repo: Path | None = None) -> Lauf:
    """:func:`lauf_aus` über die echte Prozessliste."""
    return lauf_aus(prozessbaum.prozesse(), ticket, repo=repo, echte_prozesse=True)


def still_s(repo: Path, ticket: int, jetzt: float) -> float | None:
    """Sekunden Stille der Session von ``bau <N>``; ``None`` = keine lebende Session.

    Tot (kein Claude unter ``bau.py <N>``) → ``None``, also „kein Fenster“, nie Ablösung.
    Läuft ein Werkzeug (:attr:`Lauf.werkzeug_arbeitet`) → 0. Sonst die Zeit seit dem
    jüngsten Eintrag in ``~/.claude/projects/<cwd>/<id>.jsonl`` oder einem
    Subagent-Transkript ``<id>/subagents/*.jsonl`` (Session-ID + cwd aus
    ``.to-spawn/sessions/<N>.json``, schreibt ``bau.py``).
    """
    from to_spawn.waechter_lauf import transkript_ordner  # spät: Kreis über respawn

    jetzt_lauf = lauf(ticket, repo=repo)
    if jetzt_lauf.session_pid is None:
        return None
    if jetzt_lauf.werkzeug_arbeitet:
        return 0.0
    daten = sessions_datei.lesen(repo, str(ticket))
    if not daten or not daten.get("session_id") or not daten.get("cwd"):
        return None
    ordner = transkript_ordner(Path(str(daten["cwd"])))
    sid = str(daten["session_id"])
    zeiten = []
    for datei in [ordner / f"{sid}.jsonl", *(ordner / sid / "subagents").glob("*.jsonl")]:
        try:
            zeiten.append(datei.stat().st_mtime)
        except OSError:
            continue
    return max(0.0, jetzt - max(zeiten)) if zeiten else None


class PcWerkzeug:
    """Werkzeug am PC (#501): nichts tippen, nichts lesen — finden, beenden, Tab starten."""

    def alte_session(self, repo: Path, spec: int, ticket: int) -> Alte:
        return alte_session(repo, spec, ticket)

    def lauf(self, ticket: int, *, repo: Path | None = None) -> Lauf:
        return lauf(ticket, repo=repo)

    def baum_beenden(self, pid: int) -> bool:
        return baum_beenden(pid)

    def tab_starten(self, repo: Path, ticket: int, auftrag: str) -> None:
        tab_starten(repo, ticket, auftrag)

    def jetzt(self) -> float:
        return time.time()

    def schlafen(self, s: float) -> None:
        time.sleep(s)


class _FensterListe(Protocol):
    def fenster_liste(self) -> object: ...


_T = TypeVar("_T", bound=_FensterListe)


def werkzeug(tmux: _T) -> _T | PcWerkzeug:
    """``tmux`` — außer am PC, wo tmux nicht antwortet: dann :class:`PcWerkzeug`.

    Probe ist eine Fensterliste: am Bau-Server nie gefragt, am PC mit tmux (z. B. WSL-Brücke)
    bleibt der tmux-Weg. Fehlendes tmux ist am PC der Normalfall — dessen Fehler-Log schweigt.
    """
    if not am_pc():
        return tmux
    tmux_log = logging.getLogger("to_spawn.respawn")
    vorher, tmux_log.disabled = tmux_log.disabled, True
    try:
        tmux.fenster_liste()
    except RuntimeError:  # TmuxFehler: tmux nicht aufrufbar (#501)
        return PcWerkzeug()
    finally:
        tmux_log.disabled = vorher
    return tmux


def kann_tippen(w: object) -> bool:
    """Kann das Werkzeug in ein Fenster tippen? Am PC nicht (kein Anstupsen, #501)."""
    return not isinstance(w, PcWerkzeug)


def handoff_datei(wt: Path, ticket: int, seit: float | None) -> Path | None:
    """Jüngster Handoff des Tickets (sonst Start-Prompt); mit ``seit`` nur frische."""
    from to_spawn import respawn

    ordner = wt / respawn.HANDOFF_ORDNER
    for muster in (f"HANDOFF_*_{ticket}.md", f"START_*_{ticket}.txt"):
        kandidaten = [p for p in ordner.glob(muster) if respawn._frisch(p, seit or 0.0)]
        if kandidaten:
            return max(kandidaten, key=lambda p: p.stat().st_mtime)
    return None


def _werkzeug_lauf(w: PcWerkzeug, ticket: int, repo: Path | None) -> Lauf:
    """Ruft ``w.lauf`` mit ``repo`` auf, wenn die Signatur ``repo`` akzeptiert (Test-Fakes bleiben kompatibel)."""
    params = inspect.signature(w.lauf).parameters
    if "repo" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return w.lauf(ticket, repo=repo)
    return w.lauf(ticket)


def abloesen(a: Auftrag, w: PcWerkzeug) -> Ergebnis:
    """Ablösung am PC (#501 E10): alte Session samt ``bau.py`` beenden, neuer Tab, Beleg.

    Beleg = eine andere Claude-Session für ``bau <N>`` in der Prozessliste (≤ ``BELEG_MAX_S``).
    Ausnahmen fängt die Tür ``respawn.abloesen``.
    """
    from to_spawn import respawn, spawn  # spät: respawn importiert dieses Modul

    alt = w.alte_session(a.repo, a.spec, a.ticket)
    opfer = alt.bau_pid or alt.session_pid
    jetzt_lauf = _werkzeug_lauf(w, a.ticket, a.repo)
    if jetzt_lauf.tab_pid and jetzt_lauf.bau_pid == alt.bau_pid:
        opfer = jetzt_lauf.tab_pid  # Tab-pwsh trägt nur diese Session → alter Tab geht mit
    # Ohne gemerkten Eingriff zählen nur Handoffs nach dem Start der alten Session
    # (unbekannt → keiner, also normaler Start statt eines alten Handoffs).
    seit = a.handoff_seit if a.handoff_seit is not None else (jetzt_lauf.start or w.jetzt())
    if alt.session_pid is None or opfer is None:
        return respawn.Ergebnis(
            respawn.EXIT_DUPLIKAT,
            f"{a.kopf}: alte Session fehlt — für „{a.name_alt}“ läuft kein Claude, nichts angefasst",
        )
    wt = Path(config.worktree_pfad(a.ticket, a.repo)).expanduser()
    datei = handoff_datei(wt, a.ticket, seit)
    pfad = f"{respawn.HANDOFF_ORDNER}/{datei.name}" if datei else ""
    auftrag = spawn.neustart_auftrag(pfad)
    was = f"Handoff {pfad}" if datei else "ohne Handoff (normaler Start)"
    alt_text = f"bau.py {alt.bau_pid or '-'}, claude {alt.session_pid}"
    if a.dry_run:
        return respawn.Ergebnis(
            respawn.EXIT_OK,
            f"{a.kopf}: dry-run (PC) — alte Session beenden ({alt_text}), neuer Tab "
            f"„{a.name_alt}“ mit Remote Control, {was}",
        )
    if not w.baum_beenden(opfer):
        return respawn.Ergebnis(
            respawn.EXIT_NICHT_BEWIESEN,
            f"{a.kopf}: alte Session ({alt_text}) lebt nach taskkill — nichts gestartet, Handarbeit nötig",
        )
    log.info("respawn #%s (PC): alte Session beendet (%s).", a.ticket, alt_text)
    try:
        w.tab_starten(a.repo, a.ticket, auftrag)
    except OSError as fehler:
        return respawn.Ergebnis(
            respawn.EXIT_NICHT_BEWIESEN,
            f"{a.kopf}: alte Session beendet, neuer Tab nicht gestartet ({fehler}) — Handarbeit nötig",
        )
    frist = min(a.warte_max, BELEG_MAX_S)
    ende = w.jetzt() + frist
    while True:
        neu = w.alte_session(a.repo, a.spec, a.ticket).session_pid
        if neu is not None and neu != alt.session_pid:
            return respawn.Ergebnis(
                respawn.EXIT_OK,
                f"{a.kopf}: ok (PC) — alte Session ({alt_text}) beendet, neue Session "
                f"{neu} im Tab „{a.name_alt}“, {was}",
            )
        if w.jetzt() >= ende:
            return respawn.Ergebnis(
                respawn.EXIT_NICHT_BEWIESEN,
                f"{a.kopf}: alte Session beendet, Tab „{a.name_alt}“ gestartet — neue Session "
                f"nach {int(frist)} s nicht in der Prozessliste",
            )
        w.schlafen(BELEG_TAKT_S)


# --- Spec-Ende unter Windows: wache/leitstand-Tabs schließen (M6, L6) -------------

#: Verzögerung (Sekunden) beim verzögerten Schließen des eigenen Spec-Tabs,
#: damit ``to_spawn.py spec-schliessen`` sauber mit Exit 0 zurückkehren kann.
EIGENER_TAB_VERZOEGERUNG_S = 10

_WACHE_NICHT_LAUF_FLAGS = frozenset({"-h", "--help", "--version", "--dry-run", "--print-prompt", "--abloesen"})
_WACHE_WERT_FLAGS = frozenset({"--repo", "--model", "--takt", "--resume"})
_LEITSTAND_NICHT_LAUF_FLAGS = frozenset({"-h", "--help", "--version", "--probe"})
_LEITSTAND_WERT_FLAGS = frozenset({"--repo"})
_TAB_BEIWERK_PROGRAMME = frozenset({"conhost", "openconsole"})


def _spec_aus_skript_tokens(tokens: Sequence[str], skript: str) -> int | None:
    """Liest die Spec-Nummer aus zerlegten Argumenten eines direkten ``wache.py``-/``leitstand.py``-Tab-Laufs."""
    if not tokens:
        return None
    if prozessbaum.programm_name(tokens[0], windows=True) in prozessbaum.SHELL_WRAPPER_NAMEN:
        return None
    kopf = prozessbaum.befehlskopf_aus_argv(tokens, windows=True)
    if kopf.ist_shell_wrapper:
        return None
    ziel = skript.lower()
    if (
        prozessbaum._dateiname(kopf.programm_pfad, windows=True) != ziel
        and prozessbaum._dateiname(kopf.skript, windows=True) != ziel
    ):
        return None
    skript_ziel = kopf.skript or kopf.programm_pfad
    idx = prozessbaum._launcher_skript_index(tokens, skript_ziel)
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


def _pc_spec_skript_nummer(zeile: str, skript: str) -> int | None:
    """Spec-Nummer aus direktem ``wache.py``-/``leitstand.py``-Tab-Ausführungskopf; sonst ``None``."""
    if not zeile or not zeile.strip() or prozessbaum.ist_wrapper_zeile(zeile):
        return None
    if not prozessbaum.ist_direktes_skript_ziel(zeile, skript, windows=True):
        return None
    tokens = [tok for tok, _, _ in prozessbaum._tokens_mit_spannen(zeile, windows_erst_pfad=True)]
    return _spec_aus_skript_tokens(tokens, skript)


def _pc_tab_shell_passt_zu_spec(zeile: str, skript: str, spec: int) -> bool:
    """True, wenn ``zeile`` eine Windows-Tab-Shell (``pwsh``/``powershell``) genau dieses Spec-Skripts ist."""
    if not zeile or not zeile.strip():
        return False
    kopf = prozessbaum.befehlskopf(zeile, windows=True)
    if not kopf.ist_shell_wrapper or kopf.programm.lower() not in prozessbaum.TAB_SHELL_NAMEN:
        return False
    innen = prozessbaum._entpacke_wrapper_text(kopf.wrapper_befehl)
    for seg in prozessbaum._shell_segmente(innen, ps_quotes=True):
        tokens = prozessbaum._segment_tokens(seg, ps_quotes=True)
        if _spec_aus_skript_tokens(tokens, skript) == spec:
            return True
    return False


def _pc_hat_nachfahren_in(wurzel: int, kinder: Mapping[int, list[int]], menge: set[int]) -> bool:
    offen = [wurzel]
    gesehen: set[int] = set()
    while offen:
        aktuell = offen.pop(0)
        if aktuell in gesehen:
            continue
        gesehen.add(aktuell)
        if aktuell in menge:
            return True
        offen.extend(kinder.get(aktuell, []))
    return False


def _pc_nachkommen_mit_start(
    wurzel: int,
    kinder: Mapping[int, list[int]],
    prozesse: Mapping[int, tuple[int, str, int]],
) -> tuple[tuple[int, int | None], ...]:
    """Alle Nachkommen von ``wurzel`` als ``(pid, startzeit)`` für ``prozessbaum.baum_beenden``."""
    ergebnis: list[tuple[int, int | None]] = []
    offen = list(kinder.get(wurzel, ()))
    gesehen: set[int] = {wurzel}
    while offen:
        aktuell = offen.pop(0)
        if aktuell in gesehen:
            continue
        gesehen.add(aktuell)
        start = int(prozesse[aktuell][2] or 0) if aktuell in prozesse else 0
        ergebnis.append((aktuell, start or None))
        offen.extend(kinder.get(aktuell, ()))
    return tuple(ergebnis)


def _pc_spec_tab_wurzeln(
    prozesse: Mapping[int, tuple[int, str, int]],
    repo: Path,
    spec: int,
    *,
    eigene: set[int],
    echte_prozesse: bool = False,
) -> tuple[tuple[int, ...], tuple[tuple[int, int], ...]]:
    """Liefert ``(fremde_wurzeln, eigene_wurzeln_mit_start)`` für ``wache <S>`` + ``leitstand <S>`` eines Repos.

    Multi-Repo-Schutz: ``unbekannt_zulassen=False`` (fail-closed) — nur eindeutig zu ``repo``
    gehörende Prozesse werden erfasst; fremde Repos und geteilte Shells bleiben unberührt.
    """
    kinder = _kinder_karte(prozesse)

    def _ist_beiwerk(k_pid: int) -> bool:
        zeile = prozesse.get(k_pid, (0, "", 0))[1]
        name = prozessbaum.programm_name(prozessbaum.erstes_befehlswort(zeile), windows=True)
        return name in _TAB_BEIWERK_PROGRAMME

    gefunden: dict[int, str] = {}
    for pid, (_eltern, zeile, _start) in prozesse.items():
        for skript in ("wache.py", "leitstand.py"):
            if _pc_spec_skript_nummer(zeile, skript) != spec:
                continue
            if prozessbaum.passt_zu_ziel_repo(
                prozessbaum.prozess_repo(pid, prozesse, echte_prozesse=echte_prozesse),
                repo,
                unbekannt_zulassen=False,
            ):
                gefunden[pid] = skript
            break

    # Nur äußerste Prozess-Wurzeln behalten (venv-Launcher → Kind-Python nicht doppelt; PID-Recycling-sicher über kinder)
    aussen: list[tuple[int, str]] = []
    for pid, skript in sorted(gefunden.items()):
        hat_vorfahr = False
        aktuell = pid
        besucht = {pid}
        while aktuell in prozesse:
            eltern = prozesse[aktuell][0]
            if eltern in besucht or eltern not in prozesse or aktuell not in kinder.get(eltern, []):
                break
            besucht.add(eltern)
            if eltern in gefunden:
                hat_vorfahr = True
                break
            aktuell = eltern
        if not hat_vorfahr:
            aussen.append((pid, skript))

    wurzeln: list[int] = []
    for pid, skript in aussen:
        eltern = prozesse[pid][0]
        if (
            eltern in prozesse
            and pid in kinder.get(eltern, [])
            and _pc_tab_shell_passt_zu_spec(prozesse[eltern][1], skript, spec)
            and prozessbaum.passt_zu_ziel_repo(
                prozessbaum.prozess_repo(eltern, prozesse, echte_prozesse=echte_prozesse),
                repo,
                unbekannt_zulassen=False,
            )
        ):
            neben = [k for k in kinder.get(eltern, []) if k != pid and not _ist_beiwerk(k)]
            if not neben:
                if eltern not in wurzeln:
                    wurzeln.append(eltern)
                continue
        if pid not in wurzeln:
            wurzeln.append(pid)

    fremde: list[int] = []
    eigene_ziele: list[tuple[int, int]] = []
    for wurzel in wurzeln:
        if _pc_hat_nachfahren_in(wurzel, kinder, eigene):
            eigene_ziele.append((wurzel, int(prozesse[wurzel][2] or 0)))
        else:
            fremde.append(wurzel)
    return tuple(fremde), tuple(eigene_ziele)


def _verzoegert_beenden_windows(ziele: Sequence[tuple[int, int]], verzoegerung_s: int) -> bool:
    """Plant verzögertes Beenden eigener Spec-Tabs außerhalb des Session-Jobs via ``Win32_Process.Create``.

    Prüft vor ``taskkill`` strikt (fail-closed) die Prozess-Startzeit (FILETIME ±2 s), damit
    PID-Recycling innerhalb der Wartezeit niemals einen fremden neuen Prozess treffen kann.
    """
    if not ziele:
        return True
    sek = max(1, int(verzoegerung_s))
    gueltig = [(int(pid), int(ft)) for pid, ft in ziele if int(pid) > 0 and int(ft) > 0]
    if not gueltig:
        log.warning("Verzögertes Schließen eigener PC-Spec-Tabs übersprungen: keine gültige Startzeit (%s)", ziele)
        return False
    # PowerShell-Hashtables statt geschachtelter Arrays: @(@{...}) entpackt bei 1 Ziel niemals.
    paare = ",".join(f"@{{p={pid};ft={ft}}}" for pid, ft in gueltig)
    innere_ps = (
        "$ErrorActionPreference = 'Stop'; "
        f"Start-Sleep -Seconds {sek}; "
        f"foreach ($z in @({paare})) {{ "
        "try { "
        "$p = [int]$z.p; $ft = [int64]$z.ft; $pr = $null; $ist = $null; "
        "$pr = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $p) -ErrorAction SilentlyContinue; "
        "if (-not $pr -or -not $pr.CreationDate) { continue }; "
        "$ist = [int64]$pr.CreationDate.ToUniversalTime().ToFileTimeUtc(); "
        "if ([Math]::Abs($ist - $ft) -gt 20000000) { continue }; "
        "& taskkill /PID $p /T /F *> $null "
        "} catch { continue } "
        "}"
    )
    helfer_cmd = subprocess.list2cmdline(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", innere_ps]
    )
    starter_ps = (
        "$ErrorActionPreference = 'Stop'; "
        "$si = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly; "
        "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ "
        "CommandLine = $env:_TO_SPAWN_TAB_STOP; "
        "ProcessStartupInformation = $si }; "
        "if ($r.ReturnValue -ne 0) { exit 1 }"
    )
    try:
        erg = starter.starte(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", starter_ps],
            warten=True,
            notnagel=None,
            env={**os.environ, "_TO_SPAWN_TAB_STOP": helfer_cmd},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            **konsole.UNTERPROZESS_TEXT,
            check=False,
            timeout=20,
            **prozessbaum.ohne_fenster(),
        )
    except (OSError, subprocess.SubprocessError) as fehler:
        log.warning("Verzögertes Schließen eigener PC-Spec-Tabs fehlgeschlagen: %s", fehler)
        return False
    if erg.returncode != 0:
        log.warning(
            "Verzögertes Schließen eigener PC-Spec-Tabs fehlgeschlagen (Exit %d): %s",
            erg.returncode,
            (erg.stderr or "").strip()[:200],
        )
        return False
    return True


def spec_tabs_schliessen(
    repo: Path,
    spec: int | str,
    *,
    prozesse: Mapping[int, tuple[int, str, int]] | None = None,
    eigene: set[int] | None = None,
    beenden: Callable[[int], bool] | None = None,
    verzoegert_beenden: Callable[[Sequence[tuple[int, int]], int], bool] | None = None,
    verzoegerung_s: int = EIGENER_TAB_VERZOEGERUNG_S,
) -> tuple[int, ...]:
    """Schließt unter Windows die offenen ``wache <S>``- und ``leitstand <S>``-Tabs nach ``spec-schliessen``.

    Windows-Gegenstück zu :func:`to_spawn.tmux_aufruf.spec_session_schliessen` (L6):
    - Fremde Spec-Tabs (z. B. ``leitstand <S>`` oder Aufruf von außen) werden sofort sauber beendet
      (inkl. vorab bekannter Nachkommen über :func:`prozessbaum.baum_beenden`).
    - Der eigene Spec-Tab (falls aus ``wache <S>`` heraus aufgerufen) wird verzögert über
      ``Win32_Process.Create`` mit strikter FILETIME-Startzeit-Prüfung geschlossen, damit Exit 0 ankommt.
    - Multi-Repo-fail-closed: fremde Repos und unzuordenbare Prozesse werden nie angefasst.
    """
    if prozesse is None and not am_pc():
        return ()
    echt = prozesse is None
    liste = prozesse if prozesse is not None else prozessbaum.prozesse()
    eigene_menge = eigene if eigene is not None else prozessbaum.eigene_pids()
    spec_nr = int(str(spec).strip())
    kinder = _kinder_karte(liste)
    fremde, eigene_ziele = _pc_spec_tab_wurzeln(
        liste,
        repo,
        spec_nr,
        eigene=eigene_menge,
        echte_prozesse=echt,
    )
    verzoegert_fn = verzoegert_beenden or _verzoegert_beenden_windows
    geschlossen: list[int] = []
    for pid in fremde:
        if beenden is not None:
            ok = beenden(pid)
        else:
            ok = prozessbaum.baum_beenden(
                pid,
                bekannte_kinder=_pc_nachkommen_mit_start(pid, kinder, liste),
            )
        if ok:
            geschlossen.append(pid)
    if eigene_ziele:
        if verzoegert_fn(eigene_ziele, verzoegerung_s):
            geschlossen.extend(pid for pid, ft in eigene_ziele if pid > 0 and ft > 0)
    if geschlossen:
        log.info("PC-Spec-Tabs #%d (%s) geschlossen/geplant: %s", spec_nr, repo, geschlossen)
    return tuple(geschlossen)
