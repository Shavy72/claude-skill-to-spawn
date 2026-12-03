"""Handlungs-Sperre (#1031): PreToolUse-Hook ``hook-handlung-sperre`` sperrt in Bau-Sessions
Live/Kosten/Konto/Löschen an der Handlung (Befehl bzw. Werkzeug), nie an Wörtern einer Frage.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))

from to_spawn import hooks, ja_einrichten  # noqa: E402


def _hook(werkzeug: str, befehl: str | None = None) -> tuple[int, str]:
    daten: dict = {"tool_name": werkzeug, "tool_input": {} if befehl is None else {"command": befehl}}
    fehler = io.StringIO()
    code = hooks.hook_handlung_sperre(io.StringIO(json.dumps(daten)), fehler)
    return code, fehler.getvalue()


def test_bau_session_live_deploy_gesperrt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    code, meldung = _hook("Bash", "bash scripts/safe_deploy_vps.sh --skip-ci")
    assert code == 2
    assert "Gesperrte Handlung (Live/Kosten/Konto/Löschen)" in meldung
    assert "to_spawn.py frage 1031 --handlung <live|kosten|konto|löschen>" in meldung


def test_bau_session_mcp_kauf_gesperrt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    assert _hook("mcp__shop__purchase_phone")[0] == 2


@pytest.mark.parametrize(
    "befehl",
    [
        "python -m pytest tests/x.py -q",
        "git push -u origin ticket/1031-handlung-sperre",
        "rm -rf build",
        "gh pr create --title x --body y",
        "git commit -m 'Live-Deploy vorbereiten'",  # Wort im Text ist keine Handlung
    ],
)
def test_bau_session_alltag_frei(monkeypatch: pytest.MonkeyPatch, befehl: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    assert _hook("Bash", befehl) == (0, "")


def test_ohne_bau_session_frei(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    assert _hook("Bash", "bash scripts/safe_deploy_vps.sh --skip-ci") == (0, "")


def test_kaputte_eingabe_blockiert_nicht(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    assert hooks.hook_handlung_sperre(io.StringIO("{kaputt"), io.StringIO()) == 0


def test_cli_hook_exit_2() -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("TO_SPAWN_")}
    env["TO_SPAWN_TICKET"] = "1031"
    lauf = subprocess.run(
        [sys.executable, str(SKILL / "to_spawn.py"), hooks.HANDLUNG_SPERRE_HOOK],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "gh pr merge 7"}}),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert lauf.returncode == 2, lauf.stdout + lauf.stderr
    assert "Gesperrte Handlung" in lauf.stderr


def test_registrierung_idempotent_neben_ja_sperre(tmp_path: Path) -> None:
    cli = tmp_path / "skill" / "to_spawn.py"
    assert ja_einrichten.sperre_eintragen(tmp_path, "python", cli, zeit="1") is True
    assert ja_einrichten.handlung_sperre_eintragen(tmp_path, "python", cli, zeit="1") is True
    assert ja_einrichten.handlung_sperre_eintragen(tmp_path, "python", cli, zeit="2") is False
    assert ja_einrichten.sperre_eintragen(tmp_path, "python", cli, zeit="2") is False
    blocks = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    befehle = [h["command"] for b in blocks for h in b["hooks"]]
    assert sum(hooks.HANDLUNG_SPERRE_HOOK in b for b in befehle) == 1
    assert sum(b.endswith("hook-ja-sperre") for b in befehle) == 1
    (handlung,) = [b for b in blocks if hooks.HANDLUNG_SPERRE_HOOK in b["hooks"][0]["command"]]
    assert handlung["matcher"] == ja_einrichten.HANDLUNG_MATCHER
    # Zwei Einträge im selben Stempel: die Sicherung bleibt die ältere (Stand vor der Handlungs-Sperre).
    assert hooks.HANDLUNG_SPERRE_HOOK not in (tmp_path / "settings.json.bak-1").read_text(encoding="utf-8")
