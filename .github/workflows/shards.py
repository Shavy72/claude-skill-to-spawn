"""Testdateien deterministisch auf N CI-Shards verteilen (Windows-pytest parallel).

Aufruf: ``shards.py <shard 1..N> <N> <dauern.txt> <collect-only-Ausgabe>`` — schreibt die
Testdateien des Shards je Zeile (für ``mapfile``). Grundmenge sind alle ``tests/test_*.py``;
Gewicht je Datei = gemessene Sekunden aus ``dauern.txt`` (Zeilen ``<sek> <datei>``) (unbekannte Datei: Median).
Verteilung: längste Datei zuerst auf den leichtesten Shard (LPT), Gleichstand nach Name bzw.
kleinster Shard-Nummer — gleiche Eingabe ergibt immer gleiche Shards.

Prüft vor der Ausgabe, dass jede Datei genau einem Shard gehört und jede beim Sammeln
gefundene Datei in der Grundmenge liegt; sonst Meldung auf stderr und Exit 1.
"""

import statistics
import sys
from pathlib import Path


def verteilen(dateien: list[str], dauern: dict[str, float], anzahl: int) -> list[list[str]]:
    """Dateien per LPT auf ``anzahl`` Shards; Ergebnis je Shard alphabetisch sortiert."""
    ersatz = statistics.median(dauern.values()) if dauern else 1.0
    gewicht = {d: dauern.get(d, ersatz) for d in dateien}
    shards: list[list[str]] = [[] for _ in range(anzahl)]
    last = [0.0] * anzahl
    for datei in sorted(dateien, key=lambda d: (-gewicht[d], d)):
        ziel = min(range(anzahl), key=lambda i: (last[i], i))
        shards[ziel].append(datei)
        last[ziel] += gewicht[datei]
    return [sorted(s) for s in shards]


def dauern_lesen(text: str) -> dict[str, float]:
    """Zeilen ``<sekunden> <datei>``; Leer- und ``#``-Zeilen zählen nicht."""
    dauern = {}
    for zeile in text.splitlines():
        zeile = zeile.strip()
        if zeile and not zeile.startswith("#"):
            sekunden, datei = zeile.split(maxsplit=1)
            dauern[datei] = float(sekunden)
    return dauern


def gesammelte_dateien(gesammelt: str) -> set[str]:
    """Dateipfade aus ``--collect-only -q``-Zeilen ``<datei>::<test>``."""
    zeilen = (z.strip().replace("\\", "/") for z in gesammelt.splitlines())
    return {z.split("::", 1)[0] for z in zeilen if "::" in z}


def pruefen(shards: list[list[str]], dateien: list[str], gesammelt: set[str]) -> list[str]:
    """Fehler der Verteilung: doppelt, fehlend oder gesammelt außerhalb der Grundmenge."""
    fehler = []
    alle = [d for s in shards for d in s]
    if len(alle) != len(set(alle)):
        fehler.append("Datei in mehreren Shards")
    if set(alle) != set(dateien):
        fehler.append("Datei ohne Shard: " + ", ".join(sorted(set(dateien) - set(alle))))
    fremd = sorted(gesammelt - set(dateien))
    if fremd:
        fehler.append("gesammelt, aber nicht in tests/test_*.py: " + ", ".join(fremd))
    return fehler


if __name__ == "__main__":
    nummer, anzahl = int(sys.argv[1]), int(sys.argv[2])
    dauern = dauern_lesen(Path(sys.argv[3]).read_text(encoding="utf-8"))
    gesammelt = gesammelte_dateien(Path(sys.argv[4]).read_text(encoding="utf-8", errors="replace"))
    dateien = sorted(p.as_posix() for p in Path("tests").glob("test_*.py"))
    shards = verteilen(dateien, dauern, anzahl)
    fehler = pruefen(shards, dateien, gesammelt)
    if fehler or not 1 <= nummer <= anzahl:
        sys.stderr.write("Shard-Verteilung kaputt:\n" + "".join(f"  {f}\n" for f in fehler or ["Shard-Nummer"]))
        sys.exit(1)
    sys.stderr.write(f"Shard {nummer}/{anzahl}: {len(shards[nummer - 1])} Dateien\n")
    sys.stdout.buffer.write("".join(f"{d}\n" for d in shards[nummer - 1]).encode("utf-8"))
