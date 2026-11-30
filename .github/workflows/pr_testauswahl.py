"""Testauswahl für den PR-Lauf ``pr-pytest-linux`` (#988).

Aufruf: ``pr_testauswahl.py <basis-ref>`` im Repo-Wurzelordner — schreibt die pytest-Ziele
zeilenweise auf stdout und eine Begründung auf stderr.

Gezielt: Testdateien aus dem statischen Import-Graph (``to_spawn.pruef.import_graph``) plus
Testdateien, die eine geänderte Nicht-Python-Datei beim Namen nennen (z. B. ``SKILL.md``).
Voller Lauf (Ziel ``tests``), wenn die Auswahl die Übergabe-Schwelle von Stufe 1 übersteigt,
eine Datei geändert ist, die alle Tests betreffen kann (conftest, Abhängigkeiten, Testhilfen,
Workflows), oder der Diff nicht bestimmbar ist. Leere Auswahl gibt nichts aus (kein Lauf).
"""

from __future__ import annotations

import sys
from pathlib import Path, PurePosixPath

from to_spawn.pruef import import_graph
from to_spawn.pruef.pipeline_vorlage import STANDARD_UEBERGABE_SCHWELLE

TEST_WURZEL = "tests"
VOLL = [TEST_WURZEL]
# Änderungen hier wirken auf beliebige Tests, ohne im Import-Graph aufzutauchen.
GLOBAL_PRAEFIXE = ("tests/hilfen/", ".github/workflows/")
GLOBAL_NAMEN = frozenset({"conftest.py", "requirements.txt", "ruff.toml", "pyproject.toml", "pytest.ini", "setup.cfg"})


def ziele(repo: Path, basis: str) -> tuple[list[str], str]:
    """(pytest-Ziele, Begründung) für den Diff ``basis..HEAD``."""
    geaendert = import_graph.geaenderte_dateien(repo, basis, "HEAD")
    if geaendert is None:
        return VOLL, f"Diff gegen {basis} nicht bestimmbar — voller Lauf"
    for pfad in geaendert:
        if PurePosixPath(pfad).name in GLOBAL_NAMEN or pfad.startswith(GLOBAL_PRAEFIXE):
            return VOLL, f"{pfad} betrifft alle Tests — voller Lauf"

    wahl = import_graph.auswaehlen(repo, geaendert=geaendert, test_pfade=[TEST_WURZEL])
    gewaehlt = set(wahl.tests)
    namen = {PurePosixPath(p).name for p in geaendert if not p.endswith(".py")}
    if namen:
        for test in wahl.alle_tests:
            text = (repo / test).read_text(encoding="utf-8", errors="replace")
            if any(name in text for name in namen):
                gewaehlt.add(test)

    gesamt = len(wahl.alle_tests)
    if gesamt and len(gewaehlt) / gesamt > STANDARD_UEBERGABE_SCHWELLE:
        return VOLL, f"{len(gewaehlt)}/{gesamt} Testdateien > Schwelle {STANDARD_UEBERGABE_SCHWELLE:.0%} — voller Lauf"
    return sorted(gewaehlt), f"gezielt: {len(gewaehlt)}/{gesamt} Testdateien für {len(geaendert)} geänderte Dateien"


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write("Aufruf: pr_testauswahl.py <basis-ref>\n")
        return 2
    liste, grund = ziele(Path.cwd(), argv[1])
    sys.stderr.write(grund + "\n")
    sys.stdout.write("".join(f"{z}\n" for z in liste))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
