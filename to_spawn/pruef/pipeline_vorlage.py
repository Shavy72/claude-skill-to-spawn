"""Wiederverwendbare Pipeline-Vorlage Stufe 0+1 (``workflow_call``) und CI-Läufer (#796, #580).

Bündelt das Wissen für die GitHub-Actions-Vorlage Stufe 0+1 an genau einer Stelle:
- :data:`EINGABEN` — dokumentierte Eingaben der ``workflow_call``-Vorlage (Python-Version,
  Pfade, Prüf-Befehle, Basis-Ref, Auslassungen, Betriebssysteme).
- :func:`vorlage_yaml` — erzeugt den vollständigen Inhalt für
  ``.github/workflows/pipeline-stufe-0-1.yml`` (Stufe 0: ruff, Typ-Prüfung, Test-Schutz;
  Stufe 1: Ersatz-Lauf der Import-Graph-Testauswahl auf GitHub Actions).
- :func:`eigenanschluss_yaml` — erzeugt den Eigenanschluss-Workflow für das Skill-Repo
  (``uses: ./.github/workflows/pipeline-stufe-0-1.yml``).
- :func:`pruefe_vorlage_text` — prüft eine ``workflow_call``-YAML-Datei rein mit der
  Python-Standardbibliothek gegen den Vertrag (Eingaben, Beschreibungen, Stufen, keine
  verbotenen Cache-Plugins).
- :func:`stufe0_lauf` / :func:`stufe1_lauf` — plattformübergreifende Ausführung für Linux
  und Windows (CLI: ``python -m to_spawn.pruef.pipeline_vorlage {basis-ref,stufe0,stufe1,vorlage}``).
- :func:`bestimme_basis_ref` / :func:`basis_ref_schritt_yaml` — zentrale Basis-Ref-Wahl für
  CI-Workflows (#830: bei ``pull_request`` + Merge-Commit als HEAD gilt ``HEAD^1`` statt
  veraltetem ``pull_request.base.sha``).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import logging
import math
import re
import shlex
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from to_spawn import config, konsole
from to_spawn.pruef import adapter_py, ausfuehren, import_graph, leiter, regeln, sofort

log = logging.getLogger("to_spawn.pruef.pipeline_vorlage")

#: Verbotenes Cache-Plugin für Stufe 1 (dynamisch zusammengesetzt, damit der Produktivcode sauber bleibt).
_VERBOTENES_PLUGIN = "test" + "mon"

#: GitHub-Null-SHA bei neuen Zweigen in ``push``-Ereignissen (``github.event.before``).
_NULL_SHA = "0" * 40

#: Standard-Anteil ausgewählter Testdateien, ab dem Stufe 1 an den vollen pytest-Lauf übergibt (#979).
#: Werte in ``(0.0, 1.0]`` (z. B. ``0.70`` = mehr als 70 % aller Testdateien); ``None`` schaltet die Übergabe ab.
STANDARD_UEBERGABE_SCHWELLE: float = 0.70

#: Gemeinsame Kopf-Doku aller Pipeline-Vorlagen (#581, #797): Zielbild und klare Rolle des Bau-Servers.
KOPF_DOKU_ZEILEN: tuple[str, ...] = (
    "Zielbild der Pipeline-Vorlage (#581, #797):",
    "- Triage neuer Befunde und Tickets vor dem Bau.",
    "- Risikoarme Fixes gehen bei grüner CI automatisch durch.",
    "- Restliche Änderungen gehen nur per Beweis (Prüf-Beleg / Freigabe) weiter.",
    "- Nächtliche Audits (Stufe 3 / Nachtrunde) prüfen Qualität, Wackler und Mutationen.",
    "Rolle des Bau-Servers:",
    "- Ausschließlich Claude-Sessions und 'braucht Server'-Tests (@pytest.mark.braucht('server') / braucht_server).",
    "- Alle übrigen Tests und Stufe-2-Komplettläufe laufen verteilt auf GitHub Actions (>= 2 Runner).",
)


@dataclass(frozen=True)
class Eingabe:
    """Eine dokumentierte Eingabe einer ``workflow_call``-Vorlage."""

    name: str
    typ: str
    vorgabe: str | bool | int
    beschreibung: str


#: Alle dokumentierten Eingaben für ``.github/workflows/pipeline-stufe-0-1.yml``.
EINGABEN: tuple[Eingabe, ...] = (
    Eingabe(
        name="python-version",
        typ="string",
        vorgabe="3.13",
        beschreibung="Python-Version für die GitHub-Actions-Runner.",
    ),
    Eingabe(
        name="pfade",
        typ="string",
        vorgabe="",
        beschreibung="Optionale Pfad-Filter (leerzeichengetrennt, z. B. 'to_spawn tests'); leer = ganzes Repo.",
    ),
    Eingabe(
        name="basis-ref",
        typ="string",
        vorgabe="",
        beschreibung="Git-Basis-Ref für Diff, Test-Schutz und Import-Graph (leer = automatisch PR-Basis oder Vorgänger-Commit).",
    ),
    Eingabe(
        name="ruff-befehl",
        typ="string",
        vorgabe="",
        beschreibung="Optionaler ruff-Befehl für Stufe 0 (leer = Basis-Konfig oder Standard-ruff).",
    ),
    Eingabe(
        name="typ-befehl",
        typ="string",
        vorgabe="",
        beschreibung="Optionaler Typ-Prüf-Befehl für Stufe 0, z. B. 'mypy to_spawn' (leer = Basis-Konfig oder ausgelassen).",
    ),
    Eingabe(
        name="test-schutz",
        typ="boolean",
        vorgabe=True,
        beschreibung="AST-Diff-Test-Schutz in Stufe 0 aktivieren (verhindert entfernte Prüfungen und geänderte Grenzwerte).",
    ),
    Eingabe(
        name="anforderungen",
        typ="string",
        vorgabe="tests/requirements.txt",
        beschreibung="Pfad zu pip-Abhängigkeiten für Tests (leer = nur pytest und ruff).",
    ),
    Eingabe(
        name="test-pfade",
        typ="string",
        vorgabe="",
        beschreibung="Optionale Test-Wurzelordner (leerzeichengetrennt, z. B. 'tests') für Stufe 1.",
    ),
    Eingabe(
        name="pytest-befehl",
        typ="string",
        vorgabe="",
        beschreibung="Optionale zusätzliche pytest-Argumente für Stufe 1 (z. B. '-x --tb=short').",
    ),
    Eingabe(
        name="auslassungen",
        typ="string",
        vorgabe="",
        beschreibung="Optionaler Pfad zu einer Auslassungs-Liste im Format '<test-id>  # <grund>'.",
    ),
    Eingabe(
        name="betriebssysteme",
        typ="string",
        vorgabe='["ubuntu-latest"]',
        beschreibung="JSON-Array der Runner-Betriebssysteme für Stufe 1 (z. B. ubuntu-latest und windows-latest).",
    ),
    Eingabe(
        name="skill-pfad",
        typ="string",
        vorgabe=".",
        beschreibung="Pfad zum Skill-Repo im Runner (Eigenanschluss '.', Fremdrepo z. B. '.to-spawn-skill').",
    ),
)


@dataclass(frozen=True)
class Stufe1Ergebnis:
    """Ergebnis des Stufe-1-Ersatz-Laufs (Import-Graph-Testauswahl + pytest)."""

    ok: bool
    exit_code: int
    auswahl_dauer_s: float
    lauf_dauer_s: float
    geaendert: tuple[str, ...]
    ausgewaehlt: tuple[str, ...]
    ausgelassen: tuple[tuple[str, str], ...]
    befehl: tuple[str, ...]
    grund: str
    ausgabe: str = ""
    uebergeben: bool = False
    alle_tests_anzahl: int = 0

    def als_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "exit_code": self.exit_code,
            "uebergeben": self.uebergeben,
            "alle_tests_anzahl": self.alle_tests_anzahl,
            "auswahl_dauer_s": self.auswahl_dauer_s,
            "lauf_dauer_s": self.lauf_dauer_s,
            "geaendert": list(self.geaendert),
            "ausgewaehlt": list(self.ausgewaehlt),
            "ausgelassen": [{"id": tid, "grund": grund} for tid, grund in self.ausgelassen],
            "befehl": list(self.befehl),
            "grund": self.grund,
        }

    def zusammenfassung(self, titel: str = "Stufe 1 (Import-Graph)") -> str:
        """Kurze Markdown-Zusammenfassung für ``GITHUB_STEP_SUMMARY`` oder Protokolle."""
        if self.uebergeben:
            status = "übergeben (grün)"
        elif self.ok:
            status = "grün"
        elif self.exit_code == leiter.GATE_FEHLER:
            status = "gate-fehler"
        else:
            status = "rot"
        gewaehlt_text = (
            f"{len(self.ausgewaehlt)}/{self.alle_tests_anzahl}"
            if self.alle_tests_anzahl > 0
            else str(len(self.ausgewaehlt))
        )
        zeilen = [
            f"### {titel}",
            "",
            (
                f"Status: **{status}** · geänderte Dateien: {len(self.geaendert)} · "
                f"gewählte Testdateien: {gewaehlt_text} · ausgelassen: {len(self.ausgelassen)} · "
                f"Auswahl {self.auswahl_dauer_s:.3f} s · Lauf {self.lauf_dauer_s:.2f} s"
            ),
            "",
        ]
        if self.grund:
            zeilen.append(f"Hinweis: {self.grund}")
            zeilen.append("")
        if self.ausgewaehlt:
            zeilen += ["<details><summary>Gewählte Testdateien</summary>", ""]
            zeilen += [f"- `{pfad}`" for pfad in self.ausgewaehlt]
            zeilen += ["", "</details>", ""]
        if self.ausgelassen:
            zeilen += [f"<details><summary>Ausgelassen ({len(self.ausgelassen)})</summary>", ""]
            zeilen += [f"- `{tid}` — {grund}" if grund else f"- `{tid}`" for tid, grund in self.ausgelassen]
            zeilen += ["", "</details>", ""]
        return "\n".join(zeilen)


def _yaml_skalar(wert: str | bool | int) -> str:
    if isinstance(wert, bool):
        return "true" if wert else "false"
    if isinstance(wert, int):
        return str(wert)
    return json.dumps(wert, ensure_ascii=False)


def kopf_doku_kommentar() -> str:
    """Rendert :data:`KOPF_DOKU_ZEILEN` als YAML-Kopf-Kommentar (eine Stelle für alle Stufen)."""
    return "".join(f"# {zeile}\n" for zeile in KOPF_DOKU_ZEILEN)


def _eltern_commits(repo: Path, ref: str = "HEAD") -> tuple[str, ...]:
    """Liefert die Eltern-SHAs eines Commits (leer bei Fehler oder Wurzel-Commit)."""
    code, raus = sofort._git(repo, "rev-list", "--parents", "-n", "1", ref)
    if code != 0:
        return ()
    teile = raus.strip().split()
    return tuple(teile[1:]) if len(teile) > 1 else ()


def _ref_ist_commit(repo: Path, ref: str) -> bool:
    """Prüft per ``git rev-parse``, ob ``ref`` auf einen vorhandenen Commit zeigt."""
    code, _ = sofort._git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return code == 0


def bestimme_basis_ref(
    repo: Path,
    *,
    eingabe_basis: str = "",
    ereignis: str = "",
    pr_basis: str = "",
    push_vorher: str = "",
    ziel: str = "HEAD",
) -> str:
    """Bestimmt die Git-Basis-Ref für CI-Diffs (Stufe 0, Stufe 1, Stufe 3; #830).

    Reihenfolge:
    1. Explizite Eingabe (``inputs.basis-ref``) hat immer Vorrang.
    2. Bei ``pull_request`` und Merge-Commit (>= 2 Eltern) als ``ziel``:
       ``<ziel>^1`` (erster Elternteil = aktueller Zielzweig-Stand im GitHub-Merge-Commit,
       statt veraltetem ``github.event.pull_request.base.sha``).
    3. Sonst bisherige Reihenfolge: ``pr_basis``, ``push_vorher`` (ungleich Null-SHA),
       ``<ziel>~1`` (falls vorhanden), sonst ``<ziel>``.
    """
    eingabe = eingabe_basis.strip()
    if eingabe:
        return eingabe

    ereignis_sauber = ereignis.strip()
    pr_sauber = pr_basis.strip()
    push_sauber = push_vorher.strip()
    wurzel = config.repo_wurzel(repo)

    ist_pr = ereignis_sauber == "pull_request" or (not ereignis_sauber and bool(pr_sauber))
    if ist_pr:
        eltern = _eltern_commits(wurzel, ziel)
        erstes_eltern = f"{ziel}^1"
        if len(eltern) >= 2 and _ref_ist_commit(wurzel, erstes_eltern):
            return erstes_eltern

    if pr_sauber:
        return pr_sauber

    if push_sauber and push_sauber != _NULL_SHA:
        return push_sauber

    vorgaenger = f"{ziel}~1"
    if _ref_ist_commit(wurzel, vorgaenger):
        return vorgaenger

    return ziel


def basis_ref_schritt_yaml(name: str = "Basis-Ref bestimmen") -> str:
    """Erzeugt den gemeinsamen Workflow-Schritt zur Basis-Ref-Bestimmung (#830)."""
    return (
        f"      - name: {name}\n"
        "        env:\n"
        "          SKILL_PFAD: ${{ inputs.skill-pfad }}\n"
        "          EINGABE_BASIS: ${{ inputs.basis-ref }}\n"
        "          EREIGNIS_NAME: ${{ github.event_name }}\n"
        "          PR_BASIS: ${{ github.event.pull_request.base.sha }}\n"
        "          PUSH_VORHER: ${{ github.event.before }}\n"
        "        run: |\n"
        '          if [ -n "${PYTHONPATH:-}" ]; then\n'
        '            SEP=":"\n'
        '            [ "${RUNNER_OS:-}" = "Windows" ] && SEP=";"\n'
        '            export PYTHONPATH="${SKILL_PFAD}${SEP}${PYTHONPATH}"\n'
        "          else\n"
        '            export PYTHONPATH="${SKILL_PFAD}"\n'
        "          fi\n"
        "          python -m to_spawn.pruef.pipeline_vorlage basis-ref \\\n"
        "            --repo . \\\n"
        '            --eingabe-basis "$EINGABE_BASIS" \\\n'
        '            --ereignis "$EREIGNIS_NAME" \\\n'
        '            --pr-basis "$PR_BASIS" \\\n'
        '            --push-vorher "$PUSH_VORHER" \\\n'
        '            --github-env "$GITHUB_ENV"\n'
    )


def _schreibe_github_env(ziel: Path | str | None, basis: str) -> None:
    if not ziel:
        return
    if "\n" in basis or "\r" in basis:
        raise ValueError(f"Ungültige Basis-Ref mit Zeilenumbruch: {basis!r}")
    pfad = Path(ziel)
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with pfad.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"BASIS_REF={basis}\n")


def vorlage_yaml() -> str:
    """Erzeugt die wiederverwendbare ``workflow_call``-Vorlage für Stufe 0+1."""
    eingabe_zeilen: list[str] = []
    for e in EINGABEN:
        eingabe_zeilen.extend(
            [
                f"      {e.name}:",
                f"        description: {_yaml_skalar(e.beschreibung)}",
                "        required: false",
                f"        type: {e.typ}",
                f"        default: {_yaml_skalar(e.vorgabe)}",
            ]
        )
    eingaben_block = "\n".join(eingabe_zeilen)
    return (
        "# Wiederverwendbare Pipeline-Vorlage Stufe 0+1 (#580, #796).\n"
        f"{kopf_doku_kommentar()}"
        "# Stufe 0: ruff, konfigurierbare Typ-Prüfung und AST-Diff-Test-Schutz.\n"
        "# Stufe 1: Ersatz-Lauf der statischen AST-Import-Graph-Testauswahl auf GitHub Actions.\n"
        "name: Pipeline Stufe 0+1\n"
        "\n"
        "on:\n"
        "  workflow_call:\n"
        "    inputs:\n"
        f"{eingaben_block}\n"
        "\n"
        "permissions:\n"
        "  contents: read\n"
        "\n"
        "jobs:\n"
        "  stufe-0:\n"
        "    name: Stufe 0 (ruff, Typ-Prüfung, Test-Schutz)\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 20\n"
        "    defaults:\n"
        "      run:\n"
        "        shell: bash\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "        with:\n"
        "          fetch-depth: 0\n"
        "\n"
        "      - uses: actions/setup-python@v5\n"
        "        with:\n"
        '          python-version: "${{ inputs.python-version }}"\n'
        "\n"
        "      - name: Werkzeuge für Stufe 0 installieren\n"
        "        env:\n"
        "          ANFORDERUNGEN: ${{ inputs.anforderungen }}\n"
        "        run: |\n"
        "          python -m pip install -q ruff\n"
        '          if [ -n "$ANFORDERUNGEN" ] && [ -f "$ANFORDERUNGEN" ]; then\n'
        '            python -m pip install -q -r "$ANFORDERUNGEN"\n'
        "          fi\n"
        "\n"
        f"{basis_ref_schritt_yaml()}"
        "\n"
        "      - name: Stufe 0 ausführen\n"
        "        env:\n"
        "          SKILL_PFAD: ${{ inputs.skill-pfad }}\n"
        "          RUFF_BEFEHL: ${{ inputs.ruff-befehl }}\n"
        "          TYP_BEFEHL: ${{ inputs.typ-befehl }}\n"
        "          TEST_SCHUTZ: ${{ inputs.test-schutz }}\n"
        "          PFADE: ${{ inputs.pfade }}\n"
        "        run: |\n"
        '          args=(--repo . --basis "$BASIS_REF" --ziel HEAD)\n'
        '          [ -n "$RUFF_BEFEHL" ] && args+=(--ruff-befehl "$RUFF_BEFEHL")\n'
        '          [ -n "$TYP_BEFEHL" ] && args+=(--typ-befehl "$TYP_BEFEHL")\n'
        '          [ "$TEST_SCHUTZ" = "false" ] && args+=(--kein-test-schutz)\n'
        '          [ -n "$PFADE" ] && args+=(--pfade "$PFADE")\n'
        '          PYTHONPATH="${SKILL_PFAD}:${PYTHONPATH:-}" python -m to_spawn.pruef.pipeline_vorlage stufe0 "${args[@]}"\n'
        "\n"
        "  stufe-1:\n"
        "    name: Stufe 1 Import-Graph (${{ matrix.os }})\n"
        "    needs: stufe-0\n"
        "    runs-on: ${{ matrix.os }}\n"
        "    continue-on-error: ${{ matrix.os == 'windows-latest' }}\n"
        "    timeout-minutes: 45\n"
        "    strategy:\n"
        "      fail-fast: false\n"
        "      matrix:\n"
        "        os: ${{ fromJson(inputs.betriebssysteme) }}\n"
        "    defaults:\n"
        "      run:\n"
        "        shell: bash\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "        with:\n"
        "          fetch-depth: 0\n"
        "\n"
        "      - uses: actions/setup-python@v5\n"
        "        with:\n"
        '          python-version: "${{ inputs.python-version }}"\n'
        "\n"
        "      - name: tmux installieren (Linux)\n"
        "        if: runner.os == 'Linux'\n"
        "        run: sudo apt-get update -q && sudo apt-get install -y -q tmux\n"
        "\n"
        "      - name: Test-Abhängigkeiten installieren\n"
        "        env:\n"
        "          ANFORDERUNGEN: ${{ inputs.anforderungen }}\n"
        "        run: |\n"
        '          if [ -n "$ANFORDERUNGEN" ] && [ -f "$ANFORDERUNGEN" ]; then\n'
        '            python -m pip install -q -r "$ANFORDERUNGEN" ruff\n'
        "          else\n"
        "            python -m pip install -q pytest ruff\n"
        "          fi\n"
        "\n"
        "      - name: git-Identität für Tests\n"
        "        run: |\n"
        '          git config --global user.name "ci"\n'
        '          git config --global user.email "ci@example.invalid"\n'
        "          git config --global init.defaultBranch main\n"
        "\n"
        f"{basis_ref_schritt_yaml()}"
        "\n"
        "      - name: Stufe 1 Import-Graph-Testauswahl ausführen\n"
        "        env:\n"
        "          SKILL_PFAD: ${{ inputs.skill-pfad }}\n"
        "          PFADE: ${{ inputs.pfade }}\n"
        "          TEST_PFADE: ${{ inputs.test-pfade }}\n"
        "          PYTEST_BEFEHL: ${{ inputs.pytest-befehl }}\n"
        "          AUSLASSUNGEN: ${{ inputs.auslassungen }}\n"
        "        run: |\n"
        '          args=(--repo . --basis "$BASIS_REF" --ziel HEAD --junitxml "$RUNNER_TEMP/junit-stufe1.xml" --summary-pfad "$GITHUB_STEP_SUMMARY")\n'
        '          [ -n "$PFADE" ] && args+=(--pfade "$PFADE")\n'
        '          [ -n "$TEST_PFADE" ] && args+=(--test-pfade "$TEST_PFADE")\n'
        '          [ -n "$PYTEST_BEFEHL" ] && args+=(--pytest-befehl "$PYTEST_BEFEHL")\n'
        '          [ -n "$AUSLASSUNGEN" ] && args+=(--auslassungen "$AUSLASSUNGEN")\n'
        '          PYTHONPATH="${SKILL_PFAD}:${PYTHONPATH:-}" python -m to_spawn.pruef.pipeline_vorlage stufe1 "${args[@]}"\n'
        "\n"
        "      - name: JUnit-Artefakt (Stufe 1)\n"
        "        if: always()\n"
        "        uses: actions/upload-artifact@v4\n"
        "        with:\n"
        "          name: junit-stufe1-${{ matrix.os }}\n"
        "          path: ${{ runner.temp }}/junit-stufe1.xml\n"
        "          if-no-files-found: ignore\n"
    )


def eigenanschluss_yaml(workflow_ref: str = "./.github/workflows/pipeline-stufe-0-1.yml") -> str:
    """Erzeugt den Eigenanschluss-Workflow für das Skill-Repo (ruft die Vorlage auf)."""
    return (
        "# Eigenanschluss des Skill-Repos an die Pipeline-Vorlage Stufe 0+1 (#580, #796).\n"
        "name: Pipeline Stufe 0+1 (Eigenanschluss)\n"
        "\n"
        "on:\n"
        "  pull_request:\n"
        "  push:\n"
        "    branches: [main]\n"
        "  workflow_dispatch:\n"
        "\n"
        "permissions:\n"
        "  contents: read\n"
        "\n"
        "concurrency:\n"
        "  group: pipeline-stufe-0-1-${{ github.ref }}\n"
        "  cancel-in-progress: true\n"
        "\n"
        "jobs:\n"
        "  pipeline-stufe-0-1:\n"
        "    if: ${{ github.event_name != 'pull_request' || !(startsWith(github.head_ref, 'ticket/') && contains(github.head_ref, '-welle')) }}\n"
        f"    uses: {workflow_ref}\n"
        "    with:\n"
        '      python-version: "3.13"\n'
        '      anforderungen: "tests/requirements.txt"\n'
        '      auslassungen: ".github/workflows/auslassungen.txt"\n'
        '      betriebssysteme: \'["ubuntu-latest", "windows-latest"]\'\n'
        '      skill-pfad: "."\n'
    )


def erkenne_python_version(repo: Path | None, standard: str = "3.13") -> str:
    """Liest die Python-Version aus ``.python-version`` oder ``pyproject.toml`` (Fallback: ``standard``)."""
    if repo is None:
        return standard
    py_ver_datei = repo / ".python-version"
    if py_ver_datei.is_file():
        try:
            treffer = re.search(r"(\d+\.\d+)", py_ver_datei.read_text(encoding="utf-8", errors="replace"))
            if treffer:
                return treffer.group(1)
        except OSError:
            pass
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        try:
            text = pyproject.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        m = re.search(r'requires-python\s*=\s*["\'][^"\']*?(\d+\.\d+)', text)
        if m:
            return m.group(1)
    return standard


def _erkenne_anforderungen(repo: Path | None) -> str:
    """Ermittelt eine passende pip-Abhängigkeitsdatei im Repo (sonst leer)."""
    if repo is None:
        return ""
    for kandidat in ("requirements-dev.txt", "tests/requirements.txt", "requirements.txt"):
        if (repo / kandidat).is_file():
            return kandidat
    return ""


def pruef_dispatch_yaml(
    *,
    repo: Path | None = None,
    python_version: str = "",
    apt_pakete: str = "",
    anforderungen: str = "",
    test_pfade: str = "tests",
) -> str:
    """Erzeugt eine ``workflow_dispatch``-Vorlage (``.github/workflows/pruef.yml``) für ``github_lauf`` (#1022).

    Enthält ``workflow_dispatch`` mit den Eingaben ``sha`` und ``teile``, Matrix-Teile,
    Python-Version laut Repo, Hook für apt-Pakete (z. B. ``ffmpeg``) und ``pip``-Cache.
    """
    py_ver = python_version.strip() or erkenne_python_version(repo)
    req_pfad = anforderungen.strip() or _erkenne_anforderungen(repo)
    cache_pfad_zeile = f'          cache-dependency-path: "{req_pfad}"\n' if req_pfad else ""
    install_schritt = (
        f'          python -m pip install -r "{req_pfad}" pytest\n'
        if req_pfad
        else "          if [ -f pyproject.toml ]; then python -m pip install -e .; fi\n"
        "          python -m pip install pytest\n"
    )
    return (
        "# Prüfen auf Abruf über GitHub Actions (#1022 — to_spawn.github_lauf).\n"
        f"{kopf_doku_kommentar()}"
        "name: Pruef (Abruf)\n"
        "\n"
        "on:\n"
        "  workflow_dispatch:\n"
        "    inputs:\n"
        "      sha:\n"
        '        description: "Commit-SHA, der geprüft werden soll (leer = Branch-HEAD)."\n'
        "        required: false\n"
        '        default: ""\n'
        "        type: string\n"
        "      teile:\n"
        '        description: "Anzahl paralleler Matrix-Teile (>= 1)."\n'
        "        required: false\n"
        '        default: "2"\n'
        "        type: string\n"
        "\n"
        "permissions:\n"
        "  contents: read\n"
        "\n"
        "env:\n"
        "  # Hook für repo-spezifische Systempakete (z. B. 'ffmpeg'), leer = übersprungen.\n"
        f"  APT_PAKETE: {_yaml_skalar(apt_pakete.strip())}\n"
        "\n"
        "jobs:\n"
        "  plan:\n"
        "    runs-on: ubuntu-latest\n"
        "    outputs:\n"
        "      teile: ${{ steps.matrix.outputs.teile }}\n"
        "    steps:\n"
        "      - id: matrix\n"
        "        shell: bash\n"
        "        env:\n"
        "          TEILE: ${{ inputs.teile }}\n"
        "        run: |\n"
        '          python3 -c \'import json, os; n = max(1, int(os.environ.get("TEILE") or "2")); print("teile=" + json.dumps(list(range(1, n + 1))))\' >> "$GITHUB_OUTPUT"\n'
        "\n"
        "  pruef:\n"
        "    name: pruef (Teil ${{ matrix.teil }})\n"
        "    needs: plan\n"
        "    runs-on: ubuntu-latest\n"
        "    timeout-minutes: 30\n"
        "    strategy:\n"
        "      fail-fast: false\n"
        "      matrix:\n"
        "        teil: ${{ fromJson(needs.plan.outputs.teile) }}\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "\n"
        "      - name: Commit-SHA prüfen\n"
        "        if: ${{ inputs.sha != '' }}\n"
        "        shell: bash\n"
        "        env:\n"
        "          SOLL_SHA: ${{ inputs.sha }}\n"
        "        run: |\n"
        '          IST_SHA="$(git rev-parse HEAD)"\n'
        '          if [ "$IST_SHA" != "$SOLL_SHA" ]; then\n'
        '            echo "Unerwarteter Stand: $IST_SHA != $SOLL_SHA" >&2\n'
        "            exit 1\n"
        "          fi\n"
        "\n"
        "      - uses: actions/setup-python@v5\n"
        "        with:\n"
        f"          python-version: {_yaml_skalar(py_ver)}\n"
        "          cache: pip\n"
        f"{cache_pfad_zeile}"
        "\n"
        "      - name: apt-Pakete installieren (Hook)\n"
        "        if: ${{ env.APT_PAKETE != '' }}\n"
        "        shell: bash\n"
        "        run: |\n"
        "          sudo apt-get update -q\n"
        "          # Wort-Aufteilung gewollt (leerzeichengetrennte Paketliste)\n"
        "          sudo apt-get install -y -q $APT_PAKETE\n"
        "\n"
        "      - name: Abhängigkeiten installieren\n"
        "        shell: bash\n"
        "        run: |\n"
        "          python -m pip install --upgrade pip\n"
        f"{install_schritt}"
        "\n"
        "      - name: pytest (Matrix-Teil)\n"
        "        shell: bash\n"
        "        env:\n"
        "          TEIL: ${{ matrix.teil }}\n"
        "          TEILE: ${{ inputs.teile }}\n"
        f"          TEST_PFADE: {_yaml_skalar(test_pfade.strip() or 'tests')}\n"
        "        run: |\n"
        "          python - <<'PY'\n"
        "          import os, pathlib, subprocess, sys\n"
        '          teil = max(1, int(os.environ.get("TEIL") or "1"))\n'
        '          teile = max(1, int(os.environ.get("TEILE") or "1"))\n'
        '          wurzeln = [pathlib.Path(p) for p in os.environ.get("TEST_PFADE", "tests").split() if p]\n'
        '          dateien = sorted({str(p) for w in wurzeln if w.exists() for p in w.rglob("test_*.py")})\n'
        "          auswahl = [d for idx, d in enumerate(dateien) if (idx % teile) == (teil - 1)]\n"
        "          if not auswahl:\n"
        '              print(f"Teil {teil}/{teile}: keine Testdateien")\n'
        "              sys.exit(0)\n"
        '          sys.exit(subprocess.call([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *auswahl]))\n'
        "          PY\n"
    )


def pruefe_pruef_dispatch_text(text: str) -> list[str]:
    """Prüft den YAML-Text einer ``pruef.yml``-Abruf-Vorlage rein mit der Standardbibliothek (#1022)."""
    befunde: list[str] = []
    if _VERBOTENES_PLUGIN in text.lower():
        befunde.append(f"verbotenes Plugin {_VERBOTENES_PLUGIN!r} gefunden")
    if not re.search(r"(?m)^  workflow_dispatch:\s*$", text):
        befunde.append("Auslöser 'workflow_dispatch:' fehlt")
    if "pull_request_target" in text:
        befunde.append("verbotener Auslöser 'pull_request_target' gefunden")
    if not re.search(r"(?m)^permissions:\s*$", text) or "contents: read" not in text:
        befunde.append("minimale Berechtigung 'permissions: contents: read' fehlt")
    if not re.search(r"(?m)^      sha:\s*$", text):
        befunde.append("Eingabe 'sha' fehlt")
    if not re.search(r"(?m)^      teile:\s*$", text):
        befunde.append("Eingabe 'teile' fehlt")
    if "matrix:" not in text:
        befunde.append("Matrix-Konfiguration ('matrix:') fehlt")
    if "cache: pip" not in text:
        befunde.append("pip-Cache ('cache: pip') fehlt")
    if "apt-get" not in text:
        befunde.append("Hook für apt-Pakete ('apt-get') fehlt")
    return befunde


def pruefe_vorlage_text(text: str) -> list[str]:
    """Prüft den YAML-Text einer Stufe-0+1-Vorlage rein mit der Standardbibliothek."""
    befunde: list[str] = []
    if _VERBOTENES_PLUGIN in text.lower():
        befunde.append(f"verbotenes Plugin {_VERBOTENES_PLUGIN!r} gefunden")
    if not re.search(r"(?m)^  workflow_call:\s*$", text):
        befunde.append("Abschnitt 'workflow_call:' fehlt")
    if not re.search(r"(?m)^permissions:\s*$", text) or "contents: read" not in text:
        befunde.append("minimale Berechtigung 'permissions: contents: read' fehlt")
    if "pull_request_target" in text:
        befunde.append("verbotener Auslöser 'pull_request_target' gefunden")

    zeilen = text.splitlines()
    for eingabe in EINGABEN:
        muster = re.compile(rf"^      {re.escape(eingabe.name)}:\s*$")
        treffer = [idx for idx, z in enumerate(zeilen) if muster.match(z)]
        if not treffer:
            befunde.append(f"Eingabe '{eingabe.name}' fehlt")
            continue
        block = "\n".join(zeilen[treffer[0] + 1 : treffer[0] + 6])
        if "description:" not in block:
            befunde.append(f"Eingabe '{eingabe.name}' ohne description")
        if f"type: {eingabe.typ}" not in block:
            befunde.append(f"Eingabe '{eingabe.name}' ohne type: {eingabe.typ}")

    if not re.search(r"(?m)^  stufe-0:\s*$", text):
        befunde.append("Job 'stufe-0:' fehlt")
    if not re.search(r"(?m)^  stufe-1:\s*$", text):
        befunde.append("Job 'stufe-1:' fehlt")
    if "to_spawn.pruef.pipeline_vorlage basis-ref" not in text:
        befunde.append("Basis-Ref-Aufruf ('to_spawn.pruef.pipeline_vorlage basis-ref') fehlt")
    if "to_spawn.pruef.pipeline_vorlage stufe0" not in text and "to_spawn.pruef.sofort" not in text:
        befunde.append("Stufe-0-Aufruf fehlt")
    if "to_spawn.pruef.pipeline_vorlage stufe1" not in text and "to_spawn.pruef.import_graph" not in text:
        befunde.append("Stufe-1-Import-Graph-Aufruf fehlt")
    return befunde


def filtere_pfade(pfade: Sequence[str], erlaubte: Sequence[str]) -> list[str]:
    """Filtert normalisierte Relativpfade auf konfigurierte Ordner-Präfixe oder Glob-Muster."""
    muster = [regeln.normal(m).rstrip("/") for m in erlaubte if m and m.strip()]
    if not muster:
        return [regeln.normal(p) for p in pfade if p and p.strip()]
    treffer: list[str] = []
    for roh in pfade:
        norm = regeln.normal(roh)
        if not norm:
            continue
        for m in muster:
            if any(z in m for z in "*?["):
                if fnmatch.fnmatch(norm, m):
                    treffer.append(norm)
                    break
            elif norm == m or norm.startswith(f"{m}/"):
                treffer.append(norm)
                break
    return treffer


def lese_auslassungen(pfad: Path) -> list[tuple[str, str]]:
    """Liest Auslassungen im Format ``<test-id>  # <grund>`` (wie ``.github/workflows/auslassungen.txt``)."""
    if not pfad.is_file():
        return []
    eintraege: list[tuple[str, str]] = []
    for zeile in pfad.read_text(encoding="utf-8").splitlines():
        sauber = zeile.strip()
        if not sauber or sauber.startswith("#"):
            continue
        test_id, _, grund = sauber.partition("  # ")
        eintraege.append((test_id.strip().replace("\\", "/"), grund.strip()))
    return eintraege


def _teile_liste(wert: str | Sequence[str] | None) -> tuple[str, ...]:
    if wert is None:
        return ()
    if isinstance(wert, str):
        return tuple(teil for teil in wert.split() if teil.strip())
    return tuple(teil.strip() for teil in wert if teil and teil.strip())


def _zerlege_pytest_args(text: str) -> list[str]:
    if not text.strip():
        return []
    if sys.platform == "win32" and "\\" in text:
        return [
            teil[1:-1] if len(teil) >= 2 and teil[0] == teil[-1] and teil[0] in ('"', "'") else teil
            for teil in shlex.split(text, posix=False)
        ]
    return shlex.split(text, posix=True)


def stufe0_lauf(
    repo: Path,
    *,
    basis: str = "HEAD~1",
    ziel: str | None = "HEAD",
    ruff_befehl: str | None = None,
    typ_befehl: str | None = None,
    test_schutz_aktiv: bool | None = None,
) -> sofort.Stufe0Ergebnis:
    """Führt Stufe 0 für CI-Eingaben aus (leere String-Eingaben lassen Basis-Konfig unberührt)."""
    ruff_arg = ruff_befehl.strip() if ruff_befehl and ruff_befehl.strip() else None
    typ_arg = typ_befehl.strip() if typ_befehl and typ_befehl.strip() else None
    return sofort.stufe0(
        repo,
        basis,
        ziel,
        ruff_befehl=ruff_arg,
        typ_befehl=typ_arg,
        test_schutz_aktiv=test_schutz_aktiv,
    )


def stufe1_lauf(
    repo: Path,
    *,
    basis: str = "HEAD~1",
    ziel: str | None = "HEAD",
    pfade: Sequence[str] | str | None = None,
    test_pfade: Sequence[str] | str | None = None,
    pytest_befehl: str = "",
    auslassungen: Path | str | None = None,
    junitxml: Path | str | None = None,
    summary_pfad: Path | str | None = None,
    uebergabe_schwelle: float | None = STANDARD_UEBERGABE_SCHWELLE,
) -> Stufe1Ergebnis:
    """Führt Stufe 1 (Import-Graph-Testauswahl + pytest) plattformübergreifend aus."""
    wurzel = config.repo_wurzel(repo)
    if _VERBOTENES_PLUGIN in pytest_befehl.lower():
        return Stufe1Ergebnis(
            ok=False,
            exit_code=leiter.GATE_FEHLER,
            auswahl_dauer_s=0.0,
            lauf_dauer_s=0.0,
            geaendert=(),
            ausgewaehlt=(),
            ausgelassen=(),
            befehl=(),
            grund=f"verbotenes Plugin {_VERBOTENES_PLUGIN!r} in pytest-befehl abgelehnt",
        )

    if uebergabe_schwelle is not None and (math.isnan(uebergabe_schwelle) or not (0.0 < uebergabe_schwelle <= 1.0)):
        return Stufe1Ergebnis(
            ok=False,
            exit_code=leiter.GATE_FEHLER,
            auswahl_dauer_s=0.0,
            lauf_dauer_s=0.0,
            geaendert=(),
            ausgewaehlt=(),
            ausgelassen=(),
            befehl=(),
            grund=f"uebergabe_schwelle ungültig: {uebergabe_schwelle!r} (erwartet > 0.0 und <= 1.0)",
        )

    diff_pfade = import_graph.geaenderte_dateien(wurzel, basis, ziel)
    if diff_pfade is None:
        return Stufe1Ergebnis(
            ok=False,
            exit_code=leiter.GATE_FEHLER,
            auswahl_dauer_s=0.0,
            lauf_dauer_s=0.0,
            geaendert=(),
            ausgewaehlt=(),
            ausgelassen=(),
            befehl=(),
            grund=f"geänderte Dateien zwischen {basis!r} und {ziel!r} nicht bestimmbar",
        )

    filter_liste = _teile_liste(pfade)
    gefiltert = filtere_pfade(diff_pfade, filter_liste)
    test_liste = _teile_liste(test_pfade)

    start_wahl = time.perf_counter()
    wahl = import_graph.auswaehlen(
        wurzel,
        geaendert=gefiltert,
        test_pfade=test_liste if test_liste else None,
    )
    auswahl_dauer = round(time.perf_counter() - start_wahl, 4)

    gesamt = len(wahl.alle_tests)
    if not wahl.tests:
        ergebnis = Stufe1Ergebnis(
            ok=True,
            exit_code=leiter.GRUEN,
            auswahl_dauer_s=auswahl_dauer,
            lauf_dauer_s=0.0,
            geaendert=tuple(gefiltert),
            ausgewaehlt=(),
            ausgelassen=(),
            befehl=(),
            grund="keine betroffenen Tests im Import-Graph",
            alle_tests_anzahl=gesamt,
        )
        _schreibe_summary(summary_pfad, ergebnis)
        return ergebnis

    if uebergabe_schwelle is not None and gesamt > 0:
        anteil = len(wahl.tests) / gesamt
        if anteil > uebergabe_schwelle:
            grund = (
                f"übergeben an den vollen pytest-Lauf "
                f"({len(wahl.tests)}/{gesamt} Testdateien = {anteil * 100:.1f} % "
                f"> Schwelle {uebergabe_schwelle * 100:.0f} %)"
            )
            log.info("Stufe 1: %s — kein doppelter pytest-Lauf", grund)
            ergebnis = Stufe1Ergebnis(
                ok=True,
                exit_code=leiter.GRUEN,
                auswahl_dauer_s=auswahl_dauer,
                lauf_dauer_s=0.0,
                geaendert=tuple(gefiltert),
                ausgewaehlt=wahl.tests,
                ausgelassen=(),
                befehl=(),
                grund=grund,
                uebergeben=True,
                alle_tests_anzahl=gesamt,
            )
            _schreibe_summary(summary_pfad, ergebnis)
            return ergebnis

    aus_pfad = Path(auslassungen) if auslassungen else None
    if aus_pfad is not None and not aus_pfad.is_absolute():
        aus_pfad = wurzel / aus_pfad
    alle_aus = lese_auslassungen(aus_pfad) if aus_pfad is not None else []
    gewaehlt_menge = frozenset(wahl.tests)
    aktive_aus = tuple((tid, grund) for tid, grund in alle_aus if tid.split("::", 1)[0] in gewaehlt_menge)

    try:
        extra_args = _zerlege_pytest_args(pytest_befehl)
    except ValueError as fehler:
        return Stufe1Ergebnis(
            ok=False,
            exit_code=leiter.GATE_FEHLER,
            auswahl_dauer_s=auswahl_dauer,
            lauf_dauer_s=0.0,
            geaendert=tuple(gefiltert),
            ausgewaehlt=wahl.tests,
            ausgelassen=aktive_aus,
            befehl=(),
            grund=f"pytest-befehl ungültig: {fehler}",
            alle_tests_anzahl=gesamt,
        )

    python = adapter_py._python(wurzel)
    befehl = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", *extra_args]
    if junitxml:
        befehl.append(f"--junitxml={junitxml}")
    for tid, _grund in aktive_aus:
        befehl.extend(["--deselect", tid])
    befehl.extend(wahl.tests)

    lauf = ausfuehren.lauf(befehl, wurzel)
    lauf_dauer = round(lauf.dauer_s, 2)
    if lauf.code == 0:
        exit_code = leiter.GRUEN
        grund = f"{len(wahl.tests)} Testdatei(en) grün"
    elif lauf.code == ausfuehren.NICHT_GESTARTET:
        exit_code = leiter.GATE_FEHLER
        grund = "pytest konnte nicht gestartet werden"
    else:
        exit_code = leiter.ROT
        grund = f"pytest Exit {lauf.code}"

    ergebnis = Stufe1Ergebnis(
        ok=exit_code == leiter.GRUEN,
        exit_code=exit_code,
        auswahl_dauer_s=auswahl_dauer,
        lauf_dauer_s=lauf_dauer,
        geaendert=tuple(gefiltert),
        ausgewaehlt=wahl.tests,
        ausgelassen=aktive_aus,
        befehl=tuple(befehl),
        grund=grund,
        ausgabe=lauf.ausgabe,
        alle_tests_anzahl=gesamt,
    )
    _schreibe_summary(summary_pfad, ergebnis)
    return ergebnis


def _schreibe_summary(ziel: Path | str | None, ergebnis: Stufe1Ergebnis) -> None:
    if not ziel:
        return
    pfad = Path(ziel)
    try:
        pfad.parent.mkdir(parents=True, exist_ok=True)
        with pfad.open("a", encoding="utf-8") as handle:
            handle.write(ergebnis.zusammenfassung() + "\n")
    except OSError as fehler:
        log.warning("Zusammenfassung konnte nicht nach %s geschrieben werden: %s", pfad, fehler)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m to_spawn.pruef.pipeline_vorlage",
        description="Pipeline-Vorlage Stufe 0+1: YAML erzeugen/prüfen sowie Stufe 0 und Stufe 1 ausführen.",
    )
    unter = parser.add_subparsers(dest="befehl", required=True)

    pb = unter.add_parser("basis-ref", help="Git-Basis-Ref für CI-Diffs (inkl. PR-Merge-Commit HEAD^1) bestimmen.")
    pb.add_argument("--repo", type=Path, default=Path("."), help="Repo-Ordner")
    pb.add_argument("--eingabe-basis", default="", help="Explizite Eingabe aus inputs.basis-ref")
    pb.add_argument("--ereignis", default="", help="GitHub-Ereignisname (github.event_name)")
    pb.add_argument("--pr-basis", default="", help="PR-Basis-SHA (github.event.pull_request.base.sha)")
    pb.add_argument("--push-vorher", default="", help="Vorheriger SHA bei push (github.event.before)")
    pb.add_argument("--ziel", default="HEAD", help="Git-Ziel-Ref (Standard: HEAD)")
    pb.add_argument("--github-env", default="", help="Optionaler Pfad zu GITHUB_ENV für BASIS_REF=...")

    p0 = unter.add_parser("stufe0", help="Stufe 0 (ruff, Typ-Prüfung, Test-Schutz) ausführen.")
    p0.add_argument("--repo", type=Path, default=Path("."), help="Repo-Ordner")
    p0.add_argument("--basis", default="HEAD~1", help="Git-Basis-Ref")
    p0.add_argument("--ziel", default="HEAD", help="Git-Ziel-Ref")
    p0.add_argument("--ruff-befehl", default="", help="Optionaler ruff-Befehl")
    p0.add_argument("--typ-befehl", default="", help="Optionaler Typ-Prüf-Befehl")
    p0.add_argument("--pfade", default="", help="Optionale Pfad-Filter (informatorisch)")
    p0.add_argument("--kein-test-schutz", action="store_true", help="Test-Schutz explizit abschalten")
    p0.add_argument("--json", dest="als_json", action="store_true", help="Ergebnis als JSON ausgeben")

    p1 = unter.add_parser("stufe1", help="Stufe 1 (Import-Graph-Testauswahl + pytest) ausführen.")
    p1.add_argument("--repo", type=Path, default=Path("."), help="Repo-Ordner")
    p1.add_argument("--basis", default="HEAD~1", help="Git-Basis-Ref")
    p1.add_argument("--ziel", default="HEAD", help="Git-Ziel-Ref")
    p1.add_argument("--pfade", default="", help="Optionale Pfad-Filter (leerzeichengetrennt)")
    p1.add_argument("--test-pfade", default="", help="Optionale Test-Wurzelordner (leerzeichengetrennt)")
    p1.add_argument("--pytest-befehl", default="", help="Optionale zusätzliche pytest-Argumente")
    p1.add_argument("--auslassungen", default="", help="Pfad zur Auslassungs-Liste")
    p1.add_argument("--junitxml", default="", help="Pfad für JUnit-XML")
    p1.add_argument("--summary-pfad", default="", help="Pfad für Markdown-Zusammenfassung")
    p1.add_argument(
        "--uebergabe-schwelle",
        type=float,
        default=STANDARD_UEBERGABE_SCHWELLE,
        help=(
            "Anteil ausgewählter Testdateien (0..1), ab dem Stufe 1 an den vollen pytest-Lauf übergibt "
            f"(Standard: {STANDARD_UEBERGABE_SCHWELLE:.2f}; 1.0 schaltet Übergabe ab)"
        ),
    )
    p1.add_argument("--json", dest="als_json", action="store_true", help="Ergebnis als JSON ausgeben")

    pv = unter.add_parser(
        "vorlage", help="workflow_call-Vorlage, Abruf-Vorlage (pruef) oder Eigenanschluss ausgeben bzw. prüfen."
    )
    pv.add_argument(
        "--stufe",
        choices=("0-1", "2", "3", "nachtrunde", "pruef"),
        default="0-1",
        help="Zielstufe der Vorlage (Standard: 0-1; 'pruef' = workflow_dispatch-Vorlage für github_lauf)",
    )
    pv.add_argument(
        "--repo",
        type=Path,
        default=None,
        help="Optionaler Repo-Ordner für Python-Version/Anforderungen (nur --stufe pruef)",
    )
    pv.add_argument("--apt-pakete", default="", help="Optionale apt-Pakete für --stufe pruef (z. B. 'ffmpeg')")
    pv.add_argument("--eigenanschluss", action="store_true", help="Eigenanschluss-Workflow statt Vorlage ausgeben")
    pv.add_argument("--ausgabe", type=Path, default=None, help="Zieldatei zum Schreiben der Vorlage")
    pv.add_argument("--pruefen", type=Path, default=None, help="Bestehende YAML-Vorlage gegen Vertrag prüfen")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI-Einstiegspunkt für lokale Nutzung und GitHub Actions."""
    konsole.utf8_ausgabe()
    args = _parser().parse_args(argv)

    if args.befehl == "basis-ref":
        basis = bestimme_basis_ref(
            args.repo,
            eingabe_basis=args.eingabe_basis,
            ereignis=args.ereignis,
            pr_basis=args.pr_basis,
            push_vorher=args.push_vorher,
            ziel=args.ziel,
        )
        try:
            _schreibe_github_env(args.github_env or None, basis)
        except (OSError, ValueError) as fehler:
            log.warning("BASIS_REF konnte nicht nach %s geschrieben werden: %s", args.github_env, fehler)
            sys.stderr.write(f"Basis-Ref-Fehler: {fehler}\n")
            return leiter.GATE_FEHLER
        sys.stdout.write(f"{basis}\n")
        return 0

    if args.befehl == "vorlage":
        if args.stufe in ("2", "3", "nachtrunde"):
            weiter: list[str] = ["vorlage"]
            if args.eigenanschluss:
                weiter.append("--eigenanschluss")
            if args.ausgabe is not None:
                weiter.extend(["--ausgabe", str(args.ausgabe)])
            if args.pruefen is not None:
                weiter.extend(["--pruefen", str(args.pruefen)])
            if args.stufe == "2":
                from to_spawn.pruef import pipeline_stufe2

                return pipeline_stufe2.main(weiter)
            if args.stufe == "nachtrunde":
                from to_spawn.pruef import nachtrunde

                return nachtrunde.main(weiter)
            from to_spawn.pruef import aufraeumen

            return aufraeumen.main(weiter)
        if args.pruefen is not None:
            if not args.pruefen.is_file():
                sys.stderr.write(f"Vorlage fehlt: {args.pruefen}\n")
                return 2
            pruefer = pruefe_pruef_dispatch_text if args.stufe == "pruef" else pruefe_vorlage_text
            befunde = pruefer(args.pruefen.read_text(encoding="utf-8"))
            if befunde:
                for befund in befunde:
                    sys.stderr.write(f"- {befund}\n")
                return 1
            sys.stdout.write(f"Vorlage sauber: {args.pruefen}\n")
            return 0
        if args.stufe == "pruef":
            text = pruef_dispatch_yaml(repo=args.repo, apt_pakete=args.apt_pakete)
        else:
            text = eigenanschluss_yaml() if args.eigenanschluss else vorlage_yaml()
        if args.ausgabe is not None:
            args.ausgabe.parent.mkdir(parents=True, exist_ok=True)
            args.ausgabe.write_text(text, encoding="utf-8")
            sys.stdout.write(f"Geschrieben: {args.ausgabe}\n")
        else:
            sys.stdout.write(text)
        return 0

    if args.befehl == "stufe0":
        erg0 = stufe0_lauf(
            args.repo,
            basis=args.basis,
            ziel=args.ziel,
            ruff_befehl=args.ruff_befehl,
            typ_befehl=args.typ_befehl,
            test_schutz_aktiv=False if args.kein_test_schutz else None,
        )
        if args.als_json:
            sys.stdout.write(json.dumps(erg0.als_dict(), ensure_ascii=False) + "\n")
        else:
            sys.stdout.write(erg0.bericht() + "\n")
        return erg0.exit_code

    erg1 = stufe1_lauf(
        args.repo,
        basis=args.basis,
        ziel=args.ziel,
        pfade=args.pfade,
        test_pfade=args.test_pfade,
        pytest_befehl=args.pytest_befehl,
        auslassungen=args.auslassungen or None,
        junitxml=args.junitxml or None,
        summary_pfad=args.summary_pfad or None,
        uebergabe_schwelle=args.uebergabe_schwelle,
    )
    if args.als_json:
        sys.stdout.write(json.dumps(erg1.als_dict(), ensure_ascii=False) + "\n")
    else:
        if erg1.ausgabe:
            sys.stdout.write(erg1.ausgabe.rstrip() + "\n")
        sys.stdout.write(erg1.zusammenfassung() + "\n")
    return erg1.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
