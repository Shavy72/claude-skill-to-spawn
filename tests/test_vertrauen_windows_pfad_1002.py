"""#1002: Windows-Vertrauensschlüssel in ``~/.claude.json`` (Backslash + Slash) und ``agy``.

Prüft plattformneutral (Linux + GitHub-Windows-Läufer):
- Windows-Laufwerkspfade (mit ``\\`` oder ``/``) werden normalisiert und in
  ``~/.claude.json`` unter ``projects[...]`` in beiden Schreibweisen (``C:\\...`` und
  ``C:/...``) mit ``hasTrustDialogAccepted: true`` eingetragen.
- Idempotenz: zweiter Aufruf (auch mit der jeweils anderen Schreibweise, kleinem
  Laufwerksbuchstaben oder abschließendem Trenner) liefert ``[]`` und lässt die Datei
  byte-gleich.
- Fremde Projekte, fremde Top-Level-Felder und vorhandene Projekt-Felder bleiben erhalten.
- ``agy`` (``trustedWorkspaces``) erkennt Slash-/Backslash-Varianten normalisiert als
  bereits vorhanden (keine Duplikate, byte-gleich).
- ``to_spawn.nest.setze_onboarding`` trägt Windows-Pfade konsistent in beiden
  Schreibweisen ein; Linux-Pfade bleiben ohne doppelte Einträge.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from to_spawn import nest, vertrauen

SKILL = Path(__file__).resolve().parent.parent


def _lade_skript(name: str, datei: str) -> ModuleType:
    if str(SKILL) not in sys.path:
        sys.path.insert(0, str(SKILL))
    spec = importlib.util.spec_from_file_location(name, SKILL / "skripte" / datei)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules[name] = modul
    spec.loader.exec_module(modul)
    return modul


def test_claude_vertrauen_windows_backslash_schreibt_beide_varianten_und_ist_idempotent(tmp_path: Path) -> None:
    claude_json = tmp_path / ".claude.json"
    claude_json.write_text(
        json.dumps(
            {
                "fremd": 42,
                "projects": {
                    "/anderes/projekt": {"merkmal": "bleibt"},
                    "C:/dev/probe/repo": {"allowedTools": ["Read"]},
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    geaendert = vertrauen.sicherstellen(Path(r"C:\dev\probe\repo"), claude_json=claude_json)
    assert geaendert == [r"C:\dev\probe\repo"]

    daten = json.loads(claude_json.read_text(encoding="utf-8"))
    assert daten["fremd"] == 42
    assert daten["projects"]["/anderes/projekt"] == {"merkmal": "bleibt"}
    assert daten["projects"][r"C:\dev\probe\repo"]["hasTrustDialogAccepted"] is True
    assert daten["projects"]["C:/dev/probe/repo"]["hasTrustDialogAccepted"] is True
    assert daten["projects"]["C:/dev/probe/repo"]["allowedTools"] == ["Read"]

    vorher = claude_json.read_bytes()
    assert vertrauen.sicherstellen(Path(r"C:\dev\probe\repo"), claude_json=claude_json) == []
    assert vertrauen.sicherstellen(Path("C:/dev/probe/repo"), claude_json=claude_json) == []
    assert vertrauen.sicherstellen(Path("c:/dev/probe/repo/"), claude_json=claude_json) == []
    assert claude_json.read_bytes() == vorher, "zweiter Aufruf darf ~/.claude.json nicht ändern"


def test_claude_vertrauen_windows_slash_und_heilung_alter_backslash_eintraege(tmp_path: Path) -> None:
    claude_json = tmp_path / ".claude.json"
    claude_json.write_text(
        json.dumps(
            {
                "projects": {
                    r"C:\dev\probe\alt": {"hasTrustDialogAccepted": True, "mcpServers": {"a": {}}},
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    geaendert = vertrauen.sicherstellen(
        Path("C:/dev/probe/wt-1002"),
        Path(r"C:\dev\probe\alt"),
        claude_json=claude_json,
    )
    assert geaendert == [r"C:\dev\probe\wt-1002", r"C:\dev\probe\alt"]

    daten = json.loads(claude_json.read_text(encoding="utf-8"))
    assert daten["projects"][r"C:\dev\probe\wt-1002"]["hasTrustDialogAccepted"] is True
    assert daten["projects"]["C:/dev/probe/wt-1002"]["hasTrustDialogAccepted"] is True
    assert daten["projects"][r"C:\dev\probe\alt"] == {
        "hasTrustDialogAccepted": True,
        "mcpServers": {"a": {}},
    }
    assert daten["projects"]["C:/dev/probe/alt"]["hasTrustDialogAccepted"] is True

    vorher = claude_json.read_bytes()
    assert (
        vertrauen.sicherstellen(
            Path(r"C:\dev\probe\wt-1002"),
            Path("C:/dev/probe/alt"),
            claude_json=claude_json,
        )
        == []
    )
    assert claude_json.read_bytes() == vorher


def test_claude_vertrauen_lokaler_pfad_plattformgerecht(tmp_path: Path) -> None:
    claude_json = tmp_path / ".claude.json"
    ziel = tmp_path / "arbeit-1002"
    ziel.mkdir()

    geaendert = vertrauen.sicherstellen(ziel, claude_json=claude_json)
    assert geaendert == [str(ziel.resolve())]

    daten = json.loads(claude_json.read_text(encoding="utf-8"))
    if os.name == "nt":
        assert len(daten["projects"]) == 2
        assert daten["projects"][str(ziel.resolve())]["hasTrustDialogAccepted"] is True
        assert daten["projects"][ziel.resolve().as_posix()]["hasTrustDialogAccepted"] is True
    else:
        assert list(daten["projects"].keys()) == [str(ziel.resolve())]
        assert daten["projects"][str(ziel.resolve())]["hasTrustDialogAccepted"] is True

    vorher = claude_json.read_bytes()
    assert vertrauen.sicherstellen(ziel, claude_json=claude_json) == []
    assert claude_json.read_bytes() == vorher


def test_agy_vertrauen_erkennt_windows_slash_und_backslash_normalisiert(tmp_path: Path) -> None:
    settings_json = tmp_path / "settings.json"
    settings_json.write_text(
        json.dumps(
            {
                "toolPermission": "always-proceed",
                "trustedWorkspaces": ["C:/dev/probe/agy-slash", r"C:\dev\probe\agy-backslash"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    vorher = settings_json.read_bytes()
    assert (
        vertrauen.sicherstellen(
            Path(r"C:\dev\probe\agy-slash"),
            Path("C:/dev/probe/agy-backslash"),
            Path("c:/dev/probe/agy-slash/"),
            runner="agy",
            settings_json=settings_json,
        )
        == []
    )
    assert settings_json.read_bytes() == vorher, "normalisiert bekannte Pfade dürfen keine Duplikate erzeugen"

    geaendert = vertrauen.sicherstellen(
        Path("C:/dev/probe/agy-neu"),
        runner="agy",
        settings_json=settings_json,
    )
    assert geaendert == [r"C:\dev\probe\agy-neu"]
    daten = json.loads(settings_json.read_text(encoding="utf-8"))
    assert daten["toolPermission"] == "always-proceed"
    assert daten["trustedWorkspaces"] == [
        "C:/dev/probe/agy-slash",
        r"C:\dev\probe\agy-backslash",
        r"C:\dev\probe\agy-neu",
    ]

    danach = settings_json.read_bytes()
    assert (
        vertrauen.sicherstellen(
            Path(r"C:\dev\probe\agy-neu"),
            runner="agy",
            settings_json=settings_json,
        )
        == []
    )
    assert settings_json.read_bytes() == danach


def test_nest_onboarding_schreibt_windows_beide_varianten_und_linux_einfach(tmp_path: Path) -> None:
    claude_json = tmp_path / ".claude.json"
    claude_json.write_text(
        json.dumps(
            {
                "fremd": True,
                "projects": {
                    "/srv/fremd": {"a": 1},
                    "C:/dev/probe/nest-repo": {"allowedTools": ["Bash"]},
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    nest.setze_onboarding(
        claude_json,
        [r"C:\dev\probe\nest-repo", "C:/dev/probe/nest-wt/", "/srv/probe/linux-repo"],
    )

    daten = json.loads(claude_json.read_text(encoding="utf-8"))
    assert daten["fremd"] is True
    assert daten["hasCompletedOnboarding"] is True
    assert daten["projects"]["/srv/fremd"] == {"a": 1}
    assert daten["projects"][r"C:\dev\probe\nest-repo"]["hasTrustDialogAccepted"] is True
    assert daten["projects"]["C:/dev/probe/nest-repo"] == {
        "allowedTools": ["Bash"],
        "hasTrustDialogAccepted": True,
    }
    assert daten["projects"][r"C:\dev\probe\nest-wt"]["hasTrustDialogAccepted"] is True
    assert daten["projects"]["C:/dev/probe/nest-wt"]["hasTrustDialogAccepted"] is True
    assert daten["projects"]["/srv/probe/linux-repo"] == {"hasTrustDialogAccepted": True}
    assert set(daten["projects"].keys()) == {
        "/srv/fremd",
        r"C:\dev\probe\nest-repo",
        "C:/dev/probe/nest-repo",
        r"C:\dev\probe\nest-wt",
        "C:/dev/probe/nest-wt",
        "/srv/probe/linux-repo",
    }


def test_leitstand_sitzung_vertraut_repo_vor_start_und_probe_bleibt_ohne_datei(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1002: ``leitstand_fenster.sitzung`` schreibt Vertrauen vor ``starter.starte``; ``--probe`` schreibt nichts."""
    lf = _lade_skript("leitstand_fenster_1002", "leitstand_fenster.py")
    heim = tmp_path / "heim"
    heim.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    claude_json = heim / ".claude.json"
    assert not claude_json.exists()

    ablage = lf.Ablage(repo=repo, spec="1002")
    assert lf.sitzung(ablage, probe=True) == 0
    assert not claude_json.exists(), "--probe darf ~/.claude.json nicht anlegen"

    fake_claude = tmp_path / "claude-attrappe"
    fake_claude.write_text("", encoding="utf-8")
    vor_start: dict[str, Any] = {}

    class _FakeProc:
        pid = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def _fake_starte(cmd: list[str], *, cwd: Path | str | None = None, env: dict[str, str] | None = None) -> _FakeProc:
        vor_start["existiert"] = claude_json.is_file()
        vor_start["daten"] = json.loads(claude_json.read_text(encoding="utf-8")) if claude_json.is_file() else None
        vor_start["cwd"] = cwd
        return _FakeProc()

    monkeypatch.setattr(lf.starter, "finde", lambda _name: str(fake_claude))
    monkeypatch.setattr(lf.starter, "starte", _fake_starte)
    monkeypatch.setattr(lf.sitzungsjob, "gebunden", lambda _p: contextlib.nullcontext())

    rc = lf.sitzung(ablage, aufsicht_takt=0.05, max_staffeln=1)
    assert rc == 0
    assert vor_start["existiert"] is True, "~/.claude.json muss vor starter.starte existieren"
    assert isinstance(vor_start["daten"], dict)
    projekte = vor_start["daten"]["projects"]
    varianten = vertrauen.pfad_varianten(repo)
    if os.name == "nt":
        assert len(varianten) == 2
        assert str(repo.resolve()) in varianten
        assert repo.resolve().as_posix() in varianten
    for schluessel in varianten:
        assert projekte[schluessel]["hasTrustDialogAccepted"] is True


def test_wache_vertraut_repo_ordner_und_abweichendem_start_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1002: ``wache.py`` bestätigt Vertrauen sowohl für ``REPO_ORDNER`` als auch für ``ordner`` (``cwd``)."""
    wache = _lade_skript("wache_1002", "wache.py")
    heim = tmp_path / "heim"
    heim.mkdir()
    repo_ordner = tmp_path / "haupt-repo"
    repo_ordner.mkdir()
    worktree_cwd = tmp_path / "wt-1002"
    worktree_cwd.mkdir()
    claude_json = heim / ".claude.json"
    assert not claude_json.exists()

    orig_env = os.environ.copy()
    vor_fahre: dict[str, Any] = {}

    def _fake_fahre(**kwargs: Any) -> int:
        vor_fahre["cwd"] = kwargs.get("cwd")
        vor_fahre["existiert"] = claude_json.is_file()
        vor_fahre["daten"] = json.loads(claude_json.read_text(encoding="utf-8")) if claude_json.is_file() else None
        return 0

    @contextlib.contextmanager
    def _ohne_faden(*_a: Any, **_k: Any):
        yield None

    try:
        monkeypatch.setenv("HOME", str(heim))
        monkeypatch.setenv("USERPROFILE", str(heim))
        monkeypatch.setattr(wache, "REPO_ORDNER", repo_ordner)
        monkeypatch.setattr(wache, "repo_slug_oder_abbruch", lambda: "test/repo")
        monkeypatch.setattr(wache, "start_ordner", lambda: worktree_cwd)
        monkeypatch.setattr(wache, "auf_speicher_warten", lambda *_a, **_k: 0)
        monkeypatch.setattr(wache, "_nachstarter_starten", lambda *_a, **_k: None)
        monkeypatch.setattr(wache, "terminal_log_abschalten", lambda *_a, **_k: None)
        monkeypatch.setattr(wache.config, "sicherstellen", lambda *_a, **_k: None)
        monkeypatch.setattr(wache.config, "lade", lambda *_a, **_k: {})
        monkeypatch.setattr(wache.startklar, "gate", lambda *_a, **_k: 0)
        monkeypatch.setattr(wache.nest, "git_hooks_einrichten", lambda *_a, **_k: None)
        monkeypatch.setattr(wache.context_mode, "pruefen", lambda **_k: tmp_path)
        monkeypatch.setattr(wache.context_mode, "server_eintrag", lambda *_a, **_k: {})
        monkeypatch.setattr(wache.sitzung_filter, "aufseher_skill_auswahl", lambda *_a, **_k: ([], {}))
        monkeypatch.setattr(wache.sitzung_filter, "aufseher_mcp_auswahl", lambda *_a, **_k: ({}, False))
        monkeypatch.setattr(wache.terminal_maus, "maus_ruhig", lambda *_a, **_k: None)
        monkeypatch.setattr(wache.starter, "finde", lambda *_a, **_k: "claude-attrappe")
        monkeypatch.setattr(wache, "wache_sperre_betreten", lambda *_a, **_k: (True, "", 0, contextlib.nullcontext()))
        monkeypatch.setattr(wache.handoff_blick, "laeuft", _ohne_faden)
        monkeypatch.setattr(wache.briefkasten_wecker, "laeuft", _ohne_faden)
        monkeypatch.setattr(wache.waechter_lauf, "fahre", _fake_fahre)
        lauf_dir = tmp_path / "lauf"
        lauf_dir.mkdir()
        monkeypatch.setattr(wache.tempfile, "mkdtemp", lambda **_k: str(lauf_dir))
        monkeypatch.setattr(sys, "argv", ["wache.py", "1002"])

        rc = wache.main()
    finally:
        os.environ.clear()
        os.environ.update(orig_env)

    assert rc == 0
    assert vor_fahre["cwd"] == worktree_cwd
    assert vor_fahre["existiert"] is True
    assert isinstance(vor_fahre["daten"], dict)
    projekte = vor_fahre["daten"]["projects"]
    for ziel in (repo_ordner, worktree_cwd):
        for schluessel in vertrauen.pfad_varianten(ziel):
            assert projekte[schluessel]["hasTrustDialogAccepted"] is True
