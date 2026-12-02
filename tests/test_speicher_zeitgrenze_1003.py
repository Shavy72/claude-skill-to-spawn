"""Windows-Speicher-Zeitgrenze & Spec-Eingrenzung (#1003).

Belegt die Abnahme von #1003 (Probe-Lauf 9, Windows-PC):
1. Bei 30 Worktrees (fremde + eigene Spec) unter Platznot antwortet ``speicher.cli``
   unter Windows deutlich unter 20 s und fasst fremde Worktrees nicht an.
2. Ohne Spec-Manifest grenzt ``speicher.cli`` unter Windows auf Worktrees des eigenen
   Repos ein.
3. Bei künstlicher Zeitgrenze bricht der Hausmeister-Rundgang sauber ab statt zu hängen.
4. Unter Windows wird die CIM/PowerShell-Prozessliste höchstens einmal je Rundgang
   abgefragt (auch bei Lösch-Gegenprobe) und respektiert die laufende Restzeit.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import config, hausmeister, hausmeister_windows, prozessbaum, speicher


def _git(ordner: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(ordner), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
        **prozessbaum.fensterlos(),
    )


def _mini_klon(ziel: Path, origin_url: str, zweig: str) -> None:
    ziel.mkdir(parents=True, exist_ok=True)
    assert _git(ziel, "init", "-q", "-b", zweig).returncode == 0
    assert _git(ziel, "config", "user.email", "test@example.invalid").returncode == 0
    assert _git(ziel, "config", "user.name", "Test").returncode == 0
    assert _git(ziel, "remote", "add", "origin", origin_url).returncode == 0
    (ziel / "README.md").write_text("probe\n", encoding="utf-8")
    assert _git(ziel, "add", "README.md").returncode == 0
    assert _git(ziel, "commit", "-q", "-m", "Basis").returncode == 0


def _basis_repo_und_worktrees(
    tmp_path: Path,
    *,
    eigene_tickets: list[int],
    fremde_spec_tickets: list[int],
    fremde_repo_tickets: list[int],
    mit_manifest: bool = True,
) -> tuple[config.Konfig, Path]:
    """Legt Hauptrepo (mit optionalem Spec-42-Manifest) und 30 Worktrees an."""
    eigen_url = "https://github.com/probe-org/eigen-repo.git"
    fremd_url = "https://github.com/probe-org/fremd-repo.git"

    haupt = tmp_path / "hauptrepo"
    _mini_klon(haupt, eigen_url, "main")

    konfig_datei = haupt / config.KONFIG_PFAD
    konfig_datei.parent.mkdir(parents=True, exist_ok=True)
    konfig_datei.write_text(
        json.dumps({"speicher": {"min_frei_mib": 1024, "max_sessions": 6, "staffel_s": 20}}),
        encoding="utf-8",
    )
    if mit_manifest:
        man_dir = haupt / "docs" / "agents" / "manifests"
        man_dir.mkdir(parents=True, exist_ok=True)
        (man_dir / "spec-42.json").write_text(
            json.dumps(
                {
                    "spec": 42,
                    "tickets": {str(t): {"title": f"Ticket {t}"} for t in eigene_tickets},
                }
            ),
            encoding="utf-8",
        )

    wurzeln = tmp_path / "wt"
    wurzeln.mkdir(parents=True, exist_ok=True)
    for nr in eigene_tickets:
        _mini_klon(wurzeln / f"wt-{nr}", eigen_url, f"ticket/{nr}-eigen")
    for nr in fremde_spec_tickets:
        _mini_klon(wurzeln / f"wt-{nr}", eigen_url, f"ticket/{nr}-fremd-spec")
    for nr in fremde_repo_tickets:
        _mini_klon(wurzeln / f"wt-{nr}", fremd_url, f"ticket/{nr}-fremd-repo")

    return config.lade(haupt), wurzeln


def _windows_speicher_welt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wurzeln: Path,
    *,
    platte: str = "0.095",
) -> Path:
    """Richtet eine plattformneutrale Windows-Testwelt für ``speicher.cli`` + ``hausmeister`` ein."""
    maschine = tmp_path / "maschine.json"
    maschine.write_text(
        json.dumps(
            {
                "repos": [
                    {
                        "pfad": str(tmp_path / "hauptrepo"),
                        "slug": "probe-org/eigen-repo",
                        "ticket_repo": "probe-org/eigen-repo",
                    },
                    {
                        "pfad": str(tmp_path / "fremdrepo"),
                        "slug": "probe-org/fremd-repo",
                        "ticket_repo": "probe-org/fremd-repo",
                    },
                ],
                "hausmeister": {
                    "wurzeln": [str(wurzeln / "wt-*")],
                    "ordner_praefixe": ["wt"],
                    "geschuetzte_ordner": ["hauptrepo", "fremdrepo"],
                },
            }
        ),
        encoding="utf-8",
    )
    altbestand = tmp_path / "altbestand.json"
    altbestand.write_text(json.dumps({"ordner": []}), encoding="utf-8")
    log_datei = tmp_path / "hausmeister.jsonl"

    monkeypatch.setenv("TO_SPAWN_MASCHINE", str(maschine))
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_WURZELN", str(wurzeln / "wt-*"))
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_LOG", str(log_datei))
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_PLATTE", platte)
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_ZWEIGE_LOESCHEN", "0")
    monkeypatch.setenv("TO_SPAWN_HAUSMEISTER_ALTBESTAND", str(altbestand))
    monkeypatch.delenv("TO_SPAWN_SPEC", raising=False)
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    monkeypatch.delenv("TO_SPAWN_WACHE_SPEC", raising=False)

    monkeypatch.setattr(hausmeister, "_PLATTFORM", "win32")
    monkeypatch.setattr(speicher, "_urteil_art", lambda *a, **k: (True, "Speicher frei", False))
    monkeypatch.setattr(hausmeister, "_keine_spec_sitzung", lambda _ticket: None)
    monkeypatch.setattr(hausmeister_windows, "_kein_arbeitsordner_drin", lambda _ordner: None)
    monkeypatch.setattr(hausmeister.temp_ordner, "aufraeumen", lambda **_kw: [])
    monkeypatch.setattr(hausmeister.uebergabe_sichern, "sichern", lambda **_kw: None)
    return log_datei


def test_speicher_30_worktrees_nur_eigene_spec_unter_20s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """30 Worktrees (5 eigene Spec, 20 fremde Spec, 5 fremdes Repo): ``speicher.cli``
    antwortet deutlich unter 20 s, fasst fremde Worktrees nicht an und fragt PowerShell
    höchstens einmal ab."""
    eigene = [1001, 1002, 1003, 1004, 1005]
    fremde_spec = list(range(2001, 2021))  # 20 fremde Tickets im selben Repo
    fremde_repo = list(range(3001, 3006))  # 5 Tickets in fremdem Repo
    assert len(eigene) + len(fremde_spec) + len(fremde_repo) == 30

    konfig, wurzeln = _basis_repo_und_worktrees(
        tmp_path,
        eigene_tickets=eigene,
        fremde_spec_tickets=fremde_spec,
        fremde_repo_tickets=fremde_repo,
    )
    log_datei = _windows_speicher_welt(tmp_path, monkeypatch, wurzeln, platte="0.095")

    gh_abfragen: list[int] = []

    def _fake_gh_ticket(ticket: int, _repo: str | None) -> dict[str, Any]:
        gh_abfragen.append(ticket)
        return {"state": "CLOSED", "closedAt": "2026-11-01T10:00:00Z"}

    ps_aufrufe = 0

    def _fake_prozesse(*_a: object, **_kw: object) -> list[tuple[int | None, str | None, str | None]]:
        nonlocal ps_aufrufe
        ps_aufrufe += 1
        # Alle eigenen Worktrees sind durch laufende Prozesse belegt (bleiben sauber stehen).
        return [(50000 + i, str(wurzeln / f"wt-{nr}"), None) for i, nr in enumerate(eigene)]

    monkeypatch.setattr(hausmeister, "_gh_ticket", _fake_gh_ticket)
    monkeypatch.setattr(hausmeister_windows, "_prozesse", _fake_prozesse)

    start = time.monotonic()
    rc = speicher.cli(konfig, sitzung="spec-42")
    dauer = time.monotonic() - start

    assert rc == 0
    assert dauer < 20.0, f"speicher.cli dauerte {dauer:.2f} s (Grenze < 20 s)"
    assert set(gh_abfragen) == set(eigene), (
        f"Nur eigene Spec-Tickets dürfen geprüft werden, gesehen: {sorted(set(gh_abfragen))}"
    )
    assert ps_aufrufe <= 1, f"CIM/PowerShell darf höchstens einmal je Rundgang laufen, nicht {ps_aufrufe}×"

    # Fremde Worktrees wurden weder angefasst noch ins Hausmeister-Log geschrieben.
    for nr in (*fremde_spec, *fremde_repo):
        assert (wurzeln / f"wt-{nr}").is_dir()
    if log_datei.exists():
        log_ordner = {
            Path(json.loads(z)["ordner"]).name for z in log_datei.read_text(encoding="utf-8").splitlines() if z.strip()
        }
        for nr in (*fremde_spec, *fremde_repo):
            assert f"wt-{nr}" not in log_ordner, f"Fremder Worktree wt-{nr} wurde angefasst"


def test_speicher_trocken_30_worktrees_nur_eigene_spec_ohne_globale_nacharbeiten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``speicher.cli(..., trocken=True, sitzung="spec-42")`` bei 30 Worktrees unter Windows
    und Platznot: < 20 s, nur die 5 eigenen Spec-Worktrees geprüft/geloggt, fremde Worktrees
    unberührt/ungeloggt und keine globalen Nacharbeiten (``temp_ordner.aufraeumen`` unaufgerufen)."""
    eigene = [1001, 1002, 1003, 1004, 1005]
    fremde_spec = list(range(2001, 2021))  # 20 fremde Tickets im selben Repo
    fremde_repo = list(range(3001, 3006))  # 5 Tickets in fremdem Repo
    assert len(eigene) + len(fremde_spec) + len(fremde_repo) == 30

    konfig, wurzeln = _basis_repo_und_worktrees(
        tmp_path,
        eigene_tickets=eigene,
        fremde_spec_tickets=fremde_spec,
        fremde_repo_tickets=fremde_repo,
    )
    log_datei = _windows_speicher_welt(tmp_path, monkeypatch, wurzeln, platte="0.095")

    gh_abfragen: list[int] = []

    def _fake_gh_ticket(ticket: int, _repo: str | None) -> dict[str, Any]:
        gh_abfragen.append(ticket)
        return {"state": "CLOSED", "closedAt": "2026-11-01T10:00:00Z"}

    temp_aufrufe = 0

    def _zaehle_temp_aufraeumen(**_kw: object) -> list[object]:
        nonlocal temp_aufrufe
        temp_aufrufe += 1
        return []

    monkeypatch.setattr(hausmeister, "_gh_ticket", _fake_gh_ticket)
    monkeypatch.setattr(hausmeister.gh, "json_lauf", lambda *_a, **_kw: [])
    monkeypatch.setattr(hausmeister, "_ungesichertes", lambda *_a, **_kw: ([], False, [], None))
    monkeypatch.setattr(hausmeister_windows, "_prozesse", lambda *_a, **_kw: [])
    monkeypatch.setattr(hausmeister.temp_ordner, "aufraeumen", _zaehle_temp_aufraeumen)

    start = time.monotonic()
    rc = speicher.cli(konfig, trocken=True, sitzung="spec-42")
    dauer = time.monotonic() - start

    assert rc == 0
    assert dauer < 20.0, f"speicher.cli --trocken dauerte {dauer:.2f} s (Grenze < 20 s)"
    assert set(gh_abfragen) == set(eigene), (
        f"Nur eigene Spec-Tickets dürfen im Trockenlauf geprüft werden, gesehen: {sorted(set(gh_abfragen))}"
    )
    assert temp_aufrufe == 0, f"Keine globalen Nacharbeiten im eingegrenzten Trockenlauf ({temp_aufrufe}×)"

    # Alle 30 Worktrees bleiben im Trockenlauf stehen (fremde sowieso unberührt).
    for nr in (*eigene, *fremde_spec, *fremde_repo):
        assert (wurzeln / f"wt-{nr}").is_dir()

    # Hausmeister-Log enthält genau die 5 eigenen Spec-Worktrees (trocken=True), keine fremden.
    assert log_datei.is_file(), "Hausmeister-Log für die 5 eigenen Spec-Worktrees erwartet"
    log_zeilen = [json.loads(z) for z in log_datei.read_text(encoding="utf-8").splitlines() if z.strip()]
    log_ordner = {Path(z["ordner"]).name for z in log_zeilen if z.get("ordner")}
    assert log_ordner == {f"wt-{nr}" for nr in eigene}, f"Erwartet nur eigene Worktrees im Log, gesehen: {log_ordner}"
    assert all(z.get("trocken") is True for z in log_zeilen), log_zeilen
    assert all(z.get("fehler") is False for z in log_zeilen), log_zeilen


def test_speicher_ohne_manifest_grenzt_auf_eigenes_repo_ein(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ohne Spec-Manifest prüft ``speicher.cli`` unter Windows nur Worktrees des eigenen Repos."""
    eigene = [1101, 1102]
    fremde_repo = [3101, 3102, 3103]
    konfig, wurzeln = _basis_repo_und_worktrees(
        tmp_path,
        eigene_tickets=eigene,
        fremde_spec_tickets=[],
        fremde_repo_tickets=fremde_repo,
        mit_manifest=False,
    )
    _windows_speicher_welt(tmp_path, monkeypatch, wurzeln, platte="0.095")

    gh_abfragen: list[int] = []
    monkeypatch.setattr(
        hausmeister,
        "_gh_ticket",
        lambda ticket, _repo: (gh_abfragen.append(ticket), {"state": "OPEN", "closedAt": None})[1],
    )
    monkeypatch.setattr(hausmeister_windows, "_prozesse", lambda *_a, **_kw: [])

    assert speicher.cli(konfig) == 0
    assert set(gh_abfragen) == set(eigene), f"Fremdes Repo darf nicht geprüft werden: {gh_abfragen}"


def test_speicher_bricht_bei_kuenstlicher_zeitgrenze_sauber_ab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bei kurzer Zeitgrenze bricht der Hausmeister-Lauf aus ``speicher.cli`` sauber ab,
    wirft nicht und antwortet weit vor dem vollständigen Durchlauf."""
    eigene = list(range(1201, 1216))  # 15 eigene Worktrees
    konfig, wurzeln = _basis_repo_und_worktrees(
        tmp_path,
        eigene_tickets=eigene,
        fremde_spec_tickets=[],
        fremde_repo_tickets=[],
    )
    _windows_speicher_welt(tmp_path, monkeypatch, wurzeln, platte="0.095")
    monkeypatch.setattr(hausmeister, "START_ZEITLIMIT_S", 0.15)

    gh_abfragen: list[int] = []

    def _langsames_gh(ticket: int, _repo: str | None) -> dict[str, Any]:
        gh_abfragen.append(ticket)
        time.sleep(0.08)
        return {"state": "OPEN", "closedAt": None}

    monkeypatch.setattr(hausmeister, "_gh_ticket", _langsames_gh)
    monkeypatch.setattr(hausmeister_windows, "_prozesse", lambda *_a, **_kw: [])

    start = time.monotonic()
    rc = speicher.cli(konfig, sitzung="spec-42")
    dauer = time.monotonic() - start

    assert rc == 0
    assert dauer < 2.0, f"Zeitgrenze 0.15 s nicht eingehalten (dauerte {dauer:.2f} s)"
    assert len(gh_abfragen) < len(eigene), (
        f"Lauf hätte bei Zeitgrenze vorzeitig abbrechen müssen ({len(gh_abfragen)}/{len(eigene)} geprüft)"
    )


def test_windows_prozesse_respektiert_restzeit_und_fragt_bei_timeout_nicht_erneut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PowerShell-Abfrage übernimmt die verbleibende Frist (nie volle 60 s) und bricht bei
    Zeitüberschreitung sauber ab, ohne für weitere Worktrees erneut zu starten."""
    eigene = [1301, 1302, 1303]
    konfig, wurzeln = _basis_repo_und_worktrees(
        tmp_path,
        eigene_tickets=eigene,
        fremde_spec_tickets=[],
        fremde_repo_tickets=[],
    )
    _windows_speicher_welt(tmp_path, monkeypatch, wurzeln, platte="0.095")
    monkeypatch.setattr(hausmeister, "START_ZEITLIMIT_S", 3.0)
    monkeypatch.setattr(
        hausmeister,
        "_gh_ticket",
        lambda _ticket, _repo: {"state": "CLOSED", "closedAt": "2026-11-01T10:00:00Z"},
    )

    timeouts: list[float | None] = []

    def _haengendes_subprocess_run(*_args: object, **kwargs: Any) -> object:
        timeouts.append(kwargs.get("timeout"))
        raise subprocess.TimeoutExpired(cmd="powershell", timeout=kwargs.get("timeout") or 0)

    monkeypatch.setattr(hausmeister_windows, "_POWERSHELL", "powershell-attrappe")
    monkeypatch.setattr(hausmeister_windows.subprocess, "run", _haengendes_subprocess_run)

    rc = speicher.cli(konfig, sitzung="spec-42")
    assert rc == 0
    assert len(timeouts) == 1, f"PowerShell darf nach Timeout nicht erneut starten, nicht {len(timeouts)}×"
    assert timeouts[0] is not None and timeouts[0] <= 3.0, (
        f"PowerShell-Timeout muss auf Restzeit begrenzt sein, war {timeouts[0]}"
    )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux-Referenztest")
def test_linux_start_check_bleibt_unveraendert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Auf Linux bleibt der Start-Check ohne Windows-Spec-Filterung und ohne START_ZEITLIMIT_S."""
    eigene = [1401]
    fremde_spec = [2401]
    konfig, wurzeln = _basis_repo_und_worktrees(
        tmp_path,
        eigene_tickets=eigene,
        fremde_spec_tickets=fremde_spec,
        fremde_repo_tickets=[],
    )
    _windows_speicher_welt(tmp_path, monkeypatch, wurzeln, platte="0.095")
    monkeypatch.setattr(hausmeister, "_PLATTFORM", "linux")

    gh_abfragen: list[int] = []
    monkeypatch.setattr(
        hausmeister,
        "_gh_ticket",
        lambda ticket, _repo: (gh_abfragen.append(ticket), {"state": "OPEN", "closedAt": None})[1],
    )

    assert speicher.cli(konfig, sitzung="spec-42") == 0
    assert set(gh_abfragen) == {1401, 2401}
