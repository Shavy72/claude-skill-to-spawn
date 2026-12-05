"""Tests gegen Zombie-Specs am Windows-PC und für Spec-Laufzeitspuren-Aufräumen.

Prüft die drei Schutzwände gegen wiederbelebte Alt- oder geschlossene Specs:
1. ``_pc_offene_tickets`` prüft zuerst den Status des Spec-Issues selbst (CLOSED → ``{}``,
   unlesbar → ``None`` fail-closed).
2. ``pc_aktive_specs`` ignoriert historische ``.to-spawn``-Dateileichen älter als
   :data:`aufpasser.PC_AKTIV_MAX_ALTER_S` (24 h), hält aber laufende ``wache.py``- und
   ``bau.py``-Prozesse desselben Repos altersunabhängig aktiv.
3. ``hausmeister.spec_aufraeumen`` entfernt lokale ``.to-spawn``-Laufzeitspuren der
   geschlossenen Spec (Dry-Run, echt, Cross-Spec-Schutz, Windows-``PermissionError`` auf
   ``wache_<S>.log``) und :func:`sessions_datei.loeschen` kapselt die Sessions-Datei.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from to_spawn import (
    aufpasser,
    auswahl,
    capo,
    hausmeister,
    sessions_datei,
    ticket_zustand,
)


def _git_repo(ordner: Path) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=ordner, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=ordner, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ordner, check=True, capture_output=True)
    (ordner / "README.md").write_text("probe\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=ordner, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ordner, check=True, capture_output=True)
    return ordner


def _manifest_schreiben(repo: Path, spec: int, tickets: list[int]) -> None:
    ziel = repo / "docs" / "agents" / "manifests" / f"spec-{spec}.json"
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_text(
        json.dumps({"spec": spec, "tickets": {str(t): {"title": f"T{t}"} for t in tickets}}),
        encoding="utf-8",
    )


# --- 1. Schutzwand A: _pc_offene_tickets prüft Spec-Issue selbst -----------------


def test_pc_offene_tickets_gibt_leer_zurueck_wenn_spec_geschlossen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Geschlossene Spec mit vergessenem offenem Kind-Ticket darf keinen Aufseher wecken."""
    repo = tmp_path / "app"
    repo.mkdir()
    _manifest_schreiben(repo, 9, [16])

    kinder_gerufen = False

    def fake_kinder(_gh_repo: str, _spec: int) -> list[dict]:
        nonlocal kinder_gerufen
        kinder_gerufen = True
        return [{"number": 16, "state": "OPEN", "labels": []}]

    def fake_lesen(ticket: int | str, _cwd: Path | None = None, **_kw: object) -> dict | None:
        if int(ticket) == 9:
            return {"state": "CLOSED", "stateReason": "COMPLETED", "labels": []}
        return {"state": "OPEN", "labels": []}

    monkeypatch.setattr(capo, "kinder", fake_kinder)
    monkeypatch.setattr(ticket_zustand, "lesen", fake_lesen)

    erg = aufpasser._pc_offene_tickets(9, repo, "org/app")
    assert erg == {}
    assert kinder_gerufen is False


def test_pc_offene_tickets_fail_closed_wenn_spec_unlesbar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unlesbares Spec-Issue (Timeout/Offline) liefert None (fail-closed)."""
    repo = tmp_path / "app"
    repo.mkdir()

    kinder_gerufen = False

    def fake_kinder(_gh_repo: str, _spec: int) -> list[dict]:
        nonlocal kinder_gerufen
        kinder_gerufen = True
        return [{"number": 16, "state": "OPEN", "labels": []}]

    monkeypatch.setattr(capo, "kinder", fake_kinder)
    monkeypatch.setattr(ticket_zustand, "lesen", lambda *_a, **_k: None)

    assert aufpasser._pc_offene_tickets(9, repo, "org/app") is None
    assert kinder_gerufen is False


def test_pc_offene_tickets_liest_kinder_bei_offener_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bei offener Spec werden Sub-Issues und offene Manifest-Tickets normal gesammelt."""
    repo = tmp_path / "app"
    repo.mkdir()
    _manifest_schreiben(repo, 48, [52, 53])

    def fake_lesen(ticket: int | str, _cwd: Path | None = None, **_kw: object) -> dict | None:
        nr = int(ticket)
        if nr == 48:
            return {"state": "OPEN", "labels": []}
        if nr == 53:
            return {"state": "OPEN", "labels": []}
        return {"state": "CLOSED", "labels": []}

    monkeypatch.setattr(ticket_zustand, "lesen", fake_lesen)
    monkeypatch.setattr(
        capo,
        "kinder",
        lambda _gh_repo, _spec: [{"number": 52, "state": "CLOSED", "labels": []}],
    )

    erg = aufpasser._pc_offene_tickets(48, repo, "org/app")
    assert erg is not None
    assert set(erg) == {53}


# --- 2. Schutzwand B: pc_aktive_specs Alters-Filter + laufende Prozesse ----------


def test_pc_aktive_specs_ignoriert_alte_dateileichen_ueber_24h(tmp_path: Path) -> None:
    """Historische .to-spawn-Dateien (> 24 h) ohne laufende Prozesse werden ignoriert."""
    repo = tmp_path / "alt-app"
    lokal = repo / ".to-spawn"
    lokal.mkdir(parents=True)
    jetzt = 1_800_000_000.0
    alt = jetzt - aufpasser.PC_AKTIV_MAX_ALTER_S - 600

    log_datei = lokal / "wache_48.log"
    log_datei.write_text("alt\n", encoding="utf-8")
    os.utime(log_datei, (alt, alt))

    ausw = auswahl.speichern(repo, 65, tickets=[70])
    os.utime(ausw, (alt, alt))

    sess = sessions_datei.schreiben(repo, "wache-9", "sid-alt", repo, 1)
    assert sess is not None
    os.utime(sess, (alt, alt))

    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt) == []


def test_pc_aktive_specs_erkennt_frische_spur_und_gemischte_alter(tmp_path: Path) -> None:
    """Frische Spur (< 24 h) zählt — auch wenn eine zweite Datei derselben Spec älter ist."""
    repo = tmp_path / "aktiv-app"
    lokal = repo / ".to-spawn"
    lokal.mkdir(parents=True)
    jetzt = 1_800_000_000.0
    sehr_alt = jetzt - 30 * 86400
    frisch = jetzt - 300  # 5 min alt (M5-Absturz)

    log_datei = lokal / "wache_9.log"
    log_datei.write_text("alt\n", encoding="utf-8")
    os.utime(log_datei, (sehr_alt, sehr_alt))

    sess = sessions_datei.schreiben(repo, "wache-9", "sid-frisch", repo, 1)
    assert sess is not None
    os.utime(sess, (frisch, frisch))

    alt_log = lokal / "wache_48.log"
    alt_log.write_text("alt\n", encoding="utf-8")
    os.utime(alt_log, (sehr_alt, sehr_alt))

    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt) == [9]


def test_pc_aktive_specs_behaelt_laufende_wache_auch_bei_alter_spur_und_filtert_fremdrepo(
    tmp_path: Path,
) -> None:
    """Laufender wache.py-Prozess zählt altersunabhängig im eigenen Repo, nicht aus fremdem Repo."""
    repo_a = (tmp_path / "repo-a").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    (repo_a / ".to-spawn").mkdir(parents=True)
    (repo_b / ".to-spawn").mkdir(parents=True)
    jetzt = 1_800_000_000.0
    sehr_alt = jetzt - 10 * 86400

    log_a = repo_a / ".to-spawn" / "wache_3.log"
    log_a.write_text("haengt\n", encoding="utf-8")
    os.utime(log_a, (sehr_alt, sehr_alt))

    prozesse: dict[int, tuple[int, str, int]] = {
        401: (1, f'C:\\Python313\\python.exe "{repo_a / "scripts" / "wache.py"}" 3 --repo "{repo_a}"', 1000),
        402: (1, f'C:\\Python313\\python.exe "{repo_b / "scripts" / "wache.py"}" 7 --repo "{repo_b}"', 1000),
    }

    assert aufpasser.pc_aktive_specs(repo_a, prozesse=prozesse, unbekannt_zulassen=False, jetzt=jetzt) == [3]
    assert aufpasser.pc_aktive_specs(repo_b, prozesse=prozesse, unbekannt_zulassen=False, jetzt=jetzt) == [7]


def test_pc_aufseher_pruefen_weckt_weder_alte_leichen_noch_geschlossene_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-End: > 24 h alte Spur erzeugt 0 GitHub-Calls; geschlossene Spec mit frischer Spur → 0 Starts."""
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))
    repo = tmp_path / "repo"
    (repo / ".to-spawn").mkdir(parents=True)
    jetzt = 1_800_000_000.0
    alt = jetzt - 48 * 3600
    frisch = jetzt - 120

    # Spec 48: veraltete Spur (> 24 h)
    log_alt = repo / ".to-spawn" / "wache_48.log"
    log_alt.write_text("alt\n", encoding="utf-8")
    os.utime(log_alt, (alt, alt))

    # Spec 9: frische Spur, aber Spec-Issue selbst auf GitHub CLOSED
    log_zu = repo / ".to-spawn" / "wache_9.log"
    log_zu.write_text("frisch\n", encoding="utf-8")
    os.utime(log_zu, (frisch, frisch))

    abgefragte_specs: list[int] = []

    def fake_lesen(ticket: int | str, _cwd: Path | None = None, **_kw: object) -> dict | None:
        abgefragte_specs.append(int(ticket))
        return {"state": "CLOSED", "stateReason": "COMPLETED", "labels": []}

    monkeypatch.setattr(ticket_zustand, "lesen", fake_lesen)
    gestartet: list[tuple[Path, int, str | None]] = []

    ergs = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse={},
        tab_starten=lambda r, s, res: gestartet.append((r, s, res)),
        jetzt=jetzt,
        gh_repo="org/repo",
    )

    assert abgefragte_specs == [9]  # Spec 48 gar nicht erst angefragt!
    assert len(ergs) == 1
    assert ergs[0].spec == 9
    assert ergs[0].aktion == "uebersprungen"
    assert gestartet == []


# --- 3. Schutzwand C: spec_aufraeumen entfernt .to-spawn-Laufzeitspuren ----------


def test_sessions_datei_loeschen(tmp_path: Path) -> None:
    """``sessions_datei.loeschen`` entfernt bestehende Datei und ist idempotent."""
    assert sessions_datei.loeschen(tmp_path, "wache-5") is False
    datei = sessions_datei.schreiben(tmp_path, "wache-5", "sid-5", tmp_path, 1)
    assert datei is not None and datei.is_file()
    assert sessions_datei.loeschen(tmp_path, "wache-5") is True
    assert not datei.exists()
    assert sessions_datei.loeschen(tmp_path, "wache-5") is False


def test_spec_aufraeumen_entfernt_nur_eigene_laufzeitspuren_und_schuetzt_config(tmp_path: Path) -> None:
    """``spec_aufraeumen`` löscht Spuren dieser Spec, lässt Config/Stand und fremde Specs stehen."""
    repo = _git_repo(tmp_path / "app")
    _manifest_schreiben(repo, 1, [2, 3])
    lokal = repo / ".to-spawn"
    lokal.mkdir(exist_ok=True)

    # Geschützte Dateien + fremde Spec #99
    konfig = lokal / "config.json"
    konfig.write_text("{}\n", encoding="utf-8")
    stand = lokal / "stand.json"
    stand.write_text("{}\n", encoding="utf-8")
    fremd_log = lokal / "wache_99.log"
    fremd_log.write_text("fremd\n", encoding="utf-8")
    fremd_ausw = auswahl.speichern(repo, 99, tickets=[100])
    fremd_wache = sessions_datei.schreiben(repo, "wache-99", "sid-99", repo, 1)
    fremd_bau = sessions_datei.schreiben(repo, "100", "sid-100", repo, 1)

    # Eigene Spec #1 Spuren
    eig_log = lokal / "wache_1.log"
    eig_log.write_text("log\n", encoding="utf-8")
    eig_flog = lokal / "fenster_wache_1.log"
    eig_flog.write_text("flog\n", encoding="utf-8")
    eig_ausw = auswahl.speichern(repo, 1, tickets=[2, 3])
    eig_wache = sessions_datei.schreiben(repo, "wache-1", "sid-1", repo, 1)
    eig_bau2 = sessions_datei.schreiben(repo, "2", "sid-2", repo, 1)
    eig_bau3 = sessions_datei.schreiben(repo, "3", "sid-3", repo, 1)

    # Trockenlauf meldet alle 6 Spuren, löscht nichts
    trocken = hausmeister.spec_aufraeumen(repo, 1, loeschen=False)
    assert trocken.fehler == ()
    assert len(trocken.spuren_entfernt) == 6
    assert eig_log.exists() and eig_ausw.exists() and eig_wache and eig_wache.exists()

    # Echter Lauf löscht exakt die 6 eigenen Spuren
    echt = hausmeister.spec_aufraeumen(repo, 1, loeschen=True)
    assert echt.fehler == ()
    assert len(echt.spuren_entfernt) == 6
    assert "6 Laufzeit-Spur(en) entfernt" in hausmeister.spec_aufraeumen_zeile(1, echt)
    for p in (eig_log, eig_flog, eig_ausw, eig_wache, eig_bau2, eig_bau3):
        assert p is not None and not p.exists()
    for p in (konfig, stand, fremd_log, fremd_ausw, fremd_wache, fremd_bau):
        assert p is not None and p.exists()


def test_spec_aufraeumen_toleriert_offenes_wache_log_unter_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ein von wache.py noch geöffnetes wache_<S>.log (PermissionError) erzeugt keinen M6-Fehler."""
    repo = _git_repo(tmp_path / "win-app")
    lokal = repo / ".to-spawn"
    lokal.mkdir(exist_ok=True)
    eig_log = lokal / "wache_7.log"
    eig_log.write_text("aktiv\n", encoding="utf-8")
    eig_sess = sessions_datei.schreiben(repo, "wache-7", "sid-7", repo, 1)
    assert eig_sess is not None

    orig_unlink = Path.unlink

    def fake_unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "wache_7.log":
            raise PermissionError("WinError 32: Datei noch geöffnet")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fake_unlink)

    erg = hausmeister.spec_aufraeumen(repo, 7, loeschen=True)
    assert erg.fehler == ()
    assert not eig_sess.exists()
    assert eig_log.exists()
    assert [p.name for p in erg.spuren_entfernt] == ["wache-7.json"]


def test_spec_aufraeumen_ohne_manifest_laesst_fremde_ticket_sessions_stehen(tmp_path: Path) -> None:
    """Ohne Manifest werden nur die 4 eindeutigen Spec-Spuren gelöscht, nie sessions/<T>.json."""
    repo = _git_repo(tmp_path / "ohne-manifest")
    (repo / ".to-spawn").mkdir(exist_ok=True)
    eig_wache = sessions_datei.schreiben(repo, "wache-12", "sid-12", repo, 1)
    fremd_ticket = sessions_datei.schreiben(repo, "55", "sid-55", repo, 1)
    assert eig_wache is not None and fremd_ticket is not None

    erg = hausmeister.spec_aufraeumen(repo, 12, loeschen=True)
    assert erg.fehler == ()
    assert not eig_wache.exists()
    assert fremd_ticket.exists()
