"""Regressionstests für die 4 Live-Funde aus Probe 10 (Windows PC + Linux Bau-Server).

1. ``spawn_local.ps1`` startet Tabs direkt über ``python '<skript>' …`` statt über fragile
   Shell-Profil-Funktionen (``bau``/``wache``/``leitstand``); Prozess- und Tab-Erkennung
   (``ticket_tab_aus_zeile``, ``pc_wache_spec_aus_zeile``, ``_pc_wache_tab_spec_aus_zeile``,
   ``pc_fenster.lauf_aus``) bleibt 100 % kompatibel.
2. ``install.ps1`` aktualisiert auch veraltete ``function aufseher`` auf den Skill-Rückfall
   und warnt bei veralteten Funktionen in einem abweichenden Schatten-Profil
   (``$PROFILE.CurrentUserCurrentHost``), ohne fremde Zeilen zu löschen.
3. ``aufpasser._windows_python()`` trägt nie ein Wegwerf-/venv-Python (``uv\\cache``,
   ``Temp``, ``.venv``) in die dauerhafte Windows-Aufgabe ein, solange ein stabiles
   ``base_prefix``- oder ``PATH``-``pythonw.exe`` existiert.
4. ``aufpasser.CRON_TAKT`` läuft alle 5 Minuten (``*/5 * * * *`` statt ``*/15 * * * *``)
   und ``cron_einrichten()`` stellt bestehende ``*/15``-Zeilen sauber auf ``*/5`` um.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from to_spawn import (
    aufpasser,
    hausmeister,
    hausmeister_aufgabe,
    pc_fenster,
    prozessbaum,
    spawn,
    speicher,
    starter,
    taktgeber,
    wecker,
)

SKILL = Path(__file__).resolve().parent.parent

SPAWN_LOCAL = SKILL / "spawn_local.ps1"
INSTALL_PS1 = SKILL / "install.ps1"
PWSH = shutil.which("pwsh")
PY = shutil.which("python") or shutil.which("python3")

_FT = 11644473600.0
_T0 = 1_795_000_000.0


def _ft(unix: float) -> int:
    return int((unix + _FT) * 1e7)


def _popen_flags() -> dict[str, int]:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {}


# --- BUG 1: spawn_local.ps1 direkter Python-Start + Prozesserkennung ---------


def test_bug1_spawn_local_statisch_nutzt_direkten_skript_aufruf_ohne_profil_funktion() -> None:
    """``spawn_local.ps1`` ruft im ``-Command`` nie bloßes ``$c`` (Profil-Funktion) auf."""
    text = SPAWN_LOCAL.read_text(encoding="utf-8-sig")
    assert '"$c && & {' not in text, "spawn_local.ps1 darf im Tab nicht mehr die Profil-Funktion $c aufrufen"
    assert "Set-Item Env:TO_SPAWN_REPO" in text, "Skill-Rückfall im Tab muss TO_SPAWN_REPO setzen"
    assert "leitstand.py" in text and "wache.py" in text and "bau.py" in text
    assert re.search(r"bau\\\.py\[", text), "Duplikat-Erkennung muss auch gequotete bau.py-Pfade treffen"


SPEC_PROBE = 9410
TICKET_A = 9411
TICKET_B = 9412


def _trockenlauf_spawn_local(
    tmp_path: Path,
    *,
    mit_repo_scripts: bool,
    tickets: tuple[int, ...] = (TICKET_A, TICKET_B),
    leitstand_aktiv: bool = True,
) -> tuple[str, Path, Path]:
    """Führt ``spawn_local.ps1 -DryRun`` gegen ein Probe-Repo mit/ohne ``scripts/`` aus."""
    skill = tmp_path / "skill"
    (skill / "skripte").mkdir(parents=True)
    shutil.copy(SPAWN_LOCAL, skill / "spawn_local.ps1")
    (skill / "skripte" / "bau.py").write_text(
        "import os, sys\nprint('SKILL_BAU_OK', sys.argv[1], os.environ.get('TO_SPAWN_REPO', ''))\n",
        encoding="utf-8",
    )
    (skill / "skripte" / "wache.py").write_text(
        "import os, sys\nprint('SKILL_WACHE_OK', sys.argv[1], os.environ.get('TO_SPAWN_REPO', ''))\n",
        encoding="utf-8",
    )
    (skill / "skripte" / "leitstand.py").write_text(
        f"import sys\nif len(sys.argv) > 2 and sys.argv[2] == 'aktiv': sys.exit({0 if leitstand_aktiv else 5})\n"
        "print('SKILL_LEITSTAND_OK', *sys.argv[1:])\n",
        encoding="utf-8",
    )
    (skill / "to_spawn.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "class config:\n"
        "    @staticmethod\n"
        "    def lade(repo): return repo\n"
        "    @staticmethod\n"
        "    def pfad(repo, name): return Path(repo) / 'docs' / 'agents' / 'manifests'\n"
        "if __name__ == '__main__':\n"
        "    if sys.argv[1] == 'zu-bauen':\n"
        "        for t in os.environ['PROBE_TICKETS'].split(','):\n"
        "            if t: print(t)\n"
        "    sys.exit(0)\n",
        encoding="utf-8",
    )

    repo = tmp_path / "mein repo"
    manifeste = repo / "docs" / "agents" / "manifests"
    manifeste.mkdir(parents=True)
    (manifeste / f"spec-{SPEC_PROBE}.json").write_text(
        json.dumps({"spec": SPEC_PROBE, "feature": "Probe", "tickets": {str(t): {"title": f"T{t}"} for t in tickets}}),
        encoding="utf-8",
    )
    if mit_repo_scripts:
        (repo / "scripts").mkdir(parents=True)
        (repo / "scripts" / "bau.py").write_text("import sys; print('REPO_BAU_OK', sys.argv[1])\n", encoding="utf-8")
        (repo / "scripts" / "wache.py").write_text(
            "import sys; print('REPO_WACHE_OK', sys.argv[1])\n", encoding="utf-8"
        )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "wt.cmd").write_text("@echo off\r\n", encoding="utf-8")

    env = dict(os.environ)
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["PROBE_TICKETS"] = ",".join(str(t) for t in tickets)
    env["PYTHONIOENCODING"] = "utf-8"

    lauf = subprocess.run(
        [
            str(PWSH),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(skill / "spawn_local.ps1"),
            "-Spec",
            str(SPEC_PROBE),
            "-DryRun",
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
        **_popen_flags(),
    )
    ausgabe = lauf.stdout + lauf.stderr
    assert lauf.returncode == 0, ausgabe
    wt_zeilen = [z.strip() for z in lauf.stdout.splitlines() if z.strip().startswith("wt ")]
    assert len(wt_zeilen) == 1, ausgabe
    return wt_zeilen[0], skill, repo


@pytest.mark.skipif(sys.platform != "win32" or PWSH is None or PY is None, reason="Windows + pwsh + python nötig")
def test_bug1_spawn_local_frisches_repo_startet_skill_skripte_trotz_kaputtem_profil(tmp_path: Path) -> None:
    """Frisches Repo ohne ``./scripts/bau.py``: erzeugter Tab-Befehl ruft Skill-Skript direkt
    per ``python`` auf und ignoriert kaputte ``function bau``/``function wache`` im Profil."""
    wt_zeile, skill, repo = _trockenlauf_spawn_local(tmp_path, mit_repo_scripts=False, tickets=(TICKET_A, TICKET_B))
    befehle = re.findall(r'-Command "([^"]+)"', wt_zeile)
    assert len(befehle) == 4, wt_zeile  # wache, leitstand, bau A, bau B
    assert wt_zeile.count(";") == 3, wt_zeile

    for b in befehle:
        assert ";" not in b, f"Kein ';' im -Command erlaubt: {b}"
        assert not re.match(r"^(?:bau|wache|leitstand)\s+\d+", b), f"Darf keine Profil-Funktion aufrufen: {b}"
        assert f"Set-Item Env:TO_SPAWN_REPO '{repo}'" in b, b
        assert "$LASTEXITCODE -eq 0" in b and "exit 0" in b, b

    assert str(skill / "skripte" / "wache.py") in befehle[0] and f"' {SPEC_PROBE} " in befehle[0]
    assert str(skill / "skripte" / "leitstand.py") in befehle[1] and f"' {SPEC_PROBE} sitzung " in befehle[1]
    assert "Set-Item Env:PYTHONIOENCODING 'utf-8'" in befehle[1]
    assert str(skill / "skripte" / "bau.py") in befehle[2] and f"' {TICKET_A} " in befehle[2]
    assert str(skill / "skripte" / "bau.py") in befehle[3] and f"' {TICKET_B} " in befehle[3]

    # Live-Probe: vergiftete Profil-Funktionen definieren, dann den echten Tab-Befehl ausführen.
    gift = (
        'function bau { Write-Error "GIFT_BAU_PROFIL"; exit 99 }\n'
        'function wache { Write-Error "GIFT_WACHE_PROFIL"; exit 99 }\n'
        'function leitstand { Write-Error "GIFT_LEITSTAND_PROFIL"; exit 99 }\n'
    )
    for idx, erwartet in ((0, f"SKILL_WACHE_OK {SPEC_PROBE}"), (2, f"SKILL_BAU_OK {TICKET_A}")):
        lauf = subprocess.run(
            [str(PWSH), "-NoProfile", "-NoExit", "-Command", f"{gift}{befehle[idx]}"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            **_popen_flags(),
        )
        assert lauf.returncode == 0, lauf.stdout + lauf.stderr
        assert erwartet in lauf.stdout, lauf.stdout + lauf.stderr
        assert str(repo) in lauf.stdout, lauf.stdout + lauf.stderr
        assert "GIFT_" not in (lauf.stdout + lauf.stderr)


@pytest.mark.skipif(sys.platform != "win32" or PWSH is None or PY is None, reason="Windows + pwsh + python nötig")
def test_bug1_spawn_local_mit_repo_scripts_startet_repo_skripte_direkt(tmp_path: Path) -> None:
    """Repo mit ``./scripts/bau.py`` & ``wache.py``: nutzt direkt diese Pfade per ``python``."""
    wt_zeile, _skill, repo = _trockenlauf_spawn_local(
        tmp_path, mit_repo_scripts=True, tickets=(TICKET_A,), leitstand_aktiv=False
    )
    befehle = re.findall(r'-Command "([^"]+)"', wt_zeile)
    assert len(befehle) == 2, wt_zeile
    assert str(repo / "scripts" / "wache.py") in befehle[0]
    assert str(repo / "scripts" / "bau.py") in befehle[1]
    assert "TO_SPAWN_REPO" not in befehle[0]
    assert "TO_SPAWN_REPO" not in befehle[1]


def test_bug1_prozess_und_tab_erkennung_kompatibel_mit_direktem_python_tab() -> None:
    """Direkte ``python '<skript>' <N>``-Tabs (auch mit ``Set-Item Env:TO_SPAWN_REPO``-Vorspann)
    werden von ``prozessbaum``, ``pc_fenster`` und ``aufpasser`` exakt zugeordnet."""
    pwsh_bau = (
        r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command '
        r'"Set-Item Env:TO_SPAWN_REPO '
        r"'C:\dev\probe repo' && "
        r"python 'C:\Users\x\.claude\skills\to-spawn\skripte\bau.py' 42 "
        r'&& & { if ($LASTEXITCODE -eq 0) { exit 0 } }"'
    )
    py_bau = r'"C:\Python313\python.exe" "C:\Users\x\.claude\skills\to-spawn\skripte\bau.py" 42'
    claude_bau = r'"C:\Tools\claude.exe" --model opus'

    pwsh_wache = (
        r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command '
        r'"Set-Item Env:TO_SPAWN_REPO '
        r"'C:\dev\probe repo' && "
        r"python 'C:\Users\x\.claude\skills\to-spawn\skripte\wache.py' 7 "
        r'&& & { if ($LASTEXITCODE -eq 0) { exit 0 } }"'
    )
    py_wache = r'"C:\Python313\python.exe" "C:\Users\x\.claude\skills\to-spawn\skripte\wache.py" 7'

    assert prozessbaum.ticket_tab_aus_zeile(pwsh_bau) == 42
    assert prozessbaum.bau_ticket_aus_zeile(pwsh_bau) is None
    assert prozessbaum.bau_ticket_aus_zeile(py_bau) == 42
    assert prozessbaum.ticket_tab_aus_zeile(pwsh_wache) is None
    assert aufpasser.pc_wache_spec_aus_zeile(pwsh_wache) is None
    assert aufpasser.pc_wache_spec_aus_zeile(py_wache) == 7
    assert aufpasser._pc_wache_tab_spec_aus_zeile(pwsh_wache) == 7
    assert aufpasser._pc_wache_tab_spec_aus_zeile(pwsh_bau) is None

    prozesse: dict[int, tuple[int, str, int]] = {
        100: (4, r"C:\Program Files\WindowsApps\WindowsTerminal.exe", _ft(_T0 - 60)),
        200: (100, pwsh_bau, _ft(_T0 - 50)),
        201: (200, r"C:\Windows\System32\conhost.exe 0x4", _ft(_T0 - 50)),
        300: (200, py_bau, _ft(_T0 - 45)),
        400: (300, claude_bau, _ft(_T0 - 40)),
        500: (100, pwsh_wache, _ft(_T0 - 50)),
        501: (500, r"C:\Windows\System32\conhost.exe 0x4", _ft(_T0 - 50)),
        600: (500, py_wache, _ft(_T0 - 45)),
    }
    lauf = pc_fenster.lauf_aus(prozesse, 42)
    assert lauf.tab_pid == 200 and lauf.bau_pid == 300 and lauf.session_pid == 400
    assert pc_fenster.tab_pid_aus(prozesse, 42, 300) == 200

    gruppen = prozessbaum.ticket_bau_prozesse(prozesse)
    assert list(gruppen) == [42]
    assert gruppen[42].wurzeln == (200,)
    assert gruppen[42].tab_pids == (200,)
    assert gruppen[42].bau_pids == (300,)

    wache_pids = aufpasser.pc_wache_pids(prozesse, 7)
    assert wache_pids == (600,)
    wache_wurzeln, wache_alle = aufpasser._pc_wache_teilbaum(prozesse, wache_pids, 7, set())
    assert wache_wurzeln == (500,)
    assert set(wache_alle) >= {500, 600}


def test_bug1_wt_tab_befehl_setzt_to_spawn_repo_bei_skill_rueckfall(tmp_path: Path) -> None:
    """``spawn.wt_tab_befehl`` setzt ``TO_SPAWN_REPO`` ohne ``;``, wenn das Repo kein ``scripts/bau.py`` hat."""
    repo = tmp_path / "frisches repo"
    repo.mkdir()
    cmd = spawn.wt_tab_befehl(repo, 42, "")
    innen = cmd[cmd.index("-Command") + 1]
    assert ";" not in innen
    assert f"Set-Item Env:TO_SPAWN_REPO '{repo}'" in innen


# --- BUG 2: install.ps1 aufseher-Update + Schatten-Profil-Warnung ------------


def _install_env(heim: Path, *, schatten: Path | None = None) -> dict[str, str]:
    stub_bin = heim / "_stub_bin"
    stub_bin.mkdir(parents=True, exist_ok=True)
    # Kein Eingriff in die echte Windows-Aufgabenplanung (Hausmeister-Aufgabe) während des Tests.
    (stub_bin / "schtasks.cmd").write_text("@exit /b 0\r\n", encoding="utf-8")
    env = dict(os.environ)
    env.update(
        {
            "HOME": str(heim),
            "USERPROFILE": str(heim),
            "XDG_CONFIG_HOME": str(heim / ".config"),
            "PYTHONIOENCODING": "utf-8",
            "TO_SPAWN_PY": sys.executable,
            "PATH": str(stub_bin) + os.pathsep + env.get("PATH", ""),
        }
    )
    if schatten is not None:
        env["TO_SPAWN_SCHATTEN_PROFIL"] = str(schatten)
    else:
        env.pop("TO_SPAWN_SCHATTEN_PROFIL", None)
    return env


def _install_ps1(heim: Path, profil: Path, *, schatten: Path | None = None) -> subprocess.CompletedProcess[str]:
    assert PWSH, "pwsh fehlt"
    return subprocess.run(
        [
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
        ],
        env=_install_env(heim, schatten=schatten),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
        **_popen_flags(),
    )


@pytest.mark.skipif(not PWSH, reason="pwsh fehlt")
def test_bug2_install_ps1_aktualisiert_veraltetes_aufseher_mit_skill_rueckfall(tmp_path: Path) -> None:
    """Altes Profil mit ``function aufseher`` ohne Skill-Rückfall wird sauber aktualisiert und bleibt idempotent."""
    heim = tmp_path / "heim"
    heim.mkdir()
    profil = tmp_path / "profile.ps1"
    profil.write_text(
        "# Benutzer-Header\n"
        "function meine_hilfe { Write-Host 'BLEIBT' }\n\n"
        "# --- to-spawn Aufseher: alt ---\n"
        "function aufseher {\n"
        '    if (-not (Test-Path "./scripts/wache.py")) { Write-Error "ALT_AUFSEHER_OHNE_SKILL"; return }\n'
        '    python "./scripts/wache.py" @args\n'
        "}\n",
        encoding="utf-8",
    )

    lauf1 = _install_ps1(heim, profil)
    assert lauf1.returncode == 0, lauf1.stdout + lauf1.stderr
    text1 = profil.read_text(encoding="utf-8-sig")
    assert "ALT_AUFSEHER_OHNE_SKILL" not in text1, text1
    assert len(re.findall(r"(?m)^\s*function aufseher\b", text1)) == 1, text1
    assert "function meine_hilfe { Write-Host 'BLEIBT' }" in text1
    m_auf = re.search(r"function aufseher \{(.*?)\n\}", text1, re.DOTALL)
    assert m_auf and r"\.claude\skills\to-spawn\skripte\wache.py" in m_auf.group(1), text1

    # Zweiter Lauf: idempotent.
    lauf2 = _install_ps1(heim, profil)
    assert lauf2.returncode == 0, lauf2.stdout + lauf2.stderr
    assert profil.read_text(encoding="utf-8-sig") == text1

    # Echter Aufruf im leeren Repo ohne ./scripts/wache.py nutzt Skill-Skript.
    skill_wache = heim / ".claude" / "skills" / "to-spawn" / "skripte" / "wache.py"
    skill_wache.write_text("import sys\nprint('SKILL_AUFSEHER_OK', *sys.argv[1:])\n", encoding="utf-8")
    leeres_repo = tmp_path / "leer"
    leeres_repo.mkdir()
    pruef = subprocess.run(
        [PWSH, "-NoProfile", "-Command", f'. "{profil}"; aufseher 9 --dry-run'],
        cwd=leeres_repo,
        env=_install_env(heim),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
        **_popen_flags(),
    )
    assert "ALT_AUFSEHER_OHNE_SKILL" not in (pruef.stdout + pruef.stderr)
    if sys.platform == "win32":
        assert pruef.returncode == 0, pruef.stdout + pruef.stderr
        assert "SKILL_AUFSEHER_OK 9 --dry-run" in pruef.stdout, pruef.stdout + pruef.stderr


@pytest.mark.skipif(not PWSH, reason="pwsh fehlt")
def test_bug2_install_ps1_warnt_bei_veraltetem_schatten_profil_ohne_loeschen(tmp_path: Path) -> None:
    """Abweichendes ``$PROFILE.CurrentUserCurrentHost`` mit veralteten Funktionen erzeugt Warnung,
    lässt die Datei aber unberührt; aktuelles Schatten-Profil warnt nicht."""
    heim = tmp_path / "heim"
    heim.mkdir()
    profil = tmp_path / "profile.ps1"
    schatten = tmp_path / "Microsoft.PowerShell_profile.ps1"
    schatten_inhalt = (
        "# Eigene Zeile des Nutzers\n"
        "Set-Alias g git\n"
        "function bau {\n"
        '    if (-not (Test-Path "./scripts/bau.py")) { Write-Error "kein ./scripts/bau.py"; return }\n'
        '    python "./scripts/bau.py" @args\n'
        "}\n"
        "function wache {\n"
        '    if (-not (Test-Path "./scripts/wache.py")) { Write-Error "kein ./scripts/wache.py"; return }\n'
        '    python "./scripts/wache.py" @args\n'
        "}\n"
    )
    schatten.write_text(schatten_inhalt, encoding="utf-8")

    lauf = _install_ps1(heim, profil, schatten=schatten)
    ausgabe = lauf.stdout + lauf.stderr
    assert lauf.returncode == 0, ausgabe
    assert str(schatten.resolve()) in ausgabe, f"Warnung muss Pfad des Schatten-Profils nennen: {ausgabe}"
    assert "bau" in ausgabe and "wache" in ausgabe, ausgabe
    assert "Schatten-Profil" in ausgabe, ausgabe
    assert schatten.read_text(encoding="utf-8") == schatten_inhalt, "Schatten-Profil darf nie verändert werden"

    # Aktuelles Schatten-Profil (mit Skill-Rückfall) erzeugt KEINE Warnung.
    schatten_aktuell = tmp_path / "Microsoft.PowerShell_profile_ok.ps1"
    schatten_aktuell.write_text(
        "function bau {\n"
        '    if (-not (Test-Path "./scripts/bau.py") -and (Test-Path "$env:USERPROFILE\\.claude\\skills\\to-spawn\\skripte\\bau.py")) '
        '{ python "$env:USERPROFILE\\.claude\\skills\\to-spawn\\skripte\\bau.py" @args; return }\n'
        "}\n",
        encoding="utf-8",
    )
    lauf_ok = _install_ps1(heim, profil, schatten=schatten_aktuell)
    ausgabe_ok = lauf_ok.stdout + lauf_ok.stderr
    assert lauf_ok.returncode == 0, ausgabe_ok
    assert "Schatten-Profil" not in ausgabe_ok, ausgabe_ok


@pytest.mark.skipif(not PWSH, reason="pwsh fehlt")
def test_bug2_install_ps1_aufseher_ast_kommentar_und_doppeltes_leerzeichen(tmp_path: Path) -> None:
    """``install.ps1`` prüft ``function aufseher`` rein per PowerShell-AST:
    (a) Kommentar ``# function aufseher`` ohne echte Definition → installiert ``function aufseher``.
    (b) ``function  aufseher`` (doppeltes Leerzeichen) ohne Rückfall → ersetzt sauber ohne Duplikat.
    """
    # (a) Nur Kommentar, keine echte Funktionsdefinition.
    heim_a = tmp_path / "heim_a"
    heim_a.mkdir()
    profil_a = tmp_path / "profile_kommentar.ps1"
    profil_a.write_text(
        "# Hinweis: function aufseher startet den Aufseher\nSet-Alias ll Get-ChildItem\n",
        encoding="utf-8",
    )
    lauf_a1 = _install_ps1(heim_a, profil_a)
    assert lauf_a1.returncode == 0, lauf_a1.stdout + lauf_a1.stderr
    text_a1 = profil_a.read_text(encoding="utf-8-sig")
    assert "# Hinweis: function aufseher startet den Aufseher" in text_a1, text_a1
    assert len(re.findall(r"(?mi)^\s*function\s+aufseher\b", text_a1)) == 1, text_a1
    m_a = re.search(r"function aufseher \{(.*?)\n\}", text_a1, re.DOTALL)
    assert m_a and r"\.claude\skills\to-spawn\skripte\wache.py" in m_a.group(1), text_a1

    lauf_a2 = _install_ps1(heim_a, profil_a)
    assert lauf_a2.returncode == 0, lauf_a2.stdout + lauf_a2.stderr
    assert profil_a.read_text(encoding="utf-8-sig") == text_a1

    # (b) Doppeltes Leerzeichen in alter Definition ohne Skill-Rückfall.
    heim_b = tmp_path / "heim_b"
    heim_b.mkdir()
    profil_b = tmp_path / "profile_doppel_leer.ps1"
    profil_b.write_text(
        "# Eigener Vorspann\n"
        "function  aufseher {\n"
        '    if (-not (Test-Path "./scripts/wache.py")) { Write-Error "DOPPEL_LEER_ALT"; return }\n'
        '    python "./scripts/wache.py" @args\n'
        "}\n",
        encoding="utf-8",
    )
    lauf_b1 = _install_ps1(heim_b, profil_b)
    assert lauf_b1.returncode == 0, lauf_b1.stdout + lauf_b1.stderr
    text_b1 = profil_b.read_text(encoding="utf-8-sig")
    assert "DOPPEL_LEER_ALT" not in text_b1, text_b1
    assert len(re.findall(r"(?mi)^\s*function\s+aufseher\b", text_b1)) == 1, text_b1
    m_b = re.search(r"function aufseher \{(.*?)\n\}", text_b1, re.DOTALL)
    assert m_b and r"\.claude\skills\to-spawn\skripte\wache.py" in m_b.group(1), text_b1

    lauf_b2 = _install_ps1(heim_b, profil_b)
    assert lauf_b2.returncode == 0, lauf_b2.stdout + lauf_b2.stderr
    assert profil_b.read_text(encoding="utf-8-sig") == text_b1


# --- BUG 3: aufpasser._windows_python() vermeidet uv\cache / .venv / Temp ---


def test_bug3_windows_python_vermeidet_uv_cache_und_nimmt_base_prefix_pythonw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Läuft ``to_spawn.py`` aus ``uv\\cache`` oder ``.venv``, wählt ``_windows_python()``
    ``Path(sys.base_prefix) / 'pythonw.exe'`` statt des Wegwerf-Interpreters."""
    basis = tmp_path / "Python313"
    basis.mkdir()
    basis_pyw = basis / "pythonw.exe"
    basis_pyw.write_text("", encoding="utf-8")

    uv_py = tmp_path / "AppData" / "Local" / "uv" / "cache" / "archive-v0" / "abc123" / "Scripts" / "python.exe"
    uv_py.parent.mkdir(parents=True)
    uv_py.write_text("", encoding="utf-8")

    monkeypatch.setattr(aufpasser.sys, "executable", str(uv_py))
    monkeypatch.setattr(aufpasser.sys, "prefix", str(uv_py.parent.parent))
    monkeypatch.setattr(aufpasser.sys, "base_prefix", str(basis))
    # ``tmp_path`` kann unter Temp liegen: hier testen wir explizit den stabilen ``base_prefix``-Fall.
    monkeypatch.setattr(
        aufpasser, "_ist_fluechtiges_python", lambda p: "uv" in str(p).lower() and "cache" in str(p).lower()
    )

    gewaehlt = aufpasser._windows_python()
    assert gewaehlt == str(basis_pyw)
    assert "uv" not in gewaehlt.lower()


def test_bug3_windows_python_ueberspringt_ephemeres_which_und_findet_stabiles_pythonw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne ``pythonw.exe`` in ``base_prefix`` wird ``shutil.which('pythonw.exe')`` außerhalb
    von ``uv\\cache``/``Temp``/``.venv`` gewählt."""
    venv_dir = tmp_path / "projekt" / ".venv" / "Scripts"
    venv_dir.mkdir(parents=True)
    venv_py = venv_dir / "python.exe"
    venv_pyw = venv_dir / "pythonw.exe"
    venv_py.write_text("", encoding="utf-8")
    venv_pyw.write_text("", encoding="utf-8")

    leer_basis = tmp_path / "leere_basis"
    leer_basis.mkdir()

    echtes_dir = tmp_path / "SystemPython313"
    echtes_dir.mkdir()
    echtes_pyw = echtes_dir / "pythonw.exe"
    echtes_pyw.write_text("", encoding="utf-8")

    monkeypatch.setattr(aufpasser.sys, "executable", str(venv_py))
    monkeypatch.setattr(aufpasser.sys, "prefix", str(venv_dir.parent))
    monkeypatch.setattr(aufpasser.sys, "base_prefix", str(leer_basis))
    monkeypatch.setenv("PATH", f"{venv_dir}{os.pathsep}{echtes_dir}")
    # Simuliere nicht-ephemeres SystemPython313 (tmp_path selbst kann /tmp oder \Temp enthalten).
    orig_fluechtig = aufpasser._ist_fluechtiges_python
    monkeypatch.setattr(
        aufpasser,
        "_ist_fluechtiges_python",
        lambda p: False if str(echtes_dir).lower() in str(p).lower() else orig_fluechtig(p),
    )

    def fake_which(name: str, path: str | None = None) -> str | None:
        if name.lower() != "pythonw.exe":
            return None
        suchpfad = os.environ.get("PATH", "") if path is None else path
        for eintrag in suchpfad.split(os.pathsep):
            kandidat = Path(eintrag) / "pythonw.exe"
            if kandidat.is_file():
                return str(kandidat)
        return None

    monkeypatch.setattr(shutil, "which", fake_which)

    assert aufpasser._windows_python() == str(echtes_pyw)
    # Explizit übergebenes Python gewinnt immer (z. B. Tests mit tmp_path).
    assert aufpasser._windows_python(str(venv_py)) == str(venv_py)


def test_bug3_ist_fluechtiges_python_erkennt_uv_cache_temp_venv_und_schont_system_python() -> None:
    """Reine Pfad-Prüfung (Windows- und POSIX-Pfade, ohne False-Positives auf Benutzernamen)."""
    assert aufpasser._ist_fluechtiges_python(r"C:\Users\d4veg\AppData\Local\uv\cache\archive-v0\abc\Scripts\python.exe")
    assert aufpasser._ist_fluechtiges_python(r"C:\dev\repo\.venv\Scripts\python.exe")
    assert aufpasser._ist_fluechtiges_python(r"C:\Users\d4veg\AppData\Local\Temp\x\python.exe")
    assert aufpasser._ist_fluechtiges_python("/tmp/pytest-1/venv/bin/python")
    assert not aufpasser._ist_fluechtiges_python(r"C:\Python313\python.exe")
    assert not aufpasser._ist_fluechtiges_python(
        r"C:\Users\tempuser\AppData\Local\Programs\Python\Python313\pythonw.exe"
    )
    assert not aufpasser._ist_fluechtiges_python(
        r"C:\Users\d4veg\AppData\Roaming\uv\python\cpython-3.13.1-windows-x86_64-none\pythonw.exe"
    )


def test_bug3_windows_python_system_python_und_letzter_rueckfall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Normales System-Python bleibt unverändert; fehlt jedes stabile Python, bleibt ``sys.executable``."""
    sys_py = r"C:\Python313\python.exe"
    monkeypatch.setattr(aufpasser.sys, "executable", sys_py)
    monkeypatch.setattr(aufpasser.sys, "prefix", r"C:\Python313")
    monkeypatch.setattr(aufpasser.sys, "base_prefix", r"C:\Python313")
    assert aufpasser._windows_python() == sys_py

    ephemer = tmp_path / "uv" / "cache" / "archive-v0" / "Scripts" / "python.exe"
    ephemer.parent.mkdir(parents=True)
    ephemer.write_text("", encoding="utf-8")
    monkeypatch.setattr(aufpasser.sys, "executable", str(ephemer))
    monkeypatch.setattr(aufpasser.sys, "prefix", str(ephemer.parent.parent))
    monkeypatch.setattr(aufpasser.sys, "base_prefix", str(tmp_path / "fehlt"))
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)
    assert aufpasser._windows_python() == str(ephemer)


def test_bug3_stabile_pythonw_aus_path_verwirft_relatives_pythonw_in_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relatives ``.\\pythonw.exe`` in einem ``Temp``-Arbeitsordner wird vor der
    Flüchtigkeits-Prüfung aufgelöst und übersprungen; stabiles ``pythonw.exe`` aus ``PATH`` gewinnt."""
    temp_ordner = tmp_path / "Temp" / "probe"
    temp_ordner.mkdir(parents=True)
    (temp_ordner / "pythonw.exe").write_text("", encoding="utf-8")

    echtes_dir = tmp_path / "SystemPython313"
    echtes_dir.mkdir()
    echtes_pyw = echtes_dir / "pythonw.exe"
    echtes_pyw.write_text("", encoding="utf-8")

    rel_pyw = r".\pythonw.exe" if os.name == "nt" else "./pythonw.exe"
    monkeypatch.chdir(temp_ordner)
    monkeypatch.setenv("PATH", f".{os.pathsep}{echtes_dir}")
    orig_fluechtig = aufpasser._ist_fluechtiges_python
    monkeypatch.setattr(
        aufpasser,
        "_ist_fluechtiges_python",
        lambda p: False if str(echtes_dir.resolve()).lower() in str(p).lower() else orig_fluechtig(p),
    )

    def fake_which(name: str, path: str | None = None) -> str | None:
        if name.lower() != "pythonw.exe":
            return None
        if path is None:
            return rel_pyw
        for eintrag in path.split(os.pathsep):
            if eintrag == ".":
                return rel_pyw
            kandidat = Path(eintrag) / "pythonw.exe"
            if kandidat.is_file():
                return str(kandidat)
        return None

    monkeypatch.setattr(shutil, "which", fake_which)
    assert aufpasser._stabile_pythonw_aus_path() == str(echtes_pyw.resolve())

    # Simuliert Windows-``shutil.which``, das ``os.curdir`` (``.``) auch bei gefiltertem ``path`` voranstellt.
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, path=None: rel_pyw if name.lower() == "pythonw.exe" else None,
    )
    assert aufpasser._stabile_pythonw_aus_path() == str(echtes_pyw.resolve())

    # Ohne stabiles Ziel im PATH wird relatives ``.\pythonw.exe`` in Temp verworfen (None).
    monkeypatch.setenv("PATH", ".")
    assert aufpasser._stabile_pythonw_aus_path() is None


def _uv_cache_und_basis_einrichten(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    """Richtet eine simulierte ``uv\\cache``-venv mit stabilem ``base_prefix`` ein."""
    basis = tmp_path / "Python313"
    basis.mkdir(exist_ok=True)
    basis_py = basis / "python.exe"
    basis_pyw = basis / "pythonw.exe"
    basis_py.write_text("", encoding="utf-8")
    basis_pyw.write_text("", encoding="utf-8")

    uv_dir = tmp_path / "AppData" / "Local" / "uv" / "cache" / "archive-v0" / "abc123" / "Scripts"
    uv_dir.mkdir(parents=True, exist_ok=True)
    uv_py = uv_dir / "python.exe"
    uv_py.write_text("", encoding="utf-8")
    (uv_dir / "pythonw.exe").write_text("", encoding="utf-8")

    monkeypatch.setattr(sys, "executable", str(uv_py))
    monkeypatch.setattr(sys, "prefix", str(uv_dir.parent))
    monkeypatch.setattr(sys, "base_prefix", str(basis))

    def ist_uv(p: str | Path) -> bool:
        return "uv" in str(p).lower() and "cache" in str(p).lower()

    monkeypatch.setattr(starter, "ist_fluechtiges_python", ist_uv)
    monkeypatch.setattr(aufpasser, "_ist_fluechtiges_python", ist_uv)
    return basis_py, basis_pyw, uv_py


def test_bug3_hausmeister_aufgabe_vermeidet_uv_cache_und_nimmt_base_prefix_pythonw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``hausmeister_aufgabe.aufgabe_einrichten()`` aus ``uv\\cache`` registriert stabiles ``base_prefix\\pythonw.exe``."""
    _basis_py, basis_pyw, _uv_py = _uv_cache_und_basis_einrichten(tmp_path, monkeypatch)
    creates: list[list[str]] = []

    def fake_schtasks(args: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        if "/Query" in args:
            return subprocess.CompletedProcess(args, 1, "", "FEHLER: nicht gefunden")
        if "/Create" in args:
            creates.append(list(args))
            return subprocess.CompletedProcess(args, 0, "ERFOLGREICH", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(hausmeister_aufgabe, "_ist_windows", lambda: True)
    monkeypatch.setattr(hausmeister_aufgabe.subprocess, "run", fake_schtasks)
    monkeypatch.setattr(hausmeister, "altbestand_festhalten", lambda _o: tmp_path / "altbestand.json")
    monkeypatch.setattr(hausmeister, "_kandidaten", lambda: [])

    meldung = hausmeister_aufgabe.aufgabe_einrichten()
    assert "eingerichtet" in meldung, meldung
    assert len(creates) == 1
    tr = creates[0][creates[0].index("/TR") + 1]
    assert tr.startswith(f'"{basis_pyw}" '), tr
    assert "uv" not in tr.lower(), tr


def test_bug3_taktgeber_windows_aufgaben_und_cli_vermeiden_uv_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """``taktgeber.windows_aufgaben_einrichten()`` und CLI ``taktgeber-einrichten`` aus ``uv\\cache``
    registrieren stabiles ``base_prefix\\pythonw.exe`` für Taktgeber UND Aufpasser."""
    _basis_py, basis_pyw, _uv_py = _uv_cache_und_basis_einrichten(tmp_path, monkeypatch)
    monkeypatch.setattr(pc_fenster, "am_pc", lambda: True)
    monkeypatch.setattr(prozessbaum, "ohne_fenster", dict)

    creates: list[tuple[str, str]] = []

    def fake_schtasks(args: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        tn = args[args.index("/TN") + 1] if "/TN" in args else ""
        if "/Query" in args:
            return subprocess.CompletedProcess(args, 1, "", "FEHLER: nicht gefunden")
        if "/Create" in args:
            if "/XML" in args:
                xml_text = Path(args[args.index("/XML") + 1]).read_bytes().decode("utf-16")
                creates.append((tn, xml_text))
            else:
                creates.append((tn, args[args.index("/TR") + 1]))
            return subprocess.CompletedProcess(args, 0, "ERFOLGREICH", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(taktgeber.subprocess, "run", fake_schtasks)
    repo = tmp_path / "repo"
    repo.mkdir()

    text = taktgeber.windows_aufgaben_einrichten(9410, repo)
    assert "eingerichtet" in text, text
    assert len(creates) == 2, creates
    for tn, inhalt in creates:
        assert str(basis_pyw) in inhalt, f"{tn}: {inhalt}"
        assert "uv" not in inhalt.lower(), f"{tn}: {inhalt}"

    creates.clear()
    args = argparse.Namespace(befehl="taktgeber-einrichten", spec=9411, repo_dir=str(repo), trocken=False)
    rc = taktgeber.cli_lauf(args)
    ausgabe = capsys.readouterr().out
    assert rc == 0, ausgabe
    assert len(creates) == 3, creates  # Anmelden + Takt + Aufpasser
    namen = {tn for tn, _ in creates}
    assert aufpasser.WINDOWS_AUFGABE_NAME in namen, namen
    for tn, inhalt in creates:
        assert str(basis_pyw) in inhalt, f"{tn}: {inhalt}"
        assert "uv" not in inhalt.lower(), f"{tn}: {inhalt}"


def test_bug3_wecker_windows_cron_einrichten_vermeidet_uv_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``wecker.WindowsWecker.cron_einrichten()`` aus ``uv\\cache`` registriert stabiles ``base_prefix\\pythonw.exe``."""
    _basis_py, basis_pyw, _uv_py = _uv_cache_und_basis_einrichten(tmp_path, monkeypatch)
    monkeypatch.setattr(prozessbaum, "ohne_fenster", dict)
    creates: list[list[str]] = []

    def fake_schtasks(args: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        if "/Query" in args:
            return subprocess.CompletedProcess(args, 1, "", "FEHLER: nicht gefunden")
        if "/Create" in args:
            creates.append(list(args))
            return subprocess.CompletedProcess(args, 0, "ERFOLGREICH", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(wecker.subprocess, "run", fake_schtasks)
    zustand = tmp_path / "wecker-zustand"
    kasten = wecker.WindowsWecker(zustand=zustand)
    meldung = kasten.cron_einrichten(zustand, takt_min=5, trocken=False)
    assert "eingerichtet" in meldung, meldung
    assert len(creates) == 1
    tr = creates[0][creates[0].index("/TR") + 1]
    assert tr.startswith(f'"{basis_pyw}" '), tr
    assert "uv" not in tr.lower(), tr


def test_bug3_stabiles_windows_python_konsole_fuer_ja_einrichten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``starter.stabiles_windows_python(konsole=True)`` liefert ``python.exe`` (nie ``pythonw.exe``)
    und ``install.ps1`` nutzt es für ``ja_einrichten --python``."""
    basis_py, _basis_pyw, _uv_py = _uv_cache_und_basis_einrichten(tmp_path, monkeypatch)
    gewaehlt = starter.stabiles_windows_python(konsole=True)
    assert gewaehlt == str(basis_py), gewaehlt
    assert gewaehlt.lower().endswith("python.exe")
    assert "pythonw.exe" not in gewaehlt.lower()
    assert "uv" not in gewaehlt.lower()

    install_text = INSTALL_PS1.read_text(encoding="utf-8-sig")
    assert "stabiles_windows_python(konsole=True)" in install_text


# --- BUG 4: aufpasser.CRON_TAKT = */5 + Umstellung alter */15-Zeilen ---------


def test_bug4_aufpasser_cron_takt_5_min_und_aktualisiert_alte_15_min_zeile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux-Aufpasser-Cron läuft alle 5 min (sichert M5 ≤ 15 min) und hebt alte ``*/15``-Zeilen an."""
    assert aufpasser.CRON_TAKT == "*/5 * * * *"

    ap = aufpasser.parser_fuellen(argparse.ArgumentParser())
    hilfe = ap.format_help()
    assert "alle 5 min" in hilfe, hilfe
    assert "alle 15 min" not in hilfe, hilfe

    zustand = tmp_path / "zustand"
    skript = Path("/opt/to-spawn/skripte/aufpasser.py")
    alte_crontab = (
        "0 3 * * * /usr/bin/backup.sh\n"
        f"*/15 * * * * /usr/bin/python3 {skript} >> {zustand}/{aufpasser.CRON_LOG} 2>&1  {aufpasser.CRON_MARKE}\n"
    )
    gespeichert: list[str] = [alte_crontab]

    def schein_crontab(*args: str, eingabe: str | None = None) -> subprocess.CompletedProcess[str]:
        if args == ("-l",):
            return subprocess.CompletedProcess(["crontab", "-l"], 0, gespeichert[-1], "")
        gespeichert.append(eingabe or "")
        return subprocess.CompletedProcess(["crontab", "-"], 0, "", "")

    monkeypatch.setattr(aufpasser, "_crontab", schein_crontab)
    monkeypatch.setattr(speicher, "scope_speicher_praefix", lambda **_kw: [])

    meldung1 = aufpasser.cron_einrichten(zustand, skript=skript, python="/usr/bin/python3")
    assert meldung1.startswith("Cron eingerichtet:")
    zeilen = gespeichert[-1].splitlines()
    assert "0 3 * * * /usr/bin/backup.sh" in zeilen
    auf_zeilen = [z for z in zeilen if aufpasser.CRON_MARKE in z]
    assert len(auf_zeilen) == 1, zeilen
    assert auf_zeilen[0].startswith("*/5 * * * * "), auf_zeilen[0]
    assert "*/15" not in auf_zeilen[0]

    # Sicherung der alten */15-Crontab wurde geschrieben.
    sicherungen = list(zustand.glob("crontab.vorher.*"))
    assert len(sicherungen) == 1
    assert "*/15 * * * *" in sicherungen[0].read_text(encoding="utf-8")

    # Zweiter Aufruf ist idempotent.
    meldung2 = aufpasser.cron_einrichten(zustand, skript=skript, python="/usr/bin/python3")
    assert meldung2.startswith("Cron unverändert:")
