"""Regressionstests für Session- und Launcher-Erkennung trotz ``bau.py`` im Startprompt.

``bau.py`` startet jede echte ``claude``- und ``agy``-Session mit der Ablöse-SOP im
Startprompt, die wörtlich ``bau.py`` und ``staffel_stop.py`` erwähnt. Diese Texte stehen
auf Linux (``/proc/<pid>/cmdline``) und Windows (Kernel-Kommandozeile) im Prozess-Befehl.

Die Erkennung darf deshalb ausschließlich den Ausführungs-Kopf (Programm + erstes
Ziel-Skript nach ``env``-/Laufzeit-Flags) auswerten — niemals Prompt- oder Daten-Argumente.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from to_spawn import prozessbaum, werkzeug

_WURZEL = Path(__file__).resolve().parents[1]
_WINDOWS = sys.platform == "win32"
_PYTHON = getattr(sys, "_base_executable", sys.executable) if _WINDOWS else sys.executable

#: Auszug der echten Ablöse-SOP aus ``to_spawn/anleitung.py`` (inkl. Apostroph und ``&&``).
_ECHTER_PROMPT = (
    "Terminal · Ticket #203: git fetch origin && git rebase origin/main; "
    "beendet die alte Session samt `bau.py` und Tab; "
    "der Staffel-Hook von `bau.py` (staffel_stop.py) erkennt den Handoff; don't stop"
)


@pytest.mark.parametrize(
    ("zeile", "windows"),
    [
        # Linux: natives claude + unquotierter /proc/cmdline-Prompt mit bau.py/staffel_stop.py
        (f"/home/bau/.local/bin/claude --settings /tmp/s.json --no-chrome {_ECHTER_PROMPT}", False),
        (f"claude --model claude-opus-5-5 {_ECHTER_PROMPT}", False),
        (f"claude-code --model claude-opus-5-5 {_ECHTER_PROMPT}", False),
        # Linux: env-Vorspann
        (f"env FOO=1 -u CLAUDECODE /home/bau/.local/bin/claude --model x {_ECHTER_PROMPT}", False),
        (
            f"env NODE_OPTIONS=--max-old-space-size=4096 node "
            f"/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js {_ECHTER_PROMPT}",
            False,
        ),
        # Linux: node / bun / deno / python-Stand-in
        (f"node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js --settings /tmp/s.json {_ECHTER_PROMPT}", False),
        (
            f"node --no-warnings --max-old-space-size=4096 -r ./preload.js "
            f"/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js {_ECHTER_PROMPT}",
            False,
        ),
        (f"python3 /tmp/pytest-42/bin/claude --settings /tmp/s.json {_ECHTER_PROMPT}", False),
        (f"python3 -u -W ignore -X utf8 /tmp/pytest-42/bin/claude {_ECHTER_PROMPT}", False),
        (f"python3 -Xtracemalloc /tmp/pytest-42/bin/claude {_ECHTER_PROMPT}", False),
        (f"bun /opt/node_modules/@anthropic-ai/claude-code/cli.js {_ECHTER_PROMPT}", False),
        (f"deno run --allow-all /opt/node_modules/@anthropic-ai/claude-code/cli.js {_ECHTER_PROMPT}", False),
        # Windows: native claude.exe, claude.cmd, cmd /c Shim, node + Leerzeichen im Pfad, python
        (
            rf'"C:\Users\d4veg\.local\bin\claude.exe" --settings "C:\Temp\s.json" "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'"C:\Tools\CLAUDE.EXE" --model x "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'"C:\Tools\npm\claude.cmd" --model claude-opus-5-5 "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'C:\Windows\System32\cmd.exe /c "C:\Tools\npm\claude.cmd" --model x "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            r'C:\Windows\System32\cmd.exe /c "C:\Program Files\npm\claude.cmd"',
            True,
        ),
        (
            rf'C:\Windows\System32\cmd.exe /c "C:\Tools\npm\claude.cmd --model x" "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'C:\Windows\System32\cmd.exe /d /s /c ""C:\Program Files\npm\claude.cmd" --model x "{_ECHTER_PROMPT}""',
            True,
        ),
        (
            r'"C:\Program Files\nodejs\node.exe" '
            r'"C:\Users\x\AppData\Roaming\npm\node_modules\@anthropic-ai\claude-code\cli.js" '
            rf'--settings "C:\Temp\s.json" "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'"C:\Python313\python.exe" C:\temp\claude.py "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'py -3 C:\temp\claude.py "{_ECHTER_PROMPT}"',
            True,
        ),
    ],
)
def test_echte_claude_sessions_trotz_bau_py_im_prompt(zeile: str, windows: bool) -> None:
    assert prozessbaum.ist_session_zeile(zeile, windows=windows) is True
    assert werkzeug.ist_session_zeile(zeile, windows=windows) is True
    assert prozessbaum.ist_bau_launcher_zeile(zeile, windows=windows) is False


@pytest.mark.parametrize(
    ("zeile", "windows"),
    [
        # Linux: direktes agy, env, node antigravity-cli, python-Stand-in
        (f"/usr/local/bin/agy -i {_ECHTER_PROMPT} --model gemini-4-neon-high", False),
        (f"env FOO=1 /usr/local/bin/agy -i {_ECHTER_PROMPT}", False),
        (f"node /usr/lib/node_modules/@google/antigravity-cli/cli.js -i {_ECHTER_PROMPT}", False),
        (f"python3 /tmp/pytest-42/bin/agy -i {_ECHTER_PROMPT}", False),
        # Windows: agy.exe, cmd /c agy.cmd, doppelt gequotetes cmd /d /s /c, node antigravity-cli
        (
            rf'"C:\Users\d4veg\AppData\Local\Programs\agy\agy.exe" -i "{_ECHTER_PROMPT}" --model gemini-4-neon-high',
            True,
        ),
        (
            rf'C:\Windows\System32\cmd.exe /c "C:\Tools\npm\agy.cmd" -i "{_ECHTER_PROMPT}"',
            True,
        ),
        (
            rf'C:\Windows\System32\cmd.exe /d /s /c ""C:\Program Files\npm\agy.cmd" -i "{_ECHTER_PROMPT}""',
            True,
        ),
        (
            r'"C:\Program Files\nodejs\node.exe" '
            r'"C:\Users\x\AppData\Roaming\npm\node_modules\@google\antigravity-cli\dist\index.js" '
            rf'-i "{_ECHTER_PROMPT}"',
            True,
        ),
    ],
)
def test_echte_agy_sessions_trotz_bau_py_im_prompt(zeile: str, windows: bool) -> None:
    assert prozessbaum.ist_session_zeile(zeile, windows=windows) is False
    assert werkzeug.ist_session_zeile(zeile, windows=windows) is True
    assert prozessbaum.ist_bau_launcher_zeile(zeile, windows=windows) is False


@pytest.mark.parametrize(
    ("zeile", "windows"),
    [
        ("python3 skripte/bau.py 203", False),
        ("python3 -u /home/bau/.claude/skills/to-spawn/skripte/bau.py 203", False),
        ("python3.12 -B -u -W ignore -X utf8 /home/bau/.claude/skills/to-spawn/skripte/bau.py 203", False),
        ("python3 -Wdefault skripte/bau.py 203", False),
        ("python3 -uW ignore skripte/bau.py 203", False),
        ("env -u CLAUDECODE FOO=1 python3 skripte/bau.py 203", False),
        ("/home/bau/.claude/skills/to-spawn/skripte/bau.py 203", False),
        ("bash -lc 'python3 skripte/bau.py 203'", False),
        ("bash -l -c 'python3 skripte/bau.py 203'", False),
        ("/bin/sh -c 'python3 ~/.claude/skills/to-spawn/skripte/bau.py 203'", False),
        ("zsh -c 'python3 skripte/bau.py 203'", False),
        (r'"C:\Python313\python.exe" C:\Users\x\.claude\skills\to-spawn\skripte\bau.py 203 --sofort', True),
        (r'"C:\Python313\PYTHON.EXE" C:\skill\skripte\BAU.PY 203', True),
        (r"py -3 C:\skill\skripte\bau.py 203", True),
        (r'"C:\Program Files\PowerShell\7\pwsh.exe" -NoExit -Command "python C:\skill\skripte\bau.py 203"', True),
        (r'powershell.exe -ExecutionPolicy Bypass -Command "python skripte/bau.py 203"', True),
        (r'C:\Windows\System32\cmd.exe /c "python C:\skill\skripte\bau.py 203"', True),
        (r'C:\Windows\System32\cmd.exe /c "python C:\skill\skripte\bau.py"', True),
        (r"C:\Windows\System32\cmd.exe /c python C:\skill\skripte\bau.py 203", True),
        (r'C:\Windows\System32\cmd.exe /c "cd /d C:\repo && python skripte\bau.py 203"', True),
    ],
)
def test_echte_bau_launcher_sind_keine_session_aber_launcher(zeile: str, windows: bool) -> None:
    assert prozessbaum.ist_session_zeile(zeile, windows=windows) is False
    assert werkzeug.ist_session_zeile(zeile, windows=windows) is False
    assert prozessbaum.ist_bau_launcher_zeile(zeile, windows=windows) is True


@pytest.mark.parametrize(
    ("zeile", "windows"),
    [
        ("python3 skripte/hooks/staffel_stop.py", False),
        ("python3 -u /home/bau/.claude/skills/to-spawn/skripte/hooks/staffel_stop.py", False),
        ("/bin/sh -c 'python3 ~/.claude/skills/to-spawn/skripte/hooks/staffel_stop.py'", False),
        (r'"C:\Program Files\Git\usr\bin\bash.exe" -c "python C:\x\.claude\hooks\staffel_stop.py"', True),
        ("python3 -m pytest tests/test_claude_git_sperre.py", False),
        ("python3 -u -m pytest tests/test_claude_git_sperre.py", False),
        ("python3 -c \"print('claude')\"", False),
        ("python3 -uc \"print('claude')\"", False),
        ("node -e \"console.log('claude')\"", False),
        ("node --eval=\"console.log('claude-code')\"", False),
        ("node /home/x/.claude/plugins/context-mode/start.mjs claude-code", False),
        ("python3 /tmp/skript.py /tmp/claude.py", False),
        ("pytest tests/test_claude_git_sperre.py", False),
        ("bash -lc 'claude --model x'", False),
        ("/bin/sh -c 'agy --help'", False),
        (r'pwsh -Command "claude --model x"', True),
        (r'pwsh -NoExit -Command "bau 997"', True),
        (r'C:\Windows\System32\cmd.exe /c "echo hi && C:\Tools\npm\claude.cmd"', True),
        ('git commit -m "fix claude agy bau.py"', False),
        ("", False),
        ("   ", True),
    ],
)
def test_hooks_tests_eval_und_wrapper_sind_weder_session_noch_launcher(zeile: str, windows: bool) -> None:
    assert prozessbaum.ist_session_zeile(zeile, windows=windows) is False
    assert werkzeug.ist_session_zeile(zeile, windows=windows) is False
    assert prozessbaum.ist_bau_launcher_zeile(zeile, windows=windows) is False


def test_session_vorfahr_linux_findet_claude_trotz_bau_py_im_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Vorfahren-Kette ``hook → sh -c → claude (Prompt mit bau.py) → bau.py 203`` findet ``claude``."""
    kette = [
        (4000, "/bin/sh -c 'python3 ~/.claude/skills/to-spawn/skripte/hooks/staffel_stop.py'"),
        (3000, f"/home/bau/.local/bin/claude --settings /tmp/s.json {_ECHTER_PROMPT}"),
        (2000, "python3 /home/bau/.claude/skills/to-spawn/skripte/bau.py 203"),
    ]
    monkeypatch.setattr(prozessbaum, "_WINDOWS", False)
    monkeypatch.setattr(prozessbaum, "_vorfahren_linux", lambda _pid: iter(kette))
    assert prozessbaum.session_vorfahr(5000) == 3000


def test_session_vorfahr_linux_stoppt_an_bau_py_ohne_session_dazwischen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ohne eigene Session dazwischen stoppt ``session_vorfahr`` an ``bau.py`` bzw. dessen Wrapper."""
    monkeypatch.setattr(prozessbaum, "_WINDOWS", False)

    kette_direkt = [
        (2000, "python3 /home/bau/.claude/skills/to-spawn/skripte/bau.py 203"),
        (1000, "/home/bau/.local/bin/claude --model claude-opus-5-5"),
    ]
    monkeypatch.setattr(prozessbaum, "_vorfahren_linux", lambda _pid: iter(kette_direkt))
    assert prozessbaum.session_vorfahr(5000) is None

    kette_wrapper = [
        (2000, "bash -lc 'python3 /home/bau/.claude/skills/to-spawn/skripte/bau.py 203'"),
        (1000, "/home/bau/.local/bin/claude --model claude-opus-5-5"),
    ]
    monkeypatch.setattr(prozessbaum, "_vorfahren_linux", lambda _pid: iter(kette_wrapper))
    assert prozessbaum.session_vorfahr(5000) is None


def test_session_vorfahr_windows_findet_node_claude_trotz_bau_py_im_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows-Kette ``hook → cmd → node claude-code/cli.js (Prompt mit bau.py) → bau.py``."""
    kette = [
        (
            4000,
            r"C:\Windows\System32\cmd.exe /c python C:\Users\x\.claude\skills\to-spawn\skripte\hooks\staffel_stop.py",
        ),
        (
            3000,
            r'"C:\Program Files\nodejs\node.exe" '
            r'"C:\Users\x\AppData\Roaming\npm\node_modules\@anthropic-ai\claude-code\cli.js" '
            rf'--settings "C:\Temp\s.json" "{_ECHTER_PROMPT}"',
        ),
        (2000, r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 203 --sofort'),
    ]
    monkeypatch.setattr(prozessbaum, "_WINDOWS", True)
    monkeypatch.setattr(prozessbaum, "_vorfahren_windows", lambda _pid: iter(kette))
    assert prozessbaum.session_vorfahr(5000) == 3000

    kette_ohne = [
        (2000, r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 203 --sofort'),
        (1000, r'"C:\Users\x\.local\bin\claude.exe" --model claude-opus-5-5'),
    ]
    monkeypatch.setattr(prozessbaum, "_vorfahren_windows", lambda _pid: iter(kette_ohne))
    assert prozessbaum.session_vorfahr(5000) is None


def test_bau_ticket_aus_zeile_ignoriert_bau_py_im_session_prompt() -> None:
    assert prozessbaum.bau_ticket_aus_zeile(r'"C:\Python313\python.exe" C:\skill\skripte\bau.py 203 --sofort') == 203
    assert prozessbaum.bau_ticket_aus_zeile(r'"C:\Tools\claude.exe" --model x "Starte bau.py 203 neu"') is None
    assert prozessbaum.bau_ticket_aus_zeile(r'"C:\Tools\agy.exe" -i "Starte bau.py 203 neu"') is None


def test_werkzeug_ist_session_pid_erkennt_agy_ueber_node_und_cmd(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prozessbaum, "ist_claude", lambda _pid: False)
    monkeypatch.setattr(
        prozessbaum,
        "argv",
        lambda _pid: ["node", "/usr/lib/node_modules/@google/antigravity-cli/cli.js", "-i", _ECHTER_PROMPT],
    )
    assert werkzeug.ist_session_pid(4242) is True

    monkeypatch.setattr(
        prozessbaum,
        "argv",
        lambda _pid: ["python3", "skripte/bau.py", "203"],
    )
    assert werkzeug.ist_session_pid(4242) is False


def test_session_vorfahr_echter_prozess_mit_bau_py_im_prompt(tmp_path: Path) -> None:
    """Echter Prozess-Test (Linux ``/proc`` + Windows Kernel): ``claude.py`` mit ``bau.py``
    und ``staffel_stop.py`` im Argument-Prompt wird von ``session_vorfahr`` gefunden."""
    ergebnis = tmp_path / "vorfahr.json"
    kind = tmp_path / "hook_kind.py"
    kind.write_text(
        textwrap.dedent(
            f"""
            import json, os, sys
            sys.path.insert(0, {str(_WURZEL)!r})
            from to_spawn import prozessbaum
            grenze = int(os.environ["BAU_LAUNCHER_PID"])
            ziel = prozessbaum.session_vorfahr(os.getpid(), grenze=grenze)
            with open({str(ergebnis)!r}, "w", encoding="utf-8") as fh:
                json.dump(ziel, fh)
            """
        ),
        encoding="utf-8",
    )
    session = tmp_path / "claude.py"
    session.write_text(
        textwrap.dedent(
            f"""
            import subprocess, sys
            subprocess.run([sys.executable, {str(kind)!r}], check=True, timeout=30)
            """
        ),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["BAU_LAUNCHER_PID"] = str(os.getpid())
    proc = subprocess.Popen(
        [_PYTHON, str(session), "--settings", str(tmp_path / "s.json"), _ECHTER_PROMPT],
        env=env,
        **prozessbaum.ohne_fenster(),
    )
    try:
        assert proc.wait(timeout=30) == 0
        assert json.loads(ergebnis.read_text(encoding="utf-8")) == proc.pid
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
