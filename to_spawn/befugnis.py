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

import base64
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
    powershell: bool = False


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
    ist_ps = isinstance(werkzeug, str) and werkzeug.strip().lower() == "powershell"
    kontext = _HookKontext(cwd=basis, ticket=eigen or None, zweig=zweig, lokal=True, ssh_tiefe=0, powershell=ist_ps)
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
_ZITAT = re.compile(r"\$'(?:\\.|[^'\\])*'|'[^']*'|\"(?:\\.|[^\"\\])*\"")
#: Inhalt in Anführungszeichen direkt dahinter wird ausgeführt, bleibt also drin.
_DURCHREICHEN = re.compile(
    r"(?:\b(?:bash|sh|zsh|su)\s+(?:-\S+\s+)*-\w*c"
    r"|\b(?:pwsh|powershell)(?:\.exe)?\s+(?:-\S+\s+)*-(?:c|command)"
    r"|\bcmd(?:\.exe)?\s+(?:-\S+\s+|/\S+\s+)*/c"
    r"|\beval|\bssh\b[^;&|\n]*|\bxargs(?:\s+-\S+)*"
    r"|\btimeout\s+(?:-\S+\s+)*\S+|\bwatch(?:\s+-\S+)*)\s*$"
)
_ENV = r"(?:(?<=^)|(?<=[\\/\s='\">]))\.env(?!\.(?:example|sample|template|dist)(?![\w.-]))(?![\w-])"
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
    r"(?:=|\bin\s+|['\"(\[,]\s*)[\w./\\~-]*(?:deploy|rollout|release|publish)[\w.-]*\.(?:sh|ps1|py|js|ts|bat|cmd)(?![\w.])"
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
_SSH_VERBOTENE_O = (
    "proxycommand",
    "localcommand",
    "remotecommand",
    "permitlocalcommand",
    "proxyjump",
    "knownhostscommand",
    "include",
    "match",
)
_SHELL_SCHLUESSEL = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "fi", "done"})
_BEFEHL_PRAEFIXE = frozenset({"sudo", "exec", "nohup", "env", "time", "command", "nice", "stdbuf", "setsid"})
_PRAEFIX_MIT_WERT = frozenset(
    {"-u", "-g", "-C", "-n", "-i", "-o", "-e", "-k", "-s", "-S", "--signal", "--kill-after", "--chdir"}
)
_INTERAKTIV_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "pwsh", "powershell", "cmd"})
_POSIX_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_ZUWEISUNG = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_GIT_GLOBAL_MIT_WERT = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
)
_GIT_PUSH_MIT_WERT = frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec", "--upload-pack"})
_GIT_PUSH_VERBOTENE_LANG = (
    "all",
    "mirror",
    "tags",
    "delete",
    "force",
    "force-with-lease",
    "force-if-includes",
    "prune",
    "repo",
    "receive-pack",
    "exec",
    "upload-pack",
)
_GIT_CONFIG_EXEC_KEYS = frozenset(
    {"core.sshcommand", "core.pager", "core.fsmonitor", "core.editor", "credential.helper", "diff.external"}
)
_PS_OPT_WERT_WRAPPER = frozenset(
    {
        "-executionpolicy",
        "-ep",
        "-windowstyle",
        "-w",
        "-inputformat",
        "-if",
        "-outputformat",
        "-of",
        "-configurationname",
        "-settingsfile",
        "-custompipename",
    }
)
_LOKALE_URL = re.compile(
    r"^https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:[/?#].*)?$",
    re.IGNORECASE,
)
_PS_IO_AUFRUF = re.compile(
    r"^\[(?:system\.)?io\.(?:file|directory)\]::(write\w*|append\w*|create\w*|openwrite|copy|move|replace|delete)\b",
    re.IGNORECASE,
)
_PYTHON_CMD = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|py)$")
_DEPLOY_PROD_BEFEHLE = frozenset(
    {
        "npm",
        "pnpm",
        "yarn",
        "npx",
        "vercel",
        "netlify",
        "fly",
        "flyctl",
        "wrangler",
        "firebase",
        "serverless",
        "sls",
        "cdk",
        "sam",
        "make",
        "just",
        "docker",
        "helm",
    }
)
_DB_CLIENTS = frozenset({"psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "cockroach", "duckdb"})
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
    heredocs: list[str] = field(default_factory=list)
    start: int = 0
    ende: int = 0
    nach_pipe: bool = False
    hat_stdin: bool = False


def _basisname(pfad: str) -> str:
    return pfad.replace("\\", "/").rsplit("/", 1)[-1]


def _lese_heredoc_koerper(text: str, pos: int, delim: str, strip_tabs: bool) -> tuple[str, int]:
    """Liest einen Heredoc-Körper ab Zeilenanfang ``pos`` bis zur Trennmarke ``delim``."""
    zeilen: list[str] = []
    n = len(text)
    i = pos
    while i < n:
        nl = text.find("\n", i)
        if nl == -1:
            zeile = text[i:]
            i = n
        else:
            zeile = text[i:nl]
            i = nl + 1
        pruef = zeile.rstrip("\r")
        if strip_tabs:
            pruef = pruef.lstrip("\t")
        if pruef == delim:
            return "\n".join(zeilen), i
        zeilen.append(zeile.rstrip("\r"))
    return "\n".join(zeilen), n


def _lese_klammer(text: str, pos: int, *, powershell: bool = False) -> tuple[str, int]:
    """Liest Inhalt ab direkt hinter ``$(`` bis zur passenden ``)``."""
    i, n, tiefe = pos, len(text), 1
    pending_hd: list[tuple[str, bool]] = []
    while i < n:
        ch = text[i]
        if ch == "\n" and pending_hd:
            i += 1
            for delim, strip_tabs in pending_hd:
                _, i = _lese_heredoc_koerper(text, i, delim, strip_tabs)
            pending_hd.clear()
            continue
        if not powershell and ch == "$" and i + 1 < n and text[i + 1] == "'":
            i += 2
            while i < n and text[i] != "'":
                if text[i] == "\\":
                    i += 2
                    continue
                i += 1
            if i >= n:
                raise _ShellUnlesbar("offenes $'-Zitat in $(…)")
            i += 1
            continue
        if ch == "'":
            ende = text.find("'", i + 1)
            if ende == -1:
                raise _ShellUnlesbar("offenes Einzelzitat in $(…)")
            i = ende + 1
            continue
        if ch == '"':
            i += 1
            while i < n and text[i] != '"':
                if powershell and text[i] == "`":
                    i += 2
                    continue
                if not powershell and text[i] == "\\":
                    i += 2
                    continue
                i += 1
            if i >= n:
                raise _ShellUnlesbar("offenes Doppelzitat in $(…)")
            i += 1
            continue
        if not powershell and ch == "<" and text[i : i + 2] == "<<" and text[i : i + 3] != "<<<":
            j = i + 2
            strip_tabs = j < n and text[j] == "-"
            if strip_tabs:
                j += 1
            while j < n and text[j] in " \t":
                j += 1
            m_delim = re.match(r"(['\"]?)(\w+)\1", text[j:])
            if m_delim:
                pending_hd.append((m_delim.group(2), strip_tabs))
                i = j + m_delim.end()
                continue
        if powershell and ch == "`":
            if i + 1 >= n:
                raise _ShellUnlesbar("offener Backtick in $(…)")
            i += 2
            continue
        if not powershell and ch == "\\":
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


def _zerlege_shell(text: str, *, powershell: bool = False) -> tuple[list[_ShellGlied], list[str]]:
    """Zerlegt einen Shell-Befehl in Glieder mit Text-Positionen, Heredocs und ``$(…)``/Backticks."""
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
    heredoc_strip = False
    pending_heredocs: list[tuple[str, bool, _ShellGlied]] = []
    nach_pipe = False
    n, i = len(text), 0

    def _tok_zu() -> None:
        nonlocal hat_tok, tok_dyn, tok_einzel, tok_gemischt, erwarte_umleitung, umleitung_op, heredoc_strip
        if not hat_tok:
            return
        wert = "".join(buf)
        buf.clear()
        if erwarte_umleitung:
            aktuell.umleitungen.append((umleitung_op, wert))
            if umleitung_op == "<<":
                pending_heredocs.append((wert, heredoc_strip, aktuell))
            erwarte_umleitung = False
            umleitung_op = ""
            heredoc_strip = False
        else:
            aktuell.tokens.append(_ShellToken(wert, tok_dyn, tok_einzel and not tok_gemischt))
        hat_tok = tok_dyn = tok_einzel = tok_gemischt = False

    def _glied_zu(pos: int, *, folge_pipe: bool = False) -> None:
        nonlocal aktuell, nach_pipe, erwarte_umleitung, umleitung_op, heredoc_strip
        _tok_zu()
        if erwarte_umleitung:
            raise _ShellUnlesbar("Umleitungsziel fehlt")
        if aktuell.tokens or aktuell.umleitungen or aktuell.hat_stdin:
            aktuell.ende = pos
            glieder.append(aktuell)
        nach_pipe = folge_pipe
        umleitung_op = ""
        heredoc_strip = False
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
            if pending_heredocs:
                for delim, strip_tabs, ziel_glied in pending_heredocs:
                    koerper, i = _lese_heredoc_koerper(text, i, delim, strip_tabs)
                    ziel_glied.heredocs.append(koerper)
                pending_heredocs.clear()
            aktuell.start = i
            continue
        if ch == "#" and not hat_tok:
            ende = text.find("\n", i)
            i = n if ende == -1 else ende
            continue
        if not powershell and ch == "\\" and i + 1 < n and text[i + 1] == "\n":
            i += 2
            continue
        if powershell and ch == "`":
            if text[i : i + 3] == "`\r\n":
                i += 3
                continue
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            if i + 1 < n:
                if not aktuell.tokens and not hat_tok:
                    aktuell.start = i
                buf.append(text[i + 1])
                hat_tok = True
                tok_gemischt = True
                i += 2
                continue
        if text[i : i + 2] in ("&&", "||", "|&"):
            op = text[i : i + 2]
            _glied_zu(i, folge_pipe=(op == "|&"))
            i += 2
            aktuell.start = i
            continue
        if powershell and ch == "(" and hat_tok:
            innen, i = _lese_klammer(text, i + 1, powershell=True)
            buf.append("(" + innen + ")")
            tok_gemischt = True
            continue
        if ch in ";|&()":
            if ch == "&" and i + 1 < n and text[i + 1] == ">":
                pass
            elif powershell and ch == "&" and not hat_tok and not aktuell.tokens:
                # PowerShell-Aufrufoperator ``& script.ps1``
                i += 1
                continue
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
                    heredoc_strip = True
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
        if not powershell and ch == "$" and i + 1 < n and text[i + 1] == "'":
            i += 2
            while i < n and text[i] != "'":
                if text[i] == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
                    i += 2
                    continue
                buf.append(text[i])
                i += 1
            if i >= n:
                raise _ShellUnlesbar("offenes $'-Zitat")
            hat_tok = True
            tok_gemischt = True
            i += 1
            continue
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
            tok_gemischt = True
            i += 1
            while i < n and text[i] != '"':
                c = text[i]
                if powershell and c == "`":
                    if i + 1 >= n:
                        raise _ShellUnlesbar("offenes Doppelzitat")
                    buf.append(text[i + 1])
                    i += 2
                    continue
                if not powershell and c == "\\":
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
                    innen, i = _lese_klammer(text, i + 2, powershell=powershell)
                    eingebettet.append(innen)
                    buf.append("$(" + innen + ")")
                    tok_dyn = True
                    continue
                if not powershell and c == "`":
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
        if not powershell and ch == "\\" and i + 1 < n and text[i + 1] in " \t'\"|&;<>()$":
            buf.append(text[i + 1])
            hat_tok = True
            tok_gemischt = True
            i += 2
            continue
        if ch == "$" and i + 1 < n and text[i + 1] == "(":
            innen, i = _lese_klammer(text, i + 2, powershell=powershell)
            eingebettet.append(innen)
            buf.append("$(" + innen + ")")
            hat_tok = True
            tok_dyn = True
            tok_gemischt = True
            continue
        if not powershell and ch == "`":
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


def _entpacke_vorsatz(
    tokens: list[_ShellToken],
    akt_cwd: str | None = None,
    cwd_unbekannt: bool = False,
    lokal: bool = True,
) -> tuple[int, dict[str, str], str | None, bool]:
    """Entpackt Shell-Schlüsselwörter, Zuweisungen und Befehls-Präfixe (inkl. ``env -C`` und ``uv run``)."""
    i = 0
    env_vars: dict[str, str] = {}
    cwd_out = akt_cwd
    unbek_out = cwd_unbekannt
    while i < len(tokens):
        w = tokens[i].wert
        if not tokens[i].dynamisch and w in _SHELL_SCHLUESSEL:
            i += 1
            continue
        if m_zuw := _ZUWEISUNG.match(w):
            env_vars[m_zuw.group(1)] = m_zuw.group(2)
            i += 1
            continue
        name = _basisname(w).lower()
        name_base = name[:-4] if name.endswith(".exe") else name
        if name_base in _BEFEHL_PRAEFIXE:
            i += 1
            while i < len(tokens) and tokens[i].wert.startswith("-"):
                opt = tokens[i].wert
                if name_base == "env":
                    if opt in ("-C", "--chdir") and i + 1 < len(tokens):
                        cwd_out, unbek_out = _cd_aktualisieren(cwd_out, [tokens[i + 1]], lokal)
                        i += 2
                        continue
                    if opt.startswith("-C") and len(opt) > 2:
                        cwd_out, unbek_out = _cd_aktualisieren(cwd_out, [_ShellToken(opt[2:])], lokal)
                        i += 1
                        continue
                    if opt.startswith("--chdir="):
                        cwd_out, unbek_out = _cd_aktualisieren(cwd_out, [_ShellToken(opt.split("=", 1)[1])], lokal)
                        i += 1
                        continue
                i += 2 if opt in _PRAEFIX_MIT_WERT else 1
            continue
        if name_base == "timeout":
            i += 1
            while i < len(tokens) and tokens[i].wert.startswith("-"):
                opt = tokens[i].wert
                i += 2 if opt in _PRAEFIX_MIT_WERT else 1
            if i < len(tokens):
                i += 1  # Dauer-Argument
            continue
        if name_base == "watch":
            i += 1
            while i < len(tokens) and tokens[i].wert.startswith("-"):
                opt = tokens[i].wert
                i += 2 if opt in ("-n", "--interval") else 1
            continue
        if name_base == "uv" and i + 1 < len(tokens) and tokens[i + 1].wert.lower() == "run":
            i += 2
            while i < len(tokens) and tokens[i].wert.startswith("-"):
                opt = tokens[i].wert
                if opt == "--":
                    i += 1
                    break
                i += 2 if opt in ("--with", "-w", "--python", "-p", "--directory", "--project") else 1
            continue
        break
    return i, env_vars, cwd_out, unbek_out


def _befehl_anfang(tokens: list[_ShellToken]) -> int:
    """Index des eigentlichen Befehls-Tokens hinter Shell-Schlüsselwörtern, Zuweisungen und Präfixen."""
    idx, _, _, _ = _entpacke_vorsatz(tokens)
    return idx


def _shell_wrapper_befehl(shell_base: str, args: list[_ShellToken]) -> tuple[str | None, bool, bool, str | None]:
    """Entpackt Shell-Wrapper-Argumente (``-c``, ``/c``, ``/k``, ``-Command``, ``-EncodedCommand``).

    Liefert ``(innen_befehl, ist_powershell, fehler_fail_closed, wd_override)``.
    """
    if shell_base in ("pwsh", "powershell"):
        wd_override: str | None = None
        i = 0
        while i < len(args):
            w = args[i].wert
            if not w.startswith(("-", "/")):
                break
            schalter, sep, wert_inline = w.partition(":")
            klein = schalter.lower()
            if klein.startswith("/"):
                klein = "-" + klein[1:]
            if klein in ("-ec", "-e") or (len(klein) >= 3 and "-encodedcommand".startswith(klein)):
                roh_b64 = wert_inline if sep else (args[i + 1].wert if i + 1 < len(args) else "")
                if not roh_b64:
                    return None, True, True, wd_override
                try:
                    roh_bytes = base64.b64decode(roh_b64, validate=True)
                except ValueError:
                    return None, True, True, wd_override
                kandidaten: list[str] = []
                if len(roh_bytes) % 2 == 0 and b"\x00" in roh_bytes:
                    try:
                        kandidaten.append(roh_bytes.decode("utf-16-le"))
                    except UnicodeDecodeError:
                        pass
                try:
                    utf8_txt = roh_bytes.decode("utf-8")
                    if "\x00" not in utf8_txt:
                        kandidaten.append(utf8_txt)
                except UnicodeDecodeError:
                    pass
                if not kandidaten:
                    return None, True, True, wd_override
                innen = "\n".join(k for k in kandidaten if k.strip())
                return innen, True, not innen.strip(), wd_override
            if klein == "-c" or (len(klein) >= 3 and "-command".startswith(klein)):
                teile = ([wert_inline] if sep and wert_inline else []) + [t.wert for t in args[i + 1 :]]
                innen = " ".join(teile).strip()
                return (innen or None), True, False, wd_override
            if klein in ("-wd", "-workingdirectory"):
                wd_override = wert_inline if sep else (args[i + 1].wert if i + 1 < len(args) else None)
                i += 1 if sep else 2
                continue
            if klein in ("-f", "-file"):
                return None, True, False, wd_override
            if klein in _PS_OPT_WERT_WRAPPER:
                i += 1 if sep else 2
                continue
            i += 1
        return None, True, False, wd_override

    if shell_base == "cmd":
        i = 0
        while i < len(args):
            w = args[i].wert
            klein = w.lower()
            if klein in ("/c", "/k", "//c", "//k", "-c"):
                innen = " ".join(t.wert for t in args[i + 1 :]).strip()
                return (innen or None), False, False, None
            for pfx in ("//c", "//k", "/c", "/k"):
                if klein.startswith(pfx) and len(w) > len(pfx):
                    innen = " ".join([w[len(pfx) :], *(t.wert for t in args[i + 1 :])]).strip()
                    return (innen or None), False, False, None
            if klein.startswith("/") and len(klein) >= 2:
                i += 1
                continue
            break
        return None, False, False, None

    # POSIX-Shells (bash, sh, zsh, dash, ksh, fish)
    i = 0
    while i < len(args):
        w = args[i].wert
        klein = w.lower()
        if klein == "-c" or (w.startswith("-") and not w.startswith("--") and "c" in w[1:]):
            return (args[i + 1].wert if i + 1 < len(args) else None), False, False, None
        if w in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            i += 2
            continue
        if w.startswith("-"):
            i += 1
            continue
        break
    return None, False, False, None


def _shell_c_argument(args: list[_ShellToken], shell_base: str = "bash") -> _ShellToken | None:
    """Liefert das ``-c``/``/c``/``-Command``-Argument einer Shell oder ``None``."""
    innen, _, _, _ = _shell_wrapper_befehl(shell_base, args)
    return _ShellToken(innen) if innen is not None else None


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
        name_base = name[:-4] if name.endswith(".exe") else name
        if name_base == "eval":
            return False
        if name_base in _INTERAKTIV_SHELLS:
            innen, _, fehler, _ = _shell_wrapper_befehl(name_base, glied.tokens[idx + 1 :])
            if fehler or innen is None or not innen.strip() or innen.lstrip().startswith("$"):
                return False
            if not _fern_befehl_klar(innen):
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
    roh = pfad.strip()
    if not roh:
        return None
    # UNC-Pfade (``\\server\share`` / ``//server/share``) nie auf einen POSIX-Pfad kollabieren.
    if roh.startswith(("\\\\", "//")):
        return None
    # Laufwerksrelative Windows-Pfade ohne Slash (``D:important``): Ziel auf fremdem Laufwerk unklar.
    if re.match(r"^[a-zA-Z]:(?![\\/])", roh):
        return None
    # Laufwerksbezogene Windows-Pfade mit führendem Backslash (``\ordner\ziel`` -> ``<lw>:/ordner/ziel``).
    if roh.startswith("\\"):
        if cwd is not None and (lw_m := re.match(r"^([a-zA-Z]):", str(cwd))):
            roh = f"{lw_m.group(1)}:{roh}"
        else:
            return None
    s = roh.replace("\\", "/")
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


def _ist_test_pfad(pfad: str) -> bool:
    """True, wenn ein normierter Pfad unter ``tests/`` liegt (auch Windows-Backslashes, kein ``..``-Ausbruch)."""
    norm = posixpath.normpath(pfad.strip().replace("\\", "/").lower())
    return norm.startswith("tests/") or "/tests/" in norm


_DEPLOY_SKRIPT_WORT = re.compile(r"(?<![a-z])(?:deploy|rollout|release|publish)(?![a-z])")


def _ist_deploy_skript_arg(arg: str, *, nur_skriptpfad: bool = False) -> bool:
    """True, wenn ``arg`` ein expliziter Deploy-/Rollout-/Release-/Publish-Skript- oder Target-Name ist."""
    klein = arg.strip().lower()
    if not klein or klein.startswith("-") or "=" in klein:
        return False
    if _ist_staging_nur(klein) or _ist_test_pfad(klein):
        return False
    if nur_skriptpfad and not ("/" in klein or "\\" in klein or re.search(r"\.(?:sh|ps1|py|js|ts|bat|cmd)$", klein)):
        return False
    return bool(_DEPLOY_SKRIPT_WORT.search(klein))


def _rm_pfad_erlaubt(
    pfad: str,
    *,
    einzelzitat: bool,
    kontext: _HookKontext | None,
    cwd_override: str | None = None,
    wurzel_erlaubt: bool = False,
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
            if (wurzel_erlaubt and norm_rel == ".") or (
                norm_rel != "." and norm_rel != ".." and not norm_rel.startswith("../")
            ):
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
            if wurzel_erlaubt and rest in ("wt", "tmp-bau"):
                return True
            ziel_tilde = "~/" + rest
            return bool(_RM_ERLAUBT.match(ziel_tilde)) and rest not in ("wt", "tmp-bau")
        if p_slash.startswith("/"):
            norm = posixpath.normpath(p_slash)
            pruef = norm.rstrip("/") + "/" if wurzel_erlaubt else norm
            return bool(_RM_ERLAUBT.match(pruef))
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

    def _in_wurzel(ziel: str, w: str) -> bool:
        return _ist_unterhalb(ziel, w) or (wurzel_erlaubt and ziel.rstrip("/") == w.rstrip("/"))

    # Relativer Ausbruch per ``..`` aus dem eigenen Worktree bleibt gesperrt (auch unter Temp-Ordner oder ~/wt).
    if ist_relativ and kontext is not None and kontext.lokal and (norm_rel == ".." or norm_rel.startswith("../")):
        wt = _git_worktree_wurzel(cwd)
        if wt is not None:
            wt_lex = _kanon_pfad(str(wt), real=False)
            wt_real = _kanon_pfad(str(wt), real=True)
            im_wt = (wt_lex is not None and _in_wurzel(ziel_lex, wt_lex)) and (
                ziel_real is None or wt_real is None or _in_wurzel(ziel_real, wt_real)
            )
            if not im_wt:
                return False
    heim_kanon = _heim_kanon()
    wurzeln = _erlaubte_rm_wurzeln(kontext, heim_kanon)
    wurzel_menge = {w.rstrip("/") for w in wurzeln}
    if not wurzel_erlaubt and (
        ziel_lex.rstrip("/") in wurzel_menge or (ziel_real is not None and ziel_real.rstrip("/") in wurzel_menge)
    ):
        return False
    in_heim = any(
        ziel_lex.rstrip("/") == h.rstrip("/")
        or _ist_unterhalb(ziel_lex, h)
        or (ziel_real is not None and (ziel_real.rstrip("/") == h.rstrip("/") or _ist_unterhalb(ziel_real, h)))
        for h in heim_kanon
    )
    if not in_heim and _RM_ERLAUBT.match(ziel_lex.rstrip("/") + "/" if wurzel_erlaubt else ziel_lex):
        return True
    if any(_in_wurzel(ziel_lex, w) for w in wurzeln):
        # Symlink-Ausbruch abfangen, falls ein übergeordneter Teil existiert und nach außen zeigt.
        if ziel_real is not None and ziel_real != ziel_lex:
            return any(_in_wurzel(ziel_real, w) for w in wurzeln)
        return True
    return ziel_real is not None and any(_in_wurzel(ziel_real, w) for w in wurzeln)


_LOESCH_BEFEHLE = frozenset({"rm", "unlink", "shred", "rmdir", "del", "erase", "rd", "remove-item", "ri"})
_SCHREIB_BEFEHLE_PFAD = frozenset(
    {
        "tee",
        "tee-object",
        "cp",
        "copy",
        "copy-item",
        "cpi",
        "mv",
        "move",
        "move-item",
        "mi",
        "install",
        "chmod",
        "chown",
        "set-content",
        "sc",
        "add-content",
        "ac",
        "out-file",
        "clear-content",
        "clc",
        "new-item",
        "ni",
    }
)
_LESE_BEFEHLE_FERN_PFAD = frozenset(
    {"cat", "head", "tail", "less", "more", "bat", "get-content", "gc", "type", "source", "."}
)
_DEPLOY_RUNNER = frozenset(
    {
        "bash",
        "sh",
        "zsh",
        "dash",
        "ksh",
        "source",
        ".",
        "python",
        "python3",
        "py",
        "make",
        "node",
        "npx",
        "pwsh",
        "powershell",
        "cmd",
    }
)
_PS_LOESCH_MIT_WERT = frozenset({"-path", "-literalpath", "-p", "-lp"})
_PS_OPT_MIT_WERT = frozenset(
    {
        "-filter",
        "-include",
        "-exclude",
        "-depth",
        "-attributes",
        "-erroraction",
        "-warningaction",
        "-outvariable",
        "-errorvariable",
    }
)
_PS_LIST_BEFEHLE = frozenset({"get-childitem", "gci", "dir", "ls", "get-item", "gi"})
_PS_FILTER_BEFEHLE = frozenset({"where-object", "where", "?", "select-object", "select", "sort-object", "sort"})
_INLINE_OPEN_SCHREIB = re.compile(
    r"\bopen\s*\([^()\n]*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]",
    re.IGNORECASE,
)
_INLINE_SCHREIB_FUNKTION = re.compile(
    r"\b(?:write_text|write_bytes|writefile(?:sync)?|appendfile(?:sync)?|createwritestream)\s*\(",
    re.IGNORECASE,
)
_INLINE_LOESCH_CALL = re.compile(
    r"(?:\bshutil\.rmtree|\bos\.(?:remove|unlink|rmdir|removedirs)"
    r"|\.(?:rm|rmdir|unlink)sync|\bfs\.(?:promises\.)?(?:rm|rmdir|unlink))"
    r"\s*\(\s*(?:'([^']*)'|\"([^\"]*)\")",
    re.IGNORECASE,
)
_INLINE_PATH_LOESCH = re.compile(
    r"\bPath\s*\(\s*(?:'([^']*)'|\"([^\"]*)\")\s*\)\s*\.(?:unlink|rmdir)\s*\(",
    re.IGNORECASE,
)
_INLINE_EXEC_HINWEIS = re.compile(
    r"\b(?:subprocess|os\.system|os\.popen|os\.exec\w*|child_process|execsync|spawnsync)\b",
    re.IGNORECASE,
)
_GH_OPT_MIT_WERT = frozenset({"-r", "--repo", "--hostname"})
_CLI_OPT_MIT_WERT: dict[str, frozenset[str]] = {
    "systemctl": frozenset({"-h", "--host", "-m", "--machine", "--root", "-t", "--type"}),
    "npm": frozenset({"--prefix", "-c", "--cwd", "--userconfig"}),
    "pnpm": frozenset({"-c", "--dir", "--filter", "-f"}),
    "yarn": frozenset({"--cwd"}),
    "kubectl": frozenset({"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user"}),
    "helm": frozenset({"-n", "--namespace", "--kube-context", "--kubeconfig"}),
    "aws": frozenset({"--profile", "--region", "--endpoint-url", "--output"}),
    "gcloud": frozenset({"--project", "--account", "--configuration"}),
    "terraform": frozenset({"-chdir"}),
}
_DOCKER_LOKALE_KONTEXTE = frozenset({"default", "desktop-linux", "rootless", "colima", "orbstack", "rancher-desktop"})
_CD_BEFEHLE = frozenset({"cd", "chdir", "set-location", "sl"})
_PUSHD_BEFEHLE = frozenset({"pushd", "push-location"})
_POPD_BEFEHLE = frozenset({"popd", "pop-location"})


def _cd_ziel_token(args: list[_ShellToken]) -> _ShellToken | None:
    """Extrahiert das Zielverzeichnis aus ``cd``/``pushd``/``Set-Location``-Argumenten."""
    i = 0
    while i < len(args):
        w = args[i].wert
        klein = w.lower()
        if w == "--":
            return args[i + 1] if i + 1 < len(args) else None
        if ":" in w and w.startswith("-"):
            schalter, _, wert = w.partition(":")
            if schalter.lower() in _PS_LOESCH_MIT_WERT:
                return _ShellToken(wert, args[i].dynamisch, args[i].einzelzitat)
            i += 1
            continue
        if klein in _PS_LOESCH_MIT_WERT and i + 1 < len(args):
            return args[i + 1]
        if w.startswith("-") and w != "-":
            i += 1
            continue
        return args[i]
    return None


def _cd_aktualisieren(akt_cwd: str | None, args: list[_ShellToken], lokal: bool) -> tuple[str | None, bool]:
    """Folgt ``cd``/``pushd``/``Set-Location`` im Befehls-Ablauf; liefert ``(neuer_cwd_str, unbekannt)``."""
    if not lokal:
        return akt_cwd, True
    ziel_tok = _cd_ziel_token(args)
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
        if not re.match(r"^[A-Za-z]:/", z_slash):
            return akt_cwd, True
        return str(Path(ziel)), False
    if akt_cwd is None:
        return None, True
    if akt_cwd.startswith("/") and not re.match(r"^[A-Za-z]:", akt_cwd):
        return posixpath.normpath(akt_cwd.rstrip("/") + "/" + z_slash), False
    return str((Path(akt_cwd) / Path(ziel)).resolve()), False


def _loesch_pfade_aus_args(
    cmd_base: str, args: list[_ShellToken], *, powershell: bool = False
) -> list[tuple[str, bool]]:
    """Extrahiert Zielpfade aus POSIX- und PowerShell-/CMD-Löschbefehlen (inkl. ``-Path:…``)."""
    pfade: list[tuple[str, bool]] = []
    ende_opt = False
    ist_ps_cmd = cmd_base in ("remove-item", "ri") or (powershell and cmd_base in ("rm", "del", "erase", "rd", "rmdir"))
    i = 0
    while i < len(args):
        tok = args[i]
        w = tok.wert
        klein = w.lower()
        if not ende_opt and w == "--":
            ende_opt = True
            i += 1
            continue
        if not ende_opt and ist_ps_cmd and w.startswith("-"):
            schalter, sep, wert_inline = w.partition(":")
            sk = schalter.lower()
            if sk in _PS_LOESCH_MIT_WERT:
                if sep:
                    if wert_inline:
                        pfade.append((wert_inline, tok.einzelzitat))
                    i += 1
                elif i + 1 < len(args):
                    pfade.append((args[i + 1].wert, args[i + 1].einzelzitat))
                    i += 2
                else:
                    i += 1
                continue
            if sk in _PS_OPT_MIT_WERT:
                i += 1 if sep else 2
                continue
            i += 1
            continue
        if not ende_opt and cmd_base in ("del", "erase", "rd"):
            if w.startswith("/") and len(w) <= 3 and w[1:].isalpha():
                i += 1
                continue
            if w.startswith("-") and w != "-":
                i += 1
                continue
        elif not ende_opt and cmd_base == "rmdir":
            if klein in ("/s", "/q"):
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


def _ersetze_lokale_vars(text: str, lokale_vars: dict[str, str]) -> str:
    """Ersetzt bekannte Variablen aus demselben Befehl (``$VAR`` / ``${VAR}``)."""
    if not lokale_vars or "$" not in text:
        return text

    def _sub(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2)
        return lokale_vars.get(name, m.group(0))

    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", _sub, text)


def _git_flag_verboten(flag: str) -> bool:
    """True, wenn ``flag`` ein verbotener ``git push``-Schalter ist (inkl. eindeutiger Git-Präfixe)."""
    if flag.startswith("--"):
        name = flag[2:].split("=", 1)[0]
        return len(name) >= 2 and any(v.startswith(name) for v in _GIT_PUSH_VERBOTENE_LANG)
    return bool(re.fullmatch(r"-[a-z]*[df][a-z]*", flag))


def _git_glied_gesperrt(
    args: list[_ShellToken],
    akt_cwd: str | None,
    cwd_unbekannt: bool,
    kontext: _HookKontext,
    env_vars: dict[str, str],
) -> bool:
    """Strenge ``git``-Prüfung im Hook-Modus: ``push``, ``-c alias/sshCommand``, ``config alias`` (#1031)."""
    push_cwd = akt_cwd
    push_unbekannt = cwd_unbekannt
    hat_cfg = any(k.upper().startswith("GIT_CONFIG") or k.upper() in ("GIT_DIR", "GIT_WORK_TREE") for k in env_vars)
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
    for k, v in env_vars.items():
        if k.upper() in ("GIT_SSH_COMMAND", "GIT_SSH") and v.strip():
            if _befehl_zeile(v, kontext=sub_ctx) is not None:
                return True

    c_werte: list[str] = []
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
        if w == "-c" and i + 1 < len(args):
            hat_cfg = True
            c_werte.append(args[i + 1].wert)
            i += 2
            continue
        if w.startswith("-c") and len(w) > 2:
            hat_cfg = True
            c_werte.append(w[2:])
            i += 1
            continue
        if w in ("--config-env", "--git-dir", "--work-tree") or w.startswith(
            ("--config-env=", "--git-dir=", "--work-tree=")
        ):
            hat_cfg = True
        i += 2 if w in _GIT_GLOBAL_MIT_WERT else 1

    for kv in c_werte:
        k_roh, sep, v_roh = kv.partition("=")
        if not sep:
            continue
        k_low = k_roh.strip().lower()
        val = v_roh.strip()
        if k_low.startswith("alias.") and val:
            pruef = val[1:] if val.startswith("!") else f"git {val}"
            if _befehl_zeile(pruef, kontext=sub_ctx) is not None:
                return True
        elif k_low in _GIT_CONFIG_EXEC_KEYS and val:
            if _befehl_zeile(val, kontext=sub_ctx) is not None:
                return True

    if i >= len(args):
        return False
    sub = args[i].wert.lower()

    if sub == "config":
        pos = [t.wert for t in args[i + 1 :] if not t.wert.startswith("-")]
        if len(pos) >= 2:
            k_low = pos[0].strip().lower()
            val = pos[1].strip()
            if k_low.startswith("alias.") and val:
                pruef = val[1:] if val.startswith("!") else f"git {val}"
                if _befehl_zeile(pruef, kontext=sub_ctx) is not None:
                    return True
            elif k_low in _GIT_CONFIG_EXEC_KEYS and val:
                if _befehl_zeile(val, kontext=sub_ctx) is not None:
                    return True
        return False

    if sub != "push":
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

    if hat_cfg or any(_git_flag_verboten(f) for f in flags):
        return True

    def _eigener_kopf() -> bool:
        if not kontext.lokal or not kontext.ticket or push_unbekannt:
            return False
        if kontext.zweig is not None:
            zweig = kontext.zweig
        elif push_cwd is not None:
            zweig = _aktueller_git_zweig(Path(push_cwd))
        else:
            zweig = None
        return _ist_eigener_ticket_zweig(zweig, kontext.ticket)

    if len(rest) < 2:
        if len(rest) == 1 and (rest[0].startswith("-") or any(z in rest[0] for z in (":", "+", "/", ".."))):
            return True
        return not _eigener_kopf()

    ziele_roh = rest[1:]
    if any(z.startswith((":", "+")) for z in ziele_roh):
        return True
    for z_roh in ziele_roh:
        ziel = z_roh.rpartition(":")[2]
        if ziel == "HEAD":
            if not _eigener_kopf():
                return True
            continue
        kurz = ziel.removeprefix("refs/heads/")
        if ".." in ziel or not _EIGENER_ZIEL.fullmatch(ziel):
            return True
        if kontext.ticket and not _ist_eigener_ticket_zweig(kurz, kontext.ticket):
            return True
    return False


def _ist_lokale_url(url: str) -> bool:
    s = url.strip()
    return bool(s and "@" not in s and "$" not in s and _LOKALE_URL.fullmatch(s))


def _curl_oder_wget_gesperrt(cmd_base: str, args: list[_ShellToken], kontext: _HookKontext) -> bool:
    """True für schreibendes ``curl``/``wget``, außer lokal gegen ``localhost``/``127.0.0.1``."""
    schreibt = False
    urls: list[str] = []
    if cmd_base == "curl":
        mit_wert = frozenset(
            {
                "-h",
                "--header",
                "-u",
                "--user",
                "-a",
                "--user-agent",
                "-o",
                "--output",
                "-m",
                "--max-time",
                "--connect-timeout",
                "-e",
                "--referer",
                "-b",
                "--cookie",
                "-c",
                "--cookie-jar",
                "-w",
                "--write-out",
            }
        )
        i = 0
        while i < len(args):
            w = args[i].wert
            kl = w.lower()
            if kl in ("-x", "--request"):
                meth = args[i + 1].wert.lower() if i + 1 < len(args) else ""
                if meth in ("post", "put", "delete", "patch"):
                    schreibt = True
                i += 2
                continue
            if kl.startswith("--request="):
                if kl.split("=", 1)[1] in ("post", "put", "delete", "patch"):
                    schreibt = True
                i += 1
                continue
            if w.startswith("-") and not w.startswith("--") and "X" in w[1:]:
                rest_x = w[w.index("X") + 1 :].lower()
                if rest_x in ("post", "put", "delete", "patch"):
                    schreibt = True
                    i += 1
                    continue
                if not rest_x:
                    meth = args[i + 1].wert.lower() if i + 1 < len(args) else ""
                    if meth in ("post", "put", "delete", "patch"):
                        schreibt = True
                    i += 2
                    continue
            if (
                kl in ("-d", "--form", "-t", "--upload-file", "--json")
                or w == "-F"
                or kl.startswith(("--data", "--form=", "--json=", "--upload-file="))
            ):
                schreibt = True
                i += (
                    2
                    if "=" not in w
                    and kl
                    in (
                        "-d",
                        "--form",
                        "-t",
                        "--upload-file",
                        "--json",
                        "--data",
                        "--data-raw",
                        "--data-binary",
                        "--data-urlencode",
                        "--data-ascii",
                    )
                    or w == "-F"
                    else 1
                )
                continue
            if kl == "--url" and i + 1 < len(args):
                urls.append(args[i + 1].wert)
                i += 2
                continue
            if kl.startswith("--url="):
                urls.append(w.split("=", 1)[1])
                i += 1
                continue
            if kl in mit_wert:
                i += 2
                continue
            if w.startswith("-"):
                i += 1
                continue
            urls.append(w)
            i += 1
    else:  # wget
        for tok in args:
            w = tok.wert
            kl = w.lower()
            if kl.startswith(("--post-", "--body-")) or kl in (
                "--method=post",
                "--method=put",
                "--method=delete",
                "--method=patch",
            ):
                schreibt = True
            elif not w.startswith("-"):
                urls.append(w)
    if not schreibt:
        return False
    if not kontext.lokal or not urls:
        return True
    return not all(_ist_lokale_url(u) for u in urls)


def _naechster_unterbefehl(tokens: list[_ShellToken], mit_wert: frozenset[str]) -> tuple[str, list[_ShellToken]]:
    """Erstes Positions-Argument (Unterbefehl) hinter Optionen inkl. Wert-Optionen."""
    i = 0
    while i < len(tokens):
        w = tokens[i].wert
        if w == "--":
            i += 1
            break
        if not w.startswith("-") or w == "-":
            break
        kl = w.lower()
        i += 2 if kl in mit_wert else 1
    if i >= len(tokens):
        return "", []
    return tokens[i].wert.lower(), tokens[i + 1 :]


def _gh_glied_gesperrt(args: list[_ShellToken]) -> bool:
    """Prüft ``gh`` strukturell nach Unterbefehl (nie über Text in ``--body``/``--title``)."""
    sub, rest = _naechster_unterbefehl(args, _GH_OPT_MIT_WERT)
    if not sub:
        return False
    if sub in ("auth", "secret"):
        return True
    if sub == "api":
        j = 0
        while j < len(rest):
            w = rest[j].wert
            kl = w.lower()
            if kl in ("-x", "--method"):
                meth = rest[j + 1].wert.lower() if j + 1 < len(rest) else ""
                if meth in ("post", "put", "delete", "patch"):
                    return True
                j += 2
                continue
            if kl.startswith("--method=") and kl.split("=", 1)[1] in ("post", "put", "delete", "patch"):
                return True
            if (
                w in ("-f", "-F")
                or kl in ("--field", "--raw-field", "--input")
                or kl.startswith(("--field=", "--raw-field=", "--input="))
            ):
                return True
            if w.startswith("-") and not w.startswith("--") and "X" in w[1:]:
                meth = w[w.index("X") + 1 :].lower() or (rest[j + 1].wert.lower() if j + 1 < len(rest) else "")
                if meth in ("post", "put", "delete", "patch"):
                    return True
            if not w.startswith("-") and re.search(r"/merge/?$", kl):
                return True
            j += 1
        return False
    sub2, _ = _naechster_unterbefehl(rest, _GH_OPT_MIT_WERT)
    if sub == "pr" and sub2 == "merge":
        return True
    if sub == "workflow" and sub2 == "run":
        return True
    if sub == "release" and sub2 in ("create", "publish", "edit", "upload", "delete"):
        return True
    if sub in ("repo", "issue") and sub2 == "delete":
        return True
    if sub == "variable" and sub2 in ("set", "delete"):
        return True
    if sub in ("ssh-key", "gpg-key") and sub2 in ("add", "delete"):
        return True
    return False


def _ist_lokaler_docker_host(host: str) -> bool:
    h = host.strip().lower()
    if not h:
        return True
    return h.startswith(("unix://", "npipe://")) or bool(
        re.fullmatch(r"(?:tcp|http)://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?/?", h)
    )


def _docker_glied_gesperrt(
    cmd_base: str,
    args: list[_ShellToken],
    kontext: _HookKontext,
    env_vars: dict[str, str] | None = None,
) -> bool:
    """Prüft ``docker``/``docker-compose`` lokal und strenger auf fremden Hosts (``ssh``/``-H``/``--context``)."""
    ist_lokal = kontext.lokal
    if env_vars:
        for k, v in env_vars.items():
            ku = k.upper()
            if ku == "DOCKER_HOST" and v.strip() and not _ist_lokaler_docker_host(v):
                ist_lokal = False
            elif ku == "DOCKER_CONTEXT" and v.strip() and v.strip().lower() not in _DOCKER_LOKALE_KONTEXTE:
                ist_lokal = False

    def _scan_docker_opts(toks: list[_ShellToken], extra_mit_wert: frozenset[str]) -> int:
        nonlocal ist_lokal
        k = 0
        while k < len(toks) and toks[k].wert.startswith("-"):
            w = toks[k].wert
            kl = w.lower()
            if w == "-H" or kl == "--host":
                val = toks[k + 1].wert if k + 1 < len(toks) else ""
                if not _ist_lokaler_docker_host(val):
                    ist_lokal = False
                k += 2
                continue
            if w.startswith("-H") and len(w) > 2:
                if not _ist_lokaler_docker_host(w[2:].lstrip("=")):
                    ist_lokal = False
                k += 1
                continue
            if kl.startswith("--host="):
                if not _ist_lokaler_docker_host(w.split("=", 1)[1]):
                    ist_lokal = False
                k += 1
                continue
            if kl in ("-c", "--context"):
                val = toks[k + 1].wert.strip().lower() if k + 1 < len(toks) else ""
                if val not in _DOCKER_LOKALE_KONTEXTE:
                    ist_lokal = False
                k += 2
                continue
            if kl.startswith("--context="):
                if w.split("=", 1)[1].strip().lower() not in _DOCKER_LOKALE_KONTEXTE:
                    ist_lokal = False
                k += 1
                continue
            k += 2 if kl in extra_mit_wert else 1
        return k

    if cmd_base == "docker":
        i = _scan_docker_opts(args, frozenset({"--config", "-l", "--log-level"}))
        if i >= len(args):
            return False
        sub = args[i].wert.lower()
        rest = args[i + 1 :]
    else:
        sub = "compose"
        rest = args

    if sub == "compose":
        j = _scan_docker_opts(
            rest,
            frozenset({"-f", "--file", "-p", "--project-name", "--env-file", "--profile", "--project-directory"}),
        )
        if j >= len(rest):
            return False
        c_sub = rest[j].wert.lower()
        c_flags = [t.wert.lower() for t in rest[j + 1 :]]
        if not ist_lokal and c_sub in ("up", "down", "restart", "stop", "rm", "kill", "start"):
            return True
        return c_sub == "down" and any(f in ("-v", "--volumes") for f in c_flags)

    if sub == "push":
        return True
    sub2 = next((t.wert.lower() for t in rest if not t.wert.startswith("-")), "")
    if sub == "volume" and sub2 in ("rm", "prune"):
        return True
    if sub == "system" and sub2 == "prune":
        return True
    if not ist_lokal and sub in (
        "restart",
        "stop",
        "rm",
        "kill",
        "start",
        "run",
        "exec",
        "deploy",
        "stack",
        "service",
    ):
        return True
    return False


def _rsync_glied_gesperrt(
    args: list[_ShellToken],
    akt_cwd: str | None,
    cwd_unbekannt: bool,
    kontext: _HookKontext,
) -> bool:
    """Sperrt ``rsync`` mit Remote-Ziel (``host:``) sowie ``--delete`` außerhalb tmp/Worktree."""
    mit_wert = frozenset(
        {
            "-e",
            "--rsh",
            "--exclude",
            "--include",
            "--filter",
            "-f",
            "--log-file",
            "--out-format",
            "--port",
            "--bwlimit",
            "--chmod",
            "--chown",
            "--compare-dest",
            "--copy-dest",
            "--link-dest",
            "--files-from",
            "--exclude-from",
            "--include-from",
            "--partial-dir",
            "--temp-dir",
            "--backup-dir",
            "--suffix",
        }
    )
    hat_delete = False
    pos: list[_ShellToken] = []
    ende_opt = False
    i = 0
    while i < len(args):
        tok = args[i]
        w = tok.wert
        kl = w.lower()
        if not ende_opt and w == "--":
            ende_opt = True
            i += 1
            continue
        if not ende_opt and w.startswith("-"):
            if kl in ("--delete", "--del") or kl.startswith("--delete-"):
                hat_delete = True
            i += 2 if kl in mit_wert else 1
            continue
        if re.match(r"^(?:rsync://|[\w.-]+@[\w.-]+:|[\w.-]{2,}:)", w):
            return True
        pos.append(tok)
        i += 1
    if len(pos) >= 2 and _PFAD.search(pos[-1].wert.lower()):
        return True
    if not kontext.lokal and any(_PFAD.search(t.wert.lower()) for t in pos):
        return True
    if not hat_delete:
        return False
    if not pos:
        return True
    ziel = pos[-1]
    if (
        cwd_unbekannt
        and not ziel.wert.replace("\\", "/").startswith(("/", "~", "$", "%"))
        and not re.match(r"^[A-Za-z]:", ziel.wert)
    ):
        return True
    return not _rm_pfad_erlaubt(ziel.wert, einzelzitat=ziel.einzelzitat, kontext=kontext, cwd_override=akt_cwd)


def _pruefe_argv(tokens: list[_ShellToken], kontext: _HookKontext) -> bool:
    """Prüft eine bereits zerlegte Token-Liste (``xargs``, ``subprocess.run([...])``) ohne Shell-Neu-Zerlegung."""
    if not tokens:
        return False
    zeile_nr, _ = _hook_glieder_pruefen("", kontext, glieder_vorgabe=[_ShellGlied(tokens=tokens)])
    return zeile_nr is not None


def _inline_code_gefaehrlich(code: str, kontext: _HookKontext) -> bool:
    """Prüft Inline-Code (``python -c``, ``node -e``, Heredoc) auf fremdes Löschen, ``.env``-Schreiben und gefährliche Subprozesse."""
    if not kontext.lokal and _PFAD.search(code):
        return True
    if (_INLINE_OPEN_SCHREIB.search(code) or _INLINE_SCHREIB_FUNKTION.search(code)) and _PFAD.search(code):
        return True
    for muster in (_INLINE_LOESCH_CALL, _INLINE_PATH_LOESCH):
        for m in muster.finditer(code):
            pfad = m.group(1) or m.group(2)
            if pfad and not _rm_pfad_erlaubt(pfad, einzelzitat=True, kontext=kontext):
                return True
    if _INLINE_EXEC_HINWEIS.search(code):
        # Einfache Argv-Listen (``['git', 'push', ...]``) direkt als Token-Glied prüfen (nie per Space zusammenkleben).
        for m_liste in re.finditer(r"\[([^\[\]]+)\]", code):
            teile = [m.group(1) or m.group(2) for m in re.finditer(r"'([^']*)'|\"([^\"]*)\"", m_liste.group(1))]
            if teile and _pruefe_argv([_ShellToken(t, einzelzitat=True) for t in teile], kontext):
                return True
        for m_str in re.finditer(
            r"(?:system|popen|execsync|exec|run|call|check_call|check_output)\s*\(\s*(?:'([^']*)'|\"([^\"]*)\")",
            code,
            re.IGNORECASE,
        ):
            cmd_str = m_str.group(1) or m_str.group(2)
            if cmd_str and _befehl_zeile(cmd_str, kontext=kontext) is not None:
                return True
    return False


def _ps_io_glied_gesperrt(
    cmd_roh: str,
    akt_cwd: str | None,
    cwd_unbekannt: bool,
    kontext: _HookKontext,
) -> bool:
    """Prüft PowerShell-Methodenaufrufe wie ``[IO.File]::WriteAllText('.env', …)``."""
    m = _PS_IO_AUFRUF.match(cmd_roh)
    if not m:
        return False
    methode = m.group(1).lower()
    innen = cmd_roh[m.end() :]
    if methode == "delete":
        zitate = [z.group(1) or z.group(2) for z in re.finditer(r"'([^']*)'|\"([^\"]*)\"", innen)]
        if not zitate:
            return True
        return any(
            cwd_unbekannt or not _rm_pfad_erlaubt(z, einzelzitat=True, kontext=kontext, cwd_override=akt_cwd)
            for z in zitate
        )
    return bool(_PFAD.search(innen))


def _hook_glieder_pruefen(
    befehl: str,
    kontext: _HookKontext,
    *,
    glieder_vorgabe: list[_ShellGlied] | None = None,
) -> tuple[int | None, bool]:
    """Strukturelle Shell-Prüfung im Hook-Modus: Normalisierer (Wrapper → Glieder → Handlung je Glied)."""
    if glieder_vorgabe is not None:
        glieder, eingebettet = glieder_vorgabe, []
    else:
        try:
            glieder, eingebettet = _zerlege_shell(befehl, powershell=kontext.powershell)
        except _ShellUnlesbar:
            return None, False

    for innen in eingebettet:
        if innen.strip() and _befehl_zeile(innen, kontext=kontext) is not None:
            pos = befehl.find(innen)
            return (befehl.count("\n", 0, pos) if pos >= 0 else 0), True

    akt_cwd: str | None = str(kontext.cwd) if kontext.lokal and kontext.cwd is not None else None
    cwd_unbekannt = False
    dir_stack: list[tuple[str | None, bool]] = []
    lokale_vars: dict[str, str] = {}

    def _sub_kontext(cwd_str: str | None, *, powershell: bool = False) -> _HookKontext:
        sub_cwd = (
            Path(cwd_str)
            if kontext.lokal and cwd_str and not (sys.platform == "win32" and cwd_str.startswith("/"))
            else kontext.cwd
        )
        return _HookKontext(
            cwd=sub_cwd,
            ticket=kontext.ticket,
            zweig=kontext.zweig,
            lokal=kontext.lokal,
            ssh_tiefe=kontext.ssh_tiefe,
            powershell=powershell,
        )

    for glied_idx, glied in enumerate(glieder):
        zeile_nr = befehl.count("\n", 0, glied.start)

        # 1. Ausgabe-Umleitungen auf Geheimnis-Dateien immer zuerst prüfen (auch bei ssh / bash -c).
        for op, ziel in glied.umleitungen:
            ziel_aufg = _ersetze_lokale_vars(ziel, lokale_vars)
            if ">" in op and _PFAD.search(ziel_aufg.lower()):
                return zeile_nr, True

        # Lokale Variablen aus demselben Befehl in nicht-einzelzitierten Tokens auflösen.
        tokens_roh = glied.tokens
        tokens: list[_ShellToken] = []
        for tok in tokens_roh:
            if not tok.einzelzitat and lokale_vars and "$" in tok.wert:
                neu_w = _ersetze_lokale_vars(tok.wert, lokale_vars)
                tokens.append(_ShellToken(neu_w, "$" in neu_w, False))
            else:
                tokens.append(tok)

        idx, env_vars, glied_cwd, glied_unbekannt = _entpacke_vorsatz(tokens, akt_cwd, cwd_unbekannt, kontext.lokal)
        if idx >= len(tokens):
            # Reine Zuweisung(en) wie ``CMD="…"`` oder ``S="scripts\deploy.sh"`` merken.
            for k, v in env_vars.items():
                if "$(" not in v and "`" not in v:
                    lokale_vars[k] = v
            continue

        cmd_tok_orig = tokens_roh[idx] if idx < len(tokens_roh) else tokens[idx]
        cmd_roh = tokens[idx].wert
        # Wenn der Befehl selbst aus einer lokalen Variable kam und Leerzeichen enthält (``CMD="git push …"; $CMD``):
        if not cmd_tok_orig.einzelzitat and cmd_tok_orig.wert != cmd_roh and any(c in cmd_roh for c in " \t;|&"):
            rest_str = " ".join(t.wert for t in tokens[idx + 1 :])
            voll = f"{cmd_roh} {rest_str}".strip()
            if _befehl_zeile(voll, kontext=_sub_kontext(glied_cwd, powershell=kontext.powershell)) is not None:
                return zeile_nr, True
            continue

        cmd_clean = cmd_roh.lstrip("\\")
        cmd = _basisname(cmd_clean).lower()
        cmd_base = cmd[:-4] if cmd.endswith(".exe") else cmd
        args = tokens[idx + 1 :]

        if cmd_base == "export":
            for tok in args:
                if m_zuw := _ZUWEISUNG.match(tok.wert):
                    if "$(" not in m_zuw.group(2) and "`" not in m_zuw.group(2):
                        lokale_vars[m_zuw.group(1)] = m_zuw.group(2)
            continue

        # 2. Verzeichniswechsel verfolgen (cd, chdir, pushd, popd, Set-Location, sl)
        if cmd_base in _CD_BEFEHLE:
            akt_cwd, cwd_unbekannt = _cd_aktualisieren(akt_cwd, args, kontext.lokal)
            continue
        if cmd_base in _PUSHD_BEFEHLE:
            dir_stack.append((akt_cwd, cwd_unbekannt))
            akt_cwd, cwd_unbekannt = _cd_aktualisieren(akt_cwd, args, kontext.lokal)
            continue
        if cmd_base in _POPD_BEFEHLE:
            if dir_stack:
                akt_cwd, cwd_unbekannt = dir_stack.pop()
            else:
                cwd_unbekannt = True
            continue

        # 3. SSH als Transport (Fern-Befehl rekursiv mit lokal=False)
        if cmd_base == "ssh":
            glied_aufg = _ShellGlied(
                tokens=tokens,
                umleitungen=glied.umleitungen,
                heredocs=glied.heredocs,
                start=glied.start,
                ende=glied.ende,
                nach_pipe=glied.nach_pipe,
                hat_stdin=glied.hat_stdin,
            )
            if not _ssh_glied_pruefen(glied_aufg, idx, kontext):
                return zeile_nr, True
            continue

        # 4. Shell-Wrapper auspacken (bash/sh/pwsh/powershell/cmd/eval/iex + Heredoc + Here-String + Pipe)
        if cmd_base in ("eval", "iex", "invoke-expression"):
            ist_ps_eval = cmd_base in ("iex", "invoke-expression") or kontext.powershell
            eval_args = [
                t.wert[len("-command:") :] if t.wert.lower().startswith("-command:") else t.wert
                for t in args
                if t.wert.lower() != "-command"
            ]
            innen_str = " ".join(eval_args).strip()
            if (
                innen_str
                and _befehl_zeile(innen_str, kontext=_sub_kontext(glied_cwd, powershell=ist_ps_eval)) is not None
            ):
                return zeile_nr, True
            continue

        if cmd_base in _INTERAKTIV_SHELLS:
            innen_str, ist_ps_sub, fehler_sub, wd_sub = _shell_wrapper_befehl(cmd_base, args)
            if fehler_sub:
                return zeile_nr, True
            ziel_cwd = glied_cwd
            if wd_sub:
                ziel_cwd, _ = _cd_aktualisieren(glied_cwd, [_ShellToken(wd_sub)], kontext.lokal)
            sub_ctx = _sub_kontext(ziel_cwd, powershell=ist_ps_sub)
            if innen_str is not None and innen_str.strip():
                if _befehl_zeile(innen_str, kontext=sub_ctx) is not None:
                    return zeile_nr, True
                continue
            # Here-String (``bash <<< "…"``)
            for op, ziel in glied.umleitungen:
                if op == "<<<":
                    ziel_aufg = _ersetze_lokale_vars(ziel, lokale_vars)
                    if ziel_aufg.strip() and _befehl_zeile(ziel_aufg, kontext=sub_ctx) is not None:
                        return zeile_nr, True
            # Heredoc (``bash <<EOF … EOF``)
            for hd in glied.heredocs:
                if hd.strip() and _befehl_zeile(hd, kontext=sub_ctx) is not None:
                    return zeile_nr, True
            # Pipe in Shell (``echo "…" | bash`` oder ``curl … | sh``)
            if glied.nach_pipe and glied_idx > 0:
                vor = glieder[glied_idx - 1]
                v_idx = _befehl_anfang(vor.tokens)
                if v_idx < len(vor.tokens):
                    v_cmd = _basisname(vor.tokens[v_idx].wert.lstrip("\\")).lower()
                    v_base = v_cmd[:-4] if v_cmd.endswith(".exe") else v_cmd
                    if v_base in ("curl", "wget"):
                        return zeile_nr, True
                    if v_base in ("echo", "printf"):
                        pipe_args = [
                            _ersetze_lokale_vars(t.wert, lokale_vars) if not t.einzelzitat else t.wert
                            for t in vor.tokens[v_idx + 1 :]
                            if not (v_base == "echo" and t.wert in ("-e", "-n", "-E"))
                        ]
                        pipe_cmd = " ".join(pipe_args).strip()
                        if pipe_cmd and _befehl_zeile(pipe_cmd, kontext=sub_ctx) is not None:
                            return zeile_nr, True
            # Deploy-Skript als Argument (``bash scripts/deploy.sh``, ``pwsh -File scripts/deploy.ps1``)
            for tok in args:
                w = tok.wert
                if w.startswith("-"):
                    schalter, sep, val_in = w.partition(":")
                    if sep and schalter.lower() in ("-f", "-file") and _ist_deploy_skript_arg(val_in):
                        return zeile_nr, True
                    continue
                if _ist_deploy_skript_arg(w):
                    return zeile_nr, True
                break
            continue

        # 5. xargs auspacken (``echo /opt/app | xargs rm -rf``, ``ls | xargs bash``)
        if cmd_base == "xargs":
            xj = 0
            while xj < len(args) and args[xj].wert.startswith("-"):
                opt = args[xj].wert
                xj += 2 if opt in ("-n", "-L", "-P", "-I", "-d", "-a", "-E", "-s") else 1
            if xj < len(args):
                x_cmd = _basisname(args[xj].wert.lstrip("\\")).lower()
                x_base = x_cmd[:-4] if x_cmd.endswith(".exe") else x_cmd
                x_args = args[xj + 1 :]
                if x_base in _INTERAKTIV_SHELLS:
                    return zeile_nr, True
                if x_base in _LOESCH_BEFEHLE:
                    # Erst explizite Pfade prüfen, dann die Pipe-Quelle!
                    for pfad, einzel in _loesch_pfade_aus_args(x_base, x_args, powershell=kontext.powershell):
                        if glied_unbekannt or not _rm_pfad_erlaubt(
                            pfad, einzelzitat=einzel, kontext=kontext, cwd_override=glied_cwd
                        ):
                            return zeile_nr, True
                    if glied.nach_pipe and glied_idx > 0:
                        vor = glieder[glied_idx - 1]
                        v_idx = _befehl_anfang(vor.tokens)
                        if v_idx >= len(vor.tokens):
                            return zeile_nr, True
                        v_base = _basisname(vor.tokens[v_idx].wert.lstrip("\\")).lower().removesuffix(".exe")
                        v_args = vor.tokens[v_idx + 1 :]
                        kandidaten: list[tuple[str, bool]] = []
                        if v_base in ("echo", "printf"):
                            kandidaten = [(t.wert, t.einzelzitat) for t in v_args if not t.wert.startswith("-")]
                        elif v_base == "find":
                            fk = 0
                            while fk < len(v_args) and (
                                v_args[fk].wert in ("-H", "-L", "-P") or v_args[fk].wert.startswith("-O")
                            ):
                                fk += 1
                            while (
                                fk < len(v_args)
                                and not v_args[fk].wert.startswith("-")
                                and v_args[fk].wert not in ("(", "!")
                            ):
                                kandidaten.append((v_args[fk].wert, v_args[fk].einzelzitat))
                                fk += 1
                            if not kandidaten:
                                kandidaten = [(".", False)]
                        else:
                            return zeile_nr, True
                        if not kandidaten:
                            return zeile_nr, True
                        for pfad, einzel in kandidaten:
                            if glied_unbekannt or not _rm_pfad_erlaubt(
                                pfad,
                                einzelzitat=einzel,
                                kontext=kontext,
                                cwd_override=glied_cwd,
                                wurzel_erlaubt=(v_base == "find"),
                            ):
                                return zeile_nr, True
                    else:
                        return zeile_nr, True
                else:
                    if _pruefe_argv(args[xj:], _sub_kontext(glied_cwd)):
                        return zeile_nr, True
            continue

        # 6. git (push, -c alias/sshCommand, config alias)
        if cmd_base == "git":
            if _git_glied_gesperrt(args, glied_cwd, glied_unbekannt, kontext, env_vars):
                return zeile_nr, True
            continue

        # 7. Löschbefehle (rm, unlink, shred, rmdir, del, erase, rd, Remove-Item, ri — inkl. PS-Pipe)
        if cmd_base in _LOESCH_BEFEHLE:
            pfade = _loesch_pfade_aus_args(cmd_base, args, powershell=kontext.powershell)
            wurzel_ok = False
            if not pfade and glied.nach_pipe and glied_idx > 0:
                src_idx = glied_idx - 1
                while src_idx > 0 and glieder[src_idx].nach_pipe:
                    s_tok = glieder[src_idx].tokens
                    s_i = _befehl_anfang(s_tok)
                    if s_i < len(s_tok):
                        s_b = _basisname(s_tok[s_i].wert.lstrip("\\")).lower().removesuffix(".exe")
                        if s_b in _PS_FILTER_BEFEHLE:
                            src_idx -= 1
                            continue
                    break
                vor = glieder[src_idx]
                v_idx = _befehl_anfang(vor.tokens)
                if v_idx >= len(vor.tokens):
                    return zeile_nr, True
                v_base = _basisname(vor.tokens[v_idx].wert.lstrip("\\")).lower().removesuffix(".exe")
                v_args = [
                    _ShellToken(_ersetze_lokale_vars(t.wert, lokale_vars), "$" in t.wert, False)
                    if not t.einzelzitat and lokale_vars and "$" in t.wert
                    else t
                    for t in vor.tokens[v_idx + 1 :]
                ]
                if v_base in _PS_LIST_BEFEHLE:
                    pfade = _loesch_pfade_aus_args("remove-item", v_args, powershell=True) or [(".", False)]
                    wurzel_ok = v_base not in ("get-item", "gi")
                elif v_base in ("echo", "write-output"):
                    pfade = [(t.wert, t.einzelzitat) for t in v_args if not t.wert.startswith("-")]
                    if not pfade:
                        return zeile_nr, True
                else:
                    return zeile_nr, True
            if not pfade:
                continue
            for pfad, einzel in pfade:
                if (
                    glied_unbekannt
                    and not pfad.replace("\\", "/").startswith(("/", "~", "$", "%"))
                    and not re.match(r"^[A-Za-z]:", pfad)
                ):
                    return zeile_nr, True
                if not _rm_pfad_erlaubt(
                    pfad,
                    einzelzitat=einzel,
                    kontext=kontext,
                    cwd_override=glied_cwd,
                    wurzel_erlaubt=wurzel_ok,
                ):
                    return zeile_nr, True
            continue

        # 8. find (inkl. Optionen vor Pfad wie ``find -L`` und ``-exec sh -c 'rm …'``)
        if cmd_base == "find":
            fk = 0
            while fk < len(args):
                w = args[fk].wert
                if w in ("-H", "-L", "-P") or w.startswith("-O"):
                    fk += 1
                    continue
                if w == "-D":
                    fk += 2
                    continue
                break
            such_pfade: list[tuple[str, bool]] = []
            while fk < len(args) and not args[fk].wert.startswith("-") and args[fk].wert not in ("(", "!"):
                such_pfade.append((args[fk].wert, args[fk].einzelzitat))
                fk += 1
            if not such_pfade:
                such_pfade = [(".", False)]
            arg_werte = [t.wert.lower() for t in args]
            hat_loesch = "-delete" in arg_werte
            for k, v in enumerate(arg_werte):
                if v in ("-exec", "-execdir", "-ok", "-okdir") and k + 1 < len(args):
                    sub_toks: list[_ShellToken] = []
                    m_k = k + 1
                    while m_k < len(args) and args[m_k].wert not in (";", "+"):
                        sub_toks.append(args[m_k])
                        m_k += 1
                    if not sub_toks:
                        continue
                    s_idx = _befehl_anfang(sub_toks)
                    if s_idx >= len(sub_toks):
                        continue
                    s_base = _basisname(sub_toks[s_idx].wert.lstrip("\\")).lower().removesuffix(".exe")
                    if s_base in _LOESCH_BEFEHLE:
                        hat_loesch = True
                    elif s_base in _INTERAKTIV_SHELLS:
                        innen_s, ist_ps_s, fehler_s, _ = _shell_wrapper_befehl(s_base, sub_toks[s_idx + 1 :])
                        if fehler_s or (
                            innen_s
                            and _befehl_zeile(innen_s, kontext=_sub_kontext(glied_cwd, powershell=ist_ps_s)) is not None
                        ):
                            return zeile_nr, True
            if hat_loesch:
                for pfad, einzel in such_pfade:
                    if glied_unbekannt or not _rm_pfad_erlaubt(
                        pfad,
                        einzelzitat=einzel,
                        kontext=kontext,
                        cwd_override=glied_cwd,
                        wurzel_erlaubt=True,
                    ):
                        return zeile_nr, True
            continue

        # 9. Fernzugriff & Sync (scp, sftp, rsync)
        if cmd_base in ("scp", "sftp"):
            return zeile_nr, True
        if cmd_base == "rsync":
            if _rsync_glied_gesperrt(args, glied_cwd, glied_unbekannt, kontext):
                return zeile_nr, True
            continue

        # 10. HTTP (curl, wget — localhost/127.0.0.1 erlaubt)
        if cmd_base in ("curl", "wget"):
            if _curl_oder_wget_gesperrt(cmd_base, args, kontext):
                return zeile_nr, True
            continue

        # 11. GitHub CLI (gh)
        if cmd_base == "gh":
            if _gh_glied_gesperrt(args):
                return zeile_nr, True
            continue

        # 12. Container & Dienste (docker, docker-compose, systemctl, service, crontab)
        if cmd_base in ("docker", "docker-compose"):
            eff_env = {**lokale_vars, **env_vars} if (lokale_vars or env_vars) else None
            if _docker_glied_gesperrt(cmd_base, args, kontext, eff_env):
                return zeile_nr, True
            continue
        if cmd_base == "systemctl":
            sub_sc, _ = _naechster_unterbefehl(args, _CLI_OPT_MIT_WERT["systemctl"])
            verboten_sc = (
                {"restart", "reload", "stop", "disable", "mask"}
                if kontext.lokal
                else {"restart", "reload", "stop", "start", "disable", "enable", "mask", "daemon-reload"}
            )
            if sub_sc in verboten_sc:
                return zeile_nr, True
            continue
        if cmd_base == "service":
            if not kontext.lokal and any(
                t.wert.lower() in ("restart", "reload", "stop", "start", "force-reload") for t in args
            ):
                return zeile_nr, True
            continue
        if cmd_base == "crontab":
            if any(t.wert.lower() == "-r" for t in args):
                return zeile_nr, True
            continue

        # 13. Deploy-, Cloud-, Konto- und Zahlungs-CLIs (Programm + Unterbefehl)
        if cmd_base in (
            "stripe",
            "paypal",
            "ansible-playbook",
            "useradd",
            "usermod",
            "userdel",
            "passwd",
            "chpasswd",
            "adduser",
            "deluser",
        ):
            return zeile_nr, True
        cli_opt = _CLI_OPT_MIT_WERT.get(cmd_base, frozenset())
        sub1, rest1 = _naechster_unterbefehl(args, cli_opt)
        sub2, _ = _naechster_unterbefehl(rest1, cli_opt)
        if cmd_base in ("npm", "pnpm", "yarn"):
            if sub1 in ("deploy", "release", "publish") or (sub1 == "run" and sub2 in ("deploy", "release", "publish")):
                return zeile_nr, True
        elif cmd_base in ("vercel", "netlify", "fly", "flyctl"):
            if sub1 == "deploy":
                return zeile_nr, True
        elif cmd_base == "twine" and sub1 == "upload":
            return zeile_nr, True
        elif cmd_base in ("poetry", "uv", "cargo") and sub1 == "publish":
            return zeile_nr, True
        elif cmd_base == "wrangler" and sub1 in ("deploy", "publish"):
            return zeile_nr, True
        elif cmd_base == "helm" and sub1 in ("upgrade", "install", "uninstall"):
            return zeile_nr, True
        elif cmd_base == "kubectl" and sub1 in ("apply", "delete", "rollout"):
            return zeile_nr, True
        elif cmd_base == "terraform" and sub1 in ("apply", "destroy"):
            return zeile_nr, True
        elif cmd_base == "bw" and sub1:
            return zeile_nr, True
        elif cmd_base == "op" and sub1 in ("read", "item", "signin", "inject", "account", "user", "vault", "document"):
            return zeile_nr, True
        elif cmd_base == "aws" and sub1:
            if sub1 in ("iam", "secretsmanager", "sts", "organizations") or (sub1 == "s3" and sub2 == "rm"):
                return zeile_nr, True
        elif cmd_base == "gcloud" and sub1 in ("auth", "iam"):
            return zeile_nr, True
        elif cmd_base == "az" and sub1 in ("ad", "keyvault"):
            return zeile_nr, True
        elif cmd_base == "vault" and sub1 in ("kv", "write", "delete", "auth"):
            return zeile_nr, True

        if cmd_base in _DEPLOY_PROD_BEFEHLE and any(t.wert.lower() in ("--prod", "--production") for t in args):
            return zeile_nr, True

        # 14. Python / Node Inline-Code & Heredocs (inkl. py, python3.x, -c"…")
        ist_py = bool(_PYTHON_CMD.fullmatch(cmd_base))
        if ist_py or cmd_base == "node":
            sub_ctx = _sub_kontext(glied_cwd)
            code_stuecke: list[str] = list(glied.heredocs)
            for op, ziel in glied.umleitungen:
                if op == "<<<":
                    code_stuecke.append(_ersetze_lokale_vars(ziel, lokale_vars))
            for k, tok in enumerate(args):
                w = tok.wert
                if ist_py:
                    if w == "-c" and k + 1 < len(args):
                        code_stuecke.append(args[k + 1].wert)
                        break
                    if w.startswith("-c") and len(w) > 2:
                        code_stuecke.append(w[2:])
                        break
                else:
                    if w in ("-e", "--eval", "-p", "--print") and k + 1 < len(args):
                        code_stuecke.append(args[k + 1].wert)
                        break
                    if w.startswith("-e") and len(w) > 2:
                        code_stuecke.append(w[2:])
                        break
            if any(_inline_code_gefaehrlich(c, sub_ctx) for c in code_stuecke):
                return zeile_nr, True

        # 15. Deploy-Skripte (nur als expliziter Skript-Aufruf oder Runner-Ziel, Wortgrenzen)
        if _ist_deploy_skript_arg(cmd_clean, nur_skriptpfad=True):
            return zeile_nr, True
        if cmd_base in _DEPLOY_RUNNER or ist_py:
            for k, tok in enumerate(args):
                w = tok.wert
                if w == "-m" and ist_py and k + 1 < len(args):
                    if _ist_deploy_skript_arg(args[k + 1].wert):
                        return zeile_nr, True
                    break
                if w.startswith("-"):
                    continue
                if _ist_deploy_skript_arg(w):
                    return zeile_nr, True
                break

        # 16. Geheimnis-Dateien schreiben (und auf fremdem Host auch lesen) + PowerShell [IO.File]::…
        if _ps_io_glied_gesperrt(cmd_roh, glied_cwd, glied_unbekannt, kontext):
            return zeile_nr, True
        if cmd_base == "dd":
            for tok in args:
                kl = tok.wert.lower()
                if kl.startswith("of=") and _PFAD.search(kl[3:]):
                    return zeile_nr, True
                if not kontext.lokal and kl.startswith("if=") and _PFAD.search(kl[3:]):
                    return zeile_nr, True
            continue
        if cmd_base in _SCHREIB_BEFEHLE_PFAD:
            for tok in args:
                w = tok.wert
                pruef_w = w.split(":", 1)[1] if w.startswith("-") and ":" in w else w
                if _PFAD.search(pruef_w.lower()):
                    return zeile_nr, True
            continue
        if cmd_base == "sed":
            hat_inplace = any(t.wert == "-i" or t.wert.startswith(("-i", "--in-place")) for t in args)
            if hat_inplace and any(_PFAD.search(t.wert.lower()) for t in args if not t.wert.startswith("-")):
                return zeile_nr, True
            continue
        if not kontext.lokal and cmd_base in _LESE_BEFEHLE_FERN_PFAD:
            if any(_PFAD.search(t.wert.lower()) for t in args):
                return zeile_nr, True
            continue

        # 17. SQL-Clients und bloße SQL-Befehle (nie Commit-Nachrichten / Kommentare)
        if cmd_base in _DB_CLIENTS:
            sql_texte = (
                [t.wert for t in args] + list(glied.heredocs) + [z for op, z in glied.umleitungen if op == "<<<"]
            )
            if any(_SQL.search(s.lower()) for s in sql_texte):
                return zeile_nr, True
            continue
        if cmd_base in ("drop", "delete", "truncate"):
            if _SQL.search(" ".join(t.wert for t in tokens[idx:]).lower()):
                return zeile_nr, True
            continue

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
    zeilen = befehl.splitlines() or [befehl]
    if kontext is not None:
        glied_zeile, glied_zerlegt = _hook_glieder_pruefen(befehl, kontext)
        if glied_zerlegt:
            if glied_zeile is None:
                return None
            return zeilen[min(glied_zeile, len(zeilen) - 1)]
        # Sicherer Rückfall bei unlesbarem Shell-Befehl (z. B. offenes Zitat):
        nr_fb: list[int] = []
        if m_ssh := _SSH_WORT.search(befehl):
            nr_fb.append(befehl.count("\n", 0, m_ssh.start()))
        roh_fb = befehl.lower()
        ohne_fb = _ohne_zitate(roh_fb)
        if m := _BEFEHL_HOOK.search(ohne_fb):
            nr_fb.append(ohne_fb.count("\n", 0, m.end()))
        for m in _DEPLOY_AUFRUF.finditer(ohne_fb):
            skript = m.group("skript")
            if not _ist_staging_nur(skript) and not _ist_test_pfad(skript) and "=" not in skript:
                nr_fb.append(ohne_fb.count("\n", 0, m.start("skript")))
                break
        for m in _DEPLOY_DYNAMISCH.finditer(ohne_fb):
            skript = m.group("skript")
            if not _ist_staging_nur(skript) and not _ist_test_pfad(skript):
                nr_fb.append(ohne_fb.count("\n", 0, m.start("skript")))
                break
        if m := _push_treffer(ohne_fb, befehl, kontext=kontext):
            nr_fb.append(ohne_fb.count("\n", 0, m.end()))
        if m := _rm_treffer(befehl, kontext=kontext):
            nr_fb.append(befehl.count("\n", 0, m.end()))
        if not nr_fb:
            return None
        return zeilen[min(min(nr_fb), len(zeilen) - 1)]

    nr: list[int] = []
    roh = befehl.lower()
    ohne = _ohne_zitate(roh)
    offen = re.sub(r"['\"]", " ", roh)  # Inhalte bleiben, nur die Zeichen fallen
    # Beide Sichten behalten die Zeilen-Umbrüche: Zeilen-Nummer = Umbrüche vor dem Treffer.
    if m := _BEFEHL.search(ohne):
        nr.append(ohne.count("\n", 0, m.end()))
    for m in _DEPLOY_AUFRUF.finditer(ohne):
        skript = m.group("skript")
        if not _ist_staging_nur(skript) and not _ist_test_pfad(skript) and "=" not in skript:
            nr.append(ohne.count("\n", 0, m.start("skript")))
            break
    for m in _DEPLOY_DYNAMISCH.finditer(ohne):
        skript = m.group("skript")
        if not _ist_staging_nur(skript) and not _ist_test_pfad(skript):
            nr.append(ohne.count("\n", 0, m.start("skript")))
            break
    if m := _push_treffer(ohne, befehl, kontext=None):
        nr.append(ohne.count("\n", 0, m.end()))
    for m in _DEPLOY_SKRIPT.finditer(roh):
        if not _ist_staging_nur(m.group(0)) and not _ist_test_pfad(m.group(0)):
            nr.append(roh.count("\n", 0, m.end()))
            break
    for h in _HEREDOC.finditer(roh):
        heredoc = re.sub(r"['\"]", " ", h.group(3))
        if m := _BEFEHL.search(heredoc) or _push_treffer(heredoc):
            nr.append(roh.count("\n", 0, h.start(3) + m.end()))
            break
    if m := _rm_treffer(befehl, kontext=None):
        nr.append(befehl.count("\n", 0, m.end()))
    if m := _SQL.search(offen):
        nr.append(offen.count("\n", 0, m.end()))
    if not nr:
        return None
    return zeilen[min(min(nr), len(zeilen) - 1)]


# --- Werkzeuge und Pfade ---------------------------------------------------------------------

_WERKZEUG = re.compile(
    r"^mcp__.*(?:purchase|buy|order|renew|pay|billing|charge|invoice|refund|subscri|cancel|transfer"
    r"|delete|remove|destroy|deploy|publish|release|create_?phone|outbound_?call|send|ssh|remote"
    r"|account|password|secret|credential|rotate_?key|grant|revoke|invite|ban_?user|create_?user"
    r"|update_?user|modify_?user)"
)
_PFAD = re.compile(
    _ENV
    + r"|(?:^|[\\/\s='\"])(?:id_(?:rsa|ed25519|ecdsa|dsa)|authorized_keys|\.npmrc|\.pypirc|\.netrc|\.pgpass"
    + r"|\.?htpasswd|kubeconfig|\.dockercfg)(?=$|[\\/\s'\"])"
    + r"|(?:^|[\\/\s='\"])[^\\/\s'\"]+\.(?:pem|key|p12|pfx|jks|keystore|kdbx|ppk|gpg|age)(?=$|[\s'\"])"
    + r"|(?:^|[\\/\s='\"])(?![^\\/\s'\"]*(?:example|sample|template))[^\\/\s'\"]*(?:secret|credential)"
    + r"[^\\/\s'\"]*\.(?:json|ya?ml|toml|ini|cfg|conf|properties|xml|ipynb)(?=$|[\s'\"])"
    + r"|(?:^|[\\/\s='\"])(?![^\\/\s'\"]*(?:example|sample|template))[^\\/.\s'\"]*(?:secret|credential)"
    + r"[^\\/.\s'\"]*(?=$|[\s'\"])",
    re.IGNORECASE,
)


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
