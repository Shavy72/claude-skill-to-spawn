"""Parkhaus-CLI ``to_spawn.py platz <art> -- <befehl…>`` und Anbindung an die Prüf-Tür (#1035).

Weg-Tests mit echten Prozessen: Kapazität per Test-Türen ``TO_SPAWN_SPEICHER_MEMINFO``/``_KERNE``
auf genau 1 Einheit erzwungen (1 GiB, 1 Kern → 1 Platz, jede Art wiegt 1).
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from to_spawn import github_lauf, parkhaus, prozessbaum, pruef

WURZEL = Path(__file__).resolve().parents[1]
SKRIPT = WURZEL / "to_spawn.py"

_MARKE_SCHLAFEN = r"""
import sys, time
from pathlib import Path
marken, nr, dauer = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3])
start = time.time()
(marken / f"{nr}.start").write_text(str(start), encoding="utf-8")
time.sleep(dauer)
(marken / f"{nr}.txt").write_text(f"{start} {time.time()}", encoding="utf-8")
"""


def _umgebung(ordner: Path, gib: int = 1, kerne: int = 1) -> dict[str, str]:
    meminfo = ordner / "meminfo"
    kib = gib * 1024 * 1024
    meminfo.write_text(f"MemTotal: {kib} kB\nMemAvailable: {kib} kB\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != parkhaus.HAELT_VARIABLE}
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


def _kind(ordner: Path, name: str, code: str) -> str:
    """Kind-Skript im Attrappen-Ordner (einzig erlaubter Weg für echte Kinder unter Test)."""
    datei = ordner / "bin" / f"{name}.py"
    datei.write_text(code, encoding="utf-8")
    return str(datei)


def _platz(env: dict[str, str], art: str, *befehl: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(SKRIPT), "platz", art, "--", *befehl],
        cwd=str(WURZEL),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )


def _hart_toeten(pid: int) -> None:
    hart = signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL  # Windows: TerminateProcess
    for p in reversed(prozessbaum.baum(pid)):
        with contextlib.suppress(OSError):
            os.kill(p, hart)


def _warte_auf(datei: Path, frist_s: float = 30.0) -> None:
    ende = time.monotonic() + frist_s
    while not datei.exists():
        assert time.monotonic() < ende, f"{datei} nicht erschienen"
        time.sleep(0.05)


def test_toter_halter_gibt_platz_frei(tmp_path: Path) -> None:
    env = _umgebung(tmp_path)
    marken = tmp_path / "marken"
    marken.mkdir()
    schlafen = _kind(tmp_path, "schlafen", _MARKE_SCHLAFEN)
    halter = _platz(env, "voll", sys.executable, schlafen, str(marken), "0", "60")
    try:
        _warte_auf(marken / "0.start")
        _hart_toeten(halter.pid)
        halter.wait(timeout=15)
    finally:
        if halter.poll() is None:
            halter.kill()
        halter.communicate()
    start = time.monotonic()
    zweiter = _platz(env, "voll", sys.executable, _kind(tmp_path, "nichts", "pass"))
    _, fehler = zweiter.communicate(timeout=20)
    assert zweiter.returncode == 0, fehler
    assert time.monotonic() - start < 10


def test_cli_wartende_ruecken_nach_nie_zwei_gleichzeitig(tmp_path: Path) -> None:
    env = _umgebung(tmp_path)
    marken = tmp_path / "marken"
    marken.mkdir()
    schlafen = _kind(tmp_path, "schlafen", _MARKE_SCHLAFEN)
    kinder = [_platz(env, "voll", sys.executable, schlafen, str(marken), str(i), "1.0") for i in range(3)]
    fehler_texte = []
    for kind in kinder:
        _, fehler = kind.communicate(timeout=90)
        assert kind.returncode == 0, fehler
        fehler_texte.append(fehler)
    zeiten = sorted(tuple(float(x) for x in d.read_text(encoding="utf-8").split()) for d in marken.glob("*.txt"))
    assert len(zeiten) == 3
    for (_, ende), (start, _) in zip(zeiten, zeiten[1:], strict=False):
        assert start >= ende - 0.05, zeiten
    assert any("wartet auf Platz voll" in t for t in fehler_texte), fehler_texte


def test_cli_reicht_exit_durch_und_merkt_bedarf(tmp_path: Path) -> None:
    env = _umgebung(tmp_path, gib=16, kerne=8)
    exit3 = _kind(tmp_path, "exit3", "import time\ntime.sleep(0.5)\nraise SystemExit(3)\n")
    kind = _platz(env, "gate", sys.executable, exit3)
    _, fehler = kind.communicate(timeout=30)
    assert kind.returncode == 3, fehler
    bedarf = json.loads((tmp_path / "parkhaus" / "bedarf.json").read_text(encoding="utf-8"))
    assert bedarf["gate"] and all(m > 0 for m in bedarf["gate"])


def test_cli_nicht_startbar_127_und_leer_ist_argumentfehler(tmp_path: Path) -> None:
    env = _umgebung(tmp_path, gib=16, kerne=8)
    kind = _platz(env, "gate", str(tmp_path / "bin" / "gibt-es-nicht"))
    _, fehler = kind.communicate(timeout=30)
    assert kind.returncode == parkhaus.NICHT_STARTBAR_EXIT, fehler
    assert "nicht startbar" in fehler
    leer = _platz(env, "gate")
    _, fehler = leer.communicate(timeout=30)
    assert leer.returncode not in (0, parkhaus.NICHT_STARTBAR_EXIT)
    assert "platz braucht einen Befehl" in fehler


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Test", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _repo(ort: Path, konfig: dict[str, object]) -> Path:
    ort.mkdir(parents=True)
    _git(ort, "init", "-q", "-b", "main")
    (ort / "app.py").write_text("WERT = 1\n", encoding="utf-8")
    _git(ort, "add", ".")
    _git(ort, "commit", "-qm", "start")
    _git(ort, "remote", "add", "origin", "https://github.com/test-org/probe.git")
    (ort / ".to-spawn").mkdir()
    (ort / ".to-spawn" / "config.json").write_text(json.dumps(konfig), encoding="utf-8")
    _git(ort, "add", ".to-spawn/config.json")
    _git(ort, "commit", "-qm", "konfig")
    return ort


def _py(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


@pytest.fixture
def plaetze(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    genommen: list[str] = []

    @contextlib.contextmanager
    def zaehlen(art: str) -> Iterator[None]:
        genommen.append(art)
        yield

    monkeypatch.setattr(parkhaus, "platz", zaehlen)
    return genommen


def test_pruef_lokal_nimmt_platz_github_nicht(tmp_path: Path, plaetze: list[str]) -> None:
    gruen = _py("pass")
    repo = _repo(tmp_path / "gh-gruen", {"ort_wahl": {"github_befehl": gruen}, "pruefung": {"schnell": gruen}})
    assert pruef.pruefen(repo, "HEAD~1", "HEAD", art="schnell").exit == 0
    assert plaetze == []

    gate = _py(f"import sys; sys.exit({github_lauf.EXIT_GATE_FEHLER})")
    repo = _repo(tmp_path / "gh-gate", {"ort_wahl": {"github_befehl": gate}, "pruefung": {"schnell": gruen}})
    urteil = pruef.pruefen(repo, "HEAD~1", "HEAD", art="schnell")
    assert urteil.zeile.get("ort") == "lokal", urteil.zeile
    assert plaetze == ["gate"]

    repo = _repo(tmp_path / "lokal", {"pruefung": {"komplett": gruen}})
    assert pruef.pruefen(repo, "HEAD~1", "HEAD", art="komplett").exit == 0
    assert plaetze == ["gate", "voll"]
