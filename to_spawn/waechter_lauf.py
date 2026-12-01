"""Aufsicht über die Aufseher-Session: Nutzungs-Limit erkennen, Ausweich-Modell starten (#213).

``claude --fallback-model`` greift nur bei „overloaded/not available“, nicht beim
Nutzungs-Limit („You've hit your session limit“, „You've reached your Fable limit“).
Deshalb startet :func:`fahre` den Aufseher selbst (``Popen``) und liest in einem
Hintergrund-Faden die neuen Zeilen seines Transkripts
``~/.claude/projects/<cwd>/<session-id>.jsonl``. Taucht die Limit-Zeile auf:

* Aufseher läuft noch auf dem Haupt-Modell → Prozess beenden, Bau-Log-Zeile
  ``waechter_modell``, Mail ``waechter_ausweich``, Neustart per
  ``claude --resume <session-id> --model <Ausweich>`` mit kurzem Weiter-Prompt.
* Aufseher läuft schon auf dem Ausweich-Modell → Reset-Uhrzeit aus der Limit-Zeile
  lesen (#254): nennt sie eine, pausiert der Aufseher bis dahin (plus Puffer) und
  fährt danach selbst per ``--resume`` weiter; nennt sie keine (oder liegt der
  Reset mehr als :data:`MAX_WARTE_S` weg), bleibt es bei Mail ``session_tot``.

Rückkehr auf das Haupt-Modell (#436): beim Wechsel aufs Ausweich-Modell merkt sich
:func:`fahre` den Reset-Zeitpunkt der Limit-Zeile plus Puffer (unbekannt → jetzt +
:data:`RUECKKEHR_VORGABE_S`). Ist er erreicht, endet die Ausweich-Session, Bau-Log
``waechter_modell`` (grund „Limit vorbei“) und es geht per ``--resume`` mit dem
Haupt-Modell weiter. Nach einer Limit-Pause fährt der Aufseher ebenfalls auf dem
Haupt-Modell weiter — das Limit ist dann offen.

Erzwungene Ablösung (#436, Spec #399 E17): die Aufsicht misst den Kontext jeder neuen
Modellantwort (``hooks.kontext``: input + cache_read + cache_creation) gegen die
Handoff-Grenze aus ``~/.claude/smart-zone.json`` (:func:`handoff_grenze`). Erreicht er
sie, startet :class:`Abloesung` einen Faden mit der respawn-Tür
``respawn_aufseher.aufseher_abloesen`` (Handoff + Start-Prompt ins Pane ``$TMUX_PANE``
anfordern). Exit 0 → :func:`abloesung_schreiben`; die Abbruch-Bedingung in ``wache.py``
beendet die Session und startet den Nachfolger. Fehlschlag (Exit 1/2, Ausnahme) →
neuer Versuch nach :data:`ABLOESE_ABSTAND_S`, höchstens :data:`ABLOESE_VERSUCHE_MAX`,
dann Warnung + Bau-Log ``blockiert``. Session-Ende stoppt den Faden vor dem Tippen.
Ohne tmux nur Warnung + Bau-Log-Zeile.

Der Aufpasser (#236) setzt ein stilles Aufseher-Fenster über ``fahre(session_id=…)``
mit ``--resume`` fort; die Gesprächs-ID steht in ``.to-spawn/sessions/wache-<S>.json``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import (
    anleitung,
    bau_log,
    hooks,
    melder,
    respawn,
    respawn_aufseher,
    sessions_datei,
    sitzungsjob,
    starter,
    startklar,
)

log = logging.getLogger("to_spawn.waechter_lauf")

_LIMIT_TEXT = re.compile(r"(reached|hit) your .*limit", re.IGNORECASE)
#: Uhrzeit-Angabe derselben Zeile: „· resets 5:40am (Europe/Berlin)“ (#254).
_RESET_TEXT = re.compile(
    r"resets?\s+(?:at\s+)?(?P<stunde>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<halb>am|pm)?"
    r"(?:\s*\((?P<zone>[^)]+)\))?",
    re.IGNORECASE,
)
TAKT_S = 5.0
#: Mindest-Wartezeit (s) auf den Aufsicht-Faden beim Session-Ende: ``bei_limit`` schreibt
#: über Git-Plumbing ins Ereignis-Protokoll (``bau_log.schreibe``) und mailt — unter Windows
#: dauert das länger als ein kurzer Test-Takt (``takt + 1``); im Leerlauf kehrt ``join`` sofort zurück.
AUFSICHT_JOIN_MIN_S = 30.0
#: Sekunden, nach denen ein fehlendes Transkript eine Warnung wert ist.
WARTE_TRANSKRIPT_S = 60.0
#: Puffer nach dem Reset, bevor der Aufseher weiterfährt (#254).
RESET_PUFFER_S = 120.0
#: Obergrenze der Pause. Darüber (z. B. Wochen-Limit) meldet der Aufseher wie bisher
#: und bleibt stehen — lieber ein Mensch als eine Pause über Tage.
MAX_WARTE_S = 6 * 3600.0
#: Sekunden, nach denen eine hängende Limit-Probe als „zu“ gilt (#1449, #892).
PROBE_TIMEOUT_S = 120.0
#: So weit darf ein Reset zurückliegen und noch gelten. Weiter zurück heißt: die Zeile
#: meint ein anderes Fenster — sonst startet der Aufseher im Takt des Puffers neu (F1).
RESET_TOLERANZ_S = 120.0
#: So oft pausiert der Aufseher in Folge. Danach steht er wie vor #254 — ein Limit,
#: das nach jedem Neustart sofort wieder greift, ist ein Fall für einen Menschen (F1).
MAX_PAUSEN = 3
#: Rückkehr aufs Haupt-Modell, wenn die Limit-Zeile keinen Reset nennt (#436): 5 h.
RUECKKEHR_VORGABE_S = 5 * 3600.0
#: Handoff-Grenzen in k-Token, wenn ``~/.claude/smart-zone.json`` fehlt oder schweigt.
HANDOFF_K_OPUS = 300
HANDOFF_K_NICHT_OPUS = 200
#: Umgebungs-Variable mit dem Pfad der Ablöse-Datei (setzt ``wache.py`` je Lauf).
ABLOESE_ENV = "TO_SPAWN_WACHE_ABLOESUNG"


def zahl_aus_umgebung(name: str, vorgabe: float) -> float:
    """Zahl aus einer Umgebungs-Variablen, nie negativ; Müll → ``vorgabe`` (F8)."""
    roh = (os.environ.get(name) or "").strip()
    if not roh:
        return vorgabe
    try:
        return max(0.0, float(roh))
    except ValueError:
        log.warning("%s=%r ist keine Zahl — es gilt %s.", name, roh, vorgabe)
        return vorgabe


def capo_aufruf(spec: int | str) -> str:
    """capo-Tick für den Weiter-Text des Aufsehers: Skill-Skript, keine Weiterleitung im Repo nötig."""
    return f"python {startklar.skill_pfad()}/skripte/capo.py {spec}"


def handoff_grenze(modell: str, heim: Path | None = None) -> int:
    """Handoff-Grenze in Token aus ``~/.claude/smart-zone.json`` (SSOT Doktrin Nr. 1).

    Opus-Modelle → ``haupt.handoff_k``, sonst ``haupt_nicht_opus.handoff_k``; fehlt die
    Datei oder der Wert, gelten :data:`HANDOFF_K_OPUS` / :data:`HANDOFF_K_NICHT_OPUS`.
    """
    opus = "opus" in modell.lower()
    schluessel, vorgabe = ("haupt", HANDOFF_K_OPUS) if opus else ("haupt_nicht_opus", HANDOFF_K_NICHT_OPUS)
    datei = (heim or Path.home()) / ".claude" / "smart-zone.json"
    try:
        daten: Any = json.loads(datei.read_text(encoding="utf-8"))
    except (OSError, ValueError) as fehler:
        log.info("Smart-Zone-Datei %s nicht lesbar (%s) — Grenze %s k.", datei, fehler, vorgabe)
        daten = {}
    abschnitt = daten.get(schluessel) if isinstance(daten, dict) else None
    wert = abschnitt.get("handoff_k") if isinstance(abschnitt, dict) else None
    if isinstance(wert, bool) or not isinstance(wert, (int, float)) or wert <= 0:
        wert = vorgabe
    return int(wert * 1000)


def abloesung_schreiben(ziel: Path, handoff: Path, start: str = "") -> None:
    """Ablöse-Datei ``{"handoff", "start"}`` schreiben — die einzige Schreibstelle (#436).

    ``start`` = Text des Start-Prompts (leer bei ``wache.py --abloesen``). Erst eine
    Nebendatei, dann umbenennen: die Abbruch-Bedingung in ``wache.py`` prüft nur, ob die
    Datei da ist, und darf nie eine halbe lesen.
    """
    neu = ziel.with_name(ziel.name + ".neu")
    neu.write_text(
        json.dumps({"handoff": str(handoff), "start": start}, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(neu, ziel)


def transkript_ordner(cwd: Path, heim: Path | None = None) -> Path:
    """Ordner, in den Claude Code die Transkripte einer Arbeitsmappe schreibt."""
    return (heim or Path.home()) / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def _texte(eintrag: dict[str, Any], werkzeug: bool = False) -> str:
    """Text-Blöcke eines Transkript-Eintrags; ``werkzeug`` nimmt die Eingaben von ``tool_use``
    (z. B. ``command``) mit, jeder Text-Wert eine Zeile (#372)."""
    inhalt = (eintrag.get("message") or {}).get("content")
    if isinstance(inhalt, str):
        return inhalt
    if not isinstance(inhalt, list):
        return ""
    teile: list[str] = []
    for b in inhalt:
        if not isinstance(b, dict):
            continue
        if b.get("type") == "text":
            teile.append(str(b.get("text") or ""))
        elif werkzeug and b.get("type") == "tool_use":
            offen: list[Any] = [b.get("input")]
            while offen:  # alle Text-Werte, auch verschachtelt (MultiEdit, TodoWrite)
                wert = offen.pop(0)
                if isinstance(wert, str):
                    teile.append(wert)
                elif isinstance(wert, dict):
                    offen.extend(wert.values())
                elif isinstance(wert, list):
                    offen.extend(wert)
    return ("\n" if werkzeug else " ").join(teile)


def _ist_fehlerzeile(eintrag: dict[str, Any]) -> bool:
    """Künstliche Assistent-Zeile von Claude Code (API-Fehler, 529, Credit, Limit …)."""
    return eintrag.get("type") == "assistant" and (
        bool(eintrag.get("isApiErrorMessage")) or (eintrag.get("message") or {}).get("model") == "<synthetic>"
    )


def ist_limit_zeile(eintrag: dict[str, Any]) -> bool:
    """Limit-Meldung von Claude Code (nicht: ein Zitat im Nutzer- oder Werkzeug-Text)."""
    if not _ist_fehlerzeile(eintrag):
        return False
    # ``error == "rate_limit"`` allein reicht nicht: auch kurze API-Drosselungen tragen es.
    return bool(_LIMIT_TEXT.search(_texte(eintrag)))


def ist_echte_antwort(eintrag: dict[str, Any]) -> bool:
    """Echte Modellantwort — künstliche Fehler-/Limit-Zeilen zählen nicht (#1449, #892)."""
    return eintrag.get("type") == "assistant" and not _ist_fehlerzeile(eintrag)


def _zone(name: str | None, rueckfall: tzinfo | None) -> tzinfo | None:
    """Zeitzone aus der Klammer der Limit-Zeile; unbekannter Name → Ortszeit.

    Unter Windows kennt Python die Zeitzonen nur mit dem Paket ``tzdata``. Fehlt es,
    landet jede Angabe hier im Rückfall — deshalb eine Warnung statt einer Debug-Zeile.
    """
    if name:
        try:
            return ZoneInfo(name.strip())
        except (ZoneInfoNotFoundError, ValueError) as fehler:
            log.warning(
                "Zeitzone %r unbekannt (%s) — es gilt die Ortszeit dieses Rechners. "
                "Unter Windows hilft „pip install tzdata“.",
                name,
                fehler,
            )
    return rueckfall


def _aus_quota(eintrag: dict[str, Any]) -> datetime | None:
    """``quotaLimits.resetsAt`` ist die genaue Quelle (Unix-Zeit) — sie schlägt den Text."""
    quota = eintrag.get("quotaLimits")
    wert = quota.get("resetsAt") if isinstance(quota, dict) else None
    if isinstance(wert, bool) or not isinstance(wert, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(wert), tz=UTC).astimezone()
    except (OSError, OverflowError, ValueError) as fehler:
        log.debug("resetsAt %r unbrauchbar (%s) — Text lesen.", wert, fehler)
        return None


def _aus_text(text: str, jetzt: datetime) -> datetime | None:
    """Uhrzeit aus „resets 5:40am (Europe/Berlin)“ — schon vorbei heißt: morgen."""
    treffer = _RESET_TEXT.search(text)
    if not treffer:
        return None
    stunde = int(treffer["stunde"])
    minute = int(treffer["minute"] or 0)
    halb = (treffer["halb"] or "").lower()
    if halb == "pm" and stunde < 12:
        stunde += 12
    elif halb == "am" and stunde == 12:
        stunde = 0
    elif not halb and 1 <= stunde <= 12:
        # „resets 7“ kann 7 Uhr oder 19 Uhr heißen — raten wäre bis zu 12 h daneben (F7).
        log.info("Uhrzeit %r ohne am/pm ist mehrdeutig — keine Pause.", treffer.group(0))
        return None
    if stunde > 23 or minute > 59:
        log.debug("Uhrzeit %s:%s aus der Limit-Zeile ist keine Zeit.", stunde, minute)
        return None
    ortszeit = jetzt.astimezone(_zone(treffer["zone"], jetzt.tzinfo))
    # ``fold=1``: an der Zeitumstellung gibt es die Stunde zweimal — erst nach der
    # zweiten ist das Limit wirklich offen (F7).
    ziel = ortszeit.replace(hour=stunde, minute=minute, second=0, microsecond=0, fold=1)
    if ziel <= ortszeit:
        ziel += timedelta(days=1)  # über Mitternacht hinweg
    return ziel


def reset_zeitpunkt(eintrag: dict[str, Any], jetzt: datetime | None = None) -> datetime | None:
    """Wann das Nutzungs-Limit wieder aufgeht; ``None``, wenn die Zeile es nicht sagt."""
    jetzt = jetzt or datetime.now().astimezone()
    return _aus_quota(eintrag) or _aus_text(_texte(eintrag), jetzt)


def warte_sekunden(
    ziel: datetime,
    *,
    jetzt: datetime | None = None,
    puffer: float = RESET_PUFFER_S,
    hoechstens: float = MAX_WARTE_S,
) -> float | None:
    """Sekunden bis ``ziel`` plus Puffer; ``None``, wenn das länger als ``hoechstens`` dauert."""
    jetzt = jetzt or datetime.now().astimezone()
    rest = (ziel - jetzt).total_seconds()
    if rest < -RESET_TOLERANZ_S:
        log.info(
            "Reset %s liegt %.0f s zurück — die Zeile meint ein anderes Fenster.",
            ziel,
            -rest,
        )
        return None
    sekunden = max(0.0, rest) + puffer
    if sekunden > hoechstens:
        log.info(
            "Reset erst %s (%.1f h) — das ist zu lang zum Warten.",
            ziel,
            sekunden / 3600.0,
        )
        return None
    return sekunden


def limit_offen(claude: str, modell: str, cwd: Path) -> bool:
    """Probe (#1449, #892): ist das Nutzungs-Limit von ``modell`` wieder offen?

    Ein kurzes ``claude -p`` ohne gespeicherte Session über dasselbe Programm und Abo;
    ``ANTHROPIC_API_KEY`` fliegt aus der Umgebung, die Probe rechnet nie über den
    API-Key ab. Offen = Exit 0 und kein Limit-Text. Jeder Fehler zählt als „zu“.
    """
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    try:
        lauf = starter.starte(
            [claude, "-p", "--model", modell, "--no-session-persistence", "Antworte nur: ok"],
            cwd=cwd,
            warten=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROBE_TIMEOUT_S,
            env=env,
        )
    except (OSError, subprocess.SubprocessError, starter.StartGesperrt) as fehler:
        log.info("Limit-Probe %s gescheitert (%s) — gilt als zu.", modell, fehler)
        return False
    antwort = f"{lauf.stdout or ''}\n{lauf.stderr or ''}"
    offen = lauf.returncode == 0 and not _LIMIT_TEXT.search(antwort)
    log.info("Limit-Probe %s: %s (Exit %s)", modell, "offen" if offen else "zu", lauf.returncode)
    return offen


def _warten(sekunden: float, takt: float, abbruch: Callable[[], bool] | None) -> bool:
    """Die Pause absitzen; ``False``, wenn ``abbruch`` vorher greift (z. B. Umzug, #212)."""
    ende = time.monotonic() + sekunden
    while True:
        if abbruch is not None and abbruch():
            return False
        rest = ende - time.monotonic()
        if rest <= 0:
            return True
        time.sleep(min(takt, rest))


class Aufsicht(threading.Thread):
    """Liest neue Zeilen einer Transkript-Datei ab Byte ``ab`` und meldet die erste Limit-Zeile.

    Mit ``grenze`` misst sie zusätzlich den Kontext jeder Modellantwort
    (``hooks.kontext``) und ruft ``bei_grenze(kontext)`` genau einmal, sobald er die
    Grenze erreicht (#436).
    """

    def __init__(
        self,
        datei: Path,
        ab: int,
        takt: float,
        bei_limit: Callable[[str], None],
        warte_s: float = WARTE_TRANSKRIPT_S,
        grenze: int | None = None,
        bei_grenze: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(name="waechter-aufsicht", daemon=True)
        self.datei = datei
        self.pos = ab
        self.takt = takt
        self.bei_limit = bei_limit
        self.warte_s = warte_s
        self.halt = threading.Event()
        #: Die gefundene Limit-Zeile — der Rückruf liest daraus die Reset-Uhrzeit (#254).
        self.limit_eintrag: dict[str, Any] | None = None
        self.grenze = grenze
        self.bei_grenze = bei_grenze
        #: Höchster gemessener Kontext dieser Session in Token (#436).
        self.kontext = 0
        self._grenze_gemeldet = False

    def _kontext_messen(self, eintrag: dict[str, Any]) -> None:
        messung = hooks.kontext([eintrag])
        if messung is None:
            return
        self.kontext = max(self.kontext, messung["spitze"])
        if self.grenze and self.bei_grenze is not None and not self._grenze_gemeldet and self.kontext >= self.grenze:
            self._grenze_gemeldet = True
            self.bei_grenze(self.kontext)

    def _neue_zeilen(self, rest: bytes) -> tuple[list[bytes], bytes]:
        try:
            with self.datei.open("rb") as strom:
                strom.seek(self.pos)
                stueck = strom.read()
        except OSError as fehler:
            log.debug("Transkript %s (noch) nicht lesbar: %s", self.datei, fehler)
            return [], rest
        self.pos += len(stueck)
        *zeilen, rest = (rest + stueck).split(b"\n")
        return zeilen, rest

    def _limit_in(self, zeilen: list[bytes]) -> bool:
        for roh in zeilen:
            try:
                eintrag = json.loads(roh.decode("utf-8", errors="replace"))
            except ValueError as fehler:
                log.debug("Transkript-Zeile unlesbar (%s): %.80r", fehler, roh)
                continue
            if not isinstance(eintrag, dict):
                continue
            self._kontext_messen(eintrag)
            if ist_limit_zeile(eintrag):
                self.limit_eintrag = eintrag
                self.bei_limit(_texte(eintrag)[:200] or str(eintrag.get("error")))
                return True
        return False

    def run(self) -> None:
        rest = b""
        beginn = time.monotonic()
        gewarnt = False
        while True:
            zuletzt = self.halt.is_set()  # nach dem Halt genau einmal nachlesen
            zeilen, rest = self._neue_zeilen(rest)
            if self._limit_in(zeilen) or zuletzt:
                return
            if not gewarnt and not self.datei.is_file() and time.monotonic() - beginn > self.warte_s:
                gewarnt = True
                log.warning(
                    "Transkript %s nach %.0f s nicht da — Limit-Erkennung blind.",
                    self.datei,
                    self.warte_s,
                )
            self.halt.wait(self.takt)


#: Denkstufe der Aufseher-Session, wenn die Konfig ``effort.waechter`` nichts sagt (Vorgabe des Menschen, 28.09.2026).
EFFORT = "medium"


def effort(konfig: dict[str, Any]) -> str:
    """Denkstufe des Aufsehers aus ``effort.waechter`` — eine Quelle für Aufseher und Takt-Lauf (#402)."""
    stufen = konfig.get("effort") if isinstance(konfig.get("effort"), dict) else {}
    return str(stufen.get("waechter") or EFFORT)


def _filter_flags(
    settings_pfad: Path | str | None,
    mcp_pfad: Path | str | None,
    chrome: bool | None,
) -> list[str]:
    """Optionale Skill-/MCP-Filter-Schalter für die Aufseher-Session (#412)."""
    flags: list[str] = []
    if settings_pfad:
        flags += ["--settings", str(settings_pfad)]
    if mcp_pfad:
        flags += ["--mcp-config", str(mcp_pfad), "--strict-mcp-config"]
    if chrome is False:
        flags.append("--no-chrome")
    return flags


def befehl(
    claude: str,
    modell: str,
    ausweich: str,
    remote_control: bool,
    spec: int,
    prompt: str,
    session_id: str | None = None,
    effort: str = "",
    *,
    settings_pfad: Path | str | None = None,
    mcp_pfad: Path | str | None = None,
    chrome: bool | None = None,
) -> list[str]:
    """Start-Befehl der Aufseher-Session (``effort`` → ``--effort``, Konfig ``effort.waechter``)."""
    cmd = [claude, "--model", modell]
    if effort:
        cmd += ["--effort", effort]
    if ausweich and ausweich != modell:
        cmd += ["--fallback-model", ausweich]
    if remote_control:
        cmd += ["--remote-control", f"Aufseher #{spec}"]
    cmd += _filter_flags(settings_pfad, mcp_pfad, chrome)
    if session_id:
        cmd += ["--session-id", session_id]
    return [*cmd, prompt]


def resume_befehl(
    claude: str,
    sid: str,
    modell: str,
    effort: str,
    remote_control: bool,
    spec: int,
    text: str,
    *,
    settings_pfad: Path | str | None = None,
    mcp_pfad: Path | str | None = None,
    chrome: bool | None = None,
) -> list[str]:
    """Fortsetzung eines Aufseher-Gesprächs mit denselben Flags wie beim Start."""
    cmd = [claude, "--resume", sid, "--model", modell]
    if effort:
        cmd += ["--effort", effort]
    if remote_control:
        cmd += ["--remote-control", f"Aufseher #{spec}"]
    cmd += _filter_flags(settings_pfad, mcp_pfad, chrome)
    return [*cmd, text]


def _starte(cmd: list[str], cwd: Path) -> subprocess.Popen[bytes]:
    """Aufseher-Session über die Start-Tür (unter Test nur Attrappen, #1406)."""
    return starter.starte(cmd, cwd=cwd)


def _beende(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def _log_repo(repo: Path) -> Path | None:
    """Bau-Log-Ziel: Regel des Skills (``TO_SPAWN_LOG_REPO``, fehlt der Ordner → ``None``)."""
    regel = getattr(bau_log, "log_repo", None)
    if callable(regel):
        ziel = regel(repo, versioniert=True)  # Ziel-Repo fürs Ereignis-Protokoll (#257, #903)
        return ziel if isinstance(ziel, Path) else None
    return repo


def _melde_wechsel(repo: Path, spec: int, sid: str, modell: str, ausweich: str, grund: str) -> None:
    """Mail zuerst, dann Zeile ins versionierte Bau-Log — nie ein Grund, den Neustart zu lassen."""
    try:
        melder.melden(
            repo,
            "waechter_ausweich",
            f"Aufseher #{spec} läuft auf Ausweich-Modell",
            f"Aufseher #{spec}: {modell} hat das Limit erreicht ({grund}) — weiter mit {ausweich}.",
            f"waechter_ausweich|{spec}|{sid}",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as fehler:
        log.warning("Aufseher #%s: Mail waechter_ausweich gescheitert: %s", spec, fehler)
    _log_zeile(repo, spec, "waechter_modell", von=modell, nach=ausweich, grund=grund)


def _log_zeile(repo: Path, spec: int, typ: str, **felder: Any) -> None:
    """Eine Zeile ins Ereignis-Protokoll — nie ein Grund, den Aufseher zu stoppen (#903)."""
    ziel = _log_repo(repo) or bau_log.log_rueckfall() or repo
    daten = dict(felder)
    grund_wert = str(daten.pop("grund", "") or "").strip()
    zeile_text = str(daten.get("zeile") or "").strip()
    was_text = grund_wert or zeile_text or f"Aufseher-Ereignis {typ}"
    grund_text = grund_wert or zeile_text or f"Aufseher #{spec}: {typ}"
    kontext_roh = daten.get("kontext")
    kontextstand: float | int = (
        round(kontext_roh / 1000, 1)
        if isinstance(kontext_roh, (int, float)) and not isinstance(kontext_roh, bool) and kontext_roh > 0
        else 0
    )
    try:
        bau_log.schreibe(
            typ,
            repo=ziel,
            ticket=spec,
            wer="aufseher",
            was=was_text,
            session=f"waechter-{spec}",
            commit=bau_log.git_kopf_kurz(ziel, spec),
            grund=grund_text,
            kontextstand=kontextstand,
            **daten,
        )
    except (OSError, ValueError, TimeoutError) as fehler:
        log.warning(
            "Aufseher #%s: Bau-Log-Zeile %s nicht geschrieben (%s) — Aufseher läuft weiter.",
            spec,
            typ,
            fehler,
        )


def _melde_pause(
    repo: Path,
    spec: int,
    sid: str,
    modell: str,
    ziel: datetime,
    sekunden: float,
    grund: str,
    runde: int,
) -> None:
    """Mail und Bau-Log-Zeile vor der Limit-Pause (#254).

    Die Runde steht im Melde-Schlüssel: sonst entprellt der Melder die zweite Pause
    derselben Session weg und eine Schleife liefe unsichtbar (F6).
    """
    bis = f"{ziel.astimezone():%d.%m. %H:%M}"
    try:
        melder.melden(
            repo,
            "waechter_pause",
            f"Aufseher #{spec} pausiert bis {bis}",
            f"Aufseher #{spec}: {modell} hat das Limit erreicht ({grund}). "
            f"Pause {runde} von {MAX_PAUSEN} bis {bis} ({sekunden / 60:.0f} min), "
            "danach fährt er selbst weiter.",
            f"waechter_pause|{spec}|{sid}|{runde}|{int(ziel.timestamp())}",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as fehler:
        log.warning("Aufseher #%s: Mail waechter_pause gescheitert: %s", spec, fehler)
    _log_zeile(
        repo,
        spec,
        "waechter_pause",
        modell=modell,
        bis=bis,
        sekunden=round(sekunden, 1),
        runde=runde,
        grund=grund,
    )


def _melde_stillstand(repo: Path, spec: int, sid: str, modell: str, text: str, grund: str) -> None:
    """Aufseher bleibt stehen: Spur im Bau-Log (F5) vor der Mail wie vor #254.

    Das Bau-Log wird vor der ``session_tot``-Mail geschrieben, damit die ``blockiert``-Zeile
    auch dann sicher im Ereignis-Protokoll steht, wenn die Session direkt auf die Mail hin endet.
    """
    _log_zeile(repo, spec, "blockiert", modell=modell, grund=grund)
    try:
        raus = melder.melden(
            repo,
            "session_tot",
            f"Aufseher #{spec} steht",
            f"Aufseher #{spec} hat auch auf dem Ausweich-Modell {modell} das Limit erreicht: {text}",
            f"session_tot|waechter|{spec}|{sid}|{datetime.now().astimezone():%Y-%m-%d}",
        )
    except (OSError, ValueError, subprocess.SubprocessError) as fehler:
        raus = False
        log.warning("Aufseher #%s: Mail session_tot gescheitert: %s", spec, fehler)
    if not raus:
        log.warning(
            "Aufseher #%s steht (%s) und es ging KEINE Mail raus — nur diese Zeile.",
            spec,
            grund,
        )


def _abloesen(
    repo: Path,
    spec: int,
    cwd: Path,
    kontext: int,
    grenze: int,
    laeuft: Callable[[], bool],
    *,
    werkzeug: respawn.Werkzeug | None = None,
    warte_max: float = respawn.WARTE_MAX_VORGABE,
) -> bool:
    """Ein Ablöse-Versuch über die respawn-Tür (läuft im Faden von :class:`Abloesung`, #436).

    Exit 0 und die Session läuft noch → Ablöse-Datei (Pfad aus :data:`ABLOESE_ENV`);
    die Abbruch-Bedingung in ``wache.py`` beendet dann die Session und startet den
    Nachfolger. Die Bau-Log-Zeile steht vor der Ablöse-Datei, damit sie das Ende der
    Session sicher überlebt. Rückgabe ``True`` = Fehlschlag, ein neuer Versuch kann
    helfen (respawn Exit 1/2); ``False`` = erledigt oder Wiederholen sinnlos.
    """
    pane = (os.environ.get("TMUX_PANE") or "").strip()
    if not pane:
        zeile = "keine Ablösung: TMUX_PANE fehlt (kein tmux-Fenster, respawn nur auf dem Bau-Server)"
        log.warning("Aufseher #%s: Kontext %s ≥ Grenze %s — %s.", spec, kontext, grenze, zeile)
        _log_zeile(repo, spec, "aufseher_abloesung", kontext=kontext, grenze=grenze, exit=None, zeile=zeile)
        return False
    log.warning(
        "Aufseher #%s: Kontext %s ≥ Grenze %s — Ablösung über respawn (Pane %s).",
        spec,
        kontext,
        grenze,
        pane,
    )
    erg = respawn_aufseher.aufseher_abloesen(cwd, spec, pane, werkzeug=werkzeug, warte_max=warte_max)
    ziel = (os.environ.get(ABLOESE_ENV) or "").strip()
    zeile = erg.zeile
    schreiben = erg.exit == 0 and erg.handoff is not None
    if schreiben and not ziel:
        zeile += f" — aber {ABLOESE_ENV} fehlt, kein Nachfolger"
        schreiben = False
    elif schreiben and not laeuft():
        # Session endete im Fenster → wiederholbar: die nächste Session darf neu ablösen.
        zeile += " — Session schon beendet, kein Nachfolger"
        _log_zeile(repo, spec, "aufseher_abloesung", kontext=kontext, grenze=grenze, exit=erg.exit, zeile=zeile)
        log.warning("Aufseher #%s: %s", spec, zeile)
        return True
    _log_zeile(repo, spec, "aufseher_abloesung", kontext=kontext, grenze=grenze, exit=erg.exit, zeile=zeile)
    if not schreiben or erg.handoff is None:
        log.warning("Aufseher #%s: %s", spec, zeile)
        return erg.exit != respawn.EXIT_OK
    try:
        abloesung_schreiben(Path(ziel), erg.handoff, erg.start_prompt)
    except OSError as fehler:
        log.error("Aufseher #%s: Ablöse-Datei %s nicht geschrieben: %s", spec, ziel, fehler)
        return True
    return False


#: Höchstens so viele Ablöse-Versuche je :func:`fahre`; danach Warnung + Bau-Log ``blockiert``
#: (ein Mensch muss ran). Test-Naht: ``TO_SPAWN_ABLOESE_VERSUCHE``.
ABLOESE_VERSUCHE_MAX = 3
#: Mindestabstand (s) zwischen zwei Ablöse-Versuchen — der Aufseher soll nach einem
#: Weiter-Auftrag erst ein paar Ticks arbeiten. Test-Naht: ``TO_SPAWN_ABLOESE_ABSTAND_S``.
ABLOESE_ABSTAND_S = 600.0
#: Wie lange ein Versuch auf Handoff + Start-Prompt wartet (Vorgabe der respawn-Tür).
#: Test-Naht: ``TO_SPAWN_ABLOESE_WARTE_S``.
ABLOESE_WARTE_S = respawn.WARTE_MAX_VORGABE


class _StoppWerkzeug:
    """tmux-Werkzeug des Ablöse-Fadens: nach Session-Ende (``stopp``) wird nichts mehr getippt.

    ``tippen`` und ``schlafen`` prüfen das Signal und brechen mit ``respawn._Abbruch`` ab —
    so landet nie ein Weiter-Auftrag in einer neuen Session im selben Pane. Ein begonnener
    Auftrag wird samt Enter fertig getippt (kein halber Text im Pane); der Stopp greift danach.

    Hülle statt Unterklasse: das innere Werkzeug entsteht erst beim Bau aus
    ``respawn.TmuxWerkzeug``. Eine Unterklasse band die Basis schon beim Import dieses
    Moduls — war ``respawn.TmuxWerkzeug`` da gerade ersetzt (Test-Naht der CLI), brach
    der Import mit ``TypeError``. Alle übrigen Aufrufe reicht ``__getattr__`` durch; das
    innere ``schlafen`` zeigt auf das stopp-bewusste, wie es eine Unterklasse täte.
    """

    def __init__(self, stopp: threading.Event) -> None:
        self._stopp = stopp
        self._tippt = False
        self._innen = respawn.TmuxWerkzeug()
        self._innen.schlafen = self.schlafen  # type: ignore[method-assign]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._innen, name)

    def _pruefen(self) -> None:
        if self._stopp.is_set():
            raise respawn._Abbruch(respawn.EXIT_NICHT_BEWIESEN, "Session beendet — Ablösung gestoppt")

    def tippen(self, ziel: str, text: str) -> None:
        self._pruefen()
        self._tippt = True
        try:
            self._innen.tippen(ziel, text)
        finally:
            self._tippt = False
        self._pruefen()

    def schlafen(self, s: float) -> None:
        if self._tippt:
            time.sleep(s)  # zwischen Einfügen und Enter nie abbrechen
            return
        if self._stopp.wait(s):
            self._pruefen()


class Abloesung:
    """Ablöse-Versuche des Aufsehers je :func:`fahre` (#436): ein Faden, wiederholbar, stoppbar.

    :meth:`ausloesen` (Aufsicht an der Grenze) startet den Faden, falls keiner läuft und
    weder erledigt noch aufgegeben. Der Faden versucht es bis zu ``versuche_max`` Mal,
    zwischen zwei Versuchen mindestens ``abstand_s`` Sekunden; Ausnahmen der respawn-Tür
    zählen als Fehlschlag. :meth:`stoppen` (Session-Ende) hält ihn an, bevor er tippt.
    """

    def __init__(
        self,
        repo: Path,
        spec: int,
        cwd: Path,
        *,
        versuche_max: int | None = None,
        abstand_s: float | None = None,
        warte_s: float | None = None,
    ) -> None:
        self.repo, self.spec, self.cwd = repo, spec, cwd
        self.versuche_max = (
            versuche_max
            if versuche_max is not None
            else int(zahl_aus_umgebung("TO_SPAWN_ABLOESE_VERSUCHE", ABLOESE_VERSUCHE_MAX))
        )
        self.abstand_s = (
            abstand_s if abstand_s is not None else zahl_aus_umgebung("TO_SPAWN_ABLOESE_ABSTAND_S", ABLOESE_ABSTAND_S)
        )
        self.warte_s = (
            warte_s if warte_s is not None else zahl_aus_umgebung("TO_SPAWN_ABLOESE_WARTE_S", ABLOESE_WARTE_S)
        )
        self.versuche = 0
        self.fertig = False  # erledigt oder aufgegeben — nie wieder auslösen
        self.faden: threading.Thread | None = None
        self._letzter: float | None = None  # monotonic des letzten Versuchs
        self._stopp = threading.Event()
        self._sperre = threading.Lock()
        self._faden_stopp: threading.Event | None = None  # Stopp-Signal des laufenden Fadens
        # Vorgemerkte Ablösung, solange der Faden einer beendeten Session noch hängt.
        self._nachholen: tuple[Callable[[], int], int, Callable[[], bool]] | None = None

    def ausloesen(self, kontext: Callable[[], int], grenze: int, laeuft: Callable[[], bool]) -> None:
        """Faden starten, wenn erlaubt; sonst nichts (läuft schon / fertig / Obergrenze).

        Hängt noch der Faden einer beendeten Session (tmux bis 30 s), wird die Ablösung
        vorgemerkt und beim Ende des alten Fadens nachgeholt — die Aufsicht meldet die
        Grenze nur einmal, ein stilles Verwerfen hieße: nie wieder Ablösung.
        """
        with self._sperre:
            if self.fertig or self.versuche >= self.versuche_max:
                return
            if self.faden is not None and self.faden.is_alive():
                if self._faden_stopp is not self._stopp:
                    log.warning(
                        "Aufseher #%s: alter Ablöse-Faden läuft noch — Ablösung wird nachgeholt.",
                        self.spec,
                    )
                    self._nachholen = (kontext, grenze, laeuft)
                return
            self._starten(kontext, grenze, laeuft)

    def _starten(self, kontext: Callable[[], int], grenze: int, laeuft: Callable[[], bool]) -> None:
        """Faden mit dem Stopp-Signal der laufenden Session starten (nur unter ``_sperre``)."""
        self._faden_stopp = self._stopp
        self.faden = threading.Thread(
            target=self._lauf,
            args=(self._stopp, kontext, grenze, laeuft),
            name="waechter-abloesung",
            daemon=True,
        )
        self.faden.start()

    def stoppen(self, timeout: float) -> None:
        """Session-Ende: Stop-Signal, Faden abwarten; danach darf eine neue Session neu auslösen."""
        with self._sperre:
            stopp, faden = self._stopp, self.faden
            self._stopp = threading.Event()
            self._nachholen = None  # Vormerkung galt der beendeten Session
        stopp.set()
        if faden is not None:
            faden.join(timeout)
            if faden.is_alive():
                log.warning("Aufseher #%s: Ablöse-Faden nach %.0f s nicht beendet.", self.spec, timeout)

    def _lauf(
        self,
        stopp: threading.Event,
        kontext: Callable[[], int],
        grenze: int,
        laeuft: Callable[[], bool],
    ) -> None:
        try:
            self._versuche(stopp, kontext, grenze, laeuft)
        finally:
            with self._sperre:
                nach, self._nachholen = self._nachholen, None
                if nach is not None and not self.fertig and self.versuche < self.versuche_max:
                    self._starten(*nach)

    def _gestoppt(self, nummer: int, vorher: float | None) -> None:
        """Session endete mitten im Versuch: kein Fehlschlag, zählt nicht auf die Obergrenze."""
        with self._sperre:
            self.versuche -= 1
            self._letzter = vorher
        log.info("Aufseher #%s: Ablöse-Versuch %s gestoppt — Session beendet.", self.spec, nummer)

    def _versuche(
        self,
        stopp: threading.Event,
        kontext: Callable[[], int],
        grenze: int,
        laeuft: Callable[[], bool],
    ) -> None:
        while True:
            rest = 0.0 if self._letzter is None else self._letzter + self.abstand_s - time.monotonic()
            if stopp.wait(max(0.0, rest)):
                return
            with self._sperre:
                vorher = self._letzter
                self.versuche += 1
                self._letzter = time.monotonic()
                nummer = self.versuche
            gemessen = kontext()
            try:
                fehlschlag = _abloesen(
                    self.repo,
                    self.spec,
                    self.cwd,
                    gemessen,
                    grenze,
                    laeuft,
                    werkzeug=_StoppWerkzeug(stopp),
                    warte_max=self.warte_s,
                )
            except (OSError, UnicodeDecodeError, respawn._Abbruch) as fehler:
                if stopp.is_set():
                    self._gestoppt(nummer, vorher)
                    return
                zeile = f"Ablöse-Versuch {nummer} gescheitert: {type(fehler).__name__}: {fehler}"
                log.error("Aufseher #%s: %s", self.spec, zeile)
                _log_zeile(
                    self.repo,
                    self.spec,
                    "aufseher_abloesung",
                    kontext=gemessen,
                    grenze=grenze,
                    exit=respawn.EXIT_NICHT_BEWIESEN,
                    zeile=zeile,
                )
                fehlschlag = True
            if not fehlschlag:
                self.fertig = True
                return
            if stopp.is_set() or not laeuft():
                self._gestoppt(nummer, vorher)
                return
            if nummer >= self.versuche_max:
                self.fertig = True
                grund = f"Ablösung {nummer}× gescheitert (Obergrenze) — Aufseher läuft über der Grenze weiter"
                log.warning("Aufseher #%s: %s.", self.spec, grund)
                _log_zeile(self.repo, self.spec, "blockiert", grund=grund, versuche=nummer)
                return


#: So viele Byte vom Transkript-Ende reichen für die letzte Gesprächszeile.
_RUHE_ENDE_BYTES = 256 * 1024


def session_ruhig(datei: Path, takt: float, jetzt: float | None = None) -> bool:
    """Session ruhig = gefahrlos beendbar (Modell-Rückkehr, #436): kein laufender Tool-Aufruf.

    Ruhig heißt: Transkript seit mindestens ``takt`` Sekunden unverändert UND die letzte
    Gesprächszeile (``assistant``/``user``) ist eine Assistent-Antwort ohne ``tool_use``.
    Kein Transkript oder keine Gesprächszeile → ruhig (nichts läuft, was brechen könnte).
    """
    try:
        stand = datei.stat()
        if (jetzt if jetzt is not None else time.time()) - stand.st_mtime < takt:
            return False
        with datei.open("rb") as fh:
            fh.seek(max(0, stand.st_size - _RUHE_ENDE_BYTES))
            ende = fh.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        return True
    except OSError as fehler:
        log.warning("Ruhe-Prüfung: %s nicht lesbar: %s", datei, fehler)
        return False
    for zeile in reversed(ende.splitlines()):
        try:
            eintrag = json.loads(zeile)
        except ValueError:
            continue
        if not isinstance(eintrag, dict) or eintrag.get("type") not in ("assistant", "user"):
            continue
        if eintrag["type"] != "assistant":
            return False  # Nutzer-/Tool-Ergebnis zuletzt → Modell arbeitet
        nachricht = eintrag.get("message")
        inhalt = nachricht.get("content") if isinstance(nachricht, dict) else None
        bloecke = inhalt if isinstance(inhalt, list) else []
        return not any(isinstance(b, dict) and b.get("type") == "tool_use" for b in bloecke)
    return True


def _rueckkehr_ab(eintrag: dict[str, Any] | None, puffer: float) -> float:
    """Unix-Zeit, ab der das Haupt-Modell wieder darf: Reset + Puffer, sonst jetzt + 5 h."""
    ziel = reset_zeitpunkt(eintrag or {})
    sekunden = warte_sekunden(ziel, puffer=puffer, hoechstens=float("inf")) if ziel is not None else None
    return time.time() + (RUECKKEHR_VORGABE_S if sekunden is None else sekunden)


class _WeckSignal(Protocol):
    """Schmale Naht für den PC-Wecker (#998): meldet ausstehende Aufseher-Weckrufe."""

    def ausstehend(self) -> bool: ...
    def abholen(self) -> str | None: ...


def fahre(
    *,
    claude: str,
    spec: int,
    prompt: str,
    modell: str,
    ausweich: str,
    remote_control: bool,
    repo: Path,
    cwd: Path,
    takt: float = TAKT_S,
    abbruch: Callable[[], bool] | None = None,
    weck_signal: _WeckSignal | None = None,
    session_id: str | None = None,
    puffer: float = RESET_PUFFER_S,
    hoechstens: float = MAX_WARTE_S,
    effort: str = "",
    grenze: int | None = None,
    settings_pfad: Path | str | None = None,
    mcp_pfad: Path | str | None = None,
    chrome: bool | None = None,
) -> int:
    """Aufseher starten und beaufsichtigen; Rückgabe = Exit-Code der letzten Session.

    ``abbruch`` (optional) wird je Takt gefragt; ``True`` beendet die Session mit Exit 0.
    ``session_id`` (Aufpasser, #236 R1): vorhandenes Gespräch per ``--resume`` fortsetzen
    statt frisch zu starten — nur wenn das Transkript noch da ist, sonst Exit 2.
    Die Gesprächs-ID landet in ``<repo>/.to-spawn/sessions/wache-<S>.json`` (R2).
    Auf dem Ausweich-Modell wartet der Aufseher das Limit aus, wenn die Limit-Zeile
    eine Reset-Uhrzeit nennt (#254): ``puffer`` Sekunden obendrauf, länger als
    ``hoechstens`` wird nie gewartet. Nach dem Limit kehrt der Aufseher aufs Haupt-Modell
    ``modell`` zurück (#436). ``grenze`` (Token, Test-Naht): Handoff-Grenze für die
    erzwungene Ablösung; ``None`` → :func:`handoff_grenze` des laufenden Modells.
    """
    haupt = modell
    rueckkehr_ab: float | None = None  # Unix-Zeit, ab der das Haupt-Modell wieder darf
    abloesung = Abloesung(repo, spec, cwd)  # Ablöse-Versuche je fahre(), über Sessions hinweg
    if session_id:
        sid = session_id
        transkript = transkript_ordner(cwd) / f"{sid}.jsonl"
        if not transkript.is_file():
            log.error(
                "Aufseher #%s --resume %s: Transkript %s fehlt — kein Start.",
                spec,
                sid,
                transkript,
            )
            return 2
        cmd = resume_befehl(
            claude,
            sid,
            modell,
            effort,
            remote_control,
            spec,
            f"Aufpasser: Weiter als Bau-Aufseher Spec #{spec} genau dort, wo du warst — "
            f"nächster Tick wie gehabt. {anleitung.aufseher_befugnis(startklar.skill_pfad())}",
            settings_pfad=settings_pfad,
            mcp_pfad=mcp_pfad,
            chrome=chrome,
        )
    else:
        sid = str(uuid.uuid4())
        cmd = befehl(
            claude,
            modell,
            ausweich,
            remote_control,
            spec,
            prompt,
            session_id=sid,
            effort=effort,
            settings_pfad=settings_pfad,
            mcp_pfad=mcp_pfad,
            chrome=chrome,
        )
    sessions_datei.schreiben(repo, f"wache-{spec}", sid, cwd, 1)
    pausen = 0  # Limit-Pausen dieser Session (Obergrenze MAX_PAUSEN, F1)
    while True:
        datei = transkript_ordner(cwd) / f"{sid}.jsonl"
        ab = datei.stat().st_size if datei.is_file() else 0
        proc = _starte(cmd, cwd)
        # Job hält den ganzen Baum, auch Git-Bash-Kinder; Blockende beendet den Rest (#122).
        with sitzungsjob.gebunden(proc):
            limit = threading.Event()
            gruende: list[str] = []
            pause: list[tuple[datetime, float]] = []
            auf_ausweich = not ausweich or modell == ausweich
            # Der Rückruf braucht die ganze Limit-Zeile (Reset-Uhrzeit, #254); die Aufsicht
            # legt sie vorher in ``limit_eintrag`` ab, deshalb wird sie zuerst gebaut.
            aufsicht = Aufsicht(datei, ab, takt, lambda _text: None, grenze=grenze or handoff_grenze(modell))

            def bei_grenze(
                _kontext: int,
                _proc: subprocess.Popen[bytes] = proc,
                _aufsicht: Aufsicht = aufsicht,
            ) -> None:
                abloesung.ausloesen(lambda: _aufsicht.kontext, _aufsicht.grenze or 0, lambda: _proc.poll() is None)

            aufsicht.bei_grenze = bei_grenze

            def bei_limit(
                text: str,
                _proc: subprocess.Popen[bytes] = proc,
                _auf: bool = auf_ausweich,
                _gruende: list[str] = gruende,
                _limit: threading.Event = limit,
                _modell: str = modell,
                _pause: list[tuple[datetime, float]] = pause,
                _aufsicht: Aufsicht = aufsicht,
                _runde: int = pausen + 1,
            ) -> None:
                _gruende.append(text)
                _limit.set()
                log.warning("Aufseher #%s: Nutzungs-Limit erkannt (%s) — %s", spec, _modell, text)
                if not _auf:
                    _beende(_proc)
                    return
                ziel = reset_zeitpunkt(_aufsicht.limit_eintrag or {})
                wartezeit = warte_sekunden(ziel, puffer=puffer, hoechstens=hoechstens) if ziel is not None else None
                if _runde > MAX_PAUSEN:
                    # Limit greift nach jedem Neustart sofort wieder — hier hilft nur ein Mensch (F1).
                    _melde_stillstand(
                        repo,
                        spec,
                        sid,
                        _modell,
                        text,
                        f"{MAX_PAUSEN} Pausen in Folge halfen nicht",
                    )
                    return
                if ziel is None or wartezeit is None:
                    # Keine brauchbare Uhrzeit → wie vor #254: melden, Fenster stehen lassen.
                    _melde_stillstand(repo, spec, sid, _modell, text, "keine brauchbare Reset-Uhrzeit")
                    return
                _pause.append((ziel, wartezeit))
                _beende(_proc)

            aufsicht.bei_limit = bei_limit
            aufsicht.start()
            zurueck = False
            geweckt: str | None = None
            while True:
                try:
                    rc = proc.wait(timeout=takt)
                    break
                except subprocess.TimeoutExpired:
                    if abbruch is not None and abbruch():
                        log.info(
                            "Aufseher #%s: Abbruch-Bedingung erfüllt — Session wird beendet.",
                            spec,
                        )
                        aufsicht.halt.set()
                        _beende(proc)
                        abloesung.stoppen(timeout=takt + 1)
                        return 0
                    if (
                        rueckkehr_ab is not None
                        and modell != haupt
                        and time.time() >= rueckkehr_ab
                        and session_ruhig(datei, takt)
                    ):
                        log.info("Aufseher #%s: Limit vorbei — zurück von %s auf %s.", spec, modell, haupt)
                        zurueck = True
                        aufsicht.halt.set()
                        _beende(proc)
                        rc = 0
                        break
                    if (
                        weck_signal is not None
                        and weck_signal.ausstehend()
                        and datei.is_file()
                        and session_ruhig(datei, takt)
                    ):
                        weck_text = weck_signal.abholen()
                        if weck_text:
                            log.info(
                                "Aufseher #%s: PC-Weckruf — Session ruhig, fahre per --resume fort (%s).",
                                spec,
                                weck_text[:80],
                            )
                            geweckt = weck_text
                            aufsicht.halt.set()
                            _beende(proc)
                            rc = 0
                            break
            aufsicht.halt.set()
            aufsicht_warte = max(takt + 1, AUFSICHT_JOIN_MIN_S)
            aufsicht.join(timeout=aufsicht_warte)
            if aufsicht.is_alive():
                log.warning("Aufseher #%s: Aufsicht-Faden nach %.1f s nicht beendet.", spec, aufsicht_warte)
            abloesung.stoppen(timeout=takt + 1)  # Session vorbei: Ablöse-Faden tippt nichts mehr
        if zurueck:
            _log_zeile(repo, spec, "waechter_modell", von=modell, nach=haupt, grund="Limit vorbei")
            cmd = resume_befehl(
                claude,
                sid,
                haupt,
                effort,
                remote_control,
                spec,
                f"Weiter als Bau-Aufseher Spec #{spec}: Das Nutzungs-Limit von {haupt} ist vorbei, "
                f"Modell-Wechsel {modell} → {haupt}. Nächster Tick wie gehabt "
                f"({capo_aufruf(spec)}).",
                settings_pfad=settings_pfad,
                mcp_pfad=mcp_pfad,
                chrome=chrome,
            )
            modell = haupt
            rueckkehr_ab = None
            continue
        if geweckt is not None:
            cmd = resume_befehl(
                claude,
                sid,
                modell,
                effort,
                remote_control,
                spec,
                f"{geweckt} Hinweis (PC-Wecker): Nach dieser Reaktion deinen normalen "
                f"ScheduleWakeup-Takt wieder setzen ({capo_aufruf(spec)}).",
                settings_pfad=settings_pfad,
                mcp_pfad=mcp_pfad,
                chrome=chrome,
            )
            continue
        if not limit.is_set() or (auf_ausweich and not pause):
            return rc

        grund = gruende[0] if gruende else "Nutzungs-Limit"
        if auf_ausweich:
            ziel, wartezeit = pause[0]
            pausen += 1
            _melde_pause(repo, spec, sid, modell, ziel, wartezeit, grund, pausen)
            log.warning(
                "Aufseher #%s: Limit-Pause bis %s (%.0f s) — danach fährt er selbst weiter.",
                spec,
                ziel,
                wartezeit,
            )
            if not _warten(wartezeit, takt, abbruch):
                log.info("Aufseher #%s: Abbruch während der Limit-Pause.", spec)
                return 0
            _log_zeile(
                repo,
                spec,
                "waechter_weiter",
                modell=modell,
                pause_s=round(wartezeit, 1),
                runde=pausen,
            )
            if modell != haupt and (rueckkehr_ab is None or time.time() >= rueckkehr_ab):
                # Limit des Haupt-Modells ist offen → zurück aufs Haupt-Modell (#436);
                # sonst bleibt der Aufseher auf dem Ausweich-Modell.
                _log_zeile(repo, spec, "waechter_modell", von=modell, nach=haupt, grund="Limit-Pause vorbei")
                modell = haupt
                rueckkehr_ab = None
            cmd = resume_befehl(
                claude,
                sid,
                modell,
                effort,
                remote_control,
                spec,
                f"Weiter als Bau-Aufseher Spec #{spec}: Das Nutzungs-Limit ist seit "
                f"{ziel.astimezone():%H:%M} wieder offen, die Pause ist vorbei. "
                f"Nächster Tick wie gehabt ({capo_aufruf(spec)}); "
                f"{bau_log.log_im_repo(repo, spec)} beim nächsten Handoff-Commit mitnehmen.",
                settings_pfad=settings_pfad,
                mcp_pfad=mcp_pfad,
                chrome=chrome,
            )
            continue

        _melde_wechsel(repo, spec, sid, modell, ausweich, grund)
        weiter = (
            f"Weiter als Bau-Aufseher Spec #{spec}: Modell-Wechsel {modell} → {ausweich} wegen Nutzungs-Limit. "
            f"Nächster Tick wie gehabt ({capo_aufruf(spec)}); "
            f"{bau_log.log_im_repo(repo, spec)} beim nächsten Handoff-Commit mitnehmen."
        )
        rueckkehr_ab = _rueckkehr_ab(aufsicht.limit_eintrag, puffer)
        modell = ausweich
        cmd = resume_befehl(
            claude,
            sid,
            ausweich,
            effort,
            remote_control,
            spec,
            weiter,
            settings_pfad=settings_pfad,
            mcp_pfad=mcp_pfad,
            chrome=chrome,
        )
