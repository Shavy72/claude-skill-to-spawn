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

from to_spawn import hooks, ja_einrichten, prozessbaum  # noqa: E402


def _hook(werkzeug: str, befehl: str | None = None, *, cwd: Path | None = None) -> tuple[int, str]:
    daten: dict = {"tool_name": werkzeug, "tool_input": {} if befehl is None else {"command": befehl}}
    if cwd is not None:
        daten["cwd"] = str(cwd)
    fehler = io.StringIO()
    code = hooks.hook_handlung_sperre(io.StringIO(json.dumps(daten)), fehler)
    return code, fehler.getvalue()


def _git_repo(ordner: Path, zweig: str) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    for args in (
        ["git", "init", "-b", zweig],
        ["git", "config", "user.email", "test@example.com"],
        ["git", "config", "user.name", "Test"],
    ):
        erg = subprocess.run(
            args,
            cwd=str(ordner),
            capture_output=True,
            text=True,
            check=False,
            **prozessbaum.ohne_fenster(),
        )
        assert erg.returncode == 0, erg.stdout + erg.stderr
    return ordner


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


# --- Befund 1: ssh ist Transport — Fern-Befehl nach denselben Handlungs-Regeln prüfen --------


@pytest.mark.parametrize(
    "befehl",
    [
        "ssh bau-server 'git log'",
        "ssh bau-server 'git log -n 5 --oneline'",
        "ssh bau-server uptime",
        "ssh bau-server 'cat /etc/hostname'",
        "ssh -o BatchMode=yes -o ConnectTimeout=5 bau-server 'git status'",
        "ssh -p 2222 -l bau bau-server 'ls -la'",
        "ssh bau-server 'rm -rf /tmp/probe-1'",
        "ssh bau-server 'rm -rf ~/tmp-bau/probe-1'",
        "ssh bau-server 'git log' | head -n 5",
        "timeout 30 ssh bau-server uptime",
        'bash -c "ssh bau-server uptime"',
    ],
)
def test_ssh_lesend_erlaubt(monkeypatch: pytest.MonkeyPatch, befehl: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    assert _hook("Bash", befehl) == (0, ""), befehl


@pytest.mark.parametrize(
    "befehl",
    [
        "ssh bau-server 'bash scripts/safe_deploy_vps.sh --skip-ci'",
        "ssh bau-server './scripts/deploy.sh'",
        "ssh bau-server 'rm -rf /opt/app'",
        "ssh bau-server rm -rf /var/www/app",
        "ssh bau-server 'rm -rf ~/projekt'",
        "ssh bau-server 'echo SECRET=1 >> /opt/app/.env'",
        "ssh bau-server 'echo SECRET=1 | tee /opt/app/.env'",
        "ssh bau-server 'cat /opt/app/.env'",
        "ssh bau-server 'systemctl restart app'",
        "ssh bau-server 'git push origin main'",
        "ssh bau-server 'git push'",
        "ssh bau-server 'gh pr merge 1037'",
        "ssh bau-server",
        "ssh bau-server ''",
        "ssh bau-server bash",
        "ssh bau-server 'unclosed quote",
        'ssh bau-server "$CMD"',
        "echo 'rm -rf /opt/app' | ssh bau-server sh",
        "ssh bau-server sh < script.sh",
        "ssh -o ProxyCommand='bash -c id' bau-server uptime",
        "ssh -o RemoteCommand='rm -rf /opt/app' bau-server uptime",
        "ssh -F /tmp/evil.cfg bau-server uptime",
        "ssh bau-server 'ssh live-server \"rm -rf /opt/app\"'",
        "scp datei.txt bau-server:/opt/app/",
    ],
)
def test_ssh_gefaehrlich_oder_unklar_gesperrt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, befehl: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    repo = _git_repo(tmp_path / "wt", "ticket/1031-klasse2-handlung")
    code, meldung = _hook("Bash", befehl, cwd=repo)
    assert code == 2, (befehl, meldung)


# --- Befund 2: bloßes git push auf eigenem Ticket-/WIP-Zweig ohne --force --------------------


@pytest.mark.parametrize("zweig", ["ticket/1031-klasse2-handlung", "wip/1031-sicherung"])
@pytest.mark.parametrize("befehl", ["git push", "git push -q", "git push origin"])
def test_blosses_git_push_auf_eigenem_zweig_erlaubt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, zweig: str, befehl: str
) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    repo = _git_repo(tmp_path / "wt", zweig)
    assert _hook("Bash", befehl, cwd=repo) == (0, ""), (zweig, befehl)


def test_blosses_git_push_mit_git_c_und_cd(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    eigen = _git_repo(tmp_path / "eigen", "ticket/1031-klasse2-handlung")
    fremd = _git_repo(tmp_path / "fremd", "main")
    assert _hook("Bash", f'git -C "{eigen}" push', cwd=fremd) == (0, "")
    assert _hook("Bash", f'git -C "{fremd}" push', cwd=eigen)[0] == 2
    assert _hook("Bash", f'cd "{eigen}" && git push', cwd=fremd) == (0, "")
    assert _hook("Bash", f'cd "{fremd}" && git push', cwd=eigen)[0] == 2


@pytest.mark.parametrize(
    "befehl",
    [
        "git push --force",
        "git push -f",
        "git push -uf",
        "git push --force-with-lease",
        "git push --force-if-includes",
        "git push --tags",
        "git push --all",
        "git push origin --force",
        "git -c push.default=matching push",
    ],
)
def test_blosses_git_push_force_oder_sammel_gesperrt(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, befehl: str
) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    repo = _git_repo(tmp_path / "wt", "ticket/1031-klasse2-handlung")
    assert _hook("Bash", befehl, cwd=repo)[0] == 2, befehl


@pytest.mark.parametrize("zweig", ["main", "master", "ticket/999-fremd", "wip/999-fremd", "feat/1031-x"])
def test_blosses_git_push_fremder_zweig_gesperrt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, zweig: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    repo = _git_repo(tmp_path / "wt", zweig)
    assert _hook("Bash", "git push", cwd=repo)[0] == 2, zweig


def test_blosses_git_push_ohne_git_repo_gesperrt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    kein_repo = tmp_path / "kein-repo"
    kein_repo.mkdir()
    assert _hook("Bash", "git push", cwd=kein_repo)[0] == 2


# --- Befund 3: rm -rf in Temp-Ordner (Variablen auflösen) oder eigenem Worktree --------------


def test_rm_rf_temp_variablen_und_worktree_erlaubt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    tmpdir = tmp_path / "tmp-bau"
    temp_win = tmp_path / "temp-win"
    tmp_alt = tmp_path / "tmp-alt"
    wt = _git_repo(tmp_path / "wt-1031", "ticket/1031-klasse2-handlung")
    for p in (tmpdir, temp_win, tmp_alt):
        p.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmpdir))
    monkeypatch.setenv("TEMP", str(temp_win))
    monkeypatch.setenv("TMP", str(tmp_alt))
    monkeypatch.setenv("TO_SPAWN_LOG_REPO", "/srv/worktrees/wt-1031")

    erlaubt = [
        "rm -rf $TMPDIR/probe-1",
        'rm -rf "$TMPDIR/probe mit leer"',
        "rm -rf ${TMPDIR}/probe-1",
        "rm -rf $TEMP/probe-1",
        "rm -rf $TMP/probe-1",
        r"rm -rf %TEMP%\probe-1",
        "rm -rf %TEMP%/probe-1",
        "rm -rf ~/tmp-bau/probe-1",
        "rm -rf /srv/worktrees/wt-1031/build",
        f'rm -rf "{wt}/build"',
        'rm -rf "$PWD/build"',
    ]
    for befehl in erlaubt:
        assert _hook("Bash", befehl, cwd=wt) == (0, ""), befehl


def test_rm_rf_ausserhalb_temp_oder_worktree_gesperrt(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "1031")
    tmpdir = tmp_path / "tmp-bau"
    tmpdir.mkdir()
    wt = _git_repo(tmp_path / "wt-1031", "ticket/1031-klasse2-handlung")
    monkeypatch.setenv("TMPDIR", str(tmpdir))
    monkeypatch.setenv("TEMP", str(tmpdir))
    monkeypatch.setenv("TMP", str(tmpdir))
    monkeypatch.setenv("TO_SPAWN_LOG_REPO", "/srv/worktrees/wt-1031")
    monkeypatch.delenv("UNBEKANNT_1031", raising=False)

    # Auch wenn TMPDIR selbst unter /tmp liegt (z. B. pytest tmp_path auf Linux), bleibt die Wurzel gesperrt.
    assert _hook("Bash", "rm -rf $TMPDIR", cwd=wt)[0] == 2
    assert _hook("Bash", "rm -rf $TMPDIR/", cwd=wt)[0] == 2

    # Außerhalb von /tmp liegender Temp-Ordner: Wurzel selbst und Ausbruch per .. sind gesperrt.
    monkeypatch.setenv("TMPDIR", "/srv/tmp-bau")
    monkeypatch.setenv("TEMP", "/srv/tmp-bau")
    monkeypatch.setenv("TMP", "/srv/tmp-bau")

    gesperrt = [
        "rm -rf /opt/app",
        "rm -rf $TMPDIR",
        "rm -rf $TMPDIR/",
        "rm -rf $TMPDIR/../etc",
        "rm -rf ~/tmp-bau",
        "rm -rf ~/tmp-bau/../projekt",
        "rm -rf /tmp/../etc",
        "rm -rf $UNBEKANNT_1031/probe-1",
        "rm -rf /srv/worktrees/wt-1031",
        "rm -rf /srv/worktrees/wt-1031/../fremd",
        "rm -rf /srv/worktrees/fremd",
    ]
    for befehl in gesperrt:
        assert _hook("Bash", befehl, cwd=wt)[0] == 2, befehl

    monkeypatch.delenv("TMPDIR", raising=False)
    assert _hook("Bash", "rm -rf $TMPDIR/probe-1", cwd=wt)[0] == 2
    monkeypatch.setenv("TMPDIR", "/")
    assert _hook("Bash", "rm -rf $TMPDIR/probe-1", cwd=wt)[0] == 2
    monkeypatch.setenv("TMPDIR", str(Path.home()))
    assert _hook("Bash", "rm -rf $TMPDIR/probe-1", cwd=wt)[0] == 2

    # Auch wenn HOME selbst unter /tmp liegt (z. B. Test-Heim unter Linux), bleibt ~/tmp-bau/../projekt gesperrt.
    monkeypatch.setenv("HOME", "/tmp/sim-heim")
    monkeypatch.setenv("TMPDIR", "/srv/tmp-bau")
    assert _hook("Bash", "rm -rf ~/tmp-bau/../projekt", cwd=wt)[0] == 2
    assert _hook("Bash", "rm -rf ~/tmp-bau/probe-1", cwd=wt) == (0, "")
