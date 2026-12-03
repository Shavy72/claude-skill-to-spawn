"""Befugnis einer Bau-Session: wer entscheidet was (#278, Lastenheft L8 A43–A49).

Einzige Stelle der Klassen-Tabelle. Aufrufer fragen nur:

- :func:`start_text` — Abschnitt für den Platzhalter ``{BEFUGNIS}`` im Bau-Prompt
  (gefüllt in ``skripte/bau.py``); die Ablöse-SOP lässt ihn wörtlich in den Startprompt
  der Folgesession übernehmen (Kopf :data:`KOPF`).
- :data:`HANDLUNGEN` — die gesperrten Handlungen (Klasse 2); eine Frage ist Klasse 2 nur, wenn
  die Session eine davon selbst erklärt (``frage --handlung …``), nie nach Wörtern im Text (#1031).
- :func:`einordnen` — festes Raster ``(ziel, art, gesichert) -> 1|2|3``.
- :func:`handlung_klasse_2` — steht in einem Verlauf (Befehle, Werkzeuge, Pfade) eine
  Klasse-2-Handlung? (Befehls-Katalog nur hier, PR 374 Runde 9)
- :func:`aufseher_text` — Befugnis-Abschnitt beider Aufseher-Texte (Takt + Dauer-Aufseher):
  Klasse-2-Pflicht, Briefkasten-Weg, Umgehungs-Verbot.
- :func:`klasse_2_erkennung` — Klasse 2 samt ihren Handlungen als ein Text (für jede Liste
  „was ist Live/Kosten/Konto“ außerhalb dieses Moduls).
  Ort, Format und Lesen/Schreiben des Briefkastens gehören allein in ``to_spawn/briefkasten.py``.

Klasse 1 = die Session entscheidet selbst und hält es fest · Klasse 2 = nie ohne den
Nutzer, auch der Aufseher entscheidet nicht · Klasse 3 = alles andere und jeder Zweifel
zwischen 1 und 2 → Briefkasten an den Aufseher, nie eine Frage an den Nutzer.
"""

from __future__ import annotations

import os
import posixpath
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

#: Kopf des Abschnitts — an ihm erkennt die Ablöse-SOP, was wörtlich mitwandert.
KOPF = "Befugnis (wer entscheidet, gilt als Wort des Nutzers aus diesem Start-Auftrag):"

#: Was der Aufseher mit Klasse 2 tut — die eine Wendung für jeden Aufseher-Text und jeden Takt-Eintrag.
KLASSE_2_WEITERGABE = "nie selbst freigeben, geht an den Nutzer"
#: Anfang des Ticket-Kommentars an den Nutzer — der Takt erkennt daran (mit der id) den Beleg (#315).
KLASSE_2_KOMMENTAR = "Aufseher: braucht den Nutzer"


@dataclass(frozen=True)
class _Regel:
    """Eine Zeile der Tabelle; Klasse 1 trifft nur auf ausdrücklich gelistete Ziele und Arten."""

    klasse: int
    text: str
    ziele: frozenset[str] | None
    arten: frozenset[str] | None
    braucht_sicherung: bool = False


#: Die gesperrten Handlungen (Klasse 2, nie ohne den Nutzer): Live schalten, Kosten auslösen,
#: Konten echter Personen ändern, echte Daten löschen. Eine Frage ist nur Klasse 2, wenn die Session
#: eine davon selbst erklärt (``frage --handlung …``) — nie nach Wörtern im Fragetext (#1031).
HANDLUNGEN = ("live", "kosten", "konto", "löschen")

#: Ziel-Namen, die exakt (nach :func:`_norm`) Live meinen — keine Teilwort-Suche.
_LIVE_ALIAS = frozenset({"live", "prod", "produktion", "production", "vps"})

_KLASSE_2 = _Regel(
    2,
    "Live schalten, Kosten auslösen, Konten echter Personen ändern, echte Daten löschen",
    frozenset(HANDLUNGEN) | _LIVE_ALIAS,
    frozenset(HANDLUNGEN),
)
_KLASSE_2_ZIELE: frozenset[str] = _KLASSE_2.ziele or frozenset()
_KLASSE_2_ARTEN: frozenset[str] = _KLASSE_2.arten or frozenset()

#: Interne Marke für „eigener Ticket-Zweig“; als Eingabe nie gültig: ``_norm`` macht aus „…“ per
#: NFKC „...“, die Marke entsteht also nur in :func:`_zweig_ziel`.
_EIGENER_TICKET_ZWEIG = "ticket/<n>-…"
_EIGENER_WIP_ZWEIG = "wip/<n>-…"  # wie oben: nur über :func:`_zweig_ziel`, nie als Eingabe

_ARBEIT = frozenset({"anlegen", "ändern", "lösen", "entfernen", "testen", "committen"})

#: Klasse 1 trifft nur bei passendem Ziel UND passender Art (und Sicherung, wo nötig; L8 A47).
#: Der Start-Text listet Ziele und Arten aus diesen Mengen (kein zweiter Wortlaut).
_KLASSE_1: tuple[_Regel, ...] = (
    _Regel(
        1,
        "Staging oder Test-Daten, nur mit Sicherung vorher",
        frozenset({"staging", "testdaten"}),
        frozenset({"anlegen", "ändern", "lösen", "entfernen"}),
        braucht_sicherung=True,
    ),
    _Regel(
        1,
        "Deploy auf Staging (Bau-Alltag, fasst keine Daten an, darum ohne Sicherung; L8 A47)",
        frozenset({"staging"}),
        frozenset({"deploy", "deployen"}),
    ),
    _Regel(
        1,
        "eigener Arbeitsordner und eigene Zweige",
        frozenset({"arbeitsordner", "zweig"}),
        _ARBEIT,
    ),
    _Regel(
        1,
        "eigener Sicherungs-Zweig `wip/<N>-<kurzname>` und eigener Ticket-Zweig `ticket/<N>-<kurzname>`",
        frozenset({_EIGENER_WIP_ZWEIG, _EIGENER_TICKET_ZWEIG}),
        _ARBEIT | {"pushen"},
    ),
    _Regel(
        1,
        # #411: der einzige Weg auf den Hauptzweig; die Regeln (nur Ticket-Zweig, Prüf-Tür,
        # --match-head-commit, kein Force) kennt nur to_spawn/einreichen.py.
        "fertigen Stand einreichen (`to_spawn.py einreichen <N>`: pusht nur den Ticket-Zweig, prüft und bringt ihn auf den Hauptzweig)",
        frozenset({"hauptzweig"}),
        frozenset({"einreichen"}),
    ),
    _Regel(
        1,
        "Engpass",
        frozenset({"engpass"}),
        frozenset({"warten", "wiederholen"}),
    ),
    _Regel(
        1,
        "den eigenen Bau-Schritt starten (`/implement` für das eigene Ticket)",
        frozenset({"ticket"}),
        frozenset({"implement"}),
    ),
)

#: Gültiger einfacher Zweigname, positiv definiert: nach ``ticket/<N>-`` bzw. ``wip/<N>-`` nur
#: ``[a-z0-9._-]`` — kein ``:`` (Refspec), ``+``, Leerraum, ``;``, ``~``, ``@{``, ``/``. Geprüft auf der
#: ROHEN Eingabe, weil ``_norm`` Leerraum zu „-“ macht. wip-Zweige heißen ``wip/<N>-<kurzname>``
#: (to_spawn/anleitung.py), darum auch dort nur die eigene Nummer.
# Kurzname beginnt und endet auf Buchstabe/Ziffer (kein ``--force``, ``.lock``, ``x.``).
_EIGENER_ZWEIG = re.compile(r"(ticket|wip)/([0-9]+)-[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?")


def _norm(wert: object) -> str:
    """NFKC, klein, Leerraum/„_“ zu „-“; Nicht-Strings werden leer (→ nie Klasse 1)."""
    if not isinstance(wert, str):
        return ""
    return "-".join(unicodedata.normalize("NFKC", wert).lower().replace("_", " ").split())


def _zweig_ziel(roh: object, ziel: str) -> str:
    """Eigener ``wip/<N>-…`` → Marke, eigener ``ticket/<N>-…`` → Marke; sonst ``ziel``.

    ``roh`` = Eingabe vor :func:`_norm`; nur ein gültiger einfacher Zweigname zählt (``fullmatch``).
    """
    if not isinstance(roh, str) or ".." in roh or roh.endswith(".lock"):
        return ziel  # nie Klasse 1 (Pfad-Tricks wie ``wip/../master``)
    treffer = _EIGENER_ZWEIG.fullmatch(roh)
    # ponytail: eigenes Ticket aus TO_SPAWN_TICKET (setzt bau.py); fehlt es → fremd (3).
    eigen = os.environ.get("TO_SPAWN_TICKET", "").strip()
    if not treffer or not eigen or treffer.group(2) != eigen:
        return ziel
    return _EIGENER_WIP_ZWEIG if treffer.group(1) == "wip" else _EIGENER_TICKET_ZWEIG


def einordnen(ziel: str, art: str, gesichert: bool = False) -> int:
    """Klasse 1, 2 oder 3 für eine geplante Handlung; Unbekanntes und Zweifel ergeben 3.

    ``ziel`` z. B. ``live``/``staging``/``testdaten``/``arbeitsordner``/``zweig``/
    ``wip/<N>-…``, ``ticket/<N>-…`` (nur eigene Nummer)/``engpass``/``ticket``, ``art`` z. B.
    ``ändern``/``pushen``/``warten``/``implement`` oder eine der :data:`HANDLUNGEN`; ``gesichert`` = Sicherung
    liegt vorher vor (Beleg ins Bau-Log). Klasse 2 schlägt immer 1 und 3.
    """
    roh = ziel
    ziel, art = _norm(ziel), _norm(art)
    ziel_neu = _zweig_ziel(roh, ziel)
    # Klasse 2 nur bei exaktem Treffer (#1031): Ziel oder Art ist eine Handlung bzw. Live-Alias.
    if ziel in _KLASSE_2_ZIELE or art in _KLASSE_2_ARTEN:
        return 2
    ziel = ziel_neu
    for regel in _KLASSE_1:
        # Klasse 1 nur bei ausdrücklich gelistetem Ziel UND Art; ``None`` ergibt hier nie 1.
        if (
            regel.ziele is not None
            and regel.arten is not None
            and ziel in regel.ziele
            and art in regel.arten
            and (gesichert is True or not regel.braucht_sicherung)
        ):
            return 1
    return 3


#: Steht vor jedem Handlungs-Grund (``gh pr merge 374``): Kopf der Zeile, die :func:`handlung_klasse_2` liefert.
HANDLUNG_KOPF = "Live-/Kosten-/Konto-Handlung:"


def handlung_klasse_2(
    *,
    befehle: Iterable[str] = (),
    werkzeuge: Iterable[str] = (),
    pfade: Iterable[str] = (),
) -> str | None:
    """Erste Zeile mit einer Klasse-2-HANDLUNG (Live, Kosten, Konto, Zugang, Löschen) oder ``None``.

    Für lange Verläufe (Transkript einer Session, :mod:`to_spawn.verlauf_pruefung`, PR 374
    Runde 9): gezählt wird nur eine Handlung (Mechanik), nie ein Wort im Text (#1031).
    ``befehle`` = Shell-Befehle (ohne Inhalte von Anführungszeichen und Heredocs, außer hinter
    ``bash -c``/``eval``/``ssh <host>`` …), ``werkzeuge`` = Werkzeug-Namen, ``pfade`` =
    Datei-Pfade (Inhalte nie). Rückgabe: die Zeile, zusammengezogen, mit :data:`HANDLUNG_KOPF` davor.

    Bekannte Rest-Risiken: ein Deploy-Weg ohne Muster rutscht durch (Skript ohne Deploy-Wort im
    Namen und ohne ``--prod``, Befehl in einer Datei); Kosten durch Lese-Aufrufe bezahlter
    APIs werden nicht erkannt (wie vorher); unverändert offen: T1, T10, T11 und Schreib-Verzug.
    """
    zeile = (
        _erste(befehle, _befehl_zeile)
        or _erste(werkzeuge, lambda w: w if _WERKZEUG.search(w.lower()) else None)
        or _erste(pfade, lambda p: p if _PFAD.search(p.lower()) else None)
    )
    if zeile is None:
        return None
    return f"{HANDLUNG_KOPF} {' '.join(zeile.split())}"


@dataclass(frozen=True)
class _HookKontext:
    """Kontext für den PreToolUse-Hook ``hook-handlung-sperre`` (#1031)."""

    cwd: Path | None = None
    ticket: str | None = None
    zweig: str | None = None
    lokal: bool = True
    ssh_tiefe: int = 0


def gesperrte_handlung(
    befehl: str = "",
    werkzeug: str = "",
    *,
    pfade: Iterable[str] = (),
    cwd: Path | str | None = None,
    ticket: str | None = None,
    zweig: str | None = None,
) -> str | None:
    """Einzelner Werkzeug-Aufruf (Hook ``hook-handlung-sperre``): Zeile der gesperrten Handlung oder ``None``."""
    basis = Path(cwd) if cwd is not None else Path.cwd()
    eigen = ticket.strip() if isinstance(ticket, str) else os.environ.get("TO_SPAWN_TICKET", "").strip()
    kontext = _HookKontext(cwd=basis, ticket=eigen or None, zweig=zweig, lokal=True, ssh_tiefe=0)
    zeile = (
        _erste([befehl], lambda b: _befehl_zeile(b, kontext=kontext))
        or _erste([werkzeug], lambda w: w if _WERKZEUG.search(w.lower()) else None)
        or _erste(pfade, lambda p: p if _PFAD.search(p.lower()) else None)
    )
    if zeile is None:
        return None
    return f"{HANDLUNG_KOPF} {' '.join(zeile.split())}"


def _erste(werte: Iterable[str], finde: Callable[[str], str | None]) -> str | None:
    for wert in werte:
        if isinstance(wert, str) and wert.strip():
            if (treffer := finde(unicodedata.normalize("NFKC", wert))) is not None:
                return treffer
    return None


# --- Befehle ---------------------------------------------------------------------------------

#: Heredoc-Inhalt bleibt immer im Befehl: jeder Interpreter (bash, python, psql, node …) führt ihn
#: aus. ponytail: ``cat > datei <<EOF`` mit Live-Wörtern wird Fehlalarm, sichere Richtung (PR 374 R10).
_ZITAT = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
#: Inhalt in Anführungszeichen direkt dahinter wird ausgeführt, bleibt also drin.
_DURCHREICHEN = re.compile(
    r"(?:\b(?:bash|sh|zsh|su)\s+(?:-\S+\s+)*-\w*c"
    r"|\b(?:pwsh|powershell)(?:\.exe)?\s+(?:-\S+\s+)*-(?:c|command)"
    r"|\bcmd(?:\.exe)?\s+(?:-\S+\s+|/\S+\s+)*/c"
    r"|\beval|\bssh\b[^;&|\n]*|\bxargs(?:\s+-\S+)*"
    r"|\btimeout\s+(?:-\S+\s+)*\S+|\bwatch(?:\s+-\S+)*)\s*$"
)
_ENV = r"\.env(?!\.(?:example|sample|template|dist))(?!\w)"
#: Anfang eines Befehlsteils samt Vorsätzen, die den Befehl nur weiterreichen.
_START = (
    r"(?:^|[;&|(`\n]|\$\()\s*(?:(?:sudo|exec|nohup|env|time|command)\s+(?:-\S+\s+)*)*(?:\w+=\S*\s+)*"
    r"(?:(?:timeout\s+(?:-\S+\s+)*\S+|xargs(?:\s+-\S+)*|watch(?:\s+-\S+)*)\s+)?"
)
_DEPLOY_AUFRUF = re.compile(
    _START + r"(?:(?:bash|sh|zsh|source|\.|python3?|uv\s+run(?:\s+python3?)?|make|node|npx)\s+(?:-\S+\s+)*)?"
    r"(?P<skript>[^\s;&|()`]*(?:deploy|rollout|release|publish|live|ship)[^\s;&|()`]*)"
)
#: Dynamischer Skript-Aufruf mit Deploy-Muster in ``$(…)`` (z. B. ``bash $(ls scripts/*deploy*)``).
_DEPLOY_DYNAMISCH = re.compile(
    _START + r"(?:bash|sh|zsh|source|\.|python3?|uv\s+run(?:\s+python3?)?|make|node|npx|pwsh|powershell)\s+(?:-\S+\s+)*"
    r"(?P<skript>\$\([^)\n]*(?:deploy|rollout|release|publish|live|ship)[^)\n]*\))"
)
#: Deploy-Skript-Name irgendwo im Befehl, auch in Anführungszeichen, Variable oder Schleife.
#: Nur als Wert (``S=…``, ``for s in …``, ``['…']``), nicht als bloßes Argument (``git add …``).
_DEPLOY_SKRIPT = re.compile(
    r"(?:=|\bin\s+|['\"(\[,]\s*)[\w./~-]*(?:deploy|rollout|release|publish)[\w.-]*\.(?:sh|ps1|py|js|ts)(?![\w.])"
)
#: Heredoc-Inhalt; dort zählt auch Zitiertes (``subprocess.run(['ssh', …])``).
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1[^\n]*\n(.*?)(?=\n[ \t]*\2[ \t]*(?:\n|$)|\Z)", re.S)
#: ``git`` samt beliebigen Global-Optionen (``-C <pfad>``, ``-C "…"``, ``-P``, ``--no-pager``, ``-c k=v``).
_GIT = (
    r"\bgit(?:\s+(?:-[a-z](?:\s+(?!push\b)[^-\s;&|\n][^\s;&|\n]*)?"
    r"|--[\w-]+(?:=\S+|\s+(?!push\b)[^-\s;&|\n][^\s;&|\n]*)?))*"
)
_BEFEHL_TEILE: tuple[str, ...] = (
    # Fernzugriff (Dateikopie bleibt immer gesperrt; ``ssh`` prüft im Hook den Fern-Befehl)
    r"(?<![\w.-])(?:scp|sftp)(?![\w-])",
    r"\brsync\b[^;&|\n]*\s[\w.@-]+:",
    # weitere Deploy-Befehle
    r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:deploy|release|publish)\b",
    r"\b(?:vercel|netlify|fly|flyctl)\s+deploy\b|\s--prod(?:uction)?(?![\w-])",
    r"\b(?:twine\s+upload|(?:poetry|uv|cargo)\s+publish|wrangler\s+(?:deploy|publish))\b",
    r"\bhelm\s+(?:upgrade|install|uninstall)\b|\bansible-playbook\b",
    r"\bkubectl\s+(?:apply|delete|rollout)\b|\bterraform\s+(?:apply|destroy)\b",
    r"\bgh\s+workflow\s+run\b|\bdocker\s+push\b|\bgh\s+release\s+(?:create|publish|edit|upload)\b",
    r"\bsystemctl\s+(?:restart|stop|disable)\b|\bcrontab\s+-r\b",
    # Merge (``git push`` prüft gesammelt :func:`_push_treffer`)
    r"\bgh\s+pr\s+merge\b|\bgh\s+api\b[^;&|\n]*/merge\b",
    # HTTP mit Schreib-Methode (auch schreibendes ``gh api``)
    r"\bcurl\b[^;&|\n]*?(?:\s-[a-z]*x\s*(?:post|put|delete|patch)\b|--request[\s=]+(?:post|put|delete|patch)\b"
    r"|\s-d(?![\w-])|\s--data[\w-]*|\s--form\b)",
    r"\bwget\b[^;&|\n]*--post",
    r"\bgh\s+api\b[^;&|\n]*?(?:\s-[a-z]*x\s*(?:post|put|delete|patch)\b|--method[\s=]+(?:post|put|delete|patch)\b"
    r"|\s-f(?![\w-])|\s--(?:raw-)?field\b|\s--input\b)",
    # Zugang & Konten
    r"(?<![\w.-])bw\s+[a-z]",
    r"\bgh\s+(?:auth|secret)\b|\bgh\s+variable\s+(?:set|delete)\b|\bgh\s+(?:ssh|gpg)-key\s+(?:add|delete)\b",
    r"\bop\s+(?:read|item|signin|inject|account|user|vault|document)\b",
    r"\b(?:useradd|usermod|userdel|passwd|chpasswd|adduser|deluser)\b",
    r"\baws\s+(?:iam|secretsmanager|sts|organizations)\b|\bgcloud\s+(?:auth|iam)\b|\baz\s+(?:ad|keyvault)\b",
    r"\bvault\s+(?:kv|write|delete|auth)\b",
    r"\b(?:cat|source|less|more|head|tail|bat|tee|cp|mv|sed|chmod|chown|install|set-content|add-content|out-file)\b[^;&|\n]*"
    + _ENV,
    r"(?:^|[;&|(\s])\.\s+\S*" + _ENV + r"|>>?\s*\S*" + _ENV,
    # Löschen
    r"\bgh\s+(?:repo|release)\s+delete\b",
    r"\bdocker\s+volume\s+(?:rm|prune)\b|\bdocker\s+system\s+prune\b",
    r"\bdocker[\s-]compose\b[^;&|\n]*\sdown\b[^;&|\n]*\s-v\b",
    # Geld
    r"(?<![\w.-])(?:stripe|paypal)(?![\w-])",
)
_BEFEHL = re.compile("|".join((r"(?<![\w.-])ssh(?![\w-])", *_BEFEHL_TEILE)))
_BEFEHL_HOOK = re.compile("|".join(_BEFEHL_TEILE))
#: Auch in Anführungszeichen gesucht (dort stehen Pfade und SQL meist).
_SQL = re.compile(r"\b(?:drop\s+(?:table|database|schema)|delete\s+from|truncate\s+table)\b")
_RM = re.compile(r"(?:^|[;&|(`\s])rm\s+([^;&|\n`)]*)", re.IGNORECASE)
_RM_ERLAUBT = re.compile(r"(?:/tmp/|/var/tmp/|(?:~|\$\{?home\}?|/home/[^/\s]+|/root)/(?:wt|tmp-bau)/)")
_PUSH = re.compile(_GIT + r"\s+push\b([^;&|\n]*)")
_EIGENER_ZIEL = re.compile(r"(?:refs/heads/)?(?:wip|ticket)/[a-z0-9][a-z0-9._-]*$")
_SSH_WORT = re.compile(r"(?<![\w.-])ssh(?:\.exe)?(?![\w-])", re.IGNORECASE)
_MAX_SSH_TIEFE = 5
_SSH_OPT_OHNE = frozenset("46qTtvnCaxk")
_SSH_OPT_MIT = frozenset("plio")
_SSH_VERBOTENE_O = ("proxycommand", "localcommand", "remotecommand", "permitlocalcommand", "proxyjump")
_SHELL_SCHLUESSEL = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{"})
_BEFEHL_PRAEFIXE = frozenset({"sudo", "exec", "nohup", "env", "time", "command", "nice", "stdbuf", "setsid"})
_PRAEFIX_MIT_WERT = frozenset({"-u", "-g", "-C", "-n", "-i", "-o", "-e", "-k", "-s", "--signal", "--kill-after"})
_INTERAKTIV_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "pwsh", "powershell", "cmd"})
_POSIX_SHELLS = frozenset({"bash", "sh", "zsh", "dash"})
_ZUWEISUNG = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GIT_GLOBAL_MIT_WERT = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
)
_GIT_PUSH_MIT_WERT = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec", "--upload-pack"})
_VAR_MUSTER = re.compile(
    r"\$\{env:([A-Za-z_][A-Za-z0-9_]*)\}"
    r"|\$env:([A-Za-z_][A-Za-z0-9_]*)"
    r"|\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}"
    r"|\$([A-Za-z_][A-Za-z0-9_]*)"
    r"|%([A-Za-z_][A-Za-z0-9_]*)%",
    re.IGNORECASE,
)
_SYSTEM_WURZELN = frozenset(
    {
        "/etc",
        "/opt",
        "/usr",
        "/var",
        "/bin",
        "/sbin",
        "/lib",
        "/lib64",
        "/root",
        "/boot",
        "/dev",
        "/proc",
        "/sys",
        "c:/windows",
        "c:/program files",
        "c:/program files (x86)",
    }
)


class _ShellUnlesbar(Exception):
    """Shell-Befehl konnte nicht sicher zerlegt werden (z. B. offenes Zitat)."""


@dataclass
class _ShellToken:
    wert: str
    dynamisch: bool = False
    einzelzitat: bool = False


@dataclass
class _ShellGlied:
    tokens: list[_ShellToken] = field(default_factory=list)
    umleitungen: list[tuple[str, str]] = field(default_factory=list)
    start: int = 0
    ende: int = 0
    nach_pipe: bool = False
    hat_stdin: bool = False


def _basisname(pfad: str) -> str:
    return pfad.replace("\\", "/").rsplit("/", 1)[-1]


def _lese_klammer(text: str, pos: int) -> tuple[str, int]:
    """Liest Inhalt ab direkt hinter ``$(`` bis zur passenden ``)``."""
    i, n, tiefe = pos, len(text), 1
    while i < n:
        ch = text[i]
        if ch == "'":
            ende = text.find("'", i + 1)
            if ende == -1:
                raise _ShellUnlesbar("offenes Einzelzitat in $(…)")
            i = ende + 1
            continue
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\":
                    i += 2
                    continue
                i += 1
            if i >= n:
                raise _ShellUnlesbar("offenes Doppelzitat in $(…)")
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                raise _ShellUnlesbar("offener Backslash in $(…)")
            i += 2
            continue
        if ch == "(":
            tiefe += 1
        elif ch == ")":
            tiefe -= 1
            if tiefe == 0:
                return text[pos:i], i + 1
        i += 1
    raise _ShellUnlesbar("offene Klammer $(…)")


def _zerlege_shell(text: str) -> tuple[list[_ShellGlied], list[str]]:
    """Zerlegt einen Shell-Befehl in Glieder mit Text-Positionen und eingebettete ``$(…)``/Backticks."""
    glieder: list[_ShellGlied] = []
    eingebettet: list[str] = []
    aktuell = _ShellGlied()
    buf: list[str] = []
    hat_tok = False
    tok_dyn = False
    tok_einzel = False
    tok_gemischt = False
    erwarte_umleitung = False
    umleitung_op = ""
    nach_pipe = False
    n, i = len(text), 0

    def _tok_zu() -> None:
        nonlocal hat_tok, tok_dyn, tok_einzel, tok_gemischt, erwarte_umleitung, umleitung_op
        if not hat_tok:
            return
        wert = "".join(buf)
        buf.clear()
        if erwarte_umleitung:
            aktuell.umleitungen.append((umleitung_op, wert))
            erwarte_umleitung = False
            umleitung_op = ""
        else:
            aktuell.tokens.append(_ShellToken(wert, tok_dyn, tok_einzel and not tok_gemischt))
        hat_tok = tok_dyn = tok_einzel = tok_gemischt = False

    def _glied_zu(pos: int, *, folge_pipe: bool = False) -> None:
        nonlocal aktuell, nach_pipe, erwarte_umleitung, umleitung_op
        _tok_zu()
        if erwarte_umleitung:
            raise _ShellUnlesbar("Umleitungsziel fehlt")
        if aktuell.tokens or aktuell.umleitungen or aktuell.hat_stdin:
            aktuell.ende = pos
            glieder.append(aktuell)
        nach_pipe = folge_pipe
        umleitung_op = ""
        aktuell = _ShellGlied(start=pos, nach_pipe=nach_pipe)

    while i < n:
        ch = text[i]
        if ch in " \t\r":
            _tok_zu()
            i += 1
            continue
        if ch == "\n":
            _glied_zu(i)
            i += 1
            aktuell.start = i
            continue
        if ch == "#" and not hat_tok:
            ende = text.find("\n", i)
            i = n if ende == -1 else ende
            continue
        if ch == "\\" and i + 1 < n and text[i + 1] == "\n":
            i += 2
            continue
        if text[i : i + 2] in ("&&", "||", "|&"):
            op = text[i : i + 2]
            _glied_zu(i, folge_pipe=(op == "|&"))
            i += 2
            aktuell.start = i
            continue
        if ch in ";|&()":
            if ch == "&" and i + 1 < n and text[i + 1] == ">":
                pass
            else:
                _glied_zu(i, folge_pipe=(ch == "|"))
                i += 1
                aktuell.start = i
                continue
        if ch in "<>" or (ch == "&" and i + 1 < n and text[i + 1] == ">"):
            ist_fd = hat_tok and not tok_einzel and not tok_gemischt and "".join(buf).isdigit()
            if ist_fd:
                buf.clear()
                hat_tok = tok_dyn = False
            else:
                _tok_zu()
            if text[i : i + 3] in ("<<<", "&>>"):
                op, i = text[i : i + 3], i + 3
            elif text[i : i + 2] in ("<<", ">>", ">|", "&>", "<>"):
                op, i = text[i : i + 2], i + 2
                if op == "<<" and i < n and text[i] == "-":
                    i += 1
            else:
                op, i = ch, i + 1
            if "<" in op:
                aktuell.hat_stdin = True
            if op in (">", "<") and i < n and text[i] == "&":
                i += 1
                while i < n and (text[i].isdigit() or text[i] == "-"):
                    i += 1
                continue
            erwarte_umleitung = True
            umleitung_op = op
            continue
        if not aktuell.tokens and not hat_tok:
            aktuell.start = i
        if ch == "'":
            ende = text.find("'", i + 1)
            if ende == -1:
                raise _ShellUnlesbar("offenes Einzelzitat")
            if hat_tok:
                tok_gemischt = True
            else:
                tok_einzel = True
            buf.append(text[i + 1 : ende])
            hat_tok = True
            i = ende + 1
            continue
        if ch == '"':
            if hat_tok:
                tok_gemischt = True
            else:
                tok_gemischt = True
            i += 1
            while i < n and text[i] != '"':
                c = text[i]
                if c == "\\":
                    if i + 1 >= n:
                        raise _ShellUnlesbar("offenes Doppelzitat")
                    nxt = text[i + 1]
                    if nxt == "\n":
                        i += 2
                        continue
                    if nxt in ('"', "$", "`"):
                        buf.append(nxt)
                    else:
                        buf.append("\\" + nxt)
                    i += 2
                    continue
                if c == "$" and i + 1 < n and text[i + 1] == "(":
                    innen, i = _lese_klammer(text, i + 2)
                    eingebettet.append(innen)
                    buf.append("$(" + innen + ")")
                    tok_dyn = True
                    continue
                if c == "`":
                    ende = text.find("`", i + 1)
                    if ende == -1:
                        raise _ShellUnlesbar("offener Backtick")
                    eingebettet.append(text[i + 1 : ende])
                    buf.append("`" + text[i + 1 : ende] + "`")
                    tok_dyn = True
                    i = ende + 1
                    continue
                if c == "$":
                    tok_dyn = True
                buf.append(c)
                i += 1
            if i >= n:
                raise _ShellUnlesbar("offenes Doppelzitat")
            hat_tok = True
            i += 1
            continue
        if ch == "\\" and i + 1 < n and text[i + 1] in " \t'\"|&;<>()$":
            buf.append(text[i + 1])
            hat_tok = True
            tok_gemischt = True
            i += 2
            continue
        if ch == "$" and i + 1 < n and text[i + 1] == "(":
            innen, i = _lese_klammer(text, i + 2)
            eingebettet.append(innen)
            buf.append("$(" + innen + ")")
            hat_tok = True
            tok_dyn = True
            tok_gemischt = True
            continue
        if ch == "`":
            ende = text.find("`", i + 1)
            if ende == -1:
                raise _ShellUnlesbar("offener Backtick")
            eingebettet.append(text[i + 1 : ende])
            buf.append("`" + text[i + 1 : ende] + "`")
            hat_tok = True
            tok_dyn = True
            tok_gemischt = True
            i = ende + 1
            continue
        if ch == "$":
            tok_dyn = True
        buf.append(ch)
        hat_tok = True
        if tok_einzel:
            tok_gemischt = True
        i += 1

    _glied_zu(n)
    return glieder, eingebettet


def _befehl_anfang(tokens: list[_ShellToken]) -> int:
    """Index des eigentlichen Befehls-Tokens hinter Shell-Schlüsselwörtern, Zuweisungen und Präfixen."""
    i = 0
    while i < len(tokens):
        w = tokens[i].wert
        if not tokens[i].dynamisch and w in _SHELL_SCHLUESSEL:
            i += 1
            continue
        if _ZUWEISUNG.match(w):
            i += 1
            continue
        name = _basisname(w).lower()
        if name in _BEFEHL_PRAEFIXE:
            i += 1
            while i < len(tokens) and tokens[i].wert.startswith("-"):
                opt = tokens[i].wert
                i += 2 if opt in _PRAEFIX_MIT_WERT else 1
            continue
        if name == "timeout":
            i += 1
            while i < len(tokens) and tokens[i].wert.startswith("-"):
                opt = tokens[i].wert
                i += 2 if opt in _PRAEFIX_MIT_WERT else 1
            if i < len(tokens):
                i += 1  # Dauer-Argument
            continue
        break
    return i


def _shell_c_argument(args: list[_ShellToken]) -> _ShellToken | None:
    """Liefert das ``-c``/``/c``/``-Command``-Argument einer Shell oder ``None``."""
    i = 0
    while i < len(args):
        w = args[i].wert
        klein = w.lower()
        if klein in ("-c", "/c", "-command") or (
            w.startswith("-") and not w.startswith("--") and "c" in w[1:] and klein not in ("--rcfile",)
        ):
            return args[i + 1] if i + 1 < len(args) else None
        if w in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if w.startswith("-"):
            i += 1
            continue
        break
    return None


def _fern_befehl_klar(fern_cmd: str) -> bool:
    """True, wenn ``fern_cmd`` sauber zerlegbar und kein unklarer/interaktiver Befehl ist."""
    try:
        glieder, _ = _zerlege_shell(fern_cmd)
    except _ShellUnlesbar:
        return False
    if not glieder:
        return False
    for glied in glieder:
        idx = _befehl_anfang(glied.tokens)
        if idx >= len(glied.tokens):
            continue
        cmd = glied.tokens[idx]
        if cmd.dynamisch or cmd.wert.startswith("$"):
            return False
        name = _basisname(cmd.wert).lower()
        if name == "eval":
            return False
        if name in _INTERAKTIV_SHELLS:
            innen = _shell_c_argument(glied.tokens[idx + 1 :])
            if innen is None or not innen.wert.strip() or innen.wert.lstrip().startswith("$"):
                return False
            if not _fern_befehl_klar(innen.wert):
                return False
    return True


def _ssh_glied_pruefen(glied: _ShellGlied, idx: int, kontext: _HookKontext) -> bool:
    """True = sicherer ``ssh``-Aufruf (Fern-Befehl erlaubt); False = gesperrt (sicherer Rückfall)."""
    if kontext.ssh_tiefe >= _MAX_SSH_TIEFE or glied.nach_pipe or glied.hat_stdin:
        return False
    args = glied.tokens[idx + 1 :]
    i = 0
    while i < len(args):
        tok = args[i]
        w = tok.wert
        if w == "--":
            i += 1
            break
        if not w.startswith("-") or w == "-":
            break
        if tok.dynamisch:
            return False
        if len(w) >= 2 and w[1] in _SSH_OPT_MIT:
            if len(w) > 2:
                val, i = w[2:], i + 1
            else:
                if i + 1 >= len(args) or args[i + 1].dynamisch:
                    return False
                val, i = args[i + 1].wert, i + 2
            if w[1] == "o":
                kompakt = re.sub(r"[\s=]+", "", val.lower())
                if any(v in kompakt for v in _SSH_VERBOTENE_O):
                    return False
            continue
        if all(c in _SSH_OPT_OHNE for c in w[1:]):
            i += 1
            continue
        return False
    if i >= len(args):
        return False
    host = args[i]
    if host.dynamisch or not host.wert or host.wert.startswith("-"):
        return False
    fern = args[i + 1 :]
    if not fern:
        return False
    if any(not t.einzelzitat and ("$(" in t.wert or "`" in t.wert) for t in fern):
        return False
    fern_cmd = " ".join(t.wert for t in fern).strip()
    if not fern_cmd or not _fern_befehl_klar(fern_cmd):
        return False
    fern_kontext = _HookKontext(cwd=None, ticket=None, zweig=None, lokal=False, ssh_tiefe=kontext.ssh_tiefe + 1)
    return _befehl_zeile(fern_cmd, kontext=fern_kontext) is None


def _ssh_pruefen(befehl: str, kontext: _HookKontext) -> tuple[int | None, str]:
    """Prüft alle ``ssh``-Aufrufe in ``befehl`` als Transport; ersetzt geprüfte Spannen für die Außenprüfung."""
    try:
        glieder, eingebettet = _zerlege_shell(befehl)
    except _ShellUnlesbar:
        m = _SSH_WORT.search(befehl)
        return (befehl.count("\n", 0, m.start()) if m else 0), befehl
    for innen in eingebettet:
        if innen.strip() and _befehl_zeile(innen, kontext=kontext) is not None:
            pos = befehl.find(innen)
            return (befehl.count("\n", 0, pos) if pos >= 0 else 0), befehl
    entfernen: list[tuple[int, int]] = []
    for glied in glieder:
        idx = _befehl_anfang(glied.tokens)
        if idx >= len(glied.tokens):
            continue
        name = _basisname(glied.tokens[idx].wert).lower()
        if name in ("ssh", "ssh.exe"):
            if not _ssh_glied_pruefen(glied, idx, kontext):
                return befehl.count("\n", 0, glied.start), befehl
            entfernen.append((glied.start, glied.ende))
        elif name in _POSIX_SHELLS:
            innen_tok = _shell_c_argument(glied.tokens[idx + 1 :])
            if innen_tok is not None and _SSH_WORT.search(innen_tok.wert):
                if _befehl_zeile(innen_tok.wert, kontext=kontext) is not None:
                    return befehl.count("\n", 0, glied.start), befehl
                entfernen.append((glied.start, glied.ende))
    if not entfernen:
        return None, befehl
    teile: list[str] = []
    pos = 0
    for start, ende in entfernen:
        teile.append(befehl[pos:start])
        teile.append("true" + _nur_umbrueche(befehl[start:ende]))
        pos = ende
    teile.append(befehl[pos:])
    return None, "".join(teile)


def _nur_umbrueche(text: str) -> str:
    return "\n" * text.count("\n")


def _ohne_zitate(b: str) -> str:
    """Inhalte von ``'…'``/``"…"`` weg (Umbrüche bleiben), außer sie werden ausgeführt."""
    teile: list[str] = []
    pos = 0
    for m in _ZITAT.finditer(b):
        innen = m.group(0)[1:-1]
        teile.append(b[pos : m.start()])
        if _DURCHREICHEN.search(b[max(0, m.start() - 200) : m.start()]) or (m.group(0)[0] == '"' and "$(" in innen):
            teile.append(f";{_ohne_zitate(innen)};")  # „;“: Inhalt ist ein eigener Befehlsteil
        else:
            teile.append(" " + _nur_umbrueche(innen) + " ")
        pos = m.end()
    teile.append(b[pos:])
    return "".join(teile)


def _heim_kandidaten() -> list[str]:
    werte: list[str] = []
    for k in ("HOME", "USERPROFILE"):
        v = os.environ.get(k, "").strip()
        if v and v not in werte:
            werte.append(v)
    try:
        heim = str(Path.home())
    except RuntimeError:
        heim = ""
    if heim and heim not in werte:
        werte.append(heim)
    return werte


def _env_wert(name: str, cwd: Path | None) -> str | None:
    gross = name.upper()
    if gross == "PWD" and cwd is not None:
        return str(cwd)
    if (wert := os.environ.get(name)) is not None and wert.strip():
        return wert.strip()
    for k, v in os.environ.items():
        if k.upper() == gross and v.strip():
            return v.strip()
    if gross == "HOME":
        kandidaten = _heim_kandidaten()
        return kandidaten[0] if kandidaten else None
    return None


def _variablen_aufloesen(text: str, cwd: Path | None) -> str | None:
    """Löst ``$VAR``, ``${VAR}``, ``${VAR:-…}``, ``%VAR%``, ``$env:VAR`` auf; fehlende Variable → ``None``."""
    ok = True

    def _ersetze(m: re.Match[str]) -> str:
        nonlocal ok
        name = m.group(1) or m.group(2) or m.group(3) or m.group(5) or m.group(6)
        wert = _env_wert(name, cwd)
        if wert is not None:
            return wert
        if m.group(4) is not None and m.group(4).strip():
            return m.group(4).strip()
        ok = False
        return m.group(0)

    neu = _VAR_MUSTER.sub(_ersetze, text)
    if not ok or "$" in neu or "%" in neu:
        return None
    return neu


def _kanon_pfad(pfad: str, cwd: Path | None = None, *, real: bool = False) -> str | None:
    """Normiert POSIX- und Windows-Pfade auf eine gemeinsame Vergleichsform ohne ``..``."""
    s = pfad.strip().replace("\\", "/")
    if not s:
        return None
    if sys.platform == "win32" and (msys := re.fullmatch(r"/([a-zA-Z])(/.*)?", s)):
        s = f"{msys.group(1).upper()}:{msys.group(2) or '/'}"
    ist_posix_ohne_lw = s.startswith("/")
    ist_win_lw = bool(re.match(r"^[a-zA-Z]:", s))
    if real and not (sys.platform == "win32" and ist_posix_ohne_lw) and not (sys.platform != "win32" and ist_win_lw):
        p_obj = Path(s)
        if not p_obj.is_absolute() and cwd is not None:
            p_obj = cwd / p_obj
        if p_obj.exists():
            s = os.path.realpath(p_obj).replace("\\", "/")
        else:
            rest_teile: list[str] = []
            cur = p_obj
            while not cur.exists() and cur.parent != cur:
                rest_teile.append(cur.name)
                cur = cur.parent
            if cur.exists() and rest_teile:
                basis = os.path.realpath(cur).replace("\\", "/").rstrip("/")
                s = basis + "/" + "/".join(reversed(rest_teile))
    if laufwerk := re.match(r"^([a-zA-Z]):(?:/(.*))?$", s):
        rest = posixpath.normpath("/" + (laufwerk.group(2) or ""))
        return f"{laufwerk.group(1).lower()}:{rest.lower()}"
    if s.startswith("/"):
        norm = posixpath.normpath(s)
        while norm.startswith("//"):
            norm = "/" + norm.lstrip("/")
        return norm
    if cwd is None:
        return None
    basis_kanon = _kanon_pfad(str(cwd), None, real=real)
    if basis_kanon is None:
        return None
    if re.match(r"^[a-z]:", basis_kanon):
        lw, rest = basis_kanon[:2], basis_kanon[2:]
        return f"{lw}{posixpath.normpath(rest + '/' + s).lower()}"
    return posixpath.normpath(basis_kanon + "/" + s)


def _ist_unterhalb(ziel: str, wurzel: str) -> bool:
    w = wurzel.rstrip("/")
    return ziel != w and ziel.startswith(w + "/")


def _wurzel_sicher(wurzel: str, heim_kanon: list[str]) -> bool:
    """Ablehnen, wenn ``wurzel`` Dateisystem-Wurzel, Home, Home-Vorfahr oder Systemordner ist."""
    w = wurzel.rstrip("/")
    if not w or w == "/" or re.fullmatch(r"[a-z]:", w):
        return False
    if w.lower() in _SYSTEM_WURZELN:
        return False
    for h in heim_kanon:
        hk = h.rstrip("/")
        if w == hk or _ist_unterhalb(hk, w):
            return False
    return True


def _git_worktree_wurzel(cwd: Path | None) -> Path | None:
    """Worktree-Wurzel von ``cwd`` über ``.git``-Datei/-Ordner (ohne Unterprozess)."""
    if cwd is None:
        return None
    try:
        cur = cwd.resolve()
    except OSError:
        cur = cwd
    for kandidat in (cur, *cur.parents):
        if (kandidat / ".git").exists():
            return kandidat
    return None


def _heim_kanon() -> list[str]:
    heim_kanon: list[str] = []
    for h in _heim_kandidaten():
        for real in (False, True):
            k = _kanon_pfad(h, real=real)
            if k and k not in heim_kanon:
                heim_kanon.append(k)
    return heim_kanon


def _erlaubte_rm_wurzeln(kontext: _HookKontext | None, heim_kanon: list[str] | None = None) -> list[str]:
    heim_werte = _heim_kandidaten()
    if heim_kanon is None:
        heim_kanon = _heim_kanon()
    rohe: list[str] = []
    for name in ("TMPDIR", "TEMP", "TMP", "TO_SPAWN_TEMP_ORDNER", "TO_SPAWN_LOG_REPO"):
        v = os.environ.get(name, "").strip()
        if v:
            rohe.append(v)
    for h in heim_werte:
        rohe.append(f"{h}/tmp-bau")
        rohe.append(f"{h}/wt")
    if kontext is not None and kontext.lokal:
        wt = _git_worktree_wurzel(kontext.cwd)
        if wt is not None:
            rohe.append(str(wt))
    wurzeln: list[str] = []
    for roh in rohe:
        for real in (False, True):
            k = _kanon_pfad(roh, real=real)
            if k and _wurzel_sicher(k, heim_kanon) and k not in wurzeln:
                wurzeln.append(k)
    return wurzeln


def _rm_argumente(arg_text: str) -> list[tuple[str, bool]]:
    """Zerlegt ``rm``-Argumente mit Original-Großschreibung, Quote-bewusst und Windows-Backslash-fest."""
    ohne_umleitung = re.split(r"\s+\d*[<>]", arg_text)[0]
    ergebnis: list[tuple[str, bool]] = []
    buf: list[str] = []
    hat = einzel = gemischt = False
    i, n = 0, len(ohne_umleitung)
    while i < n:
        ch = ohne_umleitung[i]
        if ch in " \t\r\n":
            if hat:
                ergebnis.append(("".join(buf), einzel and not gemischt))
                buf.clear()
                hat = einzel = gemischt = False
            i += 1
            continue
        if ch == "'":
            ende = ohne_umleitung.find("'", i + 1)
            if ende == -1:
                buf.append(ohne_umleitung[i + 1 :])
                hat, gemischt = True, True
                break
            if hat:
                gemischt = True
            else:
                einzel = True
            buf.append(ohne_umleitung[i + 1 : ende])
            hat = True
            i = ende + 1
            continue
        if ch == '"':
            gemischt = True
            i += 1
            while i < n and ohne_umleitung[i] != '"':
                if ohne_umleitung[i] == "\\" and i + 1 < n and ohne_umleitung[i + 1] == '"':
                    buf.append('"')
                    i += 2
                    continue
                buf.append(ohne_umleitung[i])
                i += 1
            hat = True
            i += 1
            continue
        if ch == "\\" and i + 1 < n and ohne_umleitung[i + 1] in " \t":
            buf.append(ohne_umleitung[i + 1])
            hat, gemischt = True, True
            i += 2
            continue
        buf.append(ch)
        hat = True
        if einzel:
            gemischt = True
        i += 1
    if hat:
        ergebnis.append(("".join(buf), einzel and not gemischt))
    return ergebnis


def _ist_staging_nur(skript: str) -> bool:
    """True nur für reine Staging-Namen (nie gemischt wie ``staging_to_live_deploy.sh``)."""
    return "staging" in skript and "live" not in skript and "prod" not in skript


def _ist_deploy_skript_arg(arg: str) -> bool:
    """True, wenn ``arg`` nach einem Deploy-/Rollout-/Release-/Publish-/Live-Skript aussieht."""
    klein = arg.strip().lower()
    if not klein or klein.startswith("-") or "=" in klein:
        return False
    if _ist_staging_nur(klein) or "tests/" in klein or "tests\\" in klein:
        return False
    return bool(re.search(r"(?:deploy|rollout|release|publish|live|ship)", klein))


def _rm_pfad_erlaubt(
    pfad: str,
    *,
    einzelzitat: bool,
    kontext: _HookKontext | None,
    cwd_override: str | None = None,
) -> bool:
    if not einzelzitat and ("$(" in pfad or "`" in pfad):
        return False
    cwd_text = (
        cwd_override
        if cwd_override is not None
        else (str(kontext.cwd) if kontext is not None and kontext.lokal and kontext.cwd is not None else None)
    )
    cwd_ist_posix = isinstance(cwd_text, str) and cwd_text.startswith("/") and not re.match(r"^[A-Za-z]:", cwd_text)
    cwd = Path(cwd_text) if cwd_text is not None and not (sys.platform == "win32" and cwd_ist_posix) else None
    p_slash = pfad.replace("\\", "/")
    ist_relativ = (
        not p_slash.startswith(("/", "~", "$", "%"))
        and not re.match(r"^[A-Za-z]:", p_slash)
        and "$" not in p_slash
        and "%" not in p_slash
    )
    if ist_relativ:
        if kontext is not None and not kontext.lokal:
            # Auf Fern-Rechnern ist das Arbeitsverzeichnis unbekannt (oft $HOME): nie blind freigeben.
            return False
        norm_rel = posixpath.normpath(p_slash)
        if kontext is None:
            if norm_rel != "." and norm_rel != ".." and not norm_rel.startswith("../"):
                return True
            if cwd is None:
                return False
            aufgeloest = p_slash
        else:
            if cwd_text is None:
                return False
            if cwd_ist_posix:
                aufgeloest = posixpath.normpath(cwd_text.rstrip("/") + "/" + p_slash)
            else:
                aufgeloest = p_slash
    elif kontext is not None and not kontext.lokal:
        if "$" in p_slash or "%" in p_slash:
            return False
        if p_slash.startswith("~/"):
            rest = posixpath.normpath(p_slash[2:])
            if rest in (".", "..") or rest.startswith("../"):
                return False
            ziel_tilde = "~/" + rest
            return bool(_RM_ERLAUBT.match(ziel_tilde)) and rest not in ("wt", "tmp-bau")
        if p_slash.startswith("/"):
            norm = posixpath.normpath(p_slash)
            return bool(_RM_ERLAUBT.match(norm))
        return False
    else:
        aufgeloest = pfad
        if "$" in aufgeloest or "%" in aufgeloest:
            if einzelzitat:
                return False
            ersetzt = _variablen_aufloesen(aufgeloest, cwd)
            if ersetzt is None:
                return False
            aufgeloest = ersetzt
        if aufgeloest == "~" or aufgeloest.startswith(("~/", "~\\")):
            if aufgeloest in ("~", "~/", "~\\"):
                return False
            heim = _heim_kandidaten()
            if not heim:
                return False
            aufgeloest = heim[0].rstrip("/\\") + "/" + aufgeloest[2:]
        elif aufgeloest.startswith("~"):
            return False

    ziel_lex = _kanon_pfad(aufgeloest, cwd, real=False)
    ziel_real = _kanon_pfad(aufgeloest, cwd, real=True)
    if ziel_lex is None:
        return False
    # Relativer Ausbruch per ``..`` aus dem eigenen Worktree bleibt gesperrt (auch wenn der Worktree unter /tmp oder ~/wt liegt).
    if ist_relativ and kontext is not None and kontext.lokal and (norm_rel == ".." or norm_rel.startswith("../")):
        wt = _git_worktree_wurzel(cwd)
        if wt is not None:
            wt_lex = _kanon_pfad(str(wt), real=False)
            wt_real = _kanon_pfad(str(wt), real=True)
            im_wt = (wt_lex is not None and _ist_unterhalb(ziel_lex, wt_lex)) and (
                ziel_real is None or wt_real is None or _ist_unterhalb(ziel_real, wt_real)
            )
            if not im_wt:
                return False
    heim_kanon = _heim_kanon()
    wurzeln = _erlaubte_rm_wurzeln(kontext, heim_kanon)
    wurzel_menge = {w.rstrip("/") for w in wurzeln}
    if ziel_lex.rstrip("/") in wurzel_menge or (ziel_real is not None and ziel_real.rstrip("/") in wurzel_menge):
        return False
    in_heim = any(
        ziel_lex.rstrip("/") == h.rstrip("/")
        or _ist_unterhalb(ziel_lex, h)
        or (ziel_real is not None and (ziel_real.rstrip("/") == h.rstrip("/") or _ist_unterhalb(ziel_real, h)))
        for h in heim_kanon
    )
    if not in_heim and _RM_ERLAUBT.match(ziel_lex):
        return True
    if any(_ist_unterhalb(ziel_lex, w) for w in wurzeln):
        # Symlink-Ausbruch abfangen, falls ein übergeordneter Teil existiert und nach außen zeigt.
        if ziel_real is not None and ziel_real != ziel_lex:
            return any(_ist_unterhalb(ziel_real, w) for w in wurzeln)
        return True
    return ziel_real is not None and any(_ist_unterhalb(ziel_real, w) for w in wurzeln)


_LOESCH_BEFEHLE = frozenset({"rm", "unlink", "shred", "rmdir", "del", "erase", "rd", "remove-item", "ri"})
_SCHREIB_BEFEHLE_PFAD = frozenset({"tee", "cp", "mv", "install", "set-content", "add-content", "out-file"})
_DEPLOY_RUNNER = frozenset(
    {"bash", "sh", "zsh", "dash", "source", ".", "python", "python3", "make", "node", "npx", "pwsh", "powershell"}
)
_PS_LOESCH_MIT_WERT = frozenset({"-path", "-literalpath"})
_PS_OPT_MIT_WERT = frozenset(
    {"-filter", "-include", "-exclude", "-erroraction", "-warningaction", "-outvariable", "-errorvariable"}
)
_INLINE_GEFAHR = re.compile(
    r"(?:" + _ENV + r"|secret|credential|\bshutil\.rmtree\b|\bos\.(?:remove|unlink|rmdir)\b|\.unlink\s*\()",
    re.IGNORECASE,
)


def _strip_heredocs(befehl: str) -> str:
    """Ersetzt Heredoc-Körper durch Leerzeilen (Zeilenzahl bleibt), damit Zitate darin nicht stören."""

    def _ers(m: re.Match[str]) -> str:
        kopf = m.group(0)[: m.start(3) - m.start(0)]
        return kopf + _nur_umbrueche(m.group(3))

    return _HEREDOC.sub(_ers, befehl)


def _cd_aktualisieren(akt_cwd: str | None, args: list[_ShellToken], lokal: bool) -> tuple[str | None, bool]:
    """Folgt ``cd`` im Befehls-Ablauf; liefert ``(neuer_cwd_str, unbekannt)``."""
    if not lokal:
        return akt_cwd, True
    ziel_tok = args[1] if len(args) >= 2 and args[0].wert == "--" else (args[0] if args else None)
    if ziel_tok is None:
        heim = _heim_kandidaten()
        return (heim[0], False) if heim else (None, True)
    ziel = ziel_tok.wert
    if ziel == "-" or ziel.startswith("-"):
        return akt_cwd, True
    if "$" in ziel or "%" in ziel:
        if ziel_tok.einzelzitat:
            return akt_cwd, True
        cwd_p = Path(akt_cwd) if akt_cwd and not (sys.platform == "win32" and akt_cwd.startswith("/")) else None
        aufg = _variablen_aufloesen(ziel, cwd_p)
        if aufg is None:
            return akt_cwd, True
        ziel = aufg
    if ziel == "~" or ziel.startswith(("~/", "~\\")):
        heim = _heim_kandidaten()
        if not heim:
            return akt_cwd, True
        ziel = heim[0].rstrip("/\\") + ("/" + ziel[2:] if len(ziel) > 2 else "")
    z_slash = ziel.replace("\\", "/")
    if z_slash.startswith("/") and not re.match(r"^[A-Za-z]:", z_slash):
        if sys.platform == "win32" and (msys := re.fullmatch(r"/([a-zA-Z])(/.*)?", z_slash)):
            return f"{msys.group(1).upper()}:{msys.group(2) or '/'}", False
        return posixpath.normpath(z_slash), False
    if re.match(r"^[A-Za-z]:", z_slash):
        return str(Path(ziel)), False
    if akt_cwd is None:
        return None, True
    if akt_cwd.startswith("/") and not re.match(r"^[A-Za-z]:", akt_cwd):
        return posixpath.normpath(akt_cwd.rstrip("/") + "/" + z_slash), False
    return str((Path(akt_cwd) / Path(ziel)).resolve()), False


def _loesch_pfade_aus_args(cmd_base: str, args: list[_ShellToken]) -> list[tuple[str, bool]]:
    """Extrahiert Zielpfade aus POSIX- und PowerShell-/CMD-Löschbefehlen."""
    pfade: list[tuple[str, bool]] = []
    ende_opt = False
    i = 0
    while i < len(args):
        tok = args[i]
        w = tok.wert
        klein = w.lower()
        if not ende_opt and w == "--":
            ende_opt = True
            i += 1
            continue
        if not ende_opt and cmd_base in ("remove-item", "ri"):
            if klein in _PS_LOESCH_MIT_WERT and i + 1 < len(args):
                pfade.append((args[i + 1].wert, args[i + 1].einzelzitat))
                i += 2
                continue
            if klein in _PS_OPT_MIT_WERT:
                i += 2
                continue
            if w.startswith("-"):
                i += 1
                continue
        elif not ende_opt and cmd_base in ("del", "erase", "rd"):
            if w.startswith("/") and len(w) <= 3 and w[1:].isalpha():
                i += 1
                continue
            if w.startswith("-") and w != "-":
                i += 1
                continue
        elif not ende_opt and w.startswith("-") and w != "-":
            i += 1
            continue
        pfade.append((w, tok.einzelzitat))
        i += 1
    return pfade


def _git_push_glied_gesperrt(
    args: list[_ShellToken],
    akt_cwd: str | None,
    cwd_unbekannt: bool,
    kontext: _HookKontext,
) -> bool:
    """Strenge ``git push``-Prüfung im Hook-Modus auf de-quotierten Shell-Tokens (#1031)."""
    push_cwd = akt_cwd
    push_unbekannt = cwd_unbekannt
    hat_cfg = False
    i = 0
    while i < len(args) and args[i].wert.startswith("-"):
        w = args[i].wert
        if w == "-C" and i + 1 < len(args):
            push_cwd, push_unbekannt = _cd_aktualisieren(push_cwd, [args[i + 1]], kontext.lokal)
            i += 2
            continue
        if w.startswith("-C") and len(w) > 2:
            push_cwd, push_unbekannt = _cd_aktualisieren(push_cwd, [_ShellToken(w[2:])], kontext.lokal)
            i += 1
            continue
        if w in ("-c", "--config-env") or w.startswith(("-c", "--config-env=")):
            hat_cfg = True
        i += 2 if w in _GIT_GLOBAL_MIT_WERT else 1
    if i >= len(args) or args[i].wert.lower() != "push":
        return False

    push_args = args[i + 1 :]
    flags: list[str] = []
    rest: list[str] = []
    ende_opt = False
    ueberspringen = False
    for tok in push_args:
        t = tok.wert
        if ueberspringen:
            ueberspringen = False
            continue
        if not ende_opt and t == "--":
            ende_opt = True
            continue
        if not ende_opt and t.startswith("-"):
            flags.append(t.lower())
            if t.lower() in _GIT_PUSH_MIT_WERT:
                ueberspringen = True
        else:
            rest.append(t)

    # Im Hook-Modus sind Config-Overrides, Force-, Lösch- und Sammel-Flags IMMER gesperrt.
    if hat_cfg:
        return True
    if any(
        re.fullmatch(
            r"--(?:all|mirror|tags|delete|force|force-if-includes|prune)"
            r"|--force-with-lease(?:=.*)?|--(?:repo|receive-pack|exec|upload-pack)(?:=.*)?"
            r"|-[a-z]*[df][a-z]*",
            f,
        )
        for f in flags
    ):
        return True

    if len(rest) < 2:
        if not kontext.lokal or not kontext.ticket or push_unbekannt:
            return True
        if len(rest) == 1 and (rest[0].startswith("-") or any(z in rest[0] for z in (":", "+", "/", ".."))):
            return True
        if kontext.zweig is not None:
            zweig = kontext.zweig
        elif push_cwd is not None:
            zweig = _aktueller_git_zweig(Path(push_cwd))
        else:
            zweig = None
        return not _ist_eigener_ticket_zweig(zweig, kontext.ticket)

    ziele_roh = rest[1:]
    if any(z.startswith((":", "+")) for z in ziele_roh):
        return True
    for z_roh in ziele_roh:
        ziel = z_roh.rpartition(":")[2]
        kurz = ziel.removeprefix("refs/heads/")
        if ".." in ziel or not _EIGENER_ZIEL.fullmatch(ziel):
            return True
        if kontext.ticket and not _ist_eigener_ticket_zweig(kurz, kontext.ticket):
            return True
    return False


def _hook_glieder_pruefen(befehl: str, kontext: _HookKontext) -> tuple[int | None, bool]:
    """Strukturelle Shell-Prüfung im Hook-Modus: liefert ``(treffer_zeile, zerlegt_ok)``."""
    ohne_hd = _strip_heredocs(befehl)
    try:
        glieder, eingebettet = _zerlege_shell(ohne_hd)
    except _ShellUnlesbar:
        return None, False

    for innen in eingebettet:
        if innen.strip() and _befehl_zeile(innen, kontext=kontext) is not None:
            pos = befehl.find(innen)
            return (befehl.count("\n", 0, pos) if pos >= 0 else 0), True

    akt_cwd: str | None = str(kontext.cwd) if kontext.lokal and kontext.cwd is not None else None
    cwd_unbekannt = False

    for glied in glieder:
        zeile_nr = befehl.count("\n", 0, glied.start)
        for op, ziel in glied.umleitungen:
            if ">" in op and _PFAD.search(ziel.lower()):
                return zeile_nr, True

        idx = _befehl_anfang(glied.tokens)
        if idx >= len(glied.tokens):
            continue
        cmd_roh = glied.tokens[idx].wert
        cmd_clean = cmd_roh.lstrip("\\")
        cmd = _basisname(cmd_clean).lower()
        cmd_base = cmd[:-4] if cmd.endswith(".exe") else cmd
        args = glied.tokens[idx + 1 :]

        if cmd_base == "cd":
            akt_cwd, cwd_unbekannt = _cd_aktualisieren(akt_cwd, args, kontext.lokal)
            continue

        if cmd_base == "git":
            if _git_push_glied_gesperrt(args, akt_cwd, cwd_unbekannt, kontext):
                return zeile_nr, True
            continue

        if cmd_base in _LOESCH_BEFEHLE:
            pfade = _loesch_pfade_aus_args(cmd_base, args)
            if not pfade:
                continue
            for pfad, einzel in pfade:
                if (
                    cwd_unbekannt
                    and not pfad.replace("\\", "/").startswith(("/", "~", "$", "%"))
                    and not re.match(r"^[A-Za-z]:", pfad)
                ):
                    return zeile_nr, True
                if not _rm_pfad_erlaubt(pfad, einzelzitat=einzel, kontext=kontext, cwd_override=akt_cwd):
                    return zeile_nr, True
            continue

        if cmd_base == "find":
            arg_werte = [t.wert.lower() for t in args]
            hat_loesch = "-delete" in arg_werte
            if not hat_loesch:
                for k, v in enumerate(arg_werte):
                    if v in ("-exec", "-execdir", "-ok", "-okdir") and k + 1 < len(arg_werte):
                        if _basisname(arg_werte[k + 1].lstrip("\\")) in _LOESCH_BEFEHLE:
                            hat_loesch = True
                            break
            if hat_loesch:
                such_pfade: list[tuple[str, bool]] = []
                for tok in args:
                    if tok.wert.startswith("-") or tok.wert in ("(", "!"):
                        break
                    such_pfade.append((tok.wert, tok.einzelzitat))
                if not such_pfade:
                    such_pfade = [(".", False)]
                for pfad, einzel in such_pfade:
                    if cwd_unbekannt or not _rm_pfad_erlaubt(
                        pfad, einzelzitat=einzel, kontext=kontext, cwd_override=akt_cwd
                    ):
                        return zeile_nr, True
            continue

        if cmd_base in _INTERAKTIV_SHELLS:
            innen_tok = _shell_c_argument(args)
            if innen_tok is not None and innen_tok.wert.strip():
                sub_cwd = (
                    Path(akt_cwd)
                    if kontext.lokal and akt_cwd and not (sys.platform == "win32" and akt_cwd.startswith("/"))
                    else kontext.cwd
                )
                sub_ctx = _HookKontext(
                    cwd=sub_cwd,
                    ticket=kontext.ticket,
                    zweig=kontext.zweig,
                    lokal=kontext.lokal,
                    ssh_tiefe=kontext.ssh_tiefe,
                )
                if _befehl_zeile(innen_tok.wert, kontext=sub_ctx) is not None:
                    return zeile_nr, True

        if cmd_base in ("python", "python3", "node"):
            flag = "-c" if cmd_base.startswith("python") else "-e"
            for k, tok in enumerate(args):
                if tok.wert == flag and k + 1 < len(args):
                    code = args[k + 1].wert
                    if _INLINE_GEFAHR.search(code):
                        return zeile_nr, True
                    break

        if _ist_deploy_skript_arg(cmd_clean):
            return zeile_nr, True

        if cmd_base in _DEPLOY_RUNNER:
            for tok in args:
                if tok.wert.startswith("-"):
                    continue
                if _ist_deploy_skript_arg(tok.wert):
                    return zeile_nr, True
                break

        if cmd_base in _SCHREIB_BEFEHLE_PFAD:
            for tok in args:
                if _PFAD.search(tok.wert.lower()):
                    return zeile_nr, True

        if cmd_base not in ("echo", "printf", "rg", "grep", "egrep", "fgrep"):
            rekonstruiert = " ".join(t.wert for t in glied.tokens[idx:]).lower()
            if _BEFEHL_HOOK.search(rekonstruiert):
                return zeile_nr, True

    return None, True


def _rm_treffer(b: str, kontext: _HookKontext | None = None) -> re.Match[str] | None:
    for m in _RM.finditer(b):
        argumente = _rm_argumente(m.group(1))
        schalter: list[str] = []
        pfade: list[tuple[str, bool]] = []
        ende_opt = False
        for text, einzel in argumente:
            if not ende_opt and text == "--":
                ende_opt = True
                continue
            if not ende_opt and text.startswith("-") and text != "-":
                schalter.append(text)
            else:
                pfade.append((text, einzel))
        if not any(re.fullmatch(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive", s) for s in schalter):
            continue
        for pfad, einzel in pfade:
            if not _rm_pfad_erlaubt(pfad, einzelzitat=einzel, kontext=kontext):
                return m
    return None


def _aktueller_git_zweig(ordner: Path) -> str | None:
    """Aktueller Git-Zweig von ``ordner`` (``git symbolic-ref --short HEAD``) oder ``None``."""
    if not ordner.is_dir():
        return None
    from . import prozessbaum

    try:
        erg = subprocess.run(
            ["git", "symbolic-ref", "--short", "HEAD"],
            cwd=str(ordner),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
            **prozessbaum.ohne_fenster(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return erg.stdout.strip() if erg.returncode == 0 and erg.stdout.strip() else None


def _ist_eigener_ticket_zweig(zweig: str | None, ticket: str | None) -> bool:
    if not zweig or not ticket or ".." in zweig or zweig.endswith(".lock"):
        return False
    treffer = _EIGENER_ZWEIG.fullmatch(zweig)
    return bool(treffer and treffer.group(2) == ticket)


def _push_ziel_ordner(befehl_orig: str, basis: Path) -> list[tuple[Path, bool]]:
    """Für jeden ``git push`` in ``befehl_orig``: ``(arbeits_ordner, hat_config_override)``."""
    try:
        glieder, _ = _zerlege_shell(befehl_orig)
    except _ShellUnlesbar:
        return []
    ordner = basis
    treffer: list[tuple[Path, bool]] = []
    for glied in glieder:
        idx = _befehl_anfang(glied.tokens)
        if idx >= len(glied.tokens):
            continue
        cmd = _basisname(glied.tokens[idx].wert).lower()
        args = glied.tokens[idx + 1 :]
        if cmd == "cd":
            ziel = args[1].wert if len(args) >= 2 and args[0].wert == "--" else (args[0].wert if args else "")
            if not ziel:
                heim = _heim_kandidaten()
                if heim:
                    ordner = Path(heim[0])
            elif not ziel.startswith("-"):
                ordner = (ordner / Path(ziel).expanduser()).resolve()
        elif cmd == "git":
            push_ordner = ordner
            hat_cfg = False
            i = 0
            while i < len(args) and args[i].wert.startswith("-"):
                w = args[i].wert
                if w == "-C" and i + 1 < len(args):
                    push_ordner = (push_ordner / Path(args[i + 1].wert).expanduser()).resolve()
                    i += 2
                    continue
                if w.startswith("-C") and len(w) > 2:
                    push_ordner = (push_ordner / Path(w[2:]).expanduser()).resolve()
                    i += 1
                    continue
                if w in ("-c", "--config-env") or w.startswith(("-c", "--config-env=")):
                    hat_cfg = True
                if w in _GIT_GLOBAL_MIT_WERT:
                    i += 2
                else:
                    i += 1
            if i < len(args) and args[i].wert == "push":
                treffer.append((push_ordner, hat_cfg))
    return treffer


def _push_treffer(b: str, b_orig: str = "", kontext: _HookKontext | None = None) -> re.Match[str] | None:
    """Jeder ``git push`` außer einem ausdrücklichen Push auf ``ticket/`` oder ``wip/`` (#383)
    sowie im Hook (#1031) einem bloßen ``git push`` ohne Force auf dem eigenen Ticket-/WIP-Zweig.

    Lösch- oder Sammel-Schalter (``--all``/``--mirror``/``--tags``/``--delete``/``-d``),
    ``:ref`` (löschen), ``+ref`` (erzwingen) und jedes fremde Ziel (inkl. ``main``/``master``)
    bleiben Klasse 2.
    """
    ordner_infos = (
        _push_ziel_ordner(b_orig, kontext.cwd or Path.cwd()) if kontext is not None and kontext.lokal and b_orig else []
    )
    for nr, m in enumerate(_PUSH.finditer(b)):
        teile = re.split(r"\s+\d*[<>]", m.group(1))[0].split()  # Umleitung „2>…“ gehört nicht dazu
        flags: list[str] = []
        rest: list[str] = []
        ende_opt = False
        ueberspringen = False
        for t in teile:
            if ueberspringen:
                ueberspringen = False
                continue
            if not ende_opt and t == "--":
                ende_opt = True
                continue
            if not ende_opt and t.startswith("-"):
                flags.append(t)
                if t in _GIT_PUSH_MIT_WERT:
                    ueberspringen = True
            else:
                rest.append(t)
        if any(re.fullmatch(r"--(?:all|mirror|tags|delete)|-[a-z]*d[a-z]*", t) for t in flags):
            return m
        if len(rest) < 2:
            if kontext is None or not kontext.lokal or not kontext.ticket:
                return m
            if any(
                re.fullmatch(
                    r"-[a-z]*f[a-z]*|--force|--force-with-lease(?:=.*)?|--force-if-includes"
                    r"|--prune|--(?:repo|receive-pack|exec|upload-pack)(?:=.*)?",
                    t,
                )
                for t in flags
            ):
                return m
            if len(rest) == 1 and (rest[0].startswith("-") or any(z in rest[0] for z in (":", "+", "/", ".."))):
                return m
            if nr < len(ordner_infos):
                repo_ordner, hat_cfg = ordner_infos[nr]
                if hat_cfg:
                    return m
            else:
                if re.search(r"(?:^|\s)(?:-c\b|--config-env\b)", b_orig):
                    return m
                repo_ordner = kontext.cwd or Path.cwd()
            zweig = kontext.zweig if kontext.zweig is not None else _aktueller_git_zweig(repo_ordner)
            if _ist_eigener_ticket_zweig(zweig, kontext.ticket):
                continue
            return m
        ziele_roh = rest[1:]
        if any(z.startswith((":", "+")) for z in ziele_roh):
            return m
        ziele = [z.rpartition(":")[2] for z in ziele_roh]
        if not ziele or not all(".." not in z and _EIGENER_ZIEL.fullmatch(z) for z in ziele):
            return m
    return None


def _befehl_zeile(befehl: str, *, kontext: _HookKontext | None = None) -> str | None:
    """Zeile von ``befehl`` mit Klasse-2-Handlung (siehe :func:`handlung_klasse_2`)."""
    pruef_befehl = befehl
    nr: list[int] = []
    if kontext is not None and _SSH_WORT.search(befehl):
        ssh_zeile, pruef_befehl = _ssh_pruefen(befehl, kontext)
        if ssh_zeile is not None:
            nr.append(ssh_zeile)
    glied_zerlegt = False
    if kontext is not None:
        glied_zeile, glied_zerlegt = _hook_glieder_pruefen(pruef_befehl, kontext)
        if glied_zeile is not None:
            nr.append(glied_zeile)
    roh = pruef_befehl.lower()
    ohne = _ohne_zitate(roh)
    offen = re.sub(r"['\"]", " ", roh)  # Inhalte bleiben, nur die Zeichen fallen
    # Beide Sichten behalten die Zeilen-Umbrüche: Zeilen-Nummer = Umbrüche vor dem Treffer.
    befehl_muster = _BEFEHL_HOOK if kontext is not None else _BEFEHL
    if m := befehl_muster.search(ohne):
        nr.append(ohne.count("\n", 0, m.end()))
    for m in _DEPLOY_AUFRUF.finditer(ohne):
        skript = m.group("skript")
        if not _ist_staging_nur(skript) and "tests/" not in skript and "=" not in skript:
            nr.append(ohne.count("\n", 0, m.start("skript")))
            break
    for m in _DEPLOY_DYNAMISCH.finditer(ohne):
        skript = m.group("skript")
        if not _ist_staging_nur(skript) and "tests/" not in skript:
            nr.append(ohne.count("\n", 0, m.start("skript")))
            break
    if not glied_zerlegt:
        if m := _push_treffer(ohne, pruef_befehl, kontext=kontext):
            nr.append(ohne.count("\n", 0, m.end()))
    for m in _DEPLOY_SKRIPT.finditer(roh):
        if not _ist_staging_nur(m.group(0)) and "tests/" not in m.group(0):
            nr.append(roh.count("\n", 0, m.end()))
            break
    for h in _HEREDOC.finditer(roh):
        heredoc = re.sub(r"['\"]", " ", h.group(3))
        if m := _BEFEHL.search(heredoc) or _push_treffer(heredoc):
            nr.append(roh.count("\n", 0, h.start(3) + m.end()))
            break
    if not glied_zerlegt:
        if m := _rm_treffer(pruef_befehl, kontext=kontext):
            nr.append(pruef_befehl.count("\n", 0, m.end()))
    if m := _SQL.search(offen):
        nr.append(offen.count("\n", 0, m.end()))
    if not nr:
        return None
    zeilen = befehl.splitlines() or [befehl]
    return zeilen[min(min(nr), len(zeilen) - 1)]


# --- Werkzeuge und Pfade ---------------------------------------------------------------------

_WERKZEUG = re.compile(
    r"^mcp__.*(?:purchase|buy|order|renew|pay|billing|charge|invoice|refund|subscri|cancel|transfer"
    r"|delete|remove|destroy|deploy|publish|release|create_?phone|outbound_?call|send|ssh|remote"
    r"|account|password|secret|credential|rotate_?key|grant|revoke|invite|ban_?user|create_?user"
    r"|update_?user|modify_?user)"
)
_PFAD = re.compile(_ENV + r"|secret|credential")


def _ziel_text(ziel: str, n: str | int) -> str:
    """Marke → lesbare Regel; ohne bekannte eigene Nummer Klartext statt ``<n>``."""
    if ziel not in (_EIGENER_TICKET_ZWEIG, _EIGENER_WIP_ZWEIG):
        return ziel
    art = ziel.split("/")[0]
    if str(n).strip().isdigit():
        return f"{art}/{str(n).strip()}-<kurzname>"
    return f"eigener {'Ticket' if art == 'ticket' else 'Sicherungs'}-Zweig {art}/<eigene Nummer>-<kurzname>"


def klasse_2_erkennung() -> str:
    """Klasse 2 mit ihren Handlungen — die eine Fassung für jede Liste „was gehört dem Nutzer“."""
    return (
        "Live schalten, Kosten auslösen, Konten echter Personen ändern, echte Daten löschen — nur wenn "
        "du diese Handlung selbst ausführen willst; erklärt mit "
        f"`--handlung <{'|'.join(HANDLUNGEN)}>`"
    )


#: Zwei typische Fälle, in denen eine Session fälschlich wartet — für Bau-Session und Aufseher gleich.
TYPISCHE_FAELLE = (
    "Hauptzweig (master) rot durch fremden Commit → nicht warten, der Aufseher startet ein Reparatur-Ticket, "
    "eigenes Ticket weiterbauen; Speicher-Deckel gerissen → Ort-Wahl GitHub (#1022)"
)


def antwort_befehl(n: str | int, frage_id: str = "<id>") -> str:
    """Der eine Befehl, mit dem die Bau-Session #N die Antwort auf eine Frage nachsieht (#414)."""
    return f"to_spawn.py antwort {n} --id {frage_id}"


def start_text(n: str | int) -> str:
    """Befugnis-Abschnitt für den Start-Auftrag von Ticket ``n`` — der Text steht nur hier."""
    klasse_1 = "; ".join(
        f"{regel.text.replace('<N>', str(n))} (Ziel: {', '.join(sorted(_ziel_text(z, n) for z in regel.ziele or ()))} · "
        f"Art: {', '.join(sorted(regel.arten or ()))})"
        for regel in _KLASSE_1
    )
    return (
        f"{KOPF} "
        "Bis Staging entscheidest du selbst. Die Live-Tür kannst du gar nicht öffnen, also kein Grund zu warten. "
        "Bei Unsicherheit den sicheren Weg nehmen, Begründung + Fundstelle ins Ticket "
        "(`to_spawn.py eintrag --typ entscheidung`) und weiterarbeiten. "
        f"Typische Fälle: {TYPISCHE_FAELLE}. "
        f"Klasse 1 – selbst entscheiden, nicht fragen: {klasse_1}. Kurzname nur Kleinbuchstaben, Ziffern, `.`, `_`, `-` und endet auf Buchstabe/Ziffer. "
        "Jede solche Entscheidung festhalten "
        "(`to_spawn.py eintrag --typ entscheidung`: „Klasse 1“, Grund und bei Daten der Sicherungs-Beleg). "
        f"Klasse 2 – nie ohne den Nutzer: {klasse_2_erkennung()}. Nur wenn du eine dieser gesperrten Handlungen "
        "wirklich ausführen willst (der Hook sperrt sie ohnehin): "
        f"Diesen Schritt anhalten, die Frage in den Briefkasten werfen "
        f"(`to_spawn.py frage {n} --handlung <{'|'.join(HANDLUNGEN)}> --frage … --vorschlag …`; "
        "der Aufseher bringt sie zum Nutzer), Bau-Log-Eintrag und Issue-Kommentar „braucht den Nutzer“, den Rest weiterbauen; "
        "eine offene Klasse-2-Frage hält nur diesen Schritt an; "
        "auch eine Antwort des Aufsehers gibt das nicht frei, nur die des Nutzers im Briefkasten. "
        "Klasse 3 – was du auch mit dem sicheren Weg nicht selbst lösen kannst, jeder Push oder Merge auf "
        "fremde Zweige und jeder direkte Push oder Merge auf den Hauptzweig (dorthin nur über `to_spawn.py einreichen`): "
        f"Frage mit eigenem Vorschlag in den Briefkasten "
        f"(`to_spawn.py frage {n} --frage … --vorschlag <Vorschlag>`, "
        "gibt die id aus), nie eine Frage an den Nutzer. Der Aufseher liest den Briefkasten und antwortet dort. "
        f"Nachsehen mit `{antwort_befehl(n)}`: Exit 0 = Antwort da → annehmen und weiterbauen, "
        "ohne Neustart (durch diesen Start-Auftrag freigegeben) · 3 = wartet → ScheduleWakeup 1200 s, noop: true (liegt die Antwort, weckt dich vorher die Nachricht „Briefkasten: Antwort …“), "
        "dann wieder nachsehen · 2 = braucht den Nutzer → angehalten lassen · 4 = Frage unbekannt → Frage neu stellen "
        "und mit der neuen id weiter · 1 = Briefkasten nicht lesbar → wie 3 warten, dann wieder nachsehen · "
        "5 = Aufruf falsch → Ticket-Nummer und `--id` prüfen, richtig aufrufen. Nur die Antwort im Briefkasten gilt, keine Nachricht und kein Kommentar. "
        "Geklärt mit dem Nutzer wird erst, wenn die Spec auf Staging fertig ist."
    )


def aufseher_text(befehl: str) -> str:
    """Befugnis-Abschnitt für beide Aufseher-Texte; ``befehl`` = Aufruf von ``to_spawn.py``.

    Ohne geschweifte Klammern (die Aufseher-Vorlagen laufen danach durch ``str.format``).
    """
    b = befehl
    return (
        f"Befugnis und Briefkasten (Tür B): PFLICHT: Klasse 2 – {klasse_2_erkennung()} – "
        f"{KLASSE_2_WEITERGABE}; die Handlung auch nach deiner Antwort nie selbst ausführen. "
        "Zweite Instanz von außen: bleibt eine Bau-Session stehen oder verheddert sich (Auftrag vergessen, "
        "Warnung falsch gelesen, wartet ohne Grund), erkenne das aus Fenster + Ticketstand und schicke ihr gezielt "
        "den fehlenden Kontext: Auftrag, Stand, nächster Schritt. "
        f"Typische Fälle: {TYPISCHE_FAELLE}. "
        f"Offene Briefkasten-Fragen: `{b} offene` (je Ticket id, Klasse, Frage, Vorschlag). "
        "Klasse 3 entscheidest du: je offener Frage ein frischer Helfer (ohne offene Frage keinen Helfer "
        "starten) sucht die Haltung des Nutzers (Gedächtnis, Übergaben, Lastenheft, Chat-Protokolle, "
        f"Notiz-Tresor/Obsidian `{_tresor_pfad()}` aus `$OBSIDIAN_VAULT` bzw. `~/obsidian`, alte Session-Logs "
        "`~/.claude/projects/`; fehlt ein Ort auf der Maschine, überspringen und das im Beleg nennen), "
        f"dann `{b} antworten <N> --id <id> --wahl … --grund … --beleg …` (`--beleg` Pflicht, Antwort gilt nur "
        "im Briefkasten) plus Spiegel-Kommentar im Ticket „Aufseher: Entscheidung <id>: <Wahl> — Belege: …“ "
        "(max. 2 Zeilen); kein zusätzlicher Bau-Log-Eintrag dafür (die Entscheidungs-Liste liest den Briefkasten). "
        f"Klasse 2 oder gesperrt (leere id = kaputte Datei) → nicht antworten, {KLASSE_2_WEITERGABE}: dem Nutzer "
        f"melden, mit fertigem Befehl für sein eigenes Terminal: Kommentar im Ticket „{KLASSE_2_KOMMENTAR}: "
        f"<Frage> — Live-Ja: {_ja_aufforderung()}; sonst bitte im eigenen Terminal ausführen: `{b} nutzer-antwort <N> --id <id> --wahl <Wahl> "
        "--grund <Grund>`“ (N und id eingesetzt). Für offene Briefkasten-Fragen gibt nur diese Antwort im Briefkasten frei, "
        "nie ein Kommentar im Ticket (Ausnahme für den Live-Schritt nach Abnahme: der Abnahme-Kommentar „passt“ des Nutzers "
        "im Abnahme-Ticket ist bereits die Live-Freigabe für diese Spec — dort keine Briefkasten-Frage stellen); "
        "eine kaputte Datei prüft und löscht nur der Nutzer. "
        "VERBOTEN: die Sperre von `nutzer-antwort` umgehen (Schein-Terminal wie `script -qc`, direkter "
        "Python-Aufruf von `nutzer_antworten`, Hand-Eintrag in die Briefkasten-Datei) und `nutzer-antwort` "
        "selbst ausführen oder von einer Session ausführen lassen. "
        "Übergang (alter Start-Auftrag: Rückfrage nur im Bau-Log als blockiert/frage, ohne Briefkasten-Frage): "
        "gleiche Klassen; Klasse 3 per Issue-Kommentar (max. 2 Zeilen) + "
        f"`{b} eintrag --ticket <N> --typ entscheidung --frage … --wahl … --grund …`; "
        f"Klasse 2 {KLASSE_2_WEITERGABE}: Kommentar im Ticket „{KLASSE_2_KOMMENTAR}: <Frage>“. "
        f"Maßstab für deine Antworten auf Fragen der Bau-Sessions: {_linie()}"
    )


def _tresor_pfad() -> str:
    """Aktueller Ort des Notiz-Tresors aus der einen Quelle :func:`config.notiz_tresor` (#365).

    Fehlt ein bestimmbarer Heimordner (z. B. Import in schmaler Umgebung, #212),
    bleibt der symbolische Pfad ``~/obsidian`` statt eines Import-Absturzes.
    """
    from . import config

    try:
        return config.notiz_tresor().as_posix()
    except config.KeinHeimOrdner:
        return "~/obsidian"


def _ja_aufforderung() -> str:
    """Kurzer Live-Ja-Befehl aus seiner einzigen Quelle (#531); spät importiert, ``briefkasten`` importiert ``befugnis``."""
    from .briefkasten import ja_aufforderung

    return ja_aufforderung()


def _linie() -> str:
    """Entscheidungs-Linie aus ihrer einzigen Quelle (#376); spät importiert, ``anleitung`` liest ``KOPF``."""
    from .anleitung import entscheidungs_linie

    return entscheidungs_linie()
