"""#1018: Auto-Install im Hausmeister (Linux + Windows) — neuen main-Stand installieren,
sobald CI grün ist, keine Läufe aktiv sind und der Klon sauber per ``git pull --ff-only``
nachziehbar ist.

Weg-Tests ohne Attrappen für die Entscheidungslogik:
- Aktive Läufe (Prozess ``bau.py``/``wache.py``/``leitstand.py``/``capo.py``, echter
  Hintergrund-Prozess, tmux-Session ``spec-*``) → verschoben, ``STAND.json`` unverändert,
  eine Zeile ``Install verschoben: …`` im Hausmeister-Log.
- Unsauberer Klon, falscher Zweig oder Divergenz (``git pull --ff-only`` scheitert) →
  verschoben, ``STAND.json`` unverändert.
- CI rot oder laufend (``install_pruefung.entscheiden`` gegen ``TO_SPAWN_GH_STUB``) →
  verschoben, ``STAND.json`` unverändert.
- Still + CI grün + sauberer Klon → zieht ``main`` nach, installiert (``install.sh`` /
  ``install.ps1``), aktualisiert ``STAND.json`` auf den neuen Commit; Folgelauf meldet
  ``aktuell`` ohne neuen Log-Eintrag.
- Hausmeister-Integration: Trockenlauf installiert nie; Lauf aus Git-Klon installiert nie.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_install_sperre_577 import _gh_ci_stub
from test_install_suite_rot_415 import _git, _lese_jsonl, _mini_klon

from to_spawn import hausmeister, prozessbaum, skill_stand

ORIGIN_URL = "ssh://git@github.com/test-org/skill-test.git"


def _ssh_upload_pack_stub(tmp_path: Path, bare: Path) -> str:
    """Plattformneutraler ``GIT_SSH_COMMAND``: leitet ``git ls-remote``/``pull`` an ``bare`` weiter."""
    skript = tmp_path / "git_ssh_stub.py"
    skript.write_text(
        f"import subprocess, sys\nsys.exit(subprocess.run(['git', 'upload-pack', {str(bare)!r}], check=False).returncode)\n",
        encoding="utf-8",
    )
    py = Path(sys.executable).as_posix()
    return f'"{py}" "{skript.as_posix()}"'


def _setup_auto_install_umgebung(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    check_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Legt bare-origin + lokalen Skill-Klon (Commit A) + installierte Kopie (STAND.json = A)
    + neuen Commit B auf ``origin/main`` an (ohne Attrappen für die Entscheidungslogik)."""
    heim = tmp_path / "heim"
    heim.mkdir(parents=True, exist_ok=True)
    skills = heim / ".claude" / "skills"
    installiert = skills / "to-spawn"
    installiert.mkdir(parents=True, exist_ok=True)
    log_datei = heim / ".claude" / "to-spawn" / "hausmeister.jsonl"
    profil = heim / "profil.ps1"

    klon, sha_alt = _mini_klon(
        tmp_path,
        test_inhalt="def test_ok() -> None:\n    assert True\n",
        name="skill-klon",
        origin_url=ORIGIN_URL,
        marker_text="Stand Alt\n",
    )
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _git(klon, "config", k, v)
    # .gitignore (wie im echten Repo, damit __pycache__ den Klon nicht dirty macht)
    # + globale_regeln.py braucht mindestens eine Regel-Datei in kette/global/.
    (klon / ".gitignore").write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
    (klon / "kette" / "global" / "00-probe.md").write_text("# Regel\n", encoding="utf-8")
    _git(klon, "add", ".gitignore", "kette/global/00-probe.md")
    _git(klon, "commit", "-q", "-m", "regel und gitignore")
    sha_alt = _git(klon, "rev-parse", "HEAD")

    # Bare-Origin lokal anlegen; origin bleibt ORIGIN_URL (github.com-Slug für install_pruefung.ci_pruefen),
    # während GIT_SSH_COMMAND git ls-remote und git pull offline an das lokale Bare-Repo leitet.
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    _git(klon, "push", "-q", str(bare), "main")

    # Installierte Kopie mit STAND.json auf Stand Alt (ohne .git)
    (installiert / "SKILL.md").write_text("# Skill\nStand Alt\n", encoding="utf-8")
    stempel_alt = {
        "commit": sha_alt,
        "zeit": "2026-12-01T06:00:00+00:00",
        "quelle": ORIGIN_URL,
        "klon": str(klon),
        "dirty": "nein",
    }
    (installiert / skill_stand.STEMPEL).write_text(json.dumps(stempel_alt, indent=2) + "\n", encoding="utf-8")

    # Zweiter Klon pusht Commit B nach origin/main (klon + installiert bleiben auf A).
    pusher = tmp_path / "pusher"
    _git(tmp_path, "clone", "-q", str(bare), str(pusher))
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("commit.gpgsign", "false")):
        _git(pusher, "config", k, v)
    (pusher / "SKILL.md").write_text("# Skill\nStand Neu\n", encoding="utf-8")
    _git(pusher, "add", "SKILL.md")
    _git(pusher, "commit", "-q", "-m", "feat: neuer Stand")
    _git(pusher, "push", "-q", "origin", "main")
    sha_neu = _git(pusher, "rev-parse", "HEAD")
    assert sha_neu != sha_alt

    gh_stand = tmp_path / "gh_stand.json"
    stub = _gh_ci_stub(tmp_path, check_runs=check_runs, zustand_datei=gh_stand)

    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("USERPROFILE", str(heim))
    monkeypatch.setenv("GIT_SSH_COMMAND", _ssh_upload_pack_stub(tmp_path, bare))
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))
    monkeypatch.setenv("TO_SPAWN_INSTALL_LOG", str(tmp_path / "install_fehler.jsonl"))
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_LOG", str(log_datei))
    # PYTEST_CURRENT_TEST entfernen, damit install_pruefung.entscheiden wirklich ci_pruefen läuft.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("TO_SPAWN_TESTLAUF", "1")

    return {
        "heim": heim,
        "skills": skills,
        "installiert": installiert,
        "klon": klon,
        "bare": bare,
        "sha_alt": sha_alt,
        "sha_neu": sha_neu,
        "log_datei": log_datei,
        "profil": profil,
        "gh_stand": gh_stand,
    }


def _gruene_ci() -> list[dict[str, Any]]:
    return [
        {
            "id": 100,
            "name": "pytest (ubuntu-latest)",
            "status": "completed",
            "conclusion": "success",
            "html_url": "https://github.com/test-org/skill-test/actions/runs/100/job/1",
        }
    ]


def _rote_ci() -> list[dict[str, Any]]:
    return [
        {
            "id": 101,
            "name": "pytest (ubuntu-latest)",
            "status": "completed",
            "conclusion": "failure",
            "html_url": "https://github.com/test-org/skill-test/actions/runs/101/job/1",
        }
    ]


def _laufende_ci() -> list[dict[str, Any]]:
    return [
        {
            "id": 102,
            "name": "pytest (ubuntu-latest)",
            "status": "in_progress",
            "conclusion": None,
            "html_url": "https://github.com/test-org/skill-test/actions/runs/102/job/1",
        }
    ]


def _stempel_commit(installiert: Path) -> str:
    return json.loads((installiert / skill_stand.STEMPEL).read_text(encoding="utf-8")).get("commit", "")


@pytest.mark.parametrize(
    ("label", "cmdline"),
    [
        ("bau", "python /repo/scripts/bau.py 1018"),
        ("wache", "python /repo/scripts/wache.py 42"),
        ("leitstand", "python /home/nutzer/.claude/skills/to-spawn/skripte/leitstand.py 42 sitzung"),
        ("capo", "python /repo/scripts/capo.py 42"),
    ],
)
def test_aktive_prozesse_verschieben_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    cmdline: str,
) -> None:
    """Aktive bau/wache/leitstand/capo-Prozesse verschieben die Installation mit Log-Zeile."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())
    prozesse = {
        1: (0, "init", 1),
        9001: (1, cmdline, 100),
    }

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse=prozesse,
        tmux_sitzungen=[],
        eigene_pids={1},
    )

    assert erg.ausgang == "verschoben", f"{label}: {erg}"
    assert _stempel_commit(u["installiert"]) == u["sha_alt"]
    zeilen = _lese_jsonl(u["log_datei"])
    assert len(zeilen) == 1
    assert zeilen[0]["art"] == "auto_install"
    assert zeilen[0]["ergebnis"] == "verschoben"
    assert zeilen[0]["meldung"].startswith("Install verschoben: ")


def test_echter_laufender_bau_prozess_wird_erkannt() -> None:
    """Weg-Test ohne Attrappen: ein echter Kind-Prozess mit ``bau.py 999`` blockiert ``aktive_laeufe``."""
    from to_spawn import auto_install

    kind = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", "bau.py", "999"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **prozessbaum.fensterlos(),
    )
    try:
        funde = auto_install.aktive_laeufe(tmux_sitzungen=[])
        assert any("bau" in f.lower() or "999" in f for f in funde), f"echter bau-Prozess nicht erkannt: {funde}"
    finally:
        kind.terminate()
        try:
            kind.wait(timeout=5)
        except subprocess.TimeoutExpired:
            kind.kill()
            kind.wait(timeout=5)


@pytest.mark.parametrize("sitzung", ["spec-42", "spec-app-1018"])
def test_aktive_tmux_spec_sitzung_verschiebt_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sitzung: str,
) -> None:
    """Laufende tmux-Sitzung ``spec-*`` verschiebt die Installation mit Log-Zeile."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())
    prozesse = {1: (0, "init", 1)}

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse=prozesse,
        tmux_sitzungen=[sitzung],
        eigene_pids={1},
    )

    assert erg.ausgang == "verschoben"
    assert sitzung in erg.grund
    assert _stempel_commit(u["installiert"]) == u["sha_alt"]
    zeilen = _lese_jsonl(u["log_datei"])
    assert len(zeilen) == 1
    assert zeilen[0]["meldung"].startswith("Install verschoben: ")
    assert sitzung in zeilen[0]["meldung"]


def test_unsauberer_klon_verschiebt_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ungespeicherte Änderungen im Skill-Klon verhindern ``git pull`` und Installation."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())
    (u["klon"] / "schmutzig.txt").write_text("lokal\n", encoding="utf-8")

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )

    assert erg.ausgang == "verschoben"
    assert _stempel_commit(u["installiert"]) == u["sha_alt"]
    zeilen = _lese_jsonl(u["log_datei"])
    assert len(zeilen) == 1
    assert zeilen[0]["meldung"].startswith("Install verschoben: ")


def test_divergierter_klon_ff_only_fehler_verschiebt_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scheitert ``git pull --ff-only`` (lokaler Commit weicht ab), bleibt alter Stand erhalten."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())
    (u["klon"] / "lokal.txt").write_text("divergiert\n", encoding="utf-8")
    _git(u["klon"], "add", "lokal.txt")
    _git(u["klon"], "commit", "-q", "-m", "lokaler commit")

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )

    assert erg.ausgang == "verschoben"
    assert _stempel_commit(u["installiert"]) == u["sha_alt"]
    zeilen = _lese_jsonl(u["log_datei"])
    assert len(zeilen) == 1
    assert zeilen[0]["meldung"].startswith("Install verschoben: ")


@pytest.mark.parametrize("ci_runs", [_rote_ci(), _laufende_ci()], ids=["ci_rot", "ci_laeuft"])
def test_ci_nicht_gruen_verschiebt_installation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ci_runs: list[dict[str, Any]],
) -> None:
    """Rote oder laufende CI auf ``origin/main`` sperrt über ``install_pruefung.entscheiden``."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=ci_runs)

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )

    assert erg.ausgang == "verschoben"
    assert _stempel_commit(u["installiert"]) == u["sha_alt"]
    zeilen = _lese_jsonl(u["log_datei"])
    assert len(zeilen) == 1
    assert zeilen[0]["meldung"].startswith("Install verschoben: ")


def test_still_und_ci_gruen_installiert_und_aktualisiert_stand_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Weg-Test ohne Attrappen: keine Läufe + CI grün + sauberer Klon → pull + Install + STAND.json neu."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )

    assert erg.ausgang == "installiert", f"erwartet installiert, bekam: {erg}"
    assert _stempel_commit(u["installiert"]) == u["sha_neu"]
    assert "Stand Neu" in (u["installiert"] / "SKILL.md").read_text(encoding="utf-8")
    zeilen = _lese_jsonl(u["log_datei"])
    assert len(zeilen) == 1
    assert zeilen[0]["art"] == "auto_install"
    assert zeilen[0]["ergebnis"] == "installiert"

    # Zweiter Lauf auf bereits aktuellem Stand: kein erneutes Install, keine neue Log-Zeile.
    erg2 = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        klon=u["klon"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )
    assert erg2.ausgang == "aktuell"
    assert len(_lese_jsonl(u["log_datei"])) == 1


def test_git_klon_statt_installierter_kopie_tut_nichts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Läuft der Hausmeister direkt aus einem Git-Klon (Entwicklung/Tests), passiert nichts."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())
    erg = auto_install.pruefen_und_installieren(
        skill=u["klon"],
        log_datei=u["log_datei"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )
    assert erg.ausgang == "kein_install"
    assert not u["log_datei"].exists()


def test_hausmeister_rundgang_ruft_auto_install_nur_bei_voll_lauf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hausmeister-Integration: Trockenlauf ruft auto_install nie; voller Lauf mit ``docker=True`` schon."""
    from to_spawn import auto_install

    wurzeln = tmp_path / "wurzeln"
    wurzeln.mkdir()
    log_datei = tmp_path / "hausmeister.jsonl"
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_WURZELN", str(wurzeln))
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_LOG", str(log_datei))
    monkeypatch.setenv("TO_SPAWN_MASCHINE", str(tmp_path / "maschine.json"))

    aufrufe: list[Path | None] = []

    def _spur(*, log_datei: Path | None = None, **_kw: Any) -> auto_install.InstallErgebnis:
        aufrufe.append(log_datei)
        return auto_install.InstallErgebnis("kein_install", "Test-Spur")

    monkeypatch.setattr(auto_install, "pruefen_und_installieren", _spur)

    # Trockenlauf: darf nicht installieren
    hausmeister.aufraeumen_alles(loeschen=False)
    assert aufrufe == []

    # Voller Löschlauf (wie PC-Aufgabe 03:30 und Server-Cron): ruft auto_install genau einmal
    hausmeister.aufraeumen_alles(loeschen=True)
    assert len(aufrufe) == 1
    assert aufrufe[0] == log_datei


def test_skill_klon_aus_maschine_json_ohne_klon_parameter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ohne explizites ``klon=`` liest ``_skill_klon`` den Pfad über ``config.maschine()`` aus ``maschine.json``."""
    from to_spawn import auto_install

    u = _setup_auto_install_umgebung(tmp_path, monkeypatch, check_runs=_gruene_ci())

    stempel_pfad = u["installiert"] / skill_stand.STEMPEL
    stempel = json.loads(stempel_pfad.read_text(encoding="utf-8"))
    stempel["klon"] = str(tmp_path / "veralteter-klon-fehlt")
    stempel_pfad.write_text(json.dumps(stempel, indent=2) + "\n", encoding="utf-8")

    maschine_datei = tmp_path / "maschine.json"
    maschine_datei.write_text(
        json.dumps(
            {
                "repos": [
                    {
                        "slug": "Shavy72/claude-skill-to-spawn",
                        "pfad": str(u["klon"]),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("TO_SPAWN_MASCHINE", str(maschine_datei))

    assert auto_install._skill_klon(u["installiert"]) == u["klon"]

    erg = auto_install.pruefen_und_installieren(
        skill=u["installiert"],
        log_datei=u["log_datei"],
        profil=u["profil"],
        prozesse={1: (0, "init", 1)},
        tmux_sitzungen=[],
        eigene_pids={1},
    )
    assert erg.ausgang == "installiert", f"erwartet installiert, bekam: {erg}"
    assert _stempel_commit(u["installiert"]) == u["sha_neu"]
