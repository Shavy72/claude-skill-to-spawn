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

import json
import os
from pathlib import Path

from to_spawn import nest, vertrauen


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
