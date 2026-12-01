"""Thermo-Review einer fertigen Spec: Aufbau-Prüfung und Prüfung „Bereit für Live?“ planen und sammeln.

Aufruf:
``python thermo_lauf.py plan <S> [--repo <pfad>] [--basis <sha>] [--kopf <ref>]``
``python thermo_lauf.py sammeln <S> [--repo <pfad>]`` (``--ohne-github`` ohne Wirkung seit E15)
``python thermo_lauf.py live-bereit plan <S> [--repo <pfad>] [--basis <sha>] [--kopf <ref>] [--neu]``
``python thermo_lauf.py live-bereit sammeln <S> [--repo <pfad>] [--ohne-github]``

``plan`` bestimmt den Code-Diff der ganzen Spec, teilt ihn auf parallele Prüfer (Subagenten mit
``model: opus``) auf und gibt JSON mit fertigen Prompts aus. Jeder Prompt nennt die neuen Namen der
ganzen Spec (alle Teile), damit der Prüfer ticket-übergreifend Dopplungen findet (E15, #582). Exit 0 = Teile geplant, 2 = keine
Code-Änderung, 4 = schon erledigt (Marker da) oder läuft schon (Sperre jünger als 120 min), 1 = Fehler.

``sammeln`` liest ``<befunde_ordner>/teil-*.json``, dedupliziert, sortiert und schreibt den Marker
``docs/agents/thermo_<S>.md`` — er trägt die Code-Befunde für die Abschluss-Mail, kein GitHub-Issue
(E15, #582). Nur Befunde — kein Umbau in der Spec.
Exit 0 = fertig, 1 = Fehler, 3 = mindestens ein Teil fehlt (kein Marker, ``lauf.json`` bleibt liegen —
fehlenden Teil erneut starten, dann ``sammeln`` wiederholen).

``live-bereit`` (#369, L9 A57) nutzt dieselbe Form „Auftrag → Lese-Helfer → sammeln“ als festen
Teil ``live_bereit`` VOR ``abschluss_paket.py ablegen --stand abnahme`` (nur lesend): prüft
(1) jede Zeile in ``entscheidungen_<S>.md`` im Code umgesetzt, (2) bei Änderung von Live-Daten
Sicherung und Rückweg vorhanden, (3) Abnahme-Beleg je Bau-Ticket. ``sammeln`` ergänzt den
maschinenlesbaren Beleg-Check, legt je Lücke ein Folge-Ticket an der Spec an (``befund.melde``)
und schreibt ``docs/agents/live_bereit_<S>.md``. Exit 0 = bereit, 2 = Lücken gefunden (kein
stilles Weiterlaufen), 3 = Antwort fehlt, 1 = Fehler.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# Skill-Wurzel in sys.path, damit ``to_spawn`` importierbar ist (#205).
_SKILL = str(Path(__file__).resolve().parent.parent)
if _SKILL not in sys.path:
    sys.path.insert(0, _SKILL)
from to_spawn import befund, belege, briefkasten, capo, config, gh, manifest, prozessbaum  # noqa: E402
from to_spawn.manifest import manifest_pfad  # noqa: E402

log = logging.getLogger("thermo_lauf")

MAX_DATEIEN = 8
MAX_ZEILEN = 800
MAX_TEILE = 4
SPERRE_MIN = 120
SCHWERE = ("hoch", "mittel", "niedrig")

_CODE_ENDUNGEN = frozenset({".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".css", ".html", ".sh", ".ps1"})
_RAUS_ORDNER = frozenset({"tests", "docs", "archive", "graphify-out"})
# Alte Marker (vor E15) trugen eine Issue-URL — bleibt für Idempotenz lesbar.
_ISSUE_URL = re.compile(r"^Issue: (https://\S+)", re.M)
MAX_NAMEN = 150
_PY_ENDUNGEN = frozenset({".py"})
_JS_ENDUNGEN = frozenset({".js", ".ts", ".tsx", ".jsx", ".mjs"})
_PY_NAME = re.compile(r"^\s*(?:async\s+def|def|class)\s+([A-Za-z_]\w*)")
_JS_IDENT = r"[A-Za-z_$][\w$]*"
_JS_NAME = re.compile(
    rf"\bfunction\s*\*?\s*({_JS_IDENT})\s*\(|\bclass\s+({_JS_IDENT})"
    rf"|\b(?:const|let)\s+({_JS_IDENT})\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|{_JS_IDENT}\s*=>)"
)


class Fehler(Exception):
    """Abbruch mit klarer Meldung (Exit 1)."""


@dataclass
class Grenzen:
    max_dateien: int = MAX_DATEIEN
    max_zeilen: int = MAX_ZEILEN
    max_teile: int = MAX_TEILE


def _git(repo: Path, *args: str) -> str:
    lauf = subprocess.run(
        ["git", "-C", str(repo), "-c", "core.quotePath=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        **prozessbaum.fensterlos(),
    )
    if lauf.returncode != 0:
        raise Fehler(f"git {' '.join(args)} fehlgeschlagen: {lauf.stderr.strip()}")
    return lauf.stdout


def befunde_ordner(repo: Path, spec: int) -> Path:
    return repo / ".to-spawn" / f"thermo_{spec}"


def repo_ordner(repo: Path, name: str) -> Path:
    """Ordner ``pfade.<name>`` aus der Repo-Konfig, genau unter dem übergebenen ``repo`` (L1 #46).

    Für ``manifeste``/``bau_log`` gelten ``manifest.manifest_ordner``/``bau_log.log_ordner``;
    hier bleibt nur ``agenten``. ponytail: dritte Kopie der Konfig-Hülle, Upgrade: ``config.pfad``
    mit ``repo``-Parameter, sobald ein weiterer Aufrufer sie braucht.
    """
    return config.pfad(config.Konfig(config.lade(repo), repo / config.KONFIG_PFAD), name)


def marker_pfad(repo: Path, spec: int) -> Path:
    return repo_ordner(repo, "agenten") / f"thermo_{spec}.md"


def lade_grenzen(repo: Path) -> Grenzen:
    """Grenzen aus ``.to-spawn/config.json`` → ``thermo``, sonst Konstanten."""
    pfad = repo / ".to-spawn" / "config.json"
    try:
        abschnitt = json.loads(pfad.read_text(encoding="utf-8")).get("thermo") or {}
    except FileNotFoundError:
        return Grenzen()
    except (OSError, ValueError, AttributeError) as fehler:
        log.warning("config.json nicht lesbar (%s) — nehme Vorgaben", fehler)
        return Grenzen()
    g = Grenzen()
    for name in ("max_dateien", "max_zeilen", "max_teile"):
        wert = abschnitt.get(name)
        if isinstance(wert, int) and wert > 0:
            setattr(g, name, wert)
    return g


def ist_code(pfad: str) -> bool:
    teile = pfad.split("/")
    name = teile[-1]
    if Path(name).suffix.lower() not in _CODE_ENDUNGEN:
        return False
    if _RAUS_ORDNER.intersection(teile[:-1]):
        return False
    stamm = name.rsplit(".", 1)[0]
    return not (name.startswith("test_") or stamm.endswith("_test") or ".spec." in name)


def lade_manifest(repo: Path, spec: int) -> tuple[Path, dict[str, Any]]:
    pfad = manifest_pfad(repo, spec)
    try:
        tickets = json.loads(pfad.read_text(encoding="utf-8")).get("tickets") or {}
    except (OSError, ValueError, AttributeError) as fehler:
        raise Fehler(f"Manifest {pfad} nicht lesbar: {fehler}") from fehler
    if not isinstance(tickets, dict):
        raise Fehler(f"Manifest {pfad}: 'tickets' ist kein dict")
    return pfad, tickets


def basis_aus_manifest(repo: Path, manifest: Path) -> str:
    """Eltern-Commit des Commits, der das Manifest angelegt hat."""
    rel = manifest.relative_to(repo).as_posix()
    anleger = _git(repo, "log", "--diff-filter=A", "--format=%H", "--", rel).split()
    if not anleger:
        raise Fehler(f"Manifest {rel} ist nicht committet — --basis angeben")
    return _git(repo, "rev-parse", "--verify", f"{anleger[-1]}^").strip()


def ticket_dateien(repo: Path, basis: str, kopf: str, nummern: list[str]) -> set[str]:
    """Dateien aus Commits ``basis..kopf``, deren Nachricht ``(N)`` oder ``#N`` nennt."""
    if not nummern:
        return set()
    alt = "|".join(re.escape(n) for n in nummern)
    muster = re.compile(rf"\(#?(?:{alt})\)|(?<![\w#])#(?:{alt})(?!\d)")
    roh = _git(repo, "log", "--no-renames", "--format=%x1e%B%x1f", "--name-only", f"{basis}..{kopf}")
    dateien: set[str] = set()
    for block in roh.split("\x1e")[1:]:
        nachricht, _, namen = block.partition("\x1f")
        if muster.search(nachricht):
            dateien.update(z.strip() for z in namen.splitlines() if z.strip())
    return dateien


def diff_zeilen(repo: Path, basis: str, kopf: str) -> dict[str, int]:
    zeilen: dict[str, int] = {}
    for z in _git(repo, "diff", "--no-renames", "--numstat", f"{basis}..{kopf}").splitlines():
        teile = z.split("\t")
        if len(teile) == 3 and teile[0].isdigit() and teile[1].isdigit():
            zeilen[teile[2]] = int(teile[0]) + int(teile[1])
    return zeilen


def aufteilen(dateien: dict[str, int], g: Grenzen) -> tuple[list[list[str]], list[str]]:
    """Größte zuerst; zu große Datei = eigener Teil; Überlauf über ``max_teile`` → ausgelassen."""
    teile: list[list[str]] = []
    summen: list[int] = []
    for datei, n in sorted(dateien.items(), key=lambda p: (-p[1], p[0])):
        ziel = next(
            (
                i
                for i, t in enumerate(teile)
                if n <= g.max_zeilen and len(t) < g.max_dateien and summen[i] + n <= g.max_zeilen
            ),
            None,
        )
        if ziel is None:
            teile.append([datei])
            summen.append(n)
        else:
            teile[ziel].append(datei)
            summen[ziel] += n
    ausgelassen = [d for t in teile[g.max_teile :] for d in t]
    return teile[: g.max_teile], ausgelassen


def neue_namen(repo: Path, basis: str, kopf: str, dateien: list[str]) -> dict[str, list[str]]:
    """Neu definierte Namen (Python def/class, JS/TS function/class/Pfeil-const) je Datei.

    Heuristik über ``+``-Zeilen des Diffs; Namen, die auch in ``-``-Zeilen derselben Datei stehen
    (geänderte Signatur, verschobene Funktion), gelten als alt und fallen weg.
    """
    if not dateien:
        return {}
    plus: dict[str, set[str]] = {}
    minus: dict[str, set[str]] = {}
    aktuell: str | None = None
    im_kopf = False
    roh = _git(
        repo, "diff", "-U0", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/", f"{basis}..{kopf}", "--", *dateien
    )
    for zeile in roh.splitlines():
        if zeile.startswith("diff --git "):
            aktuell, im_kopf = None, True
            continue
        if im_kopf:
            if zeile.startswith("+++ "):
                # Leerzeichen im Pfad: git hängt einen Tab an.
                aktuell = zeile[6:].rstrip("\t") if zeile.startswith("+++ b/") else None
            elif zeile.startswith("@@"):
                im_kopf = False
            continue
        if aktuell is None or not zeile or zeile[0] not in "+-":
            continue
        endung = Path(aktuell).suffix.lower()
        if endung in _PY_ENDUNGEN:
            treffer = [m.group(1)] if (m := _PY_NAME.match(zeile[1:])) else []
        elif endung in _JS_ENDUNGEN:
            treffer = [g for m in _JS_NAME.finditer(zeile[1:]) for g in m.groups() if g]
        else:
            continue
        if treffer:
            (plus if zeile[0] == "+" else minus).setdefault(aktuell, set()).update(treffer)
    namen = {d: sorted(n - minus.get(d, set())) for d, n in sorted(plus.items())}
    return {d: n for d, n in namen.items() if n}


def _namen_zeilen(namen: dict[str, list[str]] | None) -> list[str]:
    """Prompt-Block mit den neuen Namen der ganzen Spec, gedeckelt auf ``MAX_NAMEN``."""
    if namen is None:
        return ["Neue Namen der ganzen Spec: nicht ermittelt (git-Fehler) — Dopplung trotzdem per rg -n prüfen."]
    if not namen:
        return ["Neue Namen der ganzen Spec: keine gefunden (ausgewertet: Python, JS/TS)"]
    zeilen = ["Neue Namen der ganzen Spec (alle Teile):"]
    rest = MAX_NAMEN
    weggelassen = 0
    for datei, liste in namen.items():
        if rest <= 0:
            weggelassen += len(liste)
            continue
        zeilen.append(f"- {datei}: {', '.join(liste[:rest])}")
        weggelassen += max(0, len(liste) - rest)
        rest -= len(liste)
    if weggelassen:
        zeilen.append(f"- … {weggelassen} weitere")
    zeilen.append(
        "Prüfe über Teil-Grenzen hinweg und im übrigen Code (rg -n <name>), ob es das schon gibt: "
        "doppelte Helfer, zwei Namen für dasselbe Ding, auseinanderlaufende Schnittstellen."
    )
    return zeilen


def prompt(
    repo: Path,
    spec: int,
    nr: int,
    gesamt: int,
    basis: str,
    kopf: str,
    dateien: list[str],
    namen: dict[str, list[str]] | None,
) -> str:
    return "\n".join(
        [
            "Schätzung: ~60k Token · Lese-Budget: nur der Diff unten + je Datei max 300 Zeilen Umfeld "
            "+ rg -n für die Namensliste",
            f"Rolle: Prüfer Thermo, Teil {nr}/{gesamt}, Spec #{spec}.",
            "Lies ~/.claude/skills/thermo-nuclear-code-quality-review/SKILL.md und befolge es nur als Prüfer.",
            "Verbote: nie Dateien ändern (kein Edit/Write), keine Git-Schreibbefehle, kein stash/checkout, "
            "keine Hintergrund-Befehle.",
            f"Diff: git -C {repo} diff {basis}..{kopf} -- {' '.join(dateien)}",
            "Fokus Aufbau: Riesen-Dateien, verstreute Sonder-ifs, dünne Wrapper, Umbau-Chancen mit "
            "Verhaltensgleichheit. KEINE Bug-Jagd, kein Stil-Kleinkram (macht review-dirigent).",
            *_namen_zeilen(namen),
            "Höchstens 8 Befunde.",
            "Antwort NUR JSON:",
            f'{{"teil": {nr}, "befunde": [{{"datei": "...", "zeile": 123, "schwere": "hoch|mittel|niedrig", '
            '"titel": "...", "vorschlag": "..."}]}',
        ]
    )


def sperre_aktiv(sperre: Path) -> bool:
    """``True``, solange die Sperre jünger als ``SPERRE_MIN`` ist (Startzeit im JSON, sonst Dateizeit)."""
    try:
        start = datetime.fromisoformat(json.loads(sperre.read_text(encoding="utf-8"))["start"])
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError) as fehler:
        log.warning("Sperre %s unlesbar (%s) — nehme Dateizeit", sperre, fehler)
        start = datetime.fromtimestamp(sperre.stat().st_mtime).astimezone()
    return datetime.now().astimezone() - start.astimezone() < timedelta(minutes=SPERRE_MIN)


_sperre_aktiv = sperre_aktiv  # alter Name


def _issue_url(marker: Path) -> str | None:
    try:
        treffer = _ISSUE_URL.search(marker.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return treffer.group(1) if treffer else None


def plan(repo: Path, spec: int, basis: str | None, kopf_ref: str) -> int:
    ordner = befunde_ordner(repo, spec)
    marker = marker_pfad(repo, spec)
    if marker.exists():
        print(f"Schon erledigt: {marker}" + (f" · Issue: {url}" if (url := _issue_url(marker)) else ""))
        return 4
    sperre = ordner / "lauf.json"
    if sperre_aktiv(sperre):
        print(f"Thermo-Lauf Spec #{spec} läuft schon (Sperre {sperre}, jünger als {SPERRE_MIN} min).")
        return 4
    manifest, tickets = lade_manifest(repo, spec)
    basis = _git(repo, "rev-parse", "--verify", f"{basis}^{{commit}}").strip() if basis else None
    basis = basis or basis_aus_manifest(repo, manifest)
    kopf = _git(repo, "rev-parse", "--verify", f"{kopf_ref}^{{commit}}").strip()
    kandidaten = {
        f for t in tickets.values() if isinstance(t, dict) for f in t.get("files") or [] if isinstance(f, str)
    }
    kandidaten |= ticket_dateien(repo, basis, kopf, [str(n) for n in tickets])
    geaendert = diff_zeilen(repo, basis, kopf)
    dateien = {f: geaendert[f] for f in kandidaten if f in geaendert and ist_code(f)}
    if not dateien:
        print(f"Keine Code-Änderung in Spec #{spec} ({basis[:7]}..{kopf[:7]}) — kein Thermo-Lauf.")
        return 2
    gruppen, ausgelassen = aufteilen(dateien, lade_grenzen(repo))
    try:
        namen: dict[str, list[str]] | None = neue_namen(repo, basis, kopf, sorted(dateien))
    except Fehler as fehler:
        log.warning("Namensliste nicht ermittelt (%s) — plane ohne", fehler)
        namen = None
    teile = [
        {
            "nr": nr,
            "dateien": gruppe,
            "diff_zeilen": sum(dateien[d] for d in gruppe),
            "prompt": prompt(repo, spec, nr, len(gruppen), basis, kopf, gruppe, namen),
        }
        for nr, gruppe in enumerate(gruppen, 1)
    ]
    ordner.mkdir(parents=True, exist_ok=True)
    # Neuer Lauf: Antworten eines abgebrochenen Vorlaufs dürfen nicht als vorhanden zählen.
    for alt in ordner.glob("teil-*.json"):
        alt.unlink()
    lauf = {
        "start": datetime.now().astimezone().isoformat(timespec="seconds"),
        "spec": spec,
        "basis": basis,
        "kopf": kopf,
        "teile": len(teile),
        "teil_details": [{"nr": t["nr"], "prompt": t["prompt"]} for t in teile],
        "ausgelassen": ausgelassen,
    }
    sperre.write_text(json.dumps(lauf, ensure_ascii=False, indent=2), encoding="utf-8")
    ausgabe = {
        "spec": spec,
        "basis": basis,
        "kopf": kopf,
        "befunde_ordner": str(ordner),
        "teile": teile,
        "ausgelassen": ausgelassen,
    }
    print(json.dumps(ausgabe, ensure_ascii=False, indent=2))
    return 0


def _lies_teil(pfad: Path) -> tuple[list[dict[str, Any]], str]:
    """Befunde einer ``teil-*.json`` — kaputt → ``([], Vermerk)``."""
    try:
        roh = json.loads(pfad.read_text(encoding="utf-8"))
        befunde = roh["befunde"]
        if not isinstance(befunde, list):
            raise TypeError("'befunde' ist keine Liste")
    except (OSError, ValueError, KeyError, TypeError) as fehler:
        return [], f"kaputt ({type(fehler).__name__}: {fehler})"
    gut: list[dict[str, Any]] = []
    for b in befunde:
        if not isinstance(b, dict):
            continue
        schwere = str(b.get("schwere", "")).strip().lower()
        zeile = b.get("zeile")
        gut.append(
            {
                "datei": str(b.get("datei", "")).strip(),
                "zeile": zeile if isinstance(zeile, int) else 0,
                "schwere": schwere if schwere in SCHWERE else "niedrig",
                "titel": str(b.get("titel", "")).strip(),
                "vorschlag": str(b.get("vorschlag", "")).strip(),
            }
        )
    return gut, f"{len(gut)} Befunde"


def _zelle(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _tabelle(befunde: list[dict[str, Any]]) -> list[str]:
    zeilen = ["| Datei:Zeile | Schwere | Titel | Vorschlag |", "|---|---|---|---|"]
    zeilen += [
        f"| `{_zelle(b['datei'])}:{b['zeile']}` | {b['schwere']} | {_zelle(b['titel'])} | {_zelle(b['vorschlag'])} |"
        for b in befunde
    ]
    return zeilen


def _marker_text(spec: int, lauf: dict[str, Any], befunde: list[dict[str, Any]], vermerke: list[str]) -> str:
    basis, kopf = str(lauf.get("basis") or "?")[:7], str(lauf.get("kopf") or "?")[:7]
    zeilen = [
        f"# Thermo-Review Spec #{spec}",
        "",
        f"Stand: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"Basis..Kopf: `{basis}..{kopf}`",
        "Code-Befunde: gehen als dritter Teil in die Abschluss-Mail (#586, E15).",
        "",
        f"## Befunde ({len(befunde)})",
        "",
    ]
    zeilen += _tabelle(befunde) if befunde else ["Keine Befunde."]
    zeilen += ["", "## Teile", ""] + [f"- {v}" for v in vermerke]
    ausgelassen = lauf.get("ausgelassen") or []
    zeilen += ["", "## Ausgelassene Dateien", ""] + ([f"- `{d}`" for d in ausgelassen] or ["Keine."])
    return "\n".join(zeilen) + "\n"


_TEIL_DATEI = re.compile(r"teil-(\d+)\.json")


def _erwartete_teile(lauf: dict[str, Any]) -> set[int] | None:
    """Teil-Nummern aus ``lauf.json``, oder ``None`` wenn unbekannt (kein Abgleich möglich)."""
    details = lauf.get("teil_details")
    if isinstance(details, list) and details:
        nrs = {d.get("nr") for d in details if isinstance(d, dict) and isinstance(d.get("nr"), int)}
        if nrs:
            return nrs
    anzahl = lauf.get("teile")
    if isinstance(anzahl, int) and anzahl > 0:
        return set(range(1, anzahl + 1))
    return None


def _vorhandene_teile(ordner: Path) -> set[int]:
    gefunden = set()
    for pfad in ordner.glob("teil-*.json"):
        treffer = _TEIL_DATEI.fullmatch(pfad.name)
        if treffer:
            gefunden.add(int(treffer.group(1)))
    return gefunden


def _fehlende_teile_meldung(fehlend: list[int], lauf: dict[str, Any]) -> str:
    prompts = {
        d.get("nr"): d.get("prompt")
        for d in (lauf.get("teil_details") or [])
        if isinstance(d, dict) and isinstance(d.get("nr"), int)
    }
    bloecke = []
    for nr in fehlend:
        zeile = f"Teil {nr} fehlt — Subagent für diesen Teil erneut starten, dann sammeln erneut aufrufen."
        prompt_text = prompts.get(nr)
        if prompt_text:
            zeile += f"\nPrompt Teil {nr}:\n{prompt_text}"
        bloecke.append(zeile)
    return "\n\n".join(bloecke)


def sammeln(repo: Path, spec: int) -> int:
    ordner = befunde_ordner(repo, spec)
    marker = marker_pfad(repo, spec)
    sperre = ordner / "lauf.json"
    if url := _issue_url(marker):
        print(url)
        return 0
    try:
        lauf = json.loads(sperre.read_text(encoding="utf-8"))
    except (OSError, ValueError) as fehler:
        log.warning("lauf.json fehlt/unlesbar (%s) — Basis/Kopf unbekannt", fehler)
        lauf = {}
    erwartet = _erwartete_teile(lauf)
    if erwartet is not None:
        fehlend = sorted(erwartet - _vorhandene_teile(ordner))
        if fehlend:
            print(_fehlende_teile_meldung(fehlend, lauf))
            return 3
    try:
        befunde: list[dict[str, Any]] = []
        vermerke: list[str] = []
        gesehen: set[tuple[str, int, str]] = set()
        for pfad in sorted(ordner.glob("teil-*.json")):
            teil, vermerk = _lies_teil(pfad)
            vermerke.append(f"{pfad.name}: {vermerk}")
            for b in teil:
                schluessel = (b["datei"], b["zeile"], b["titel"].lower())
                if schluessel not in gesehen:
                    gesehen.add(schluessel)
                    befunde.append(b)
        befunde.sort(key=lambda b: (SCHWERE.index(b["schwere"]), b["datei"], b["zeile"]))
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(_marker_text(spec, lauf, befunde, vermerke), encoding="utf-8")
        print(f"Marker: {marker} · {len(befunde)} Befunde")
        return 0
    finally:
        sperre.unlink(missing_ok=True)


# --- #369 (L9 A57): fester Teil „live_bereit“ vor „bereit zur Abnahme“ ---------------------------

LIVE_BEREIT_TEIL = "live_bereit"
LIVE_BEREIT_FRAGEN: tuple[tuple[str, str], ...] = (
    ("entscheidungen", "Jede Zeile in `entscheidungen_{spec}.md` ist im Code umgesetzt?"),
    ("live_daten", "Ändert die Spec Live-Daten, gibt es Sicherung und Rückweg?"),
    ("abnahme_belege", "Hat jedes Ticket seinen Abnahme-Beleg?"),
)
_ERGEBNIS_ZEILE = re.compile(r"^Ergebnis:\s*(.+)$", re.M)
_FOLGE_NR = re.compile(r"Folge-Ticket #(\d+)")
_FRAGE_ZEILE = re.compile(r"^\|\s*([123])\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*([^|]+)\|$", re.M)


@dataclass(frozen=True)
class LiveBereitStand:
    """Geprüfter Stand der „Bereit für Live?“-Prüfung einer Spec (#369)."""

    bereit: bool
    zeile: str
    maengel: list[str]
    marker: str


def live_bereit_ordner(repo: Path, spec: int) -> Path:
    return repo / ".to-spawn" / f"live_bereit_{spec}"


def live_bereit_marker_pfad(repo: Path, spec: int) -> Path:
    return repo_ordner(repo, "agenten") / f"live_bereit_{spec}.md"


def _rel_pfad(repo: Path, pfad: Path) -> str:
    try:
        return pfad.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        return pfad.as_posix()


def _ist_abnahme_ticket(titel: str) -> bool:
    return titel.strip().lower().startswith("abnahme")


def _ist_live_bereit_folge(eintrag: Any) -> bool:
    return (
        isinstance(eintrag, dict)
        and "gelb_von" in eintrag
        and str(eintrag.get("umfang") or "").strip().startswith("Bereit für Live (")
    )


def belege_pruefen(
    repo: Path, spec: int, tickets: dict[str, Any] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Prüft für jedes Bau-Ticket der Spec den Abnahme-Beleg über ``to_spawn.belege`` (nur lesend)."""
    if tickets is None:
        try:
            _, tickets = lade_manifest(repo, spec)
        except Fehler:
            return [], []
    konfig = config.lade(repo)
    ordner_rel = capo.belege_ordner(konfig)
    verify_hard = repo / ordner_rel
    uebersicht: list[dict[str, Any]] = []
    luecken: list[dict[str, Any]] = []
    for nr in sorted(tickets, key=manifest.ticket_schluessel):
        eintrag = tickets[nr]
        titel = str(eintrag.get("title") or "").strip() if isinstance(eintrag, dict) else ""
        if _ist_abnahme_ticket(titel):
            uebersicht.append(
                {"ticket": nr, "titel": titel, "status": "abnahme", "beleg": "Abnahme-Ticket (offen vor Abnahme)"}
            )
            continue
        ausw = belege.auswerten(verify_hard, str(nr))
        if ausw.status == "gruen":
            quelle = ausw.lauf.datei if ausw.lauf else (ausw.abnahme_datei or ", ".join(ausw.dateien))
            uebersicht.append({"ticket": nr, "titel": titel, "status": "gruen", "beleg": f"{ordner_rel}/{quelle}"})
            continue
        if not ausw.dateien:
            grund = f"kein Abnahme-Beleg in {ordner_rel}"
        elif ausw.status == "rot":
            quelle = ausw.lauf.datei if ausw.lauf else (ausw.abnahme_datei or ", ".join(ausw.dateien))
            detail = ausw.abnahme or (ausw.lauf.zeile if ausw.lauf else "fehlgeschlagen")
            grund = f"Abnahme-Beleg rot ({ordner_rel}/{quelle}: {detail})"
        elif ausw.hinweis:
            grund = f"Abnahme-Beleg offen: {ausw.hinweis}"
        else:
            grund = f"Abnahme-Beleg offen/unvollständig ({', '.join(ausw.dateien)})"
        uebersicht.append(
            {
                "ticket": nr,
                "titel": titel,
                "status": ausw.status,
                "beleg": grund,
                "dateien": list(ausw.dateien),
                "verdeckt": ausw.verdeckt is not None,
            }
        )
        nr_int = int(nr) if str(nr).isdigit() else None
        luecke: dict[str, Any] = {
            "frage": "abnahme_belege",
            "ticket": nr_int,
            "titel": f"Abnahme-Beleg für #{nr} fehlt/nicht grün",
            "grund": grund,
        }
        if _ist_live_bereit_folge(eintrag) and nr_int is not None:
            # Offenes Bereit-für-Live-Folge-Ticket ist selbst schon das Folge-Ticket (keine Endlos-Kette).
            luecke["bestehende_folge"] = nr_int
        luecken.append(luecke)
    return uebersicht, luecken


def _entscheidungen_lesen(repo: Path, spec: int, tickets: dict[str, Any]) -> tuple[str, list[str]]:
    """Liest Entscheidungszeilen aus ``entscheidungen_<S>.md`` und ``briefkasten.liste`` (nur lesend)."""
    datei = capo.entscheidungs_datei(repo, spec)
    rel = _rel_pfad(repo, datei)
    zeilen: list[str] = []
    if datei.is_file():
        try:
            zeilen = [z for z in datei.read_text(encoding="utf-8").splitlines() if z.startswith("| #")]
        except OSError as fehler:
            log.warning("Entscheidungs-Datei %s nicht lesbar: %s", datei, fehler)
    if not zeilen:
        nummern = sorted(int(n) for n in tickets if str(n).isdigit())
        for e in briefkasten.liste(nummern, log_repo=repo, hauptbaum=repo):
            quelle = _zelle(str(e.get("beleg") or "").strip()) or "keine Quelle"
            zeilen.append(
                f"| #{e.get('ticket', '')} | {_zelle(str(e.get('was') or ''))} | "
                f"{_zelle(str(e.get('warum') or ''))} | {quelle} |"
            )
    return rel, zeilen


def _optionale_git_spanne(repo: Path, manifest_datei: Path, basis: str | None, kopf_ref: str) -> tuple[str, str]:
    """Löst ``basis..kopf`` auf; explizites ``--basis`` bricht bei Fehler ab, sonst Best-Effort."""
    if basis:
        b = _git(repo, "rev-parse", "--verify", f"{basis}^{{commit}}").strip()
        k = _git(repo, "rev-parse", "--verify", f"{kopf_ref}^{{commit}}").strip()
        return b, k
    try:
        b = basis_aus_manifest(repo, manifest_datei)
        k = _git(repo, "rev-parse", "--verify", f"{kopf_ref}^{{commit}}").strip()
        return b, k
    except Fehler as fehler:
        log.warning("Git-Spanne für live_bereit nicht ermittelt (%s) — plane ohne Diff-Spanne", fehler)
        return "", ""


def live_bereit_prompt(
    repo: Path,
    spec: int,
    basis: str,
    kopf: str,
    dateien: list[str],
    ent_pfad: str,
    ent_zeilen: list[str],
    beleg_uebersicht: list[dict[str, Any]],
) -> str:
    """Nur-lesender Auftrag für den Prüfer des festen Teils ``live_bereit`` (#369)."""
    diff_zeile = (
        f"Diff: git -C {repo} diff {basis}..{kopf}" + (f" -- {' '.join(dateien)}" if dateien else "")
        if basis and kopf
        else f"Repo: {repo} (kein Git-Diff-Bereich ermittelt — geänderte Dateien direkt lesen)"
    )
    ent_block = ent_zeilen or ["(keine Entscheidungen gefunden)"]
    beleg_block = [
        f"- #{b['ticket']} ({b['titel'] or 'ohne Titel'}): {b['status']} — {b['beleg']}" for b in beleg_uebersicht
    ] or ["- (keine Tickets im Manifest)"]
    schema = (
        '{"teil": "live_bereit", "fragen": {'
        '"entscheidungen": {"ok": true, "beleg": "..."}, '
        '"live_daten": {"ok": true, "aendert_live_daten": false, "beleg": "..."}, '
        '"abnahme_belege": {"ok": true, "beleg": "..."}}, '
        '"luecken": [{"frage": "entscheidungen|live_daten|abnahme_belege", "ticket": 123, '
        '"titel": "...", "grund": "..."}]}'
    )
    return "\n".join(
        [
            "Schätzung: ~40k Token · Lese-Budget: Entscheidungs-Liste, Spec-Diff und Belegseiten lesen",
            f"Rolle: Prüfer Bereit für Live (Teil {LIVE_BEREIT_TEIL}), Spec #{spec}.",
            "Verbote: nie Dateien ändern (kein Edit/Write), keine Git-Schreibbefehle, kein stash/checkout, "
            "keine Hintergrund-Befehle, nichts auf Live anfassen.",
            diff_zeile,
            "Beantworte alle drei Fragen mit konkretem Beleg (Datei:Zeile, Diff-Stelle oder Belegdatei):",
            f"1. Jede Zeile in `{ent_pfad}` ist im Code umgesetzt?",
            *ent_block,
            (
                "2. Ändert die Spec Live-Daten (Migrationen, Datenbank-Schema, Live-Skripte, Produktiv-Konfig), "
                "gibt es Sicherung und Rückweg? Falls keine Live-Daten geändert werden, mit Beleg aus dem Diff bestätigen."
            ),
            "3. Hat jedes Bau-Ticket seinen Abnahme-Beleg? (Vorprüfung aus den Belegseiten):",
            *beleg_block,
            "Jede ungelöste Lücke gehört als eigener Eintrag in `luecken` (nie still übergehen).",
            "Antwort NUR JSON:",
            schema,
        ]
    )


def live_bereit_plan(repo: Path, spec: int, basis: str | None, kopf_ref: str, *, neu: bool = False) -> int:
    """Plant den festen Lese-Prüfschritt ``live_bereit`` vor ``ablegen --stand abnahme`` (#369)."""
    ordner = live_bereit_ordner(repo, spec)
    marker = live_bereit_marker_pfad(repo, spec)
    if not neu and marker.is_file():
        stand = live_bereit_pruefen(repo, spec)
        if stand.bereit:
            print(f"Schon erledigt: {marker} · {stand.zeile}")
            return 4
    sperre = ordner / "lauf.json"
    if not neu and sperre_aktiv(sperre):
        print(f"Bereit-für-Live-Prüfung Spec #{spec} läuft schon (Sperre {sperre}, jünger als {SPERRE_MIN} min).")
        return 4
    manifest_datei, tickets = lade_manifest(repo, spec)
    b, k = _optionale_git_spanne(repo, manifest_datei, basis, kopf_ref)
    kandidaten = {
        f for t in tickets.values() if isinstance(t, dict) for f in t.get("files") or [] if isinstance(f, str)
    }
    if b and k:
        kandidaten |= ticket_dateien(repo, b, k, [str(n) for n in tickets])
    dateien = sorted(kandidaten)
    ent_pfad, ent_zeilen = _entscheidungen_lesen(repo, spec, tickets)
    beleg_uebersicht, beleg_luecken = belege_pruefen(repo, spec, tickets)
    prompt_text = live_bereit_prompt(repo, spec, b, k, dateien, ent_pfad, ent_zeilen, beleg_uebersicht)
    teil = {"nr": LIVE_BEREIT_TEIL, "dateien": dateien, "prompt": prompt_text}
    ordner.mkdir(parents=True, exist_ok=True)
    antwort_pfad = ordner / f"teil-{LIVE_BEREIT_TEIL}.json"
    antwort_pfad.unlink(missing_ok=True)
    lauf = {
        "start": datetime.now().astimezone().isoformat(timespec="seconds"),
        "spec": spec,
        "teil": LIVE_BEREIT_TEIL,
        "basis": b,
        "kopf": k,
        "teil_details": [{"nr": LIVE_BEREIT_TEIL, "prompt": prompt_text}],
    }
    sperre.write_text(json.dumps(lauf, ensure_ascii=False, indent=2), encoding="utf-8")
    ausgabe = {
        "spec": spec,
        "teil": LIVE_BEREIT_TEIL,
        "basis": b,
        "kopf": k,
        "befunde_ordner": str(ordner),
        "antwort_datei": str(antwort_pfad),
        "teile": [teil],
        "vorpruefung": {
            "entscheidungen": ent_zeilen,
            "belege_luecken": beleg_luecken,
        },
    }
    print(json.dumps(ausgabe, ensure_ascii=False, indent=2))
    return 0


def _ticket_int(wert: Any) -> int | None:
    if isinstance(wert, bool):
        return None
    if isinstance(wert, int):
        return wert
    text = str(wert or "").strip().lstrip("#")
    return int(text) if text.isdigit() else None


def _lies_live_bereit_antwort(pfad: Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Liest und prüft ``teil-live_bereit.json``; fehlende Frage oder leerer Beleg zählt als Lücke."""
    try:
        roh = json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError) as fehler:
        raise Fehler(f"Antwort {pfad} nicht lesbar: {fehler}") from fehler
    if not isinstance(roh, dict):
        raise Fehler(f"Antwort {pfad}: JSON-Objekt erwartet")
    fragen_roh = roh.get("fragen")
    if not isinstance(fragen_roh, dict):
        raise Fehler(f"Antwort {pfad}: Feld 'fragen' fehlt oder ist kein Objekt")
    fragen: dict[str, dict[str, Any]] = {}
    luecken: list[dict[str, Any]] = []
    for schluessel, _text in LIVE_BEREIT_FRAGEN:
        eintrag = fragen_roh.get(schluessel)
        if not isinstance(eintrag, dict):
            fragen[schluessel] = {"ok": False, "beleg": "Antwort fehlt"}
            luecken.append(
                {
                    "frage": schluessel,
                    "ticket": None,
                    "titel": f"Antwort zu Frage „{schluessel}“ fehlt",
                    "grund": "Prüf-Antwort unvollständig",
                }
            )
            continue
        ok = bool(eintrag.get("ok"))
        beleg = str(eintrag.get("beleg") or "").strip()
        if not beleg:
            ok = False
            beleg = "Beleg fehlt"
            luecken.append(
                {
                    "frage": schluessel,
                    "ticket": None,
                    "titel": f"Beleg zu Frage „{schluessel}“ fehlt",
                    "grund": "Jede Frage braucht einen konkreten Beleg",
                }
            )
        norm: dict[str, Any] = {"ok": ok, "beleg": beleg}
        if schluessel == "live_daten":
            norm["aendert_live_daten"] = bool(eintrag.get("aendert_live_daten"))
        fragen[schluessel] = norm
    for eintrag in roh.get("luecken") or []:
        if not isinstance(eintrag, dict):
            continue
        frage = str(eintrag.get("frage") or "").strip()
        if frage not in {k for k, _ in LIVE_BEREIT_FRAGEN}:
            frage = "entscheidungen"
        titel = str(eintrag.get("titel") or "").strip() or f"Lücke in {frage}"
        grund = str(eintrag.get("grund") or "").strip() or titel
        luecken.append(
            {
                "frage": frage,
                "ticket": _ticket_int(eintrag.get("ticket")),
                "titel": titel,
                "grund": grund,
            }
        )
    for schluessel, _text in LIVE_BEREIT_FRAGEN:
        if not fragen[schluessel]["ok"] and not any(l["frage"] == schluessel for l in luecken):
            luecken.append(
                {
                    "frage": schluessel,
                    "ticket": None,
                    "titel": f"Lücke in Frage „{schluessel}“",
                    "grund": fragen[schluessel]["beleg"],
                }
            )
    return fragen, luecken


def _folge_tickets_anlegen(
    repo: Path, spec: int, luecken: list[dict[str, Any]], *, ohne_github: bool
) -> list[dict[str, Any]]:
    """Legt je Lücke genau ein Folge-Ticket an der Spec an (``befund.melde``, idempotent)."""
    slug = "" if ohne_github else gh.repo_aus_origin(repo)
    hat_gh = bool(slug and gh.gh_befehl() is not None)
    ergebnis_liste: list[dict[str, Any]] = []
    for luecke in luecken:
        eintrag = dict(luecke)
        ursprung = eintrag["ticket"] if isinstance(eintrag.get("ticket"), int) else spec
        text = f"Bereit für Live ({eintrag['frage']}): {eintrag['titel']} — {eintrag['grund']}"
        if hat_gh:
            erg = befund.melde(repo, slug, spec, ursprung, "gelb", text)
            zeilen_text = " | ".join(erg.zeilen)
            treffer = _FOLGE_NR.search(zeilen_text)
            eintrag["folge_ticket"] = int(treffer.group(1)) if treffer else None
            if not erg.ok:
                log.warning("Folge-Ticket für Lücke (%s) nicht vollständig angelegt: %s", eintrag["titel"], zeilen_text)
                eintrag["folge_hinweis"] = zeilen_text
        else:
            eintrag["folge_ticket"] = None
            eintrag["folge_hinweis"] = (
                f"ohne GitHub — von Hand: to_spawn.py befund --spec {spec} --ticket {ursprung} --stufe gelb"
            )
        ergebnis_liste.append(eintrag)
    return ergebnis_liste


def _frage_urteil(schluessel: str, daten: dict[str, Any]) -> str:
    if not daten.get("ok"):
        return "nein"
    if schluessel == "live_daten" and not daten.get("aendert_live_daten"):
        return "entfällt"
    return "ja"


def _live_bereit_marker_text(
    spec: int,
    lauf: dict[str, Any],
    fragen: dict[str, dict[str, Any]],
    luecken: list[dict[str, Any]],
) -> tuple[str, str]:
    """Baut Ergebniszeile + Marker-Markdown für ``docs/agents/live_bereit_<S>.md``."""
    basis = str(lauf.get("basis") or "?")[:7]
    kopf = str(lauf.get("kopf") or "?")[:7]
    if not luecken:
        ergebnis = "BEREIT — 3/3 Fragen belegt, 0 Lücken"
    else:
        nummern = [f"#{l['folge_ticket']}" for l in luecken if l.get("folge_ticket")]
        folge_text = ", ".join(nummern) if nummern else "offen"
        wort = "Lücke" if len(luecken) == 1 else "Lücken"
        label = "Folge-Ticket" if len(luecken) == 1 else "Folge-Tickets"
        ergebnis = f"NICHT BEREIT — {len(luecken)} {wort} ({label}: {folge_text})"
    zeilen = [
        f"# Bereit für Live? Spec #{spec}",
        "",
        f"Stand: {datetime.now().astimezone().isoformat(timespec='seconds')}",
        f"Basis..Kopf: `{basis}..{kopf}`",
        f"Ergebnis: {ergebnis}",
        "",
        "## Drei Fragen",
        "",
        "| # | Frage | Urteil | Beleg |",
        "|---|---|---|---|",
    ]
    for idx, (schluessel, vorlage) in enumerate(LIVE_BEREIT_FRAGEN, 1):
        frage_text = vorlage.format(spec=spec)
        urteil = _frage_urteil(schluessel, fragen[schluessel])
        beleg = _zelle(str(fragen[schluessel].get("beleg") or ""))
        zeilen.append(f"| {idx} | {_zelle(frage_text)} | {urteil} | {beleg} |")
    zeilen += ["", f"## Lücken ({len(luecken)})", ""]
    if not luecken:
        zeilen.append("Keine Lücken.")
    else:
        for luecke in luecken:
            ticket_tag = f" (#{luecke['ticket']})" if luecke.get("ticket") else ""
            if luecke.get("folge_ticket"):
                folge = f"Folge-Ticket: #{luecke['folge_ticket']}"
            else:
                folge = f"Folge-Ticket: {luecke.get('folge_hinweis') or 'offen'}"
            zeilen.append(f"- [{luecke['frage']}]{ticket_tag} {luecke['titel']} — {luecke['grund']} · {folge}")
    return ergebnis, "\n".join(zeilen) + "\n"


def _beleg_durch_pruefer_abgedeckt(
    beleg_luecke: dict[str, Any],
    uebersicht_map: dict[str, dict[str, Any]],
    fragen: dict[str, dict[str, Any]],
    pruefer_luecken: list[dict[str, Any]],
) -> bool:
    """Prüft, ob eine nicht-harte Vorprüfungs-Lücke durch ein ausdrückliches Prüfer-Urteil abgedeckt ist (#992).

    Echte fehlende Belege (keine Dateien), tatsächlich rote Belege (``status == "rot"``) und
    unabgedeckte rote Teil-Läufe (``verdeckt``) werden nie überstimmt.
    """
    if not fragen.get("abnahme_belege", {}).get("ok"):
        return False
    if any(luecke.get("frage") == "abnahme_belege" for luecke in pruefer_luecken):
        return False
    ticket = beleg_luecke.get("ticket")
    if ticket is None:
        return False
    info = uebersicht_map.get(str(ticket))
    if not info:
        return False
    dateien = info.get("dateien") or []
    if not dateien or info.get("status") == "rot" or info.get("verdeckt"):
        return False
    beleg_text = str(fragen.get("abnahme_belege", {}).get("beleg") or "")
    if re.search(rf"(?<!\d)#{re.escape(str(ticket))}(?!\d)", beleg_text):
        return True
    return any(datei in beleg_text or Path(datei).name in beleg_text for datei in dateien)


def live_bereit_sammeln(repo: Path, spec: int, *, ohne_github: bool = False) -> int:
    """Sammelt ``teil-live_bereit.json``, ergänzt Beleg-Check, legt Folge-Tickets an, schreibt Marker."""
    ordner = live_bereit_ordner(repo, spec)
    marker = live_bereit_marker_pfad(repo, spec)
    sperre = ordner / "lauf.json"
    antwort_pfad = ordner / f"teil-{LIVE_BEREIT_TEIL}.json"
    try:
        lauf = json.loads(sperre.read_text(encoding="utf-8"))
    except (OSError, ValueError) as fehler:
        log.warning("lauf.json fehlt/unlesbar (%s) — Basis/Kopf unbekannt", fehler)
        lauf = {}
    if not antwort_pfad.is_file():
        prompt_text = ""
        for d in lauf.get("teil_details") or []:
            if isinstance(d, dict) and d.get("nr") == LIVE_BEREIT_TEIL:
                prompt_text = str(d.get("prompt") or "")
                break
        meldung = (
            f"Teil {LIVE_BEREIT_TEIL} fehlt — Subagent für diesen Teil erneut starten, "
            "dann live-bereit sammeln erneut aufrufen."
        )
        if prompt_text:
            meldung += f"\nPrompt Teil {LIVE_BEREIT_TEIL}:\n{prompt_text}"
        print(meldung)
        return 3
    try:
        fragen, luecken = _lies_live_bereit_antwort(antwort_pfad)
        pruefer_luecken = list(luecken)
        uebersicht, beleg_luecken = belege_pruefen(repo, spec)
        uebersicht_map = {str(u["ticket"]): u for u in uebersicht}
        offene_folgen = [b for b in beleg_luecken if b.get("bestehende_folge")]
        neue_beleg_luecken: list[dict[str, Any]] = []
        for bl in beleg_luecken:
            if bl.get("bestehende_folge"):
                continue
            if _beleg_durch_pruefer_abgedeckt(bl, uebersicht_map, fragen, pruefer_luecken):
                log.info(
                    "Vorprüfung für Ticket #%s (offen) durch ausdrückliches Lese-Prüfer-Urteil abgedeckt.",
                    bl.get("ticket"),
                )
                continue
            neue_beleg_luecken.append(bl)
        for bl in neue_beleg_luecken:
            if not any(l["frage"] == "abnahme_belege" and l.get("ticket") == bl.get("ticket") for l in luecken):
                luecken.append(bl)
        gesehen: set[tuple[str, int | None, str]] = set()
        eindeutig: list[dict[str, Any]] = []
        for luecke in luecken:
            key = (luecke["frage"], luecke.get("ticket"), luecke["titel"].lower())
            if key not in gesehen:
                gesehen.add(key)
                eindeutig.append(luecke)
        mit_folgen = _folge_tickets_anlegen(repo, spec, eindeutig, ohne_github=ohne_github) if eindeutig else []
        abgedeckt = {l["folge_ticket"] for l in mit_folgen if l.get("folge_ticket")}
        unabgedeckt_folgen: list[dict[str, Any]] = []
        for bl in offene_folgen:
            if bl["bestehende_folge"] not in abgedeckt:
                eintrag = {k: v for k, v in bl.items() if k != "bestehende_folge"}
                eintrag["folge_ticket"] = bl["bestehende_folge"]
                unabgedeckt_folgen.append(eintrag)
        mit_folgen.extend(unabgedeckt_folgen)
        alle_beleg_luecken = [*neue_beleg_luecken, *unabgedeckt_folgen]
        if alle_beleg_luecken:
            fragen["abnahme_belege"]["ok"] = False
            fehlend_text = ", ".join(f"#{b['ticket']}" for b in alle_beleg_luecken if b.get("ticket"))
            if fehlend_text and fehlend_text not in fragen["abnahme_belege"]["beleg"]:
                fragen["abnahme_belege"]["beleg"] = (
                    f"{fragen['abnahme_belege']['beleg']} (Beleg-Prüfung rot/fehlend: {fehlend_text})"
                )
        ergebnis, text = _live_bereit_marker_text(spec, lauf, fragen, mit_folgen)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(text, encoding="utf-8")
        print(f"Bereit für Live?: {ergebnis} · Marker: {marker}")
        for eintrag in mit_folgen:
            ticket_tag = f" #{eintrag['ticket']}" if eintrag.get("ticket") else ""
            folge_tag = f" → Folge-Ticket #{eintrag['folge_ticket']}" if eintrag.get("folge_ticket") else ""
            print(f"- [{eintrag['frage']}]{ticket_tag} {eintrag['titel']}: {eintrag['grund']}{folge_tag}")
        return 0 if not mit_folgen else 2
    finally:
        sperre.unlink(missing_ok=True)


def live_bereit_pruefen(repo: Path, spec: int) -> LiveBereitStand:
    """Einzige Stelle der Prüfung von ``docs/agents/live_bereit_<S>.md`` (für ``abschluss_paket.py``)."""
    marker = live_bereit_marker_pfad(repo, spec)
    rel = _rel_pfad(repo, marker)
    if not marker.is_file():
        _, beleg_luecken = belege_pruefen(repo, spec)
        extra = [f"Lücke ({b['frage']}): {b['titel']} — {b['grund']}" for b in beleg_luecken]
        return LiveBereitStand(
            bereit=False,
            zeile=f"fehlt ({rel})",
            maengel=[
                (
                    f"Prüfung „Bereit für Live?“ fehlt ({rel}) — erst "
                    f"`thermo_lauf.py live-bereit plan {spec}` + Lese-Prüfer + "
                    f"`thermo_lauf.py live-bereit sammeln {spec}` ausführen."
                ),
                *extra,
            ],
            marker=rel,
        )
    try:
        text = marker.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as fehler:
        return LiveBereitStand(
            bereit=False,
            zeile=f"unlesbar ({rel})",
            maengel=[f"Marker {rel} nicht lesbar: {fehler}"],
            marker=rel,
        )
    treffer = _ERGEBNIS_ZEILE.search(text)
    if not treffer:
        return LiveBereitStand(
            bereit=False,
            zeile=f"ungültig ({rel})",
            maengel=[f"Marker {rel} enthält keine `Ergebnis:`-Zeile — Prüfung erneut ausführen."],
            marker=rel,
        )
    ergebnis = treffer.group(1).strip()
    if not ergebnis.startswith("BEREIT"):
        luecken_zeilen = [z.lstrip("- ").strip() for z in text.splitlines() if z.startswith("- [")]
        return LiveBereitStand(
            bereit=False,
            zeile=f"{ergebnis} ({rel})",
            maengel=[f"Bereit für Live? {ergebnis} ({rel})", *luecken_zeilen],
            marker=rel,
        )
    fragen_treffer = {m.group(1): (m.group(3).strip().lower(), m.group(4).strip()) for m in _FRAGE_ZEILE.finditer(text)}
    maengel: list[str] = []
    for nr in ("1", "2", "3"):
        if nr not in fragen_treffer:
            maengel.append(f"Marker {rel}: Frage {nr} fehlt in der Tabelle.")
            continue
        urteil, beleg = fragen_treffer[nr]
        if urteil == "nein" or not beleg:
            maengel.append(f"Marker {rel}: Frage {nr} nicht mit positivem Beleg beantwortet ({urteil}).")
    if maengel:
        return LiveBereitStand(bereit=False, zeile=f"unvollständig ({rel})", maengel=maengel, marker=rel)
    return LiveBereitStand(bereit=True, zeile=f"{ergebnis} ({rel})", maengel=[], marker=rel)


def main(argv: list[str] | None = None) -> int:
    for strom in (sys.stdout, sys.stderr):
        if hasattr(strom, "reconfigure"):
            strom.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(
        description="Thermo-Review und Prüfung „Bereit für Live?“ einer Spec planen und sammeln."
    )
    unter = parser.add_subparsers(dest="befehl", required=True)
    p_plan = unter.add_parser("plan")
    p_plan.add_argument("spec", type=int)
    p_plan.add_argument("--repo", default=".")
    p_plan.add_argument("--basis")
    p_plan.add_argument("--kopf", help="Standard: origin/<Hauptzweig>")
    p_sam = unter.add_parser("sammeln")
    p_sam.add_argument("spec", type=int)
    p_sam.add_argument("--repo", default=".")
    p_sam.add_argument("--ohne-github", action="store_true", help="ohne Wirkung seit E15 (kein Issue mehr)")
    p_lb = unter.add_parser("live-bereit", help="Prüfung „Bereit für Live?“ vor „bereit zur Abnahme“ (#369)")
    lb_unter = p_lb.add_subparsers(dest="lb_befehl", required=True)
    p_lb_plan = lb_unter.add_parser("plan")
    p_lb_plan.add_argument("spec", type=int)
    p_lb_plan.add_argument("--repo", default=".")
    p_lb_plan.add_argument("--basis")
    p_lb_plan.add_argument("--kopf", help="Standard: origin/<Hauptzweig>")
    p_lb_plan.add_argument("--neu", action="store_true", help="auch bei bestehendem Marker neu planen")
    p_lb_sam = lb_unter.add_parser("sammeln")
    p_lb_sam.add_argument("spec", type=int)
    p_lb_sam.add_argument("--repo", default=".")
    p_lb_sam.add_argument("--ohne-github", action="store_true", help="keine Folge-Tickets auf GitHub anlegen")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        if args.befehl == "plan":
            return plan(repo, args.spec, args.basis, args.kopf or f"origin/{gh.hauptzweig(repo)}")
        if args.befehl == "live-bereit":
            if args.lb_befehl == "plan":
                return live_bereit_plan(
                    repo,
                    args.spec,
                    args.basis,
                    args.kopf or f"origin/{gh.hauptzweig(repo)}",
                    neu=args.neu,
                )
            return live_bereit_sammeln(repo, args.spec, ohne_github=args.ohne_github)
        return sammeln(repo, args.spec)
    except Fehler as fehler:
        log.error("%s", fehler)
        return 1


if __name__ == "__main__":
    sys.exit(main())
