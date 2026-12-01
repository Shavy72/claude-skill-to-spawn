"""#1000: install.ps1 aktualisiert bestehende Profil-Funktionen (bau/wache/sessions) über Marker-Block, idempotent."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
INSTALL_PS1 = SKILL / "install.ps1"
PWSH = shutil.which("pwsh") or shutil.which("powershell")
MARKER_START = "# >>> to-spawn >>>"
MARKER_ENDE = "# <<< to-spawn <<<"


def _umgebung(heim: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(heim),
            "USERPROFILE": str(heim),
            "XDG_CONFIG_HOME": str(heim / ".config"),
            "PYTHONIOENCODING": "utf-8",
            "TO_SPAWN_PY": sys.executable,
        }
    )
    return env


def _install_ps1_lauf(heim: Path, profil: Path) -> subprocess.CompletedProcess[str]:
    assert PWSH, "pwsh/powershell fehlt"
    befehl = [
        PWSH,
        "-NoProfile",
        "-File",
        str(INSTALL_PS1),
        "-Skills",
        str(heim / ".claude" / "skills"),
        "-ClaudeMd",
        str(heim / ".claude" / "CLAUDE.md"),
        "-Profil",
        str(profil),
    ]
    return subprocess.run(
        befehl,
        env=_umgebung(heim),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )


def test_install_ps1_hat_marker_block_fuer_profil_funktionen() -> None:
    """Struktur-Prüfung (läuft auch ohne pwsh): Marker-Block und -Profil-Parameter sind vorhanden."""
    text = INSTALL_PS1.read_text(encoding="utf-8-sig")
    assert MARKER_START in text, "Start-Marker '# >>> to-spawn >>>' fehlt in install.ps1"
    assert MARKER_ENDE in text, "End-Marker '# <<< to-spawn <<<' fehlt in install.ps1"
    assert "[string]$Profil" in text, "Parameter -Profil fehlt in install.ps1"
    # Alle drei Profil-Funktionen liegen innerhalb des Marker-Blocks.
    m = re.search(rf"(?m)^{re.escape(MARKER_START)}\r?\n(.*?)^{re.escape(MARKER_ENDE)}", text, re.DOTALL)
    assert m, "Marker-Block in install.ps1 nicht zusammenhängend"
    block = m.group(1)
    for fn in ("bau", "wache", "sessions"):
        assert f"function {fn} {{" in block, f"function {fn} fehlt im Marker-Block"


@pytest.mark.skipif(not PWSH, reason="pwsh/powershell fehlt — Live-Prüfung läuft auf Windows/mit pwsh")
def test_install_ps1_aktualisiert_altes_profil_und_ist_idempotent(tmp_path: Path) -> None:
    """#1000: Altes Profil mit bau/wache ohne Weiterleitung + eigenem Inhalt wird sauber aktualisiert und bleibt idempotent."""
    heim = tmp_path / "heim"
    heim.mkdir()
    profil = tmp_path / "profile.ps1"
    altes_profil = (
        "# Benutzerdefinierter Vorspann\n"
        "Set-Alias ll Get-ChildItem\n"
        "\n"
        "# --- to-spawn (github.com/Shavy72/claude-skill-to-spawn): läuft in jedem Repo mit ./scripts/bau.py ---\n"
        "function bau {\n"
        '    if (-not (Test-Path "./scripts/bau.py")) { Write-Error "ALT_OHNE_WEITERLEITUNG_BAU"; return }\n'
        '    python "./scripts/bau.py" @args\n'
        "}\n"
        "function wache {\n"
        '    if (-not (Test-Path "./scripts/wache.py")) { Write-Error "ALT_OHNE_WEITERLEITUNG_WACHE"; return }\n'
        '    python "./scripts/wache.py" @args\n'
        "}\n"
        "\n"
        "function meine_eigene_funktion {\n"
        '    Write-Host "Benutzerinhalt bleibt erhalten"\n'
        "}\n"
    )
    profil.write_text(altes_profil, encoding="utf-8")

    lauf1 = _install_ps1_lauf(heim, profil)
    assert lauf1.returncode == 0, lauf1.stdout + lauf1.stderr
    nach_lauf1 = profil.read_text(encoding="utf-8-sig")

    assert nach_lauf1.count(MARKER_START) == 1, nach_lauf1
    assert nach_lauf1.count(MARKER_ENDE) == 1, nach_lauf1
    assert "ALT_OHNE_WEITERLEITUNG_BAU" not in nach_lauf1
    assert "ALT_OHNE_WEITERLEITUNG_WACHE" not in nach_lauf1
    assert len(re.findall(r"(?m)^\s*function bau\b", nach_lauf1)) == 1
    assert len(re.findall(r"(?m)^\s*function wache\b", nach_lauf1)) == 1
    assert len(re.findall(r"(?m)^\s*function sessions\b", nach_lauf1)) == 1
    for skript in ("bau.py", "wache.py", "sessions_stand.py"):
        assert f"\\.claude\\skills\\to-spawn\\skripte\\{skript}" in nach_lauf1
    assert "# Benutzerdefinierter Vorspann" in nach_lauf1
    assert "Set-Alias ll Get-ChildItem" in nach_lauf1
    assert "function meine_eigene_funktion {" in nach_lauf1
    assert 'Write-Host "Benutzerinhalt bleibt erhalten"' in nach_lauf1

    # Zweiter Lauf: vollständig idempotent, kein Doppel-Block, keine neuen Leerzeilen.
    lauf2 = _install_ps1_lauf(heim, profil)
    assert lauf2.returncode == 0, lauf2.stdout + lauf2.stderr
    nach_lauf2 = profil.read_text(encoding="utf-8-sig")
    assert nach_lauf2 == nach_lauf1
    assert nach_lauf2.count(MARKER_START) == 1
    assert nach_lauf2.count(MARKER_ENDE) == 1


@pytest.mark.skipif(not PWSH, reason="pwsh/powershell fehlt — Live-Prüfung läuft auf Windows/mit pwsh")
def test_install_ps1_ersetzt_vorhandenen_veralteten_marker_block(tmp_path: Path) -> None:
    """#1000: Bestehender Marker-Block mit veraltetem Inhalt wird an Ort und Stelle ersetzt."""
    heim = tmp_path / "heim"
    heim.mkdir()
    profil = tmp_path / "profile.ps1"
    vorher = (
        "# Eigener Teil davor\n"
        f"{MARKER_START}\n"
        'function bau { Write-Host "VERALTETER_MARKER_INHALT" }\n'
        f"{MARKER_ENDE}\n"
        "# Eigener Teil danach\n"
    )
    profil.write_text(vorher, encoding="utf-8")

    lauf = _install_ps1_lauf(heim, profil)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr
    text = profil.read_text(encoding="utf-8-sig")

    assert "VERALTETER_MARKER_INHALT" not in text
    assert text.count(MARKER_START) == 1
    assert text.count(MARKER_ENDE) == 1
    assert text.index("# Eigener Teil davor") < text.index(MARKER_START) < text.index("# Eigener Teil danach")
    assert "\\.claude\\skills\\to-spawn\\skripte\\bau.py" in text


@pytest.mark.skipif(not PWSH, reason="pwsh/powershell fehlt — Live-Prüfung läuft auf Windows/mit pwsh")
def test_install_ps1_aktualisierte_bau_funktion_nutzt_skill_skript_rueckfall(tmp_path: Path) -> None:
    """#1000: Nach Aktualisierung eines alten Profils leitet `bau` ohne ./scripts/bau.py auf das Skill-Skript weiter."""
    heim = tmp_path / "heim"
    heim.mkdir()
    profil = tmp_path / "profile.ps1"
    profil.write_text(
        'function bau { Write-Error "ALT_KAPUTT"; return }\n',
        encoding="utf-8",
    )

    lauf = _install_ps1_lauf(heim, profil)
    assert lauf.returncode == 0, lauf.stdout + lauf.stderr

    # Attrappen-Skill-Skript im Zielpfad, damit der Aufruf lokal und schnell prüfbar ist.
    skill_bau = heim / ".claude" / "skills" / "to-spawn" / "skripte" / "bau.py"
    skill_bau.write_text("import sys\nprint('SKILL_BAU_OK', *sys.argv[1:])\n", encoding="utf-8")
    arbeitsordner = tmp_path / "leeres_repo"
    arbeitsordner.mkdir()

    # Profil laden und `bau` ausführen (ohne ./scripts/bau.py im Arbeitsordner).
    # Unter Linux löst PowerShell Backslashes in Test-Path auf, Python erwartet jedoch Slash-Pfade.
    befehl = f'. "{profil}"; bau 42 --dry-run'
    pruef = subprocess.run(
        [PWSH, "-NoProfile", "-Command", befehl],
        cwd=arbeitsordner,
        env=_umgebung(heim),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=60,
    )
    assert "ALT_KAPUTT" not in (pruef.stdout + pruef.stderr)
    if sys.platform == "win32":
        assert pruef.returncode == 0, pruef.stdout + pruef.stderr
        assert "SKILL_BAU_OK 42 --dry-run" in pruef.stdout, pruef.stdout + pruef.stderr
    else:
        assert re.search(r"skripte\\+bau\.py", pruef.stdout + pruef.stderr), pruef.stdout + pruef.stderr
