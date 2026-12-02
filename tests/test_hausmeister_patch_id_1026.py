"""Hausmeister #1026: Patch-IDs speicherarm streamen, Kandidaten je Lauf begrenzen, Cron-Speichergrenze.

Prüft:
1. Spitzenspeicher in Python (``tracemalloc``) bei großen Commits / großem Gesamt-Diff
   bleibt konstant unter 2 MiB (kein Diff-Puffer in Python).
2. Pipe- und Block-Nachweis: ``git log`` streamt direkt in ``git patch-id --stable`` und
   zerlegt große SHA-Listen in Blöcke (begrenzt auch den ``git``-Objekt-Cache).
3. Vergleichstest: identische Patch-IDs wie ein direkter Einzel-Abgleich (inkl. Merge-
   und Leer-Commits, Binärdaten, mehrere Blöcke).
4. Obergrenze der Kandidaten je Hausmeister-Lauf (``max_kandidaten`` / Cursor), Rest
   kommt im nächsten Lauf dran.
5. Cron-Einrichtung setzt ``systemd-run --user --scope -p MemoryMax=2G -p MemorySwapMax=0``
   (mit Fallback ohne User-Bus) und ``install.sh`` zieht einen vorhandenen Aufpasser-Cron mit.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tracemalloc
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import aufpasser, hausmeister, speicher


def _git(repo: Path, *args: str, eingabe: bytes | None = None) -> bytes:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
    }
    erg = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        input=eingabe,
        env=env,
        capture_output=True,
        check=False,
    )
    assert erg.returncode == 0, f"git {' '.join(args)} gescheitert: {erg.stderr.decode('utf-8', errors='replace')}"
    return erg.stdout


def _repo_anlegen(pfad: Path) -> Path:
    pfad.mkdir(parents=True, exist_ok=True)
    _git(pfad, "init", "-q", "-b", "main")
    (pfad / "basis.txt").write_text("start\n", encoding="utf-8")
    _git(pfad, "add", "basis.txt")
    _git(pfad, "commit", "-q", "-m", "basis")
    return pfad


def _grosse_commits_erzeugen(repo: Path, anzahl: int = 12, zeilen_je_commit: int = 24000) -> list[str]:
    """Erzeugt ``anzahl`` Commits mit je ~1,5 MiB eindeutigem Text-Diff."""
    shas: list[str] = []
    for nr in range(anzahl):
        datei = repo / f"gross_{nr:02d}.txt"
        # Jede Zeile eindeutig (~64 Bytes) → ca. 1,5 MiB je Commit, kaum komprimierbare Diff-Größe.
        block = "".join(
            f"commit-{nr:02d}-zeile-{i:06d}-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\n" for i in range(zeilen_je_commit)
        )
        datei.write_text(block, encoding="utf-8")
        _git(repo, "add", datei.name)
        _git(repo, "commit", "-q", "-m", f"gross {nr}")
        shas.append(_git(repo, "rev-parse", "HEAD").decode("ascii").strip())
    return shas


def _referenz_patch_ids(repo: Path, shas: list[str]) -> dict[str, str]:
    """Einzel-Referenz je Commit (``git log --no-walk --no-merges -p`` → ``git patch-id --stable``)."""
    erwartet: dict[str, str] = {}
    for sha in shas:
        diff = _git(
            repo,
            "log",
            "--no-walk",
            "--no-merges",
            "--format=commit %H",
            "-p",
            *hausmeister._DIFF_OPTIONEN,
            sha,
        )
        if not diff:
            continue
        roh = _git(repo, "patch-id", "--stable", eingabe=diff).decode("ascii", errors="replace").strip()
        teile = roh.split()
        if len(teile) >= 2:
            erwartet[teile[1]] = teile[0]
    return erwartet


# --- 1. Spitzenspeicher (Rot-Beweis & Grenze) ------------------------------------------------


def test_1026_patch_ids_spitzenspeicher_bleibt_unter_grenze(tmp_path: Path) -> None:
    """~18 MiB Gesamt-Diff dürfen in Python nie als ein Puffer landen (< 2 MiB Spitze)."""
    repo = _repo_anlegen(tmp_path / "repo")
    shas = _grosse_commits_erzeugen(repo, anzahl=12, zeilen_je_commit=24000)

    tracemalloc.start()
    try:
        ids = hausmeister._patch_ids_von_commits(repo, shas)
        _, spitze = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert set(ids.keys()) == set(shas)
    assert spitze < 2 * 1024 * 1024, f"Python-Spitzenspeicher zu hoch: {spitze / (1024 * 1024):.2f} MiB (Grenze 2 MiB)"


def test_1026_diff_patch_id_spitzenspeicher_bleibt_unter_grenze(tmp_path: Path) -> None:
    """Auch ``_diff_patch_id`` (Squash-Merge) streamt direkt ohne Python-Puffer (< 2 MiB Spitze)."""
    repo = _repo_anlegen(tmp_path / "repo")
    basis = _git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    shas = _grosse_commits_erzeugen(repo, anzahl=8, zeilen_je_commit=24000)
    ziel = shas[-1]

    tracemalloc.start()
    try:
        pid = hausmeister._diff_patch_id(repo, basis, ziel)
        _, spitze = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert pid is not None and len(pid) == 40
    assert spitze < 2 * 1024 * 1024, f"Python-Spitzenspeicher zu hoch: {spitze / (1024 * 1024):.2f} MiB (Grenze 2 MiB)"


# --- 2. Vergleichstest & Block-Nachweis ------------------------------------------------------


def test_1026_patch_ids_identisch_zu_referenz_mit_merges_leeren_und_bloecken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gleiche Patch-IDs wie Einzel-Referenz über mehrere Blöcke, inkl. Merge-, Leer- und Binär-Commit."""
    repo = _repo_anlegen(tmp_path / "repo")
    shas: list[str] = []

    # 7 normale Text-Commits
    for i in range(7):
        datei = repo / f"f_{i}.txt"
        datei.write_text(f"zeile {i}\ninhalt-{i}\n", encoding="utf-8")
        _git(repo, "add", datei.name)
        _git(repo, "commit", "-q", "-m", f"commit {i}")
        shas.append(_git(repo, "rev-parse", "HEAD").decode("ascii").strip())

    # Leerer Commit (kein Diff → darf nicht im Ergebnis stehen)
    _git(repo, "commit", "-q", "--allow-empty", "-m", "leer")
    shas.append(_git(repo, "rev-parse", "HEAD").decode("ascii").strip())

    # Binär-Commit
    (repo / "bild.bin").write_bytes(b"\x00\x01\x02\xff" * 64)
    _git(repo, "add", "bild.bin")
    _git(repo, "commit", "-q", "-m", "binaer")
    shas.append(_git(repo, "rev-parse", "HEAD").decode("ascii").strip())

    # Merge-Commit (muss durch --no-merges ausgelassen werden)
    _git(repo, "checkout", "-q", "-b", "seite", shas[0])
    (repo / "seite.txt").write_text("seitenzweig\n", encoding="utf-8")
    _git(repo, "add", "seite.txt")
    _git(repo, "commit", "-q", "-m", "seite")
    shas.append(_git(repo, "rev-parse", "HEAD").decode("ascii").strip())
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "seite", "-m", "merge seite")
    shas.append(_git(repo, "rev-parse", "HEAD").decode("ascii").strip())

    # Blockgröße klein setzen, damit garantiert mehrere Blöcke laufen
    assert hasattr(hausmeister, "_PATCH_ID_BLOCK")
    monkeypatch.setattr(hausmeister, "_PATCH_ID_BLOCK", 3)

    pipe_aufrufe: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    orig_pipe = hausmeister._git_pipe_bytes

    def zaehle_pipe(
        cwd: Path, erzeuger: tuple[str, ...] | list[str], verbraucher: tuple[str, ...] | list[str], **kw: object
    ) -> bytes:
        pipe_aufrufe.append((tuple(erzeuger), tuple(verbraucher)))
        return orig_pipe(cwd, erzeuger, verbraucher, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(hausmeister, "_git_pipe_bytes", zaehle_pipe)

    erhalten = hausmeister._patch_ids_von_commits(repo, shas)
    erwartet = _referenz_patch_ids(repo, shas)

    assert erhalten == erwartet
    assert len(pipe_aufrufe) == 4  # 11 SHAs in Blöcken zu 3 → 4 Pipe-Aufrufe
    assert all("log" in e and "patch-id" in v for e, v in pipe_aufrufe)


def test_1026_diff_patch_id_identisch_und_leer_liefert_none(tmp_path: Path) -> None:
    repo = _repo_anlegen(tmp_path / "repo")
    basis = _git(repo, "rev-parse", "HEAD").decode("ascii").strip()
    assert hausmeister._diff_patch_id(repo, basis, basis) is None

    (repo / "neu.txt").write_text("hallo welt\n", encoding="utf-8")
    _git(repo, "add", "neu.txt")
    _git(repo, "commit", "-q", "-m", "neu")
    ziel = _git(repo, "rev-parse", "HEAD").decode("ascii").strip()

    diff = _git(repo, "diff", *hausmeister._DIFF_OPTIONEN, basis, ziel)
    erwartet = _git(repo, "patch-id", "--stable", eingabe=diff).decode("ascii").split()[0]
    assert hausmeister._diff_patch_id(repo, basis, ziel) == erwartet


# --- 3. Kandidaten-Obergrenze pro Lauf, Rest beim nächsten Lauf ------------------------------


def test_1026_kandidaten_obergrenze_rest_beim_naechsten_lauf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pro Lauf werden höchstens ``max_kandidaten`` Ordner geprüft; der Rest folgt in den nächsten Läufen."""
    log_datei = tmp_path / "state" / "hausmeister.jsonl"
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_LOG", str(log_datei))
    ordner = [tmp_path / f"wt-{i}" for i in range(5)]
    for o in ordner:
        o.mkdir()

    monkeypatch.setattr(hausmeister, "_kandidaten", lambda: list(ordner))
    monkeypatch.setattr(hausmeister, "_frei_anteil", lambda: 0.5)
    monkeypatch.setattr(hausmeister, "_sperre_nehmen", lambda: None)
    monkeypatch.setattr(hausmeister, "_kennzahl_schreiben", lambda *a, **k: None)
    monkeypatch.setattr(hausmeister, "_agy_session_heime_im_takt", lambda **k: None)
    monkeypatch.setattr(hausmeister.temp_ordner, "aufraeumen", lambda **k: None)
    monkeypatch.setattr(hausmeister, "_pt_reste_im_takt", lambda **k: None)
    monkeypatch.setattr(hausmeister, "_uebungs_live_im_takt", lambda **k: None)
    monkeypatch.setattr(hausmeister, "_temp_inodes_im_takt", lambda: None)
    monkeypatch.setattr(hausmeister, "_zweige_im_takt", lambda *a, **k: None)
    monkeypatch.setattr(hausmeister, "_zweig_pruefung_im_takt", lambda *a, **k: None)
    monkeypatch.setattr(hausmeister.uebergabe_sichern, "sichern", lambda **k: None)

    geprueft: list[list[str]] = []
    aktuell: list[str] = []

    def schein_aufraeumen(o: Path, **_kw: object) -> hausmeister.Ergebnis:
        aktuell.append(o.name)
        return hausmeister.Ergebnis(o, "bleibt", "test", None, trocken=True)

    monkeypatch.setattr(hausmeister, "_aufraeumen", schein_aufraeumen)

    for _ in range(3):
        aktuell = []
        rund = hausmeister.rundgang(loeschen=False, max_kandidaten=2)
        assert rund.gelaufen
        geprueft.append(list(aktuell))

    assert geprueft[0] == ["wt-0", "wt-1"]
    assert geprueft[1] == ["wt-2", "wt-3"]
    assert geprueft[2][0] == "wt-4"
    # Alle 5 Kandidaten wurden über die Läufe hinweg besucht
    assert {name for lauf in geprueft for name in lauf} == {o.name for o in ordner}


# --- 4. Cron-Speichergrenze (Linux) & install.sh ---------------------------------------------


def test_1026_scope_speicher_praefix_mit_und_ohne_systemd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(speicher.sys, "platform", "linux")
    mit = speicher.scope_speicher_praefix(
        memory_max="2G",
        swap_max="0",
        uid=1000,
        hat=lambda name: f"/usr/bin/{name}" if name == "systemd-run" else None,
        bus_da=lambda pfad: str(pfad) == "/run/user/1000/bus",
    )
    assert "systemd-run" in mit
    assert "--user" in mit and "--scope" in mit
    assert "MemoryMax=2G" in mit
    assert "MemorySwapMax=0" in mit
    assert "XDG_RUNTIME_DIR=/run/user/1000" in mit
    assert "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus" in mit

    # Ohne User-Bus → sauberer Rückfall ohne Absturz
    ohne_bus = speicher.scope_speicher_praefix(
        memory_max="2G",
        swap_max="0",
        uid=1000,
        hat=lambda name: "/usr/bin/systemd-run",
        bus_da=lambda _pfad: False,
    )
    assert ohne_bus == []

    # Nicht-Linux (Windows) → leer
    monkeypatch.setattr(speicher.sys, "platform", "win32")
    assert speicher.scope_speicher_praefix(memory_max="2G", swap_max="0", uid=1000) == []


def test_1026_cron_einrichten_setzt_speichergrenze(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gespeichert: list[str] = []

    def schein_crontab(*args: str, eingabe: str | None = None) -> subprocess.CompletedProcess[str]:
        if args == ("-l",):
            return subprocess.CompletedProcess(["crontab", "-l"], 0, gespeichert[-1] if gespeichert else "", "")
        gespeichert.append(eingabe or "")
        return subprocess.CompletedProcess(["crontab", "-"], 0, "", "")

    monkeypatch.setattr(aufpasser, "_crontab", schein_crontab)
    monkeypatch.setattr(
        speicher,
        "scope_speicher_praefix",
        lambda **_kw: [
            "env",
            "XDG_RUNTIME_DIR=/run/user/1000",
            "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus",
            "systemd-run",
            "--user",
            "--scope",
            "--quiet",
            "-p",
            "MemoryMax=2G",
            "-p",
            "MemorySwapMax=0",
            "--",
        ],
    )
    zustand = tmp_path / "zustand"
    meldung = aufpasser.cron_einrichten(zustand, python="/usr/bin/python3", skript=Path("/opt/aufpasser.py"))
    assert "Cron eingerichtet:" in meldung
    zeile = gespeichert[-1].strip()
    assert "systemd-run --user --scope" in zeile
    assert "-p MemoryMax=2G -p MemorySwapMax=0 -- /usr/bin/python3 /opt/aufpasser.py" in zeile
    assert zeile.endswith(aufpasser.CRON_MARKE)
    # Idempotent beim zweiten Aufruf
    assert aufpasser.cron_einrichten(zustand, python="/usr/bin/python3", skript=Path("/opt/aufpasser.py")).startswith(
        "Cron unverändert:"
    )


def test_1026_install_sh_aktualisiert_vorhandenen_aufpasser_cron() -> None:
    inhalt = (SKILL / "install.sh").read_text(encoding="utf-8")
    assert "--cron-einrichten" in inhalt
