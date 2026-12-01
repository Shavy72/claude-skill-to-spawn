"""#1001: agy-Bau filtert globale MCP-Server (keine fremden Projektpfade im Start).

Prüft:
- ``to_spawn.werkzeug.agy_globale_mcp_server`` liest globale MCP-Server aus
  ``~/.gemini/config/mcp_config.json`` (und Legacy-Pfad ``~/.gemini/antigravity/mcp_config.json``).
- ``to_spawn.werkzeug.agy_mcp_konfig_inhalt`` und ``agy_mcp_konfig_schreiben``
  deaktivieren fremde globale MCP-Server (``"disabled": True``) im Worktree unter
  ``.agents/mcp_config.json``, lassen nur fürs Ticket gewünschte MCPs aktiv und
  tragen ``.agents/mcp_config.json`` lokal in ``.git/info/exclude`` ein.
- ``to_spawn.werkzeug.agy_session_settings`` und ``werkzeug.startbefehl("agy", ...)``
  übergeben per ``--settings`` eine Session-Sperre gegen fremde MCP-Werkzeuge.
- ``skripte/bau.py`` wendet den Filter beim ``agy``-Start konsequent an (leer bzw.
  Manifest-Auswahl), ohne das ``claude``-Verhalten (``--mcp-config`` +
  ``--strict-mcp-config``) zu verändern.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
from pathlib import Path

import pytest

from to_spawn import werkzeug

SKILL = Path(__file__).resolve().parent.parent
SKRIPTE = SKILL / "skripte"


def _lade_bau(monkeypatch: pytest.MonkeyPatch, repo: Path) -> types.ModuleType:
    monkeypatch.setenv("TO_SPAWN_REPO", str(repo))
    spec = importlib.util.spec_from_file_location("bau_1001_test", SKRIPTE / "bau.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules["bau_1001_test"] = modul
    try:
        spec.loader.exec_module(modul)
    finally:
        sys.modules.pop("bau_1001_test", None)
    return modul


def _schreibe_globale_agy_mcps(heim: Path, server: dict[str, dict[str, object]]) -> Path:
    pfad = heim / ".gemini" / "config" / "mcp_config.json"
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_text(json.dumps({"mcpServers": server}, ensure_ascii=False, indent=2), encoding="utf-8")
    return pfad


def test_agy_mcp_konfig_deaktiviert_fremde_globale_server_und_behaelt_erlaubte(tmp_path: Path) -> None:
    heim = tmp_path / "heim"
    _schreibe_globale_agy_mcps(
        heim,
        {
            "duoplus_n8n": {"command": "python", "args": ["fremd/codex_n8n_mcp.py"]},
            "ticket_erlaubt": {"command": "node", "args": ["erlaubt.js"]},
        },
    )
    wt = tmp_path / "wt-1001"
    (wt / ".git" / "info").mkdir(parents=True)

    # Leere Auswahl: alle globalen MCP-Server werden im Worktree deaktiviert.
    ziel = werkzeug.agy_mcp_konfig_schreiben(wt, {}, heim=heim)
    assert ziel == wt / ".agents" / "mcp_config.json"
    daten_leer = json.loads(ziel.read_text(encoding="utf-8"))
    assert daten_leer["mcpServers"]["duoplus_n8n"]["disabled"] is True
    assert daten_leer["mcpServers"]["ticket_erlaubt"]["disabled"] is True

    # Git-Exclude enthält .agents/mcp_config.json (idempotent, kein Dirty-Worktree).
    exclude_pfad = wt / ".git" / "info" / "exclude"
    assert ".agents/mcp_config.json" in exclude_pfad.read_text(encoding="utf-8").splitlines()

    # Gezielte Auswahl: nur ticket_erlaubt bleibt aktiv, fremder Server bleibt deaktiviert.
    werkzeug.agy_mcp_konfig_schreiben(
        wt,
        {"ticket_erlaubt": {"command": "node", "args": ["erlaubt.js"]}},
        heim=heim,
    )
    daten_gefiltert = json.loads(ziel.read_text(encoding="utf-8"))
    assert daten_gefiltert["mcpServers"]["duoplus_n8n"]["disabled"] is True
    assert daten_gefiltert["mcpServers"]["ticket_erlaubt"].get("disabled") is not True
    assert exclude_pfad.read_text(encoding="utf-8").splitlines().count(".agents/mcp_config.json") == 1


def test_agy_session_settings_und_startbefehl_uebergeben_settings_flag(tmp_path: Path) -> None:
    globale = {
        "duoplus_n8n": {"command": "python", "args": ["codex_n8n_mcp.py"]},
        "ticket_erlaubt": {"command": "node", "args": ["erlaubt.js"]},
    }
    settings_leer = werkzeug.agy_session_settings({}, globale_server=globale)
    assert settings_leer == {"permissions": {"deny": ["mcp(*)"]}}

    settings_teil = werkzeug.agy_session_settings(
        {"ticket_erlaubt": globale["ticket_erlaubt"]},
        globale_server=globale,
    )
    assert settings_teil == {"permissions": {"deny": ["mcp(duoplus_n8n/*)"]}}

    settings_pfad = tmp_path / "agy-settings.json"
    cmd = werkzeug.startbefehl(
        "agy",
        programm="/opt/bin/agy",
        modell="gemini-4-neon-medium",
        prompt="Baue Ticket #1001",
        interaktiv=True,
        agy_settings_pfad=settings_pfad,
    )
    assert "--settings" in cmd
    assert cmd[cmd.index("--settings") + 1] == str(settings_pfad)
    assert "--mcp-config" not in cmd
    assert "--strict-mcp-config" not in cmd


def test_bau_agy_filtert_globale_mcps_und_claude_bleibt_unveraendert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, test_heim: Path
) -> None:
    orig_env = dict(os.environ)
    try:
        _schreibe_globale_agy_mcps(
            test_heim,
            {
                "duoplus_n8n": {"command": "python", "args": ["codex_n8n_mcp.py"]},
                "manifest_mcp": {"command": "node", "args": ["manifest_mcp.js"]},
            },
        )
        repo = tmp_path / "repo"
        (repo / ".to-spawn").mkdir(parents=True)
        (repo / ".to-spawn" / "config.json").write_text(json.dumps({"runner": "agy"}), encoding="utf-8")
        wt = tmp_path / "wt-1001"
        (wt / ".git" / "info").mkdir(parents=True)

        bau = _lade_bau(monkeypatch, repo)
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.delenv("LOCALAPPDATA", raising=False)
        monkeypatch.delenv("BAU_AUFTRAG", raising=False)
        monkeypatch.setattr(bau, "gh_repo_ermitteln", lambda _repo: "test/agy-mcp-filter")
        monkeypatch.setattr(bau.config, "sicherstellen", lambda _repo: None)
        monkeypatch.setattr(bau, "load_default", lambda *_a, **_k: {"prompt_template": "TEMPLATE"})
        monkeypatch.setattr(
            bau,
            "find_manifest",
            lambda _t: ({"spec": "56"}, {"title": "Ticket 1001", "mcp": ["manifest_mcp"]}),
        )
        monkeypatch.setattr(bau, "build_prompt", lambda *_a, **_k: "GRUND-PROMPT")
        monkeypatch.setattr(bau, "known_skill_names", lambda: set())
        monkeypatch.setattr(bau, "mcp_catalog", dict)
        monkeypatch.setattr(bau.nest, "sandbox_start", lambda *_a, **_k: [])
        monkeypatch.setattr(bau.nest, "git_hooks_einrichten", lambda _r: None)
        monkeypatch.setattr(bau.starter, "finde", lambda name: f"/bin/{name}")
        monkeypatch.setattr(bau, "worktree_pfad", lambda _t: str(wt))
        monkeypatch.setattr(bau, "blocker_schranke", lambda *_a, **_k: None)
        monkeypatch.setattr(bau, "auf_speicher_warten", lambda *_a, **_k: None)
        monkeypatch.setattr(bau.terminal_maus, "maus_ruhig", lambda: None)
        monkeypatch.setattr(bau, "umzug_anfragen_aufraeumen", lambda _t: tmp_path / "umzug-anfrage.json")
        monkeypatch.setattr(
            bau.startstelle,
            "betreten",
            lambda *_a, **_k: bau.startstelle.Entscheidung(True, 0, "", "", ""),
        )
        monkeypatch.setattr(
            bau.startstelle,
            "weiter_entscheidung",
            lambda _t, _r: bau.startstelle.Entscheidung(True, 0, "", "", ""),
        )
        monkeypatch.setattr(bau.werkzeug, "agy_bau_log_nachtragen", lambda *_a, **_k: None)

        gesehen_cmd: list[str] = []
        mcp_konfig_beim_start: dict[str, object] = {}

        def _starte_session(cmd: list[str], _umzug: Path) -> tuple[int, None]:
            gesehen_cmd.extend(cmd)
            konfig_pfad = wt / ".agents" / "mcp_config.json"
            if konfig_pfad.is_file():
                mcp_konfig_beim_start.update(json.loads(konfig_pfad.read_text(encoding="utf-8")))
            return 0, None

        monkeypatch.setattr(bau, "starte_session", _starte_session)
        monkeypatch.setattr(sys, "argv", ["bau.py", "1001"])
        assert bau.main() == 0

        # Startbefehl übergibt gefilterte Session-Settings für agy.
        assert gesehen_cmd[0] == "/bin/agy"
        assert "--settings" in gesehen_cmd
        agy_settings_pfad = Path(gesehen_cmd[gesehen_cmd.index("--settings") + 1])
        assert agy_settings_pfad.is_file()
        agy_settings = json.loads(agy_settings_pfad.read_text(encoding="utf-8"))
        assert agy_settings == {"permissions": {"deny": ["mcp(duoplus_n8n/*)"]}}

        # Worktree-MCP-Konfig lag VOR Session-Start vor und sperrt duoplus_n8n aus.
        servers = mcp_konfig_beim_start.get("mcpServers")
        assert isinstance(servers, dict)
        assert servers["duoplus_n8n"]["disabled"] is True
        assert servers["manifest_mcp"].get("disabled") is not True

        # Claude-Startbefehl bleibt unverändert (--mcp-config + --strict-mcp-config).
        claude_cmd = werkzeug.startbefehl(
            "claude",
            programm="/bin/claude",
            modell="claude-opus-5-5",
            prompt="Baue Ticket #1001",
            settings_pfad=tmp_path / "claude-settings.json",
            mcp_pfad=tmp_path / "claude-mcp.json",
        )
        assert "--mcp-config" in claude_cmd
        assert "--strict-mcp-config" in claude_cmd
    finally:
        os.environ.clear()
        os.environ.update(orig_env)
