"""#1001: agy-Bau isoliert globale MCP-Server über einen eigenen Session-Heim-Kontext.

Prüft:
- ``to_spawn.werkzeug.agy_globale_mcp_server`` liest globale MCP-Server aus
  ``~/.gemini/config/mcp_config.json`` (und Legacy-Pfad ``~/.gemini/antigravity/mcp_config.json``).
- ``to_spawn.werkzeug.agy_mcp_konfig_inhalt`` trägt ausschließlich fürs Ticket erlaubte
  MCP-Server ein (leer ``{"mcpServers": {}}`` oder Manifest-Auswahl — fremde globale
  Server fehlen komplett statt nur ``"disabled": True``).
- ``to_spawn.werkzeug.agy_session_heim_anlegen``, ``agy_session_umgebung`` und
  ``agy_session_heim_entfernen`` bauen einen plattformübergreifenden Session-Konfig-Kontext
  (Linux ``HOME``, Windows ``USERPROFILE``/``HOME``), bewahren ``.gemini/antigravity-cli``,
  ``git``/``gh``/``ssh`` sowie die echte globale ``mcp_config.json`` und räumen sauber auf.
- ``to_spawn.werkzeug.agy_session_settings`` und ``werkzeug.startbefehl("agy", ...)``
  übergeben per ``--settings`` eine zweite Verteidigungslinie gegen fremde MCP-Werkzeuge.
- ``skripte/bau.py`` nutzt den isolierten Session-Kontext beim ``agy``-Start (ohne
  wirkungsloses ``<worktree>/.agents/mcp_config.json``) und räumt ihn beim Beenden wieder
  auf, während das ``claude``-Verhalten (``--mcp-config`` + ``--strict-mcp-config``)
  unverändert bleibt.
- ``to_spawn.hausmeister.agy_session_heime_aufraeumen`` entfernt verwaiste Session-Kontexte
  ohne aktive Sessions oder Nutzerdaten zu beschädigen.
- Echter Prozessbaum-Test gegen ``agy`` im isolierten Temp-HOME (übersprungen, wenn ``agy``
  nicht im ``PATH`` liegt): fremder globaler ``codex_n8n_mcp.py`` wird NICHT gespawnt,
  erlaubter Dummy-MCP startet.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from to_spawn import hausmeister, prozessbaum, sitzungsjob, vertrauen, werkzeug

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


def _schreibe_dummy_mcp(pfad: Path, marker: Path) -> None:
    """Kleiner plattformneutraler stdio-Dummy-MCP, der beim Start PID/PPID in ``marker`` schreibt."""
    pfad.write_text(
        textwrap.dedent(
            f"""\
            import os, sys, time
            from pathlib import Path

            marker = Path({str(marker)!r})
            marker.write_text(f"{{os.getpid()}} {{os.getppid()}}\\n", encoding="utf-8")
            ende = time.monotonic() + 20.0
            try:
                while time.monotonic() < ende:
                    zeile = sys.stdin.readline()
                    if not zeile:
                        break
            except (OSError, KeyboardInterrupt):
                pass
            """
        ),
        encoding="utf-8",
    )


def test_agy_mcp_konfig_deaktiviert_fremde_globale_server_und_behaelt_erlaubte(tmp_path: Path) -> None:
    heim = tmp_path / "heim"
    globale_datei = _schreibe_globale_agy_mcps(
        heim,
        {
            "duoplus_n8n": {"command": "python", "args": ["fremd/codex_n8n_mcp.py"]},
            "ticket_erlaubt": {"command": "node", "args": ["erlaubt.js"]},
        },
    )
    basis = tmp_path / "session-basis"

    # Leere Auswahl: fremde globale Server werden gar nicht erst eingetragen.
    assert werkzeug.agy_mcp_konfig_inhalt({}) == {"mcpServers": {}}
    kontext_leer = werkzeug.agy_session_heim_anlegen(basis, {}, echtes_heim=heim, ticket="1001")
    try:
        daten_leer = json.loads(kontext_leer.mcp_config_pfad.read_text(encoding="utf-8"))
        assert daten_leer == {"mcpServers": {}}
        assert "duoplus_n8n" not in daten_leer["mcpServers"]
        assert "ticket_erlaubt" not in daten_leer["mcpServers"]
    finally:
        assert werkzeug.agy_session_heim_entfernen(kontext_leer.session_heim) is True
        assert not kontext_leer.session_heim.exists()

    # Gezielte Auswahl: ausschließlich ticket_erlaubt steht in der Session-mcp_config.json.
    kontext_teil = werkzeug.agy_session_heim_anlegen(
        basis,
        {"ticket_erlaubt": {"command": "node", "args": ["erlaubt.js"], "disabled": False}},
        echtes_heim=heim,
        ticket="1001",
    )
    try:
        daten_gefiltert = json.loads(kontext_teil.mcp_config_pfad.read_text(encoding="utf-8"))
        assert list(daten_gefiltert["mcpServers"]) == ["ticket_erlaubt"]
        assert "duoplus_n8n" not in daten_gefiltert["mcpServers"]
        assert "disabled" not in daten_gefiltert["mcpServers"]["ticket_erlaubt"]
    finally:
        assert werkzeug.agy_session_heim_entfernen(kontext_teil.session_heim) is True
        assert not kontext_teil.session_heim.exists()

    # Die echte globale mcp_config.json des Nutzers bleibt unbeschädigt.
    echte_daten = json.loads(globale_datei.read_text(encoding="utf-8"))
    assert set(echte_daten["mcpServers"]) == {"duoplus_n8n", "ticket_erlaubt"}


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


def test_agy_session_umgebung_linux_und_windows() -> None:
    # Linux: HOME umgebogen, git/gh/XDG auf das echte Home weitergereicht.
    linux_env = werkzeug.agy_session_umgebung(
        PurePosixPath("/tmp/bau/agy-home-1001"),
        PurePosixPath("/home/nutzer"),
        basis_env={},
        plattform="linux",
        gitconfig_da=True,
    )
    assert linux_env["HOME"] == "/tmp/bau/agy-home-1001"
    assert "USERPROFILE" not in linux_env
    assert linux_env["GIT_CONFIG_GLOBAL"] == "/home/nutzer/.gitconfig"
    assert linux_env["GH_CONFIG_DIR"] == "/home/nutzer/.config/gh"
    assert linux_env["XDG_CONFIG_HOME"] == "/home/nutzer/.config"
    assert linux_env["XDG_DATA_HOME"] == "/home/nutzer/.local/share"

    # Ohne vorhandene .gitconfig wird GIT_CONFIG_GLOBAL nicht gesetzt (git bräche sonst ab).
    linux_ohne_git = werkzeug.agy_session_umgebung(
        PurePosixPath("/tmp/bau/agy-home-1001"),
        PurePosixPath("/home/nutzer"),
        basis_env={"GH_CONFIG_DIR": "/eigene/gh", "XDG_CONFIG_HOME": "/eigene/cfg"},
        plattform="linux",
        gitconfig_da=False,
    )
    assert "GIT_CONFIG_GLOBAL" not in linux_ohne_git
    assert "GH_CONFIG_DIR" not in linux_ohne_git
    assert "XDG_CONFIG_HOME" not in linux_ohne_git
    assert linux_ohne_git["XDG_DATA_HOME"] == "/home/nutzer/.local/share"

    # Windows: USERPROFILE + HOME + HOMEDRIVE/HOMEPATH umgebogen, APPDATA/GH/git erhalten.
    win_env = werkzeug.agy_session_umgebung(
        PureWindowsPath(r"C:\Users\nutzer\tmp-bau\agy-home-1001"),
        PureWindowsPath(r"C:\Users\nutzer"),
        basis_env={
            "APPDATA": r"C:\Users\nutzer\AppData\Roaming",
            "LOCALAPPDATA": r"C:\Users\nutzer\AppData\Local",
        },
        plattform="win32",
        gitconfig_da=True,
    )
    assert win_env["USERPROFILE"] == r"C:\Users\nutzer\tmp-bau\agy-home-1001"
    assert win_env["HOME"] == r"C:\Users\nutzer\tmp-bau\agy-home-1001"
    assert win_env["HOMEDRIVE"] == "C:"
    assert win_env["HOMEPATH"] == r"\Users\nutzer\tmp-bau\agy-home-1001"
    assert win_env["GIT_CONFIG_GLOBAL"] == r"C:\Users\nutzer\.gitconfig"
    assert win_env["GH_CONFIG_DIR"] == r"C:\Users\nutzer\AppData\Roaming\GitHub CLI"
    assert win_env["XDG_CONFIG_HOME"] == r"C:\Users\nutzer\.config"
    assert win_env["XDG_DATA_HOME"] == r"C:\Users\nutzer\.local\share"
    assert "APPDATA" not in win_env  # bereits vorhanden → unverändert aus basis_env


def test_agy_session_heim_bewahrt_antigravity_cli_git_gh_und_entfernt_sicher(tmp_path: Path) -> None:
    echtes_heim = tmp_path / "nutzer_heim"
    (echtes_heim / ".gemini" / "antigravity-cli").mkdir(parents=True)
    echte_settings = echtes_heim / ".gemini" / "antigravity-cli" / "settings.json"
    echte_settings.write_text(json.dumps({"trustedWorkspaces": ["/wt/test"]}), encoding="utf-8")
    echte_auth = echtes_heim / ".gemini" / "antigravity-cli" / "auth.json"
    echte_auth.write_text('{"token": "dummy"}', encoding="utf-8")

    (echtes_heim / ".gemini" / "config" / "projects").mkdir(parents=True)
    (echtes_heim / ".gemini" / "config" / "config.json").write_text('{"theme": "dark"}', encoding="utf-8")
    (echtes_heim / ".gemini" / "config" / "projects" / "eintrag.txt").write_text("ok", encoding="utf-8")
    echte_mcp = _schreibe_globale_agy_mcps(
        echtes_heim,
        {"duoplus_n8n": {"command": "python", "args": ["codex_n8n_mcp.py"]}},
    )
    # Legacy-Pfad im echten Home darf im Session-Home NICHT sichtbar sein.
    legacy_mcp = echtes_heim / ".gemini" / "antigravity" / "mcp_config.json"
    legacy_mcp.parent.mkdir(parents=True)
    legacy_mcp.write_text(
        json.dumps({"mcpServers": {"legacy_fremd": {"command": "python", "args": ["legacy.py"]}}}),
        encoding="utf-8",
    )

    (echtes_heim / ".ssh").mkdir()
    (echtes_heim / ".ssh" / "config").write_text("Host example\n", encoding="utf-8")
    (echtes_heim / ".config" / "gh").mkdir(parents=True)
    (echtes_heim / ".config" / "gh" / "hosts.yml").write_text("github.com:\n", encoding="utf-8")
    (echtes_heim / ".local" / "share").mkdir(parents=True)
    (echtes_heim / ".local" / "share" / "daten.txt").write_text("behalten", encoding="utf-8")
    (echtes_heim / ".claude" / "to-spawn").mkdir(parents=True)
    (echtes_heim / ".claude" / "to-spawn" / "marker.txt").write_text("behalten", encoding="utf-8")
    (echtes_heim / ".gitconfig").write_text("[user]\n\tname = Nutzer\n", encoding="utf-8")

    kontext = werkzeug.agy_session_heim_anlegen(
        tmp_path / "basis",
        {},
        echtes_heim=echtes_heim,
        ticket="1001",
    )
    s_heim = kontext.session_heim
    assert (s_heim / ".gemini" / "antigravity-cli" / "auth.json").read_text(encoding="utf-8") == '{"token": "dummy"}'
    assert (s_heim / ".gemini" / "config" / "config.json").read_text(encoding="utf-8") == '{"theme": "dark"}'
    assert (s_heim / ".gemini" / "config" / "projects" / "eintrag.txt").read_text(encoding="utf-8") == "ok"
    assert json.loads((s_heim / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8")) == {
        "mcpServers": {}
    }
    assert not (s_heim / ".gemini" / "antigravity" / "mcp_config.json").exists()
    assert (s_heim / ".ssh" / "config").read_text(encoding="utf-8") == "Host example\n"
    assert (s_heim / ".config" / "gh" / "hosts.yml").read_text(encoding="utf-8") == "github.com:\n"
    assert (s_heim / ".local" / "share" / "daten.txt").read_text(encoding="utf-8") == "behalten"
    assert (s_heim / ".claude" / "to-spawn" / "marker.txt").read_text(encoding="utf-8") == "behalten"

    # Änderungen in antigravity-cli landen im echten Datenordner (Transkripte/DB).
    (s_heim / ".gemini" / "antigravity-cli" / "session_spur.txt").write_text("geschrieben", encoding="utf-8")
    assert (echtes_heim / ".gemini" / "antigravity-cli" / "session_spur.txt").read_text(
        encoding="utf-8"
    ) == "geschrieben"

    # Aufräumen entfernt nur den Session-Kontext und lässt ALLE Nutzerdaten unangetastet.
    assert werkzeug.agy_session_heim_entfernen(s_heim) is True
    assert not s_heim.exists()
    assert echte_auth.is_file()
    assert echte_settings.is_file()
    assert echte_mcp.is_file()
    assert "duoplus_n8n" in json.loads(echte_mcp.read_text(encoding="utf-8"))["mcpServers"]
    assert (echtes_heim / ".gemini" / "config" / "projects" / "eintrag.txt").is_file()
    assert (echtes_heim / ".ssh" / "config").is_file()
    assert (echtes_heim / ".config" / "gh" / "hosts.yml").is_file()
    assert (echtes_heim / ".local" / "share" / "daten.txt").is_file()
    assert (echtes_heim / ".claude" / "to-spawn" / "marker.txt").is_file()
    assert (echtes_heim / ".gitconfig").is_file()

    # Fremde Ordner ohne Marker werden niemals gelöscht.
    fremd = tmp_path / "fremd"
    fremd.mkdir()
    (fremd / "wichtig.txt").write_text("nicht loeschen", encoding="utf-8")
    with pytest.raises(ValueError, match="Marker"):
        werkzeug.agy_session_heim_entfernen(fremd)
    assert (fremd / "wichtig.txt").is_file()


def test_hausmeister_raeumt_verwaiste_agy_session_heime_und_schuetzt_aktive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_LOG", str(tmp_path / "hausmeister.jsonl"))
    echtes_heim = tmp_path / "nutzer_heim"
    (echtes_heim / ".gemini" / "antigravity-cli").mkdir(parents=True)
    spur = echtes_heim / ".gemini" / "antigravity-cli" / "wichtig.txt"
    spur.write_text("bleibt", encoding="utf-8")

    basis = tmp_path / "tmp-bau"
    ticket_temp = basis / "t1001-abc"
    aktiv = werkzeug.agy_session_heim_anlegen(basis, {}, echtes_heim=echtes_heim, ticket="1001")
    verwaist = werkzeug.agy_session_heim_anlegen(ticket_temp, {}, echtes_heim=echtes_heim, ticket="1001")

    # Verwaistes Session-Heim auf tote PID umstellen (simuliert Absturz/SIGKILL von bau.py).
    marker_pfad = verwaist.session_heim / werkzeug.AGY_SESSION_HEIM_MARKER
    marker = json.loads(marker_pfad.read_text(encoding="utf-8"))
    marker["pid"] = 999_999_999
    marker["pid_start"] = None
    marker_pfad.write_text(json.dumps(marker), encoding="utf-8")

    # Trockenlauf: entscheidet, löscht aber noch nichts.
    trocken = dict(
        hausmeister.agy_session_heime_aufraeumen(
            basen=[basis],
            loeschen=False,
            pid_lebt=lambda pid, _start: pid == os.getpid(),
        )
    )
    assert aktiv.session_heim in trocken and trocken[aktiv.session_heim].startswith("bleibt:")
    assert verwaist.session_heim in trocken and not trocken[verwaist.session_heim].startswith("bleibt:")
    assert verwaist.session_heim.is_dir()

    # Echter Lauf: entfernt nur das verwaiste Session-Heim; aktives und Nutzerdaten bleiben.
    echt = dict(
        hausmeister.agy_session_heime_aufraeumen(
            basen=[basis],
            loeschen=True,
            pid_lebt=lambda pid, _start: pid == os.getpid(),
        )
    )
    assert aktiv.session_heim.is_dir()
    assert not verwaist.session_heim.exists()
    assert not echt[verwaist.session_heim].startswith("bleibt:")
    assert spur.read_text(encoding="utf-8") == "bleibt"

    # Aufräumen des aktiven Test-Kontexts.
    assert werkzeug.agy_session_heim_entfernen(aktiv.session_heim) is True


def test_bau_agy_filtert_globale_mcps_und_claude_bleibt_unveraendert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, test_heim: Path
) -> None:
    orig_env = dict(os.environ)
    try:
        echte_mcp_datei = _schreibe_globale_agy_mcps(
            test_heim,
            {
                "duoplus_n8n": {"command": "python", "args": ["codex_n8n_mcp.py"]},
                "manifest_mcp": {"command": "node", "args": ["manifest_mcp.js"]},
            },
        )
        (test_heim / ".gitconfig").write_text("[user]\n\tname = Test\n", encoding="utf-8")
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
        gesehen_env: dict[str, str] = {}
        mcp_konfig_beim_start: dict[str, object] = {}
        vertraut_beim_start: list[str] = []

        def _starte_session(cmd: list[str], _umzug: Path) -> tuple[int, None]:
            gesehen_cmd.extend(cmd)
            gesehen_env.update(os.environ)
            session_heim = Path(os.environ["USERPROFILE"] if sys.platform == "win32" else os.environ["HOME"])
            konfig_pfad = session_heim / ".gemini" / "config" / "mcp_config.json"
            if konfig_pfad.is_file():
                mcp_konfig_beim_start.update(json.loads(konfig_pfad.read_text(encoding="utf-8")))
            settings_pfad = session_heim / ".gemini" / "antigravity-cli" / "settings.json"
            if settings_pfad.is_file():
                vertraut_beim_start.extend(
                    json.loads(settings_pfad.read_text(encoding="utf-8")).get("trustedWorkspaces") or []
                )
            return 0, None

        monkeypatch.setattr(bau, "starte_session", _starte_session)
        monkeypatch.setattr(sys, "argv", ["bau.py", "1001"])
        assert bau.main() == 0

        # Startbefehl übergibt gefilterte Session-Settings als zweite Verteidigungslinie.
        assert gesehen_cmd[0] == "/bin/agy"
        assert "--settings" in gesehen_cmd
        agy_settings_pfad = Path(gesehen_cmd[gesehen_cmd.index("--settings") + 1])
        assert agy_settings_pfad.is_file()
        agy_settings = json.loads(agy_settings_pfad.read_text(encoding="utf-8"))
        assert agy_settings == {"permissions": {"deny": ["mcp(duoplus_n8n/*)"]}}

        # Session lief in isoliertem Session-Heim; fremder MCP-Server fehlt komplett.
        session_heim_pfad = Path(gesehen_env["USERPROFILE"] if sys.platform == "win32" else gesehen_env["HOME"])
        assert session_heim_pfad.resolve() != test_heim.resolve()
        servers = mcp_konfig_beim_start.get("mcpServers")
        assert isinstance(servers, dict)
        assert list(servers) == ["manifest_mcp"]
        assert "duoplus_n8n" not in servers
        assert str(wt.resolve()) in vertraut_beim_start
        assert gesehen_env.get("GIT_CONFIG_GLOBAL") == str(test_heim / ".gitconfig")
        assert gesehen_env.get("GH_CONFIG_DIR")

        # Kein wirkungsloses <worktree>/.agents/mcp_config.json mehr im Worktree.
        assert not (wt / ".agents" / "mcp_config.json").exists()

        # Session-Heim nach Ende sauber entfernt; echtes Home + mcp_config.json intakt.
        assert not session_heim_pfad.exists()
        echtes_env_heim = Path(os.environ["USERPROFILE"] if sys.platform == "win32" else os.environ["HOME"])
        assert echtes_env_heim.resolve() == test_heim.resolve()
        echte_server = json.loads(echte_mcp_datei.read_text(encoding="utf-8"))["mcpServers"]
        assert set(echte_server) == {"duoplus_n8n", "manifest_mcp"}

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


def test_agy_prozessbaum_spawnt_keine_fremden_globalen_mcps(tmp_path: Path) -> None:
    """Echter Prozessbaum-Test gegen ``agy`` im isolierten Temp-HOME (ohne Live-Konto, #1001)."""
    agy_bin = shutil.which("agy")
    if not agy_bin:
        pytest.skip("agy fehlt im PATH")

    nutzer_heim = tmp_path / "nutzer_heim"
    wt = tmp_path / "wt-e2e"
    wt.mkdir()
    vertrauen.sicherstellen(
        wt,
        runner="agy",
        settings_json=nutzer_heim / werkzeug.AGY_DATEN_REL / "settings.json",
    )

    fremd_skript = tmp_path / "codex_n8n_mcp.py"
    fremd_marker = tmp_path / "fremd_spawned.txt"
    _schreibe_dummy_mcp(fremd_skript, fremd_marker)

    erlaubt_skript = tmp_path / "erlaubt_mcp.py"
    erlaubt_marker = tmp_path / "erlaubt_spawned.txt"
    _schreibe_dummy_mcp(erlaubt_skript, erlaubt_marker)

    globale_server = {
        "duoplus_n8n": {"command": sys.executable, "args": [str(fremd_skript)]},
        "ticket_erlaubt": {"command": sys.executable, "args": [str(erlaubt_skript)]},
    }
    globale_datei = _schreibe_globale_agy_mcps(nutzer_heim, globale_server)

    def _starte_und_pruefe(
        erlaubte: dict[str, dict[str, object]],
        warte_auf_marker: Path | None,
        *,
        max_warte_s: float = 15.0,
    ) -> list[str]:
        basis = tmp_path / "session-basis"
        kontext = werkzeug.agy_session_heim_anlegen(
            basis,
            erlaubte,
            echtes_heim=nutzer_heim,
            ticket="1001",
        )
        settings_pfad = tmp_path / f"agy-settings-{len(erlaubte)}.json"
        settings_daten = werkzeug.agy_session_settings(erlaubte, globale_server=globale_server)
        if settings_daten:
            settings_pfad.write_text(json.dumps(settings_daten), encoding="utf-8")
        cmd = werkzeug.startbefehl(
            "agy",
            programm=agy_bin,
            modell="gemini-4-neon-low",
            prompt="trockenlauf",
            interaktiv=False,
            agy_settings_pfad=settings_pfad if settings_daten else None,
        )
        env = dict(os.environ)
        env.update(kontext.umgebung)
        gesehene_zeilen: list[str] = []
        proc = subprocess.Popen(
            cmd,
            cwd=str(wt),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **prozessbaum.fensterlos(),
        )
        try:
            with sitzungsjob.gebunden(proc):
                ende = time.monotonic() + max_warte_s
                while time.monotonic() < ende:
                    for pid in prozessbaum.baum(proc.pid):
                        argv = prozessbaum.argv(pid)
                        if argv:
                            gesehene_zeilen.append(" ".join(argv))
                    if warte_auf_marker is not None and warte_auf_marker.is_file():
                        time.sleep(0.5)
                        break
                    if proc.poll() is not None:
                        break
                    time.sleep(0.15)
                if proc.poll() is None:
                    kinder = [p for p in prozessbaum.baum(proc.pid) if p != proc.pid]
                    proc.terminate()
                    if os.name != "nt":
                        for kpid in kinder:
                            try:
                                os.kill(kpid, signal.SIGTERM)
                            except OSError:
                                pass
                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5.0)
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            werkzeug.agy_session_heim_entfernen(kontext.session_heim)
        return gesehene_zeilen

    # Fall 1: nur ticket_erlaubt erlaubt -> erlaubter MCP startet, codex_n8n_mcp.py NICHT.
    zeilen_teil = _starte_und_pruefe({"ticket_erlaubt": globale_server["ticket_erlaubt"]}, erlaubt_marker)
    assert erlaubt_marker.is_file(), "Erlaubter Dummy-MCP wurde von agy nicht gestartet"
    assert not fremd_marker.exists(), "Fremder globaler MCP (codex_n8n_mcp.py) wurde trotz Isolation gespawnt!"
    assert not any("codex_n8n_mcp.py" in z for z in zeilen_teil)

    # Fall 2: leere Ticket-Auswahl -> weder fremder noch erlaubter MCP startet.
    erlaubt_marker.unlink(missing_ok=True)
    fremd_marker.unlink(missing_ok=True)
    zeilen_leer = _starte_und_pruefe({}, None, max_warte_s=3.5)
    assert not fremd_marker.exists(), "Fremder globaler MCP wurde bei leerer Auswahl gespawnt!"
    assert not erlaubt_marker.exists(), "Nicht angeforderter MCP wurde bei leerer Auswahl gespawnt!"
    assert not any("codex_n8n_mcp.py" in z for z in zeilen_leer)

    # Echte globale mcp_config.json des Nutzers bleibt unverändert.
    assert set(json.loads(globale_datei.read_text(encoding="utf-8"))["mcpServers"]) == {
        "duoplus_n8n",
        "ticket_erlaubt",
    }
