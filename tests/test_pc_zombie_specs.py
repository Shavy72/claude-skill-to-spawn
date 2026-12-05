"""Tests gegen Zombie-Specs am Windows-PC und für Spec-Laufzeitspuren-Aufräumen.

Prüft die drei Schutzwände gegen wiederbelebte Alt- oder geschlossene Specs:
1. ``_pc_offene_tickets`` prüft zuerst den Status des Spec-Issues über ``--repo <gh_repo>``
   (CLOSED → ``{}``, unlesbar → ``None`` fail-closed).
2. ``pc_aktive_specs`` ignoriert historische ``.to-spawn``-Dateileichen älter als
   :data:`aufpasser.PC_AKTIV_MAX_ALTER_S` (24 h), verlängert Frische über das eindeutige
   Aufseher-Transkript und hält nur echte ``wache.py``-/``bau.py``-Prozesse desselben Repos
   altersunabhängig aktiv (keine False-Positives aus ``ssh``/``wt``/``claude``/``python -c``).
3. ``hausmeister.spec_aufraeumen`` entfernt lokale ``.to-spawn``-Laufzeitspuren der
   geschlossenen Spec (Dry-Run, echt, Cross-Spec-Schutz, Symlink-/Junction-Schutz,
   Windows-``PermissionError`` auf ``wache_<S>.log`` vs. andere Spuren) und
   :func:`sessions_datei.loeschen` kapselt Fehler sowie Symlink-/Junction-Prüfungen.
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
    gh,
    hausmeister,
    sessions_datei,
    ticket_zustand,
    werkzeug,
)
from to_spawn.aufpasser import transkript_ordner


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


def _unix_zu_filetime(sekunden: float) -> int:
    return int((sekunden + 11644473600.0) * 10_000_000)


# --- 1. Schutzwand A: _pc_offene_tickets prüft Spec-Issue über --repo <gh_repo> --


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


def test_pc_offene_tickets_reicht_gh_repo_an_gh_json_lauf_weiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec-Issue und Manifest-Tickets werden explizit mit ``--repo <gh_repo>`` gelesen (auch ohne Remote)."""
    repo = tmp_path / "ohne-remote"
    repo.mkdir()
    _manifest_schreiben(repo, 48, [52, 53])

    aufrufe: list[list[str]] = []

    def fake_json_lauf(args: list[str], cwd: Path | None = None, timeout: float = 30.0) -> dict | None:
        del cwd, timeout
        aufrufe.append(list(args))
        nr = int(args[2])
        if nr == 48:
            return {"state": "OPEN", "labels": []}
        if nr == 53:
            return {"state": "OPEN", "labels": []}
        return {"state": "CLOSED", "labels": []}

    monkeypatch.setattr(gh, "json_lauf", fake_json_lauf)
    monkeypatch.setattr(
        capo,
        "kinder",
        lambda _gh_repo, _spec: [{"number": 52, "state": "CLOSED", "labels": []}],
    )

    erg = aufpasser._pc_offene_tickets(48, repo, "org/fremdes-ticket-repo")
    assert erg is not None
    assert set(erg) == {53}
    assert len(aufrufe) == 2
    for args in aufrufe:
        assert "--repo" in args
        assert args[args.index("--repo") + 1] == "org/fremdes-ticket-repo"


# --- 2. Schutzwand B: pc_aktive_specs Alters-Filter, Transkript, BefehlsKopf ----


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


def test_pc_aktive_specs_erkennt_frische_spur_exaktgrenze_unicode_und_kaputten_symlink(
    tmp_path: Path,
) -> None:
    """Exaktgrenze (24 h), max_alter_s=0, Unicode-Ziffern, kaputte Symlinks und gemischte Alter."""
    repo = tmp_path / "aktiv-app"
    lokal = repo / ".to-spawn"
    lokal.mkdir(parents=True)
    jetzt = 1_800_000_000.0
    sehr_alt = jetzt - 30 * 86400

    # Exakt auf der 24-h-Grenze → noch frisch
    log_grenze = lokal / "wache_10.log"
    log_grenze.write_text("grenze\n", encoding="utf-8")
    os.utime(log_grenze, (jetzt - aufpasser.PC_AKTIV_MAX_ALTER_S, jetzt - aufpasser.PC_AKTIV_MAX_ALTER_S))

    # 1 Sekunde über der Grenze → veraltet
    log_drueber = lokal / "wache_11.log"
    log_drueber.write_text("drüber\n", encoding="utf-8")
    os.utime(log_drueber, (jetzt - aufpasser.PC_AKTIV_MAX_ALTER_S - 1, jetzt - aufpasser.PC_AKTIV_MAX_ALTER_S - 1))

    # Gemischtes Alter: Log alt, Session frisch → aktiv
    log_misch = lokal / "wache_9.log"
    log_misch.write_text("alt\n", encoding="utf-8")
    os.utime(log_misch, (sehr_alt, sehr_alt))
    sess = sessions_datei.schreiben(repo, "wache-9", "sid-frisch", repo, 1)
    assert sess is not None
    os.utime(sess, (jetzt - 300, jetzt - 300))

    # Unicode-Ziffer im Namen darf keinen ValueError werfen
    (lokal / "wache_².log").write_text("unicode\n", encoding="utf-8")

    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt) == [9, 10]

    # max_alter_s=0 lehnt alle vergangenen Dateien ab, nimmt aber mtime == jetzt an
    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt, max_alter_s=0) == []
    os.utime(log_grenze, (jetzt, jetzt))
    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt, max_alter_s=0) == [10]

    # Kaputter Symlink und Verzeichnis gelten auch bei max_alter_s=None nicht als frische Datei
    (lokal / "wache_77.log").mkdir()
    try:
        (lokal / "wache_78.log").symlink_to(tmp_path / "existiert-nicht.log")
    except OSError:
        pass
    assert 77 not in aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt, max_alter_s=None)
    assert 78 not in aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt, max_alter_s=None)


def test_pc_aktive_specs_verlaengert_frische_ueber_eindeutiges_transkript(tmp_path: Path) -> None:
    """Ein > 24 h ruhiger Aufseher mit frischem eigenem Transkript wird nach Absturz weiter geweckt."""
    repo = (tmp_path / "langlaeufer").resolve()
    heim = tmp_path / "heim"
    (repo / ".to-spawn").mkdir(parents=True)
    heim.mkdir()
    jetzt = 1_800_000_000.0
    alt = jetzt - 48 * 3600

    sid = "12345678-1234-1234-1234-123456789abc"
    sess = sessions_datei.schreiben(repo, "wache-4", sid, repo, 1)
    assert sess is not None
    os.utime(sess, (alt, alt))
    log_alt = repo / ".to-spawn" / "wache_4.log"
    log_alt.write_text("start\n", encoding="utf-8")
    os.utime(log_alt, (alt, alt))

    tr_pfad = transkript_ordner(repo, heim) / f"{sid}.jsonl"
    tr_pfad.parent.mkdir(parents=True, exist_ok=True)
    tr_pfad.write_text('{"type":"assistant"}\n', encoding="utf-8")
    os.utime(tr_pfad, (jetzt - 120, jetzt - 120))

    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt, heim=heim) == [4]
    # Nach > 24 h auch im Transkript fällt die Spec raus
    os.utime(tr_pfad, (alt, alt))
    assert aufpasser.pc_aktive_specs(repo, prozesse={}, jetzt=jetzt, heim=heim) == []


def test_pc_wache_spec_und_aktive_specs_blocken_fremde_prozesse_ohne_wache_kopf(tmp_path: Path) -> None:
    """Nur echter wache.py-Ausführungskopf zählt — keine False-Positives aus ssh/wt/claude/rg/python -c."""
    repo_a = (tmp_path / "repo-a").resolve()
    repo_b = (tmp_path / "repo-b").resolve()
    (repo_a / ".to-spawn").mkdir(parents=True)
    (repo_b / ".to-spawn").mkdir(parents=True)
    jetzt = 1_800_000_000.0
    sehr_alt = jetzt - 10 * 86400

    log_a = repo_a / ".to-spawn" / "wache_3.log"
    log_a.write_text("hängt\n", encoding="utf-8")
    os.utime(log_a, (sehr_alt, sehr_alt))

    fremd_zeilen = [
        f"pwsh.exe -NoExit -Command \"python '{repo_a / 'scripts' / 'wache.py'}' 41 --repo '{repo_a}'\"",
        f"wt.exe -w 0 new-tab pwsh -NoExit -Command \"python '{repo_a / 'scripts' / 'wache.py'}' 42\"",
        'ssh.exe bau-server "python scripts/wache.py 43"',
        f'claude.exe --model opus "prüfe {repo_a / "scripts" / "wache.py"} 44 --repo {repo_a}"',
        'rg.exe "wache.py 45"',
        "C:\\Python313\\python.exe -c \"print('scripts/wache.py 46')\"",
    ]
    for z in fremd_zeilen:
        assert aufpasser.pc_wache_spec_aus_zeile(z) is None, f"False-Positive bei: {z}"

    prozesse: dict[int, tuple[int, str, int]] = {
        401: (1, f'C:\\Python313\\python.exe "{repo_a / "scripts" / "wache.py"}" 3 --repo "{repo_a}"', 1000),
        402: (1, f'C:\\Python313\\python.exe "{repo_b / "scripts" / "wache.py"}" 7 --repo "{repo_b}"', 1000),
    }
    for idx, z in enumerate(fremd_zeilen, start=500):
        prozesse[idx] = (1, z, 1000)

    assert aufpasser.pc_aktive_specs(repo_a, prozesse=prozesse, unbekannt_zulassen=False, jetzt=jetzt) == [3]
    assert aufpasser.pc_aktive_specs(repo_b, prozesse=prozesse, unbekannt_zulassen=False, jetzt=jetzt) == [7]


def test_pc_aufseher_pruefen_zombie_schutz_und_positive_neustarts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-End: Zombie-Specs bleiben tot; frischer Absturz und > 24 h hängender Aufseher starten neu."""
    monkeypatch.setenv("TO_SPAWN_START_SPERREN", str(tmp_path / "sperren"))
    repo = (tmp_path / "repo").resolve()
    heim = tmp_path / "heim"
    (repo / ".to-spawn").mkdir(parents=True)
    heim.mkdir()
    jetzt = 1_800_000_000.0
    alt = jetzt - 48 * 3600
    frisch = jetzt - 120

    # Spec 48: veraltete Spur (> 24 h, kein Prozess) → 0 GitHub-Calls
    log_alt = repo / ".to-spawn" / "wache_48.log"
    log_alt.write_text("alt\n", encoding="utf-8")
    os.utime(log_alt, (alt, alt))

    # Spec 9: frische Spur, aber Spec-Issue CLOSED → übersprungen
    log_zu = repo / ".to-spawn" / "wache_9.log"
    log_zu.write_text("frisch\n", encoding="utf-8")
    os.utime(log_zu, (frisch, frisch))

    # Spec 12: frische Spur (< 24 h), offene Spec + offenes Ticket, kein Prozess → gestartet (M5)
    log_m5 = repo / ".to-spawn" / "wache_12.log"
    log_m5.write_text("abgestürzt\n", encoding="utf-8")
    os.utime(log_m5, (frisch, frisch))

    # Spec 15: > 24 h alte Spur, aber wache.py 15 läuft und hängt seit 48 h → neugestartet_haengt
    log_haengt = repo / ".to-spawn" / "wache_15.log"
    log_haengt.write_text("hängt\n", encoding="utf-8")
    os.utime(log_haengt, (alt, alt))

    prozesse: dict[int, tuple[int, str, int]] = {
        601: (
            1,
            f'C:\\Python313\\python.exe "{repo / "scripts" / "wache.py"}" 15 --repo "{repo}"',
            _unix_zu_filetime(alt),
        ),
    }

    abgefragte_specs: list[int] = []

    def fake_lesen(ticket: int | str, _cwd: Path | None = None, **_kw: object) -> dict | None:
        nr = int(ticket)
        abgefragte_specs.append(nr)
        if nr == 9:
            return {"state": "CLOSED", "stateReason": "COMPLETED", "labels": []}
        return {"state": "OPEN", "labels": []}

    monkeypatch.setattr(ticket_zustand, "lesen", fake_lesen)
    monkeypatch.setattr(
        capo,
        "kinder",
        lambda _gh, spec: [{"number": spec * 10 + 1, "state": "OPEN", "labels": []}],
    )
    gestartet: list[tuple[Path, int, str | None]] = []
    beendet: list[tuple[int, tuple[int, ...]]] = []

    ergs = aufpasser.pc_aufseher_pruefen(
        repo,
        prozesse=prozesse,
        tab_starten=lambda r, s, res: gestartet.append((r, s, res)),
        beenden=lambda w, alle: beendet.append((w, tuple(alle))) or True,
        hang_min=90,
        jetzt=jetzt,
        heim=heim,
        gh_repo="org/repo",
    )

    assert 48 not in abgefragte_specs
    nach_spec = {e.spec: e for e in ergs}
    assert set(nach_spec) == {9, 12, 15}
    assert nach_spec[9].aktion == "uebersprungen"
    assert nach_spec[12].aktion == "gestartet"
    assert nach_spec[15].aktion == "neugestartet_haengt"
    assert [s for _, s, _ in gestartet] == [12, 15]
    assert beendet and beendet[0][0] == 601


# --- 3. Schutzwand C: sessions_datei.loeschen & spec_aufraeumen ------------------


def test_sessions_datei_loeschen_idempotent_oserror_und_symlink_schutz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``sessions_datei.loeschen`` ist idempotent, fängt OSError ab und weist Symlinks/Verzeichnisse ab."""
    assert sessions_datei.loeschen(tmp_path, "wache-5") is False
    datei = sessions_datei.schreiben(tmp_path, "wache-5", "sid-5", tmp_path, 1)
    assert datei is not None and datei.is_file()
    assert sessions_datei.loeschen(tmp_path, "wache-5") is True
    assert not datei.exists()
    assert sessions_datei.loeschen(tmp_path, "wache-5") is False

    # Verzeichnis am Zielpfad → nicht löschen
    dir_ziel = sessions_datei.pfad(tmp_path, "wache-6")
    dir_ziel.mkdir(parents=True, exist_ok=True)
    assert sessions_datei.loeschen(tmp_path, "wache-6") is False
    assert dir_ziel.is_dir()

    # OSError schon bei is_symlink/is_file → False (kein Crash)
    datei7 = sessions_datei.schreiben(tmp_path, "wache-7", "sid-7", tmp_path, 1)
    assert datei7 is not None
    monkeypatch.setattr(Path, "is_symlink", lambda _self: (_ for _ in ()).throw(PermissionError("gesperrt")))
    assert sessions_datei.loeschen(tmp_path, "wache-7") is False
    monkeypatch.undo()

    # Junction auf .to-spawn/sessions → abgewiesen, Datei bleibt unberührt
    monkeypatch.setattr(werkzeug, "_ist_junction", lambda p: p.name == "sessions")
    assert sessions_datei.loeschen(tmp_path, "wache-7") is False
    assert datei7.is_file()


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
    fremd_wecker = lokal / "wecker-99.json"
    fremd_wecker.write_text("{}\n", encoding="utf-8")
    fremd_ausw = auswahl.speichern(repo, 99, tickets=[100])
    fremd_wache = sessions_datei.schreiben(repo, "wache-99", "sid-99", repo, 1)
    fremd_bau = sessions_datei.schreiben(repo, "100", "sid-100", repo, 1)

    # Eigene Spec #1 Spuren (7 Dateien inkl. wecker-1.json)
    eig_log = lokal / "wache_1.log"
    eig_log.write_text("log\n", encoding="utf-8")
    eig_flog = lokal / "fenster_wache_1.log"
    eig_flog.write_text("flog\n", encoding="utf-8")
    eig_wecker = lokal / "wecker-1.json"
    eig_wecker.write_text("{}\n", encoding="utf-8")
    eig_ausw = auswahl.speichern(repo, 1, tickets=[2, 3])
    eig_wache = sessions_datei.schreiben(repo, "wache-1", "sid-1", repo, 1)
    eig_bau2 = sessions_datei.schreiben(repo, "2", "sid-2", repo, 1)
    eig_bau3 = sessions_datei.schreiben(repo, "3", "sid-3", repo, 1)

    trocken = hausmeister.spec_aufraeumen(repo, 1, loeschen=False)
    assert trocken.fehler == ()
    assert len(trocken.spuren_entfernt) == 7
    assert eig_log.exists() and eig_wecker.exists() and eig_ausw.exists() and eig_wache and eig_wache.exists()

    echt = hausmeister.spec_aufraeumen(repo, 1, loeschen=True)
    assert echt.fehler == ()
    assert len(echt.spuren_entfernt) == 7
    assert "7 Laufzeit-Spur(en) entfernt" in hausmeister.spec_aufraeumen_zeile(1, echt)
    for p in (eig_log, eig_flog, eig_wecker, eig_ausw, eig_wache, eig_bau2, eig_bau3):
        assert p is not None and not p.exists()
    for p in (konfig, stand, fremd_log, fremd_wecker, fremd_ausw, fremd_wache, fremd_bau):
        assert p is not None and p.exists()


def test_spec_aufraeumen_permission_error_wache_log_vs_andere_spur(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Offenes wache_<S>.log (PermissionError) = kein Fehler; PermissionError auf anderer Spur = Fehler."""
    repo = _git_repo(tmp_path / "win-app")
    lokal = repo / ".to-spawn"
    lokal.mkdir(exist_ok=True)
    eig_log = lokal / "wache_7.log"
    eig_log.write_text("aktiv\n", encoding="utf-8")
    eig_ausw = auswahl.speichern(repo, 7, tickets=[70])
    eig_sess = sessions_datei.schreiben(repo, "wache-7", "sid-7", repo, 1)
    assert eig_sess is not None

    orig_unlink = Path.unlink

    # Fall A: nur wache_7.log gesperrt → toleriert, 0 Fehler
    def fake_unlink_log(self: Path, missing_ok: bool = False) -> None:
        if self.name == "wache_7.log":
            raise PermissionError("WinError 32: Datei noch geöffnet")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fake_unlink_log)
    erg_a = hausmeister.spec_aufraeumen(repo, 7, loeschen=True)
    assert erg_a.fehler == ()
    assert not eig_sess.exists() and not eig_ausw.exists()
    assert eig_log.exists()

    # Fall B: andere Spur (auswahl-7.json) gesperrt → landet in erg.fehler
    auswahl.speichern(repo, 7, tickets=[70])

    def fake_unlink_ausw(self: Path, missing_ok: bool = False) -> None:
        if self.name == "auswahl-7.json":
            raise PermissionError("Zugriff verweigert")
        orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fake_unlink_ausw)
    erg_b = hausmeister.spec_aufraeumen(repo, 7, loeschen=True)
    assert any("auswahl-7.json" in f for f in erg_b.fehler)


def test_spec_aufraeumen_weist_junction_elternordner_ab_und_entfernt_geschwister_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Symlink/Junction auf .to-spawn oder sessions wird abgewiesen; Geschwister-Symlink verdeckt Ziel nicht."""
    repo = _git_repo(tmp_path / "sym-app")
    lokal = repo / ".to-spawn"
    lokal.mkdir(exist_ok=True)
    eig_ausw = auswahl.speichern(repo, 3, tickets=[30])
    eig_sess = sessions_datei.schreiben(repo, "wache-3", "sid-3", repo, 1)
    assert eig_sess is not None

    # 1) Junction auf .to-spawn → gar keine Spur wird gelöscht
    monkeypatch.setattr(werkzeug, "_ist_junction", lambda p: p.name == ".to-spawn")
    erg_j1 = hausmeister.spec_aufraeumen(repo, 3, loeschen=True)
    assert erg_j1.spuren_entfernt == ()
    assert eig_ausw.is_file() and eig_sess.is_file()

    # 2) Junction auf .to-spawn/sessions → sessions bleiben geschützt, direkte .to-spawn-Dateien gehen
    monkeypatch.setattr(werkzeug, "_ist_junction", lambda p: p.name == "sessions")
    erg_j2 = hausmeister.spec_aufraeumen(repo, 3, loeschen=True)
    assert [p.name for p in erg_j2.spuren_entfernt] == ["auswahl-3.json"]
    assert not eig_ausw.exists() and eig_sess.is_file()
    monkeypatch.undo()

    # 3) Geschwister-Symlink wache_3.log → auswahl-3.json: unaufgelöste Deduplizierung löscht BEIDE
    eig_ausw2 = auswahl.speichern(repo, 3, tickets=[30])
    sym_log = lokal / "wache_3.log"
    try:
        sym_log.symlink_to(eig_ausw2)
    except OSError:
        pytest.skip("Symlinks ohne Entwicklermodus unter Windows nicht anlegbar")
    erg_sym = hausmeister.spec_aufraeumen(repo, 3, loeschen=True)
    assert erg_sym.fehler == ()
    assert not sym_log.exists() and not sym_log.is_symlink()
    assert not eig_ausw2.exists()


def test_spec_aufraeumen_ohne_manifest_laesst_fremde_ticket_sessions_stehen(tmp_path: Path) -> None:
    """Ohne Manifest werden nur die eindeutigen Spec-Spuren gelöscht, nie sessions/<T>.json."""
    repo = _git_repo(tmp_path / "ohne-manifest")
    (repo / ".to-spawn").mkdir(exist_ok=True)
    eig_wache = sessions_datei.schreiben(repo, "wache-12", "sid-12", repo, 1)
    fremd_ticket = sessions_datei.schreiben(repo, "55", "sid-55", repo, 1)
    assert eig_wache is not None and fremd_ticket is not None

    erg = hausmeister.spec_aufraeumen(repo, 12, loeschen=True)
    assert erg.fehler == ()
    assert not eig_wache.exists()
    assert fremd_ticket.exists()
