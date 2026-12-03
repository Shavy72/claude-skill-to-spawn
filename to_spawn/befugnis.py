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
import re
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass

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


def gesperrte_handlung(befehl: str = "", werkzeug: str = "") -> str | None:
    """Einzelner Werkzeug-Aufruf (Hook ``hook-handlung-sperre``): Zeile der gesperrten Handlung oder ``None``."""
    return handlung_klasse_2(befehle=[befehl], werkzeuge=[werkzeug])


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
    r"(?:\b(?:bash|sh|zsh|su)\s+(?:-\S+\s+)*-\w*c|\beval|\bssh\b[^;&|\n]*|\bxargs(?:\s+-\S+)*"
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
#: Deploy-Skript-Name irgendwo im Befehl, auch in Anführungszeichen, Variable oder Schleife.
#: Nur als Wert (``S=…``, ``for s in …``, ``['…']``), nicht als bloßes Argument (``git add …``).
_DEPLOY_SKRIPT = re.compile(
    r"(?:=|\bin\s+|['\"(\[,]\s*)[\w./~-]*(?:deploy|rollout|release|publish)[\w.-]*\.(?:sh|ps1)(?![\w.])"
)
#: Heredoc-Inhalt; dort zählt auch Zitiertes (``subprocess.run(['ssh', …])``).
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1[^\n]*\n(.*?)(?=\n[ \t]*\2[ \t]*(?:\n|$)|\Z)", re.S)
#: ``git`` samt beliebigen Global-Optionen (``-C <pfad>``, ``-C "…"``, ``-P``, ``--no-pager``, ``-c k=v``).
_GIT = (
    r"\bgit(?:\s+(?:-[a-z](?:\s+(?!push\b)[^-\s;&|\n][^\s;&|\n]*)?"
    r"|--[\w-]+(?:=\S+|\s+(?!push\b)[^-\s;&|\n][^\s;&|\n]*)?))*"
)
_BEFEHL = re.compile(
    "|".join(
        (
            # Fernzugriff
            r"(?<![\w.-])(?:ssh|scp|sftp)(?![\w-])",
            r"\brsync\b[^;&|\n]*\s[\w.@-]+:",
            # weitere Deploy-Befehle
            r"\b(?:npm|pnpm|yarn)\s+(?:run\s+)?(?:deploy|release|publish)\b",
            r"\b(?:vercel|netlify|fly|flyctl)\s+deploy\b|\s--prod(?:uction)?(?![\w-])",
            r"\bkubectl\s+(?:apply|delete|rollout)\b|\bterraform\s+(?:apply|destroy)\b",
            r"\bgh\s+workflow\s+run\b|\bdocker\s+push\b|\bgh\s+release\s+create\b",
            r"\bsystemctl\s+(?:restart|stop|disable)\b|\bcrontab\s+-r\b",
            # Merge (``git push`` prüft gesammelt :func:`_push_treffer`)
            r"\bgh\s+pr\s+merge\b|\bgh\s+api\b[^;&|\n]*/merge\b",
            # HTTP mit Schreib-Methode
            r"\bcurl\b[^;&|\n]*?(?:\s-[a-z]*x\s*(?:post|put|delete|patch)\b|--request[\s=]+(?:post|put|delete|patch)\b"
            r"|\s-d(?![\w-])|\s--data[\w-]*|\s--form\b)",
            r"\bwget\b[^;&|\n]*--post",
            # Zugang
            r"(?<![\w.-])bw\s+[a-z]",
            r"\bgh\s+(?:auth|secret)\b|\bop\s+(?:read|item|signin|inject)\b",
            r"\b(?:cat|source|less|more|head|tail|bat)\b[^;&|\n]*" + _ENV,
            r"(?:^|[;&|(\s])\.\s+\S*" + _ENV + r"|>>?\s*\S*" + _ENV,
            # Löschen
            r"\bgh\s+(?:repo|release)\s+delete\b",
            r"\bdocker\s+volume\s+(?:rm|prune)\b|\bdocker\s+system\s+prune\b",
            r"\bdocker[\s-]compose\b[^;&|\n]*\sdown\b[^;&|\n]*\s-v\b",
            # Geld
            r"(?<![\w.-])(?:stripe|paypal)(?![\w-])",
        )
    )
)
#: Auch in Anführungszeichen gesucht (dort stehen Pfade und SQL meist).
_SQL = re.compile(r"\b(?:drop\s+(?:table|database|schema)|delete\s+from|truncate\s+table)\b")
_RM = re.compile(r"(?:^|[;&|(`\s])rm\s+([^;&|\n`)]*)")
_RM_ERLAUBT = re.compile(r"(?:/tmp/|/var/tmp/|(?:~|\$\{?home\}?|/home/[^/\s]+|/root)/wt/)")
_PUSH = re.compile(_GIT + r"\s+push\b([^;&|\n]*)")
_EIGENER_ZIEL = re.compile(r"(?:refs/heads/)?(?:wip|ticket)/[a-z0-9][a-z0-9._-]*$")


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


def _rm_treffer(b: str) -> re.Match[str] | None:
    for m in _RM.finditer(b):
        teile = m.group(1).split()
        if not any(re.fullmatch(r"-[a-z]*r[a-z]*|--recursive", t) for t in teile):
            continue
        for t in teile:
            if t[:1] in "/~$" and not t.startswith("-") and not _RM_ERLAUBT.match(t):
                return m
    return None


def _push_treffer(b: str) -> re.Match[str] | None:
    """Jeder ``git push`` außer einem ausdrücklichen Push auf ``ticket/`` oder ``wip/`` (#383).

    Ohne Ziel oder mit ``HEAD``, Lösch- oder Sammel-Schaltern (``--all``/``--mirror``/``--tags``/
    ``--delete``/``-d``), ``:ref`` (löschen), ``+ref`` (erzwingen) und jedem fremden Ziel (inkl.
    ``main``/``master``) ist der Aufruf Klasse 2.
    """
    for m in _PUSH.finditer(b):
        teile = re.split(r"\s+\d*[<>]", m.group(1))[0].split()  # Umleitung „2>…“ gehört nicht dazu
        flags = [t for t in teile if t.startswith("-")]
        rest = [t for t in teile if not t.startswith("-")]
        if any(re.fullmatch(r"--(?:all|mirror|tags|delete)|-[a-z]*d[a-z]*", t) for t in flags):
            return m
        if len(rest) < 2:
            return m
        ziele_roh = rest[1:]
        if any(z.startswith((":", "+")) for z in ziele_roh):
            return m
        ziele = [z.rpartition(":")[2] for z in ziele_roh]
        if not ziele or not all(".." not in z and _EIGENER_ZIEL.fullmatch(z) for z in ziele):
            return m
    return None


def _befehl_zeile(befehl: str) -> str | None:
    """Zeile von ``befehl`` mit Klasse-2-Handlung (siehe :func:`handlung_klasse_2`)."""
    roh = befehl.lower()
    ohne = _ohne_zitate(roh)
    offen = re.sub(r"['\"]", " ", roh)  # Inhalte bleiben, nur die Zeichen fallen
    # Beide Sichten behalten die Zeilen-Umbrüche: Zeilen-Nummer = Umbrüche vor dem Treffer.
    nr: list[int] = []
    if m := _BEFEHL.search(ohne):
        nr.append(ohne.count("\n", 0, m.end()))
    for m in _DEPLOY_AUFRUF.finditer(ohne):
        skript = m.group("skript")
        if "staging" not in skript and "tests/" not in skript and "=" not in skript:
            nr.append(ohne.count("\n", 0, m.start("skript")))
            break
    if m := _push_treffer(ohne):
        nr.append(ohne.count("\n", 0, m.end()))
    for m in _DEPLOY_SKRIPT.finditer(roh):
        if "staging" not in m.group(0) and "tests/" not in m.group(0):
            nr.append(roh.count("\n", 0, m.end()))
            break
    for h in _HEREDOC.finditer(roh):
        heredoc = re.sub(r"['\"]", " ", h.group(3))
        if m := _BEFEHL.search(heredoc) or _push_treffer(heredoc):
            nr.append(roh.count("\n", 0, h.start(3) + m.end()))
            break
    if m := _rm_treffer(offen) or _SQL.search(offen):
        nr.append(offen.count("\n", 0, m.end()))
    if not nr:
        return None
    zeilen = befehl.splitlines() or [befehl]
    return zeilen[min(min(nr), len(zeilen) - 1)]


# --- Werkzeuge und Pfade ---------------------------------------------------------------------

_WERKZEUG = re.compile(
    r"^mcp__.*(?:purchase|buy|order|renew|pay|billing|delete|remove|destroy|deploy|create_?phone|send"
    r"|ssh|remote)"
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
