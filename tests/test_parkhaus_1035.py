"""Parkhaus für teure Aktionen (#1035): Platzzahl aus Hardware, Gewicht je Art, Warteschlange.

Weg-Test: N echte Python-Prozesse nehmen je ``parkhaus.platz("voll")`` auf einer klein
erzwungenen Maschine (Test-Türen ``TO_SPAWN_SPEICHER_MEMINFO``/``_KERNE``) — höchstens P
laufen gleichzeitig, alle N kommen durch. Modus ``ohne`` ist der Rot-Vergleich ohne Parkhaus.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

WURZEL = Path(__file__).resolve().parents[1]

_KIND = r"""
import contextlib, sys, time
from pathlib import Path
modus, marken, nr = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
if modus == "parkhaus":
    from to_spawn import parkhaus
    halter = parkhaus.platz("voll")
else:
    halter = contextlib.nullcontext()
with halter:
    start = time.time()
    time.sleep(1.0)
    ende = time.time()
(marken / f"{nr}.txt").write_text(f"{start} {ende}", encoding="utf-8")
"""


def _maschine(ordner: Path, gib: int, kerne: int) -> dict[str, str]:
    """Umgebung einer erzwungenen Maschine mit ``gib`` GiB RAM und ``kerne`` Kernen."""
    meminfo = ordner / "meminfo"
    kib = gib * 1024 * 1024
    meminfo.write_text(f"MemTotal: {kib} kB\nMemAvailable: {kib} kB\n", encoding="utf-8")
    return {
        "TO_SPAWN_SPEICHER_MEMINFO": str(meminfo),
        "TO_SPAWN_SPEICHER_KERNE": str(kerne),
        "TO_SPAWN_PARKHAUS_ORDNER": str(ordner / "parkhaus"),
    }


def _max_gleichzeitig(zeiten: list[tuple[float, float]]) -> int:
    ereignisse = sorted([(s, 1) for s, _ in zeiten] + [(e, -1) for _, e in zeiten])
    laufend = spitze = 0
    for _, schritt in ereignisse:
        laufend += schritt
        spitze = max(spitze, laufend)
    return spitze


def messe(modus: str, ordner: Path, n: int = 4) -> tuple[int, int]:
    """Startet ``n`` Kinder; liefert (max. Gleichzeitigkeit, Zahl fertiger Kinder)."""
    marken = ordner / "marken"
    marken.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "TO_SPAWN_PARKHAUS_HAELT"}
    # 12 GiB / 6 Kerne → roh 12 → 8 Einheiten; voll = 4 Einheiten → P = 2.
    env.update(_maschine(ordner, 12, 6))
    kinder = [
        subprocess.Popen(
            [sys.executable, "-c", _KIND, modus, str(marken), str(i)],
            cwd=str(WURZEL),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        for i in range(n)
    ]
    for kind in kinder:
        _, fehler = kind.communicate(timeout=60)
        assert kind.returncode == 0, fehler
    zeiten = []
    for datei in marken.glob("*.txt"):
        start, ende = datei.read_text(encoding="utf-8").split()
        zeiten.append((float(start), float(ende)))
    return _max_gleichzeitig(zeiten), len(zeiten)


def test_parkhaus_begrenzt_gleichzeitigkeit_und_alle_ruecken_nach(tmp_path: Path) -> None:
    spitze, fertig = messe("parkhaus", tmp_path, n=4)
    assert fertig == 4
    assert spitze <= 2
    assert spitze >= 1


@pytest.mark.parametrize(
    ("gesamt_mib", "kerne", "erwartet"),
    [
        (16 * 1024, 8, 11),  # roh 16 → minus ⅓ Puffer
        (128 * 1024, 32, 43),  # roh min(128, 64) = 64 → 43
        (6 * 1024, 3, 4),  # roh 6 → 4
        (1024, 1, 1),
        (512, 1, 1),  # roh 0 → mindestens 1
        (None, 4, 6),  # RAM unbekannt → nur Kerne: roh 8 → 6
        (8 * 1024, None, 6),  # Kerne unbekannt → nur RAM: roh 8 → 6
        (None, None, 1),
    ],
)
def test_einheiten_aus_hardware(gesamt_mib: int | None, kerne: int | None, erwartet: int) -> None:
    from to_spawn import parkhaus

    assert parkhaus.einheiten(gesamt_mib, kerne) == erwartet


def test_grosse_maschine_hat_deutlich_mehr_plaetze() -> None:
    from to_spawn import parkhaus

    assert parkhaus.einheiten(128 * 1024, 32) > 3 * parkhaus.einheiten(16 * 1024, 8)


@pytest.fixture
def maschine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for schluessel, wert in _maschine(tmp_path, 12, 6).items():  # 8 Einheiten
        monkeypatch.setenv(schluessel, wert)
    monkeypatch.delenv("TO_SPAWN_PARKHAUS_HAELT", raising=False)
    return tmp_path / "parkhaus"


def test_gewicht_startwert_messung_und_kappung(maschine: Path) -> None:
    from to_spawn import parkhaus

    assert parkhaus.gewicht("voll") == 4
    assert parkhaus.gewicht("gate") == 4
    assert parkhaus.gewicht("browser") == 2
    parkhaus.bedarf_merken("browser", 5000)
    assert parkhaus.gewicht("browser") == 5
    for _ in range(5):
        parkhaus.bedarf_merken("browser", 1500)
    assert parkhaus.gewicht("browser") == 2  # 5000 fiel aus den letzten 5
    parkhaus.bedarf_merken("voll", 100_000)
    assert parkhaus.gewicht("voll") == 8  # gekappt auf alle Einheiten
    for _ in range(5):
        parkhaus.bedarf_merken("gate", 10)
    assert parkhaus.gewicht("gate") == 1  # mindestens 1


def test_unbekannte_art_nennt_arten(maschine: Path) -> None:
    from to_spawn import parkhaus

    for aufruf in (
        lambda: parkhaus.gewicht("xyz"),
        lambda: parkhaus.bedarf_merken("xyz", 100),
    ):
        with pytest.raises(ValueError, match="voll"):
            aufruf()
    with pytest.raises(ValueError, match="browser"), parkhaus.platz("xyz"):
        pass


def test_geschachtelt_ist_noop_und_umgebung_wird_wiederhergestellt(maschine: Path) -> None:
    from to_spawn import parkhaus

    parkhaus.bedarf_merken("voll", 100_000)  # voll belegt alle 8 Einheiten
    start = time.monotonic()
    with parkhaus.platz("voll"):
        assert os.environ.get("TO_SPAWN_PARKHAUS_HAELT") == "voll"
        with parkhaus.platz("voll"), parkhaus.platz("browser"):
            pass
    assert time.monotonic() - start < 5
    assert "TO_SPAWN_PARKHAUS_HAELT" not in os.environ
    # Danach ist der Platz wieder frei.
    with parkhaus.platz("voll"):
        pass
