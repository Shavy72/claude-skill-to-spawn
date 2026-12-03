"""Parkhaus (#1038): Gate-Vorrang, Wartegrenze (warte_max), stand()/kapazitaet() und Vorfahren-Prüfung.

Echte Mehrprozess-Weg-Tests (Linux + Windows identisch über ``to_spawn.sperre.halte``).
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from to_spawn import manifest, parkhaus, prozessbaum, sperre

WURZEL = Path(__file__).resolve().parents[1]
SKRIPT = WURZEL / "to_spawn.py"

_HALTER_SKRIPT = r"""
import json, os, sys, time
from pathlib import Path
from to_spawn import parkhaus

art = sys.argv[1]
bereit = Path(sys.argv[2])
weiter = Path(sys.argv[3])
ausgabe = Path(sys.argv[4])

with parkhaus.platz(art):
    start = time.time()
    bereit.write_text(str(os.getpid()), encoding="utf-8")
    while not weiter.exists():
        time.sleep(0.05)
    ende = time.time()
ausgabe.write_text(json.dumps({"art": art, "pid": os.getpid(), "start": start, "ende": ende}), encoding="utf-8")
"""

_LAEUFER_SKRIPT = r"""
import json, os, sys, time
from pathlib import Path
from to_spawn import parkhaus

art = sys.argv[1]
gestartet = Path(sys.argv[2])
ausgabe = Path(sys.argv[3])
dauer = float(sys.argv[4])

gestartet.write_text(str(os.getpid()), encoding="utf-8")
with parkhaus.platz(art):
    start = time.time()
    time.sleep(dauer)
    ende = time.time()
ausgabe.write_text(json.dumps({"art": art, "pid": os.getpid(), "start": start, "ende": ende}), encoding="utf-8")
"""


def _maschine_env(ordner: Path, gib: int = 6, kerne: int = 3) -> dict[str, str]:
    """Erzwungene Maschine: Vorgabe 6 GiB / 3 Kerne → 4 Einheiten (voll=4, gate=4, browser=2)."""
    meminfo = ordner / "meminfo"
    kib = gib * 1024 * 1024
    meminfo.write_text(f"MemTotal: {kib} kB\nMemAvailable: {kib} kB\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("TO_SPAWN_PARKHAUS_HAELT", "TO_SPAWN_PARKHAUS_HAELT_PID")}
    env.update(
        {
            "TO_SPAWN_SPEICHER_MEMINFO": str(meminfo),
            "TO_SPAWN_SPEICHER_KERNE": str(kerne),
            "TO_SPAWN_PARKHAUS_ORDNER": str(ordner / "parkhaus"),
            "TO_SPAWN_TEST_BIN": str(ordner / "bin"),
        }
    )
    (ordner / "bin").mkdir(exist_ok=True)
    return env


def _starte_py(env: dict[str, str], code: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", code, *args],
        cwd=str(WURZEL),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        **prozessbaum.ohne_fenster(),
    )


def _warte_auf(bedingung, frist_s: float = 20.0, hinweis: str = "Bedingung nicht erfüllt") -> None:
    ende = time.monotonic() + frist_s
    while not bedingung():
        assert time.monotonic() < ende, hinweis
        time.sleep(0.05)


def _ist_gesperrt(pfad: Path) -> bool:
    """Nicht-blockierende Probe über ``sperre.halte``: ``True`` nur, wenn ein anderer Prozess sperrt."""
    if not pfad.is_file():
        return False
    with sperre.halte(pfad) as frei:
        return not frei


def _hart_toeten(pid: int) -> None:
    hart = signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL
    for p in reversed(prozessbaum.baum(pid)):
        with contextlib.suppress(OSError):
            os.kill(p, hart)


def _beende_sauber(kind: subprocess.Popen[str]) -> None:
    if kind.poll() is None:
        _hart_toeten(kind.pid)
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            kind.wait(timeout=10)
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        kind.communicate(timeout=5)


@pytest.fixture
def maschine_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    env = _maschine_env(tmp_path, gib=6, kerne=3)
    for k in ("TO_SPAWN_SPEICHER_MEMINFO", "TO_SPAWN_SPEICHER_KERNE", "TO_SPAWN_PARKHAUS_ORDNER"):
        monkeypatch.setenv(k, env[k])
    monkeypatch.delenv("TO_SPAWN_PARKHAUS_HAELT", raising=False)
    monkeypatch.delenv("TO_SPAWN_PARKHAUS_HAELT_PID", raising=False)
    return env


def test_kapazitaet_und_stand_mit_halter_und_totem_halter(tmp_path: Path, maschine_4: dict[str, str]) -> None:
    ordner = Path(maschine_4["TO_SPAWN_PARKHAUS_ORDNER"])
    assert not ordner.exists()
    assert parkhaus.kapazitaet() == 4

    leer = parkhaus.stand()
    assert leer.kapazitaet == 4
    assert leer.belegt == 0
    assert leer.frei == 4
    assert leer.halter == ()
    assert leer.gate_wartet is False
    assert leer.gewichte == {"voll": 4, "gate": 4, "browser": 2}
    assert not ordner.exists(), "stand() darf fehlenden Parkhaus-Ordner nicht anlegen"

    bereit = tmp_path / "bereit"
    weiter = tmp_path / "weiter"
    aus = tmp_path / "aus.json"
    halter = _starte_py(maschine_4, _HALTER_SKRIPT, "browser", str(bereit), str(weiter), str(aus))
    try:
        _warte_auf(bereit.exists, hinweis="Browser-Halter hat Platz nicht belegt")
        belegt = parkhaus.stand()
        assert belegt.kapazitaet == 4
        assert belegt.belegt == 2
        assert belegt.frei == 2
        assert len(belegt.halter) == 1
        eintrag = belegt.halter[0]
        assert eintrag.pid == halter.pid
        assert eintrag.art == "browser"
        assert eintrag.einheiten == 2
        assert len(eintrag.plaetze) == 2
        assert eintrag.seit
        assert "T" in eintrag.seit, f"seit muss ISO-8601 sein, nicht {eintrag.seit!r}"
        seit_dt = datetime.fromisoformat(eintrag.seit)
        assert seit_dt.tzinfo is not None and seit_dt.utcoffset() is not None, eintrag.seit
        assert "parkhaus: 2 von 4 Einheiten belegt" in str(belegt)
        assert str(halter.pid) in str(belegt)

        # Harter Tod lässt ggf. Begleit-JSON zurück — Sperre fällt trotzdem sofort, stand() zählt 0.
        _hart_toeten(halter.pid)
        halter.wait(timeout=15)
    finally:
        _beende_sauber(halter)

    nachher = parkhaus.stand()
    assert nachher.belegt == 0
    assert nachher.frei == 4
    assert nachher.halter == ()


def test_gate_ueberholt_wartende_nicht_gate_ohne_ueberladen(tmp_path: Path, maschine_4: dict[str, str]) -> None:
    bereit_a = tmp_path / "a.bereit"
    weiter_a = tmp_path / "a.weiter"
    aus_a = tmp_path / "a.json"
    start_b = tmp_path / "b.gestartet"
    aus_b = tmp_path / "b.json"
    start_c = tmp_path / "c.gestartet"
    aus_c = tmp_path / "c.json"

    proc_a = _starte_py(maschine_4, _HALTER_SKRIPT, "voll", str(bereit_a), str(weiter_a), str(aus_a))
    proc_b: subprocess.Popen[str] | None = None
    proc_c: subprocess.Popen[str] | None = None
    try:
        _warte_auf(bereit_a.exists, hinweis="Halter A hat Platz nicht belegt")
        eingang = Path(maschine_4["TO_SPAWN_PARKHAUS_ORDNER"]) / "eingang.lock"
        assert not _ist_gesperrt(eingang), "Eingang muss nach A-Belegung wieder frei sein"
        # Normaler Lauf B stellt sich zuerst an.
        proc_b = _starte_py(maschine_4, _LAEUFER_SKRIPT, "voll", str(start_b), str(aus_b), "0.5")
        _warte_auf(start_b.exists, hinweis="Wartender B nicht gestartet")
        _warte_auf(lambda: _ist_gesperrt(eingang), hinweis="B wartet noch nicht am Eingang")

        # Gate C startet NACH B und muss dennoch vor B dran kommen.
        proc_c = _starte_py(maschine_4, _LAEUFER_SKRIPT, "gate", str(start_c), str(aus_c), "0.5")
        _warte_auf(lambda: parkhaus.stand().gate_wartet, hinweis="Gate C wartet nicht am Vorrang-Eingang")

        # Halter A gibt frei → erst Gate C, dann erst B, nie gleichzeitig.
        weiter_a.write_text("go", encoding="utf-8")
        for p in (proc_a, proc_b, proc_c):
            _, err = p.communicate(timeout=30)
            assert p.returncode == 0, err
    finally:
        for p in (proc_a, proc_b, proc_c):
            if p is not None:
                _beende_sauber(p)

    daten_a = json.loads(aus_a.read_text(encoding="utf-8"))
    daten_b = json.loads(aus_b.read_text(encoding="utf-8"))
    daten_c = json.loads(aus_c.read_text(encoding="utf-8"))
    assert daten_c["start"] >= daten_a["ende"] - 0.1, (daten_a, daten_c)
    assert daten_b["start"] >= daten_c["ende"] - 0.1, (daten_c, daten_b)


def test_gate_wird_nicht_von_kleinem_browser_ausgehungert(tmp_path: Path, maschine_4: dict[str, str]) -> None:
    """Während Gate (4 Einheiten) auf 2 freie Einheiten wartet, darf kein Browser (2) die Lücke stehlen."""
    bereit_a = tmp_path / "a.bereit"
    weiter_a = tmp_path / "a.weiter"
    aus_a = tmp_path / "a.json"
    start_g = tmp_path / "g.gestartet"
    aus_g = tmp_path / "g.json"
    start_b = tmp_path / "b.gestartet"
    aus_b = tmp_path / "b.json"

    proc_a = _starte_py(maschine_4, _HALTER_SKRIPT, "browser", str(bereit_a), str(weiter_a), str(aus_a))
    proc_g: subprocess.Popen[str] | None = None
    proc_b: subprocess.Popen[str] | None = None
    try:
        _warte_auf(bereit_a.exists, hinweis="Browser A hat Platz nicht belegt")
        proc_g = _starte_py(maschine_4, _LAEUFER_SKRIPT, "gate", str(start_g), str(aus_g), "0.4")
        _warte_auf(lambda: parkhaus.stand().gate_wartet, hinweis="Gate G wartet nicht")

        # Browser B passt eigentlich in die 2 freien Einheiten, muss aber dem wartenden Gate den Vortritt lassen.
        proc_b = _starte_py(maschine_4, _LAEUFER_SKRIPT, "browser", str(start_b), str(aus_b), "0.2")
        _warte_auf(start_b.exists, hinweis="Browser B nicht gestartet")
        eingang = Path(maschine_4["TO_SPAWN_PARKHAUS_ORDNER"]) / "eingang.lock"
        _warte_auf(lambda: _ist_gesperrt(eingang), hinweis="Browser B wartet noch nicht am Eingang")
        time.sleep(0.6)
        assert not aus_b.exists(), "Browser B hat sich am wartenden Gate vorbeigedrängelt"

        weiter_a.write_text("go", encoding="utf-8")
        for p in (proc_a, proc_g, proc_b):
            _, err = p.communicate(timeout=30)
            assert p.returncode == 0, err
    finally:
        for p in (proc_a, proc_g, proc_b):
            if p is not None:
                _beende_sauber(p)

    daten_g = json.loads(aus_g.read_text(encoding="utf-8"))
    daten_b = json.loads(aus_b.read_text(encoding="utf-8"))
    assert daten_b["start"] >= daten_g["ende"] - 0.1, (daten_g, daten_b)


def test_toter_wartender_gate_blockiert_eingang_nicht(tmp_path: Path, maschine_4: dict[str, str]) -> None:
    bereit_a = tmp_path / "a.bereit"
    weiter_a = tmp_path / "a.weiter"
    aus_a = tmp_path / "a.json"
    start_g = tmp_path / "g.gestartet"
    aus_g = tmp_path / "g.json"

    proc_a = _starte_py(maschine_4, _HALTER_SKRIPT, "voll", str(bereit_a), str(weiter_a), str(aus_a))
    proc_g: subprocess.Popen[str] | None = None
    try:
        _warte_auf(bereit_a.exists, hinweis="Halter A hat Platz nicht belegt")
        proc_g = _starte_py(maschine_4, _LAEUFER_SKRIPT, "gate", str(start_g), str(aus_g), "0.2")
        _warte_auf(lambda: parkhaus.stand().gate_wartet, hinweis="Gate G wartet nicht")

        _hart_toeten(proc_g.pid)
        proc_g.wait(timeout=15)
        assert parkhaus.stand().gate_wartet is False

        weiter_a.write_text("go", encoding="utf-8")
        _, err = proc_a.communicate(timeout=20)
        assert proc_a.returncode == 0, err
    finally:
        for p in (proc_a, proc_g):
            if p is not None:
                _beende_sauber(p)

    with parkhaus.platz("voll", warte_max=2.0):
        pass


def test_warte_max_bricht_mit_parkhaus_voll_error_und_stand_ab(
    tmp_path: Path, maschine_4: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(parkhaus, "WARTE_TAKT_S", 0.05)
    for ungueltig in (-1, -0.1, float("nan"), True):
        with pytest.raises(ValueError, match="warte_max"), parkhaus.platz("voll", warte_max=ungueltig):
            pass

    bereit = tmp_path / "bereit"
    weiter = tmp_path / "weiter"
    aus = tmp_path / "aus.json"
    halter = _starte_py(maschine_4, _HALTER_SKRIPT, "voll", str(bereit), str(weiter), str(aus))
    try:
        _warte_auf(bereit.exists, hinweis="Halter hat Platz nicht belegt")

        # warte_max=0 → sofortiger Abbruch mit ParkhausVollError (Unterklasse von TimeoutError)
        t0 = time.monotonic()
        with pytest.raises(parkhaus.ParkhausVollError) as info, parkhaus.platz("voll", warte_max=0.0):
            raise AssertionError("darf nicht eintreten")
        assert time.monotonic() - t0 < 2.0
        fehler = info.value
        assert isinstance(fehler, TimeoutError)
        assert fehler.art == "voll"
        assert fehler.noetig == 4
        assert fehler.warte_max == 0.0
        assert fehler.stand.belegt == 4
        assert fehler.stand.kapazitaet == 4
        assert any(h.pid == halter.pid and h.art == "voll" for h in fehler.stand.halter)
        assert "4/4" in str(fehler) and str(halter.pid) in str(fehler)

        # warte_max=0.25 → wartet kurz und bricht dann sauber ab
        t1 = time.monotonic()
        with pytest.raises(parkhaus.ParkhausVollError), parkhaus.platz("voll", warte_max=0.25):
            raise AssertionError("darf nicht eintreten")
        assert 0.2 <= time.monotonic() - t1 < 3.0

        # CLI --warte-max endet sauber mit VOLL_EXIT statt Traceback
        cli = subprocess.run(
            [sys.executable, str(SKRIPT), "platz", "--warte-max", "0.1", "voll", "--", sys.executable, "-c", "pass"],
            cwd=str(WURZEL),
            env=maschine_4,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            **prozessbaum.ohne_fenster(),
        )
        assert cli.returncode == parkhaus.VOLL_EXIT, cli.stderr
        assert "Parkhaus voll" in cli.stderr, cli.stderr

        # Freigabe vor Fristende → kommt durch
        weiter.write_text("go", encoding="utf-8")
        with parkhaus.platz("voll", warte_max=5.0):
            pass
        _, err = halter.communicate(timeout=20)
        assert halter.returncode == 0, err
    finally:
        _beende_sauber(halter)


def test_haelt_vorfahren_pruefung_ignoriert_fremde_umgebung(
    tmp_path: Path, maschine_4: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bereit = tmp_path / "bereit"
    weiter = tmp_path / "weiter"
    aus = tmp_path / "aus.json"

    # 1. Echtes Halten setzt Art + PID; Kindprozess erkennt Vorfahr als gültigen Halter.
    with parkhaus.platz("voll"):
        assert os.environ.get(parkhaus.HAELT_VARIABLE) == "voll"
        assert os.environ.get(parkhaus.HAELT_PID_VARIABLE) == str(os.getpid())
        assert parkhaus.haelt_platz() is True
        kind = subprocess.run(
            [
                sys.executable,
                "-c",
                "from to_spawn import parkhaus\n"
                "assert parkhaus.haelt_platz() is True\n"
                "with parkhaus.platz('voll', warte_max=0.0):\n"
                "    pass\n",
            ],
            cwd=str(WURZEL),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            **prozessbaum.ohne_fenster(),
        )
        assert kind.returncode == 0, kind.stderr
    assert parkhaus.HAELT_VARIABLE not in os.environ
    assert parkhaus.HAELT_PID_VARIABLE not in os.environ
    assert parkhaus.haelt_platz() is False

    # 2. Fremde/verwaiste Umgebung schaltet das Parkhaus NICHT ab (weder ohne PID noch mit Fremd-PID).
    halter = _starte_py(maschine_4, _HALTER_SKRIPT, "voll", str(bereit), str(weiter), str(aus))
    try:
        _warte_auf(bereit.exists, hinweis="Halter hat Platz nicht belegt")

        monkeypatch.setenv(parkhaus.HAELT_VARIABLE, "voll")
        monkeypatch.delenv(parkhaus.HAELT_PID_VARIABLE, raising=False)
        assert parkhaus.haelt_platz() is False
        with pytest.raises(parkhaus.ParkhausVollError), parkhaus.platz("voll", warte_max=0.0):
            raise AssertionError("fremde HAELT-Variable ohne PID darf Parkhaus nicht umgehen")

        monkeypatch.setenv(parkhaus.HAELT_PID_VARIABLE, str(halter.pid))
        assert parkhaus.haelt_platz() is False
        with pytest.raises(parkhaus.ParkhausVollError), parkhaus.platz("voll", warte_max=0.0):
            raise AssertionError("fremde Halter-PID darf Parkhaus nicht umgehen")
    finally:
        weiter.write_text("go", encoding="utf-8")
        _beende_sauber(halter)


def test_meta_atomar_und_verwaiste_meta_nie_neuem_halter_zugerechnet(
    tmp_path: Path, maschine_4: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_meta_schreiben`` und ``bedarf_merken`` nutzen ``manifest.schreibe_atomar``; verwaiste Meta zählt nie mit."""
    ordner = Path(maschine_4["TO_SPAWN_PARKHAUS_ORDNER"])
    aufrufe: list[Path] = []
    echt_schreibe = manifest.schreibe_atomar

    def mitschreiben(datei: Path, daten: dict[str, object]) -> None:
        aufrufe.append(datei)
        echt_schreibe(datei, daten)

    monkeypatch.setattr(manifest, "schreibe_atomar", mitschreiben)
    parkhaus.bedarf_merken("browser", 2048)
    assert ordner / "bedarf.json" in aufrufe

    aufrufe.clear()
    with parkhaus.platz("browser"):
        assert any(p.name.startswith("platz-") and p.suffix == ".json" for p in aufrufe), aufrufe
        assert not list(ordner.glob("*.tmp"))

    # Echten Halter hart töten → seine Begleit-JSONs bleiben verwaist auf Platte liegen.
    bereit = tmp_path / "tot.bereit"
    weiter = tmp_path / "tot.weiter"
    aus = tmp_path / "tot.json"
    toter = _starte_py(maschine_4, _HALTER_SKRIPT, "browser", str(bereit), str(weiter), str(aus))
    try:
        _warte_auf(bereit.exists, hinweis="Halter hat Platz nicht belegt")
        tote_pid = toter.pid
        _hart_toeten(tote_pid)
        toter.wait(timeout=15)
    finally:
        _beende_sauber(toter)

    verwaist = sorted(ordner.glob("platz-*.json"))
    assert verwaist, "harter Tod sollte mindestens eine verwaiste Begleitdatei hinterlassen"
    verwaist_inhalt = verwaist[0].read_text(encoding="utf-8")

    # Fall 1: Scheitert _meta_schreiben beim neuen Halter (z. B. I/O-/Lesekonflikt), wird die
    # verwaiste Datei weggeräumt und nie dem neuen Halter zugerechnet.
    def scheitere(datei: Path, daten: dict[str, object]) -> None:
        raise OSError("simulierter Lesekonflikt")

    monkeypatch.setattr(manifest, "schreibe_atomar", scheitere)
    with parkhaus.platz("browser"):
        assert not any(ordner.glob("platz-*.json")), "verwaiste Begleitdatei muss bei Schreibfehler weggeräumt werden"
        belegt = parkhaus.stand()
        assert belegt.belegt == 2
        assert all(h.pid != tote_pid for h in belegt.halter), belegt
        assert all(h.pid is None for h in belegt.halter), belegt

        # Fall 2: Selbst wenn die verwaiste Datei eines toten Halters nicht gelöscht werden konnte
        # (oder vor Abschluss von _meta_schreiben gelesen wird), verwirft stand() die tote PID.
        verwaist[0].write_text(verwaist_inhalt, encoding="utf-8")
        belegt_trotz_rest = parkhaus.stand()
        assert belegt_trotz_rest.belegt == 2
        assert all(h.pid != tote_pid for h in belegt_trotz_rest.halter), belegt_trotz_rest
