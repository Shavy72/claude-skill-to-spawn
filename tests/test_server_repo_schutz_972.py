"""#972 — Server-Hauptbaum (``server_repo``) als reiner Lese-/Startbaum.

Belegt alle vier Punkte aus Issue #972 (Linux-Teil / Bau-Server):
1. ``vorfall.in_katalog``, ``capo.katalog_pflegen``, ``vorfall.schreibe``, ``bau_log.schreibe``,
   ``capo.entscheidung_anhaengen``, ``capo.uebersicht`` und ``einrichten`` ändern im ``server_repo``
   keine getrackten Dateien; im Spec-Klon funktionieren Katalog-Pflege und Entscheidungs-Liste weiter.
2. ``einrichten`` zieht ``server_repo`` selbst auf ``origin/<Hauptzweig>`` nach, wenn eigene
   Commits ausschließlich Bau-Artefakte (``docs/agents/bau_log/``, ``HANDOFF_*``,
   Wächter-Stände) enthalten — vorher Sicherungs-Bundle + Ast. Echter Code oder ungesicherte
   Änderungen führen weiter zum Abbruch mit Hinweis.
3. Server-lokale Konfig-Abweichungen (z. B. ``max_sessions``, ``effort.ticket``) liegen in
   der ungetrackten Override-Datei ``.to-spawn/config.local.json`` statt in der getrackten
   ``.to-spawn/config.json``.
4. Prüfung, die rot wird, sobald ein Befehl im ``server_repo`` eine getrackte Datei ändert.
"""

from __future__ import annotations

import io
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from to_spawn import arbeitsstand, bau_log, capo, config, einrichten, skill_stand, vorfall

_KATALOG_VORLAGE = """# Fehlerkatalog

### 3.3 Skill

| Nr | Symptom | Ursache | Lösung | Schutz | Beispiel |
| --- | --- | --- | --- | --- | --- |
| S1 | Alt | Altgrund | Altlösung | manuell | #1 |
"""


def _git(ort: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Test", *args],
        cwd=ort,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout.strip()


def _commit(ort: Path, nachricht: str) -> str:
    _git(ort, "add", "-A")
    _git(ort, "commit", "-q", "-m", nachricht)
    return _git(ort, "rev-parse", "HEAD")


def _getrackte_aenderungen(repo: Path) -> str:
    """Alle geänderten getrackten Dateien im Arbeitsbaum (leer = sauber)."""
    return _git(repo, "status", "--porcelain", "--untracked-files=no")


def _server_repo_welt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Legt Bare-Origin, Server-Hauptbaum (``server_repo``) und einen getrennten Spec-Klon an."""
    heim = tmp_path / "heim"
    heim.mkdir()
    monkeypatch.setenv("HOME", str(heim))
    monkeypatch.setenv("TO_SPAWN_PROTOKOLL_PUFFER", str(tmp_path / "protokoll-puffer"))
    stub = tmp_path / "gh_stub.py"
    stub.write_text("import sys\nsys.exit(0)\n", encoding="utf-8")
    monkeypatch.setenv("TO_SPAWN_GH_STUB", str(stub))
    monkeypatch.setattr(skill_stand, "vergleich", lambda *a, **k: (skill_stand.AKTUELL, "abc123456789 = main"))

    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "master", str(bare))

    quelle = tmp_path / "quelle"
    quelle.mkdir()
    _git(quelle, "init", "-q", "-b", "master")
    _git(quelle, "remote", "add", "origin", str(bare))

    srv = tmp_path / "app-haupt"
    (quelle / "README.md").write_text("start\n", encoding="utf-8")
    (quelle / "docs" / "agents").mkdir(parents=True)
    (quelle / "docs" / "agents" / vorfall.KATALOG_NAME).write_text(_KATALOG_VORLAGE, encoding="utf-8")
    (quelle / "docs" / "agents" / "entscheidungen_42.md").write_text(
        "# Entscheidungen Spec #42\n\nalt\n",
        encoding="utf-8",
    )
    (quelle / ".to-spawn").mkdir()
    (quelle / ".to-spawn" / "config.json").write_text(
        json.dumps(
            {
                "server_repo": str(srv),
                "hauptzweig": "master",
                "max_sessions": 4,
                "effort": {"ticket": "high", "aufseher": "high"},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    _commit(quelle, "basis")
    _git(quelle, "push", "-q", "origin", "master")

    _git(tmp_path, "clone", "-q", str(bare), str(srv))
    spec_klon = tmp_path / "app-spec-42"
    _git(tmp_path, "clone", "-q", str(bare), str(spec_klon))
    return {"heim": heim, "bare": bare, "quelle": quelle, "srv": srv, "spec": spec_klon}


# --- Punkt 1 & 4: Schreibschutz server_repo ----------------------------------


def test_server_repo_befehle_aendern_keine_getrackte_datei(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kein Befehl im ``server_repo`` darf eine getrackte Datei verändern (#972)."""
    welt = _server_repo_welt(tmp_path, monkeypatch)
    srv = welt["srv"]
    katalog = srv / "docs" / "agents" / vorfall.KATALOG_NAME
    vorher = katalog.read_text(encoding="utf-8")
    neu = vorfall.Vorfall(
        klasse="skill",
        symptom="Neuer Stillstand",
        ursache="Server-Hauptbaum beschrieben",
        loesung="Nur im Spec-Klon schreiben",
        ticket="972",
        quelle="capo",
    )

    # 1. vorfall.in_katalog direkt auf dem server_repo
    erg = vorfall.in_katalog(katalog, [neu])
    assert erg.nummern == []
    assert erg.probleme, "Direkter Schreibversuch ins server_repo muss gemeldet werden"
    assert katalog.read_text(encoding="utf-8") == vorher
    assert _getrackte_aenderungen(srv) == ""

    # 2. capo.katalog_pflegen auf dem server_repo
    konfig = config.lade(srv)
    zeilen = capo.katalog_pflegen(srv, konfig, [neu])
    assert katalog.read_text(encoding="utf-8") == vorher
    assert not (katalog.with_name(katalog.name + ".lock")).exists()
    assert not any("FEHLER" in z for z in zeilen), zeilen
    assert _getrackte_aenderungen(srv) == ""

    # 3. vorfall.schreibe + bau_log.schreibe auf dem server_repo
    vorfall.schreibe(
        srv,
        1473,
        klasse="infra",
        symptom="Timeout",
        ursache="Netz kurz weg",
        loesung="Retry",
        quelle="aufpasser",
    )
    bau_log.schreibe(
        "start",
        repo=srv,
        ticket="1473",
        wer="aufseher",
        was="Prüflauf",
        session="capo",
        commit="abc1234",
        grund="Test",
        kontextstand=0,
    )
    assert not (srv / "docs" / "agents" / "bau_log").exists()
    assert _getrackte_aenderungen(srv) == ""

    # 4. config.sicherstellen + einrichten (prüfen und einrichten)
    config.sicherstellen(srv)
    assert einrichten.einrichten(srv, ausgabe=io.StringIO()) == 0
    einrichten.einrichten(srv, pruefen=True, ausgabe=io.StringIO())
    assert _getrackte_aenderungen(srv) == ""

    # 5. capo.entscheidung_anhaengen + capo.uebersicht im server_repo -> .to-spawn/, nicht docs/agents/
    entscheidungen_getrackt = srv / "docs" / "agents" / "entscheidungen_42.md"
    entscheidungen_vorher = entscheidungen_getrackt.read_text(encoding="utf-8")
    erwartet_srv = srv / config.KONFIG_PFAD.parent / "entscheidungen_42.md"
    wann = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

    pfad_anhang = capo.entscheidung_anhaengen(srv, 42, 972, "Schreiben?", "nur in .to-spawn", "Schutz", wann)
    assert pfad_anhang == erwartet_srv
    assert pfad_anhang.is_file()
    assert entscheidungen_getrackt.read_text(encoding="utf-8") == entscheidungen_vorher
    assert _getrackte_aenderungen(srv) == ""
    assert _git(srv, "status", "--porcelain") == ""

    pfad_uebersicht = capo.uebersicht(srv, 42, [972])
    assert pfad_uebersicht == erwartet_srv
    assert pfad_uebersicht.is_file()
    assert entscheidungen_getrackt.read_text(encoding="utf-8") == entscheidungen_vorher
    assert _getrackte_aenderungen(srv) == ""
    assert _git(srv, "status", "--porcelain") == ""

    # Im Spec-Klon bleibt docs/agents/entscheidungen_<S>.md das Schreibziel
    spec = welt["spec"]
    erwartet_spec = spec.resolve() / "docs" / "agents" / "entscheidungen_42.md"
    assert capo.entscheidung_anhaengen(spec, 42, 972, "Im Spec?", "ja", "Klon", wann) == erwartet_spec
    assert "Im Spec? → ja" in erwartet_spec.read_text(encoding="utf-8")
    assert capo.uebersicht(spec, 42, [972]) == erwartet_spec
    assert "# Entscheidungen Spec #42" in erwartet_spec.read_text(encoding="utf-8")


def test_spec_klon_darf_katalog_weiter_pflegen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In einem getrennten Spec-Klon bleibt ``vorfall.in_katalog`` / ``capo.katalog_pflegen`` erlaubt."""
    welt = _server_repo_welt(tmp_path, monkeypatch)
    spec = welt["spec"]
    neu = vorfall.Vorfall(
        klasse="skill",
        symptom="Spec-Klon-Fund",
        ursache="Echter Fund im Spec-Klon",
        loesung="Im Spec-Klon eintragen",
        ticket="972",
        quelle="capo",
    )
    konfig = config.lade(spec)
    zeilen = capo.katalog_pflegen(spec, konfig, [neu])
    assert any("S2" in z for z in zeilen), zeilen
    inhalt = (spec / "docs" / "agents" / vorfall.KATALOG_NAME).read_text(encoding="utf-8")
    assert "Spec-Klon-Fund" in inhalt


# --- Punkt 2: server_repo automatisch nachziehen -----------------------------


@pytest.mark.parametrize(
    ("pfad", "erlaubt"),
    [
        ("docs/agents/bau_log/1473.jsonl", True),
        ("docs/HANDOFF_2026-09-28_waechter_330.md", True),
        ("docs/handoffs/HANDOFF_2026-09-28_330.md", True),
        ("docs/handoffs/START_2026-09-28_waechter_330.txt", True),
        ("HANDOFF_330.md", True),
        ("docs/agents/waechter_stand_330.md", True),
        ("docs/agents/aufseher_stand_330.md", True),
        ("docs/agents/FEHLERKATALOG_spawn.md", True),
        ("src/app.py", False),
        ("to_spawn/config.py", False),
        (".to-spawn/config.json", False),
        ("README.md", False),
        ("docs/specs/spec_330.md", False),
    ],
)
def test_ist_bau_artefakt_pfad_streng(pfad: str, erlaubt: bool) -> None:
    """Nur Bau-Logs, Handoffs und Aufseher-Stände gelten als automatisch rücksetzbare Artefakte."""
    assert arbeitsstand.ist_bau_artefakt_pfad(pfad) is erlaubt


def test_ist_bau_artefakt_pfad_liest_konfig_pfade() -> None:
    """Konfigurierte ``pfade.bau_log``/``pfade.agenten`` gelten statt fester Ordnernamen (#972)."""
    konfig = {"pfade": {"bau_log": "protokoll/bau", "agenten": "meta/agenten"}}
    assert arbeitsstand.ist_bau_artefakt_pfad("protokoll/bau/972.jsonl", konfig=konfig) is True
    assert arbeitsstand.ist_bau_artefakt_pfad("meta/agenten/aufseher_stand_42.md", konfig=konfig) is True
    assert arbeitsstand.ist_bau_artefakt_pfad("src/app.py", konfig=konfig) is False
    # Absolute oder hochkletternde Konfig-Pfade dürfen niemals alles freigeben
    assert arbeitsstand.ist_bau_artefakt_pfad("src/app.py", konfig={"pfade": {"bau_log": "/var/log"}}) is False
    assert arbeitsstand.ist_bau_artefakt_pfad("src/app.py", konfig={"pfade": {"bau_log": "../raus"}}) is False


def test_einrichten_zieht_server_repo_mit_reinen_artefakt_commits_nach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``einrichten`` sichert (Bundle + Ast) und setzt ``server_repo`` auf ``origin/master`` zurück."""
    monkeypatch.delenv(arbeitsstand.TEST_OK_ENV, raising=False)
    welt = _server_repo_welt(tmp_path, monkeypatch)
    quelle, srv, heim = welt["quelle"], welt["srv"], welt["heim"]

    # Origin läuft weiter
    (quelle / "README.md").write_text("neu von origin\n", encoding="utf-8")
    origin_sha = _commit(quelle, "origin weiter")
    _git(quelle, "push", "-q", "origin", "master")

    # server_repo hat eigene Commits ausschließlich mit Bau-Artefakten
    (srv / "docs" / "agents" / "bau_log").mkdir(parents=True, exist_ok=True)
    (srv / "docs" / "agents" / "bau_log" / "1473.jsonl").write_text('{"typ":"start"}\n', encoding="utf-8")
    (srv / "docs" / "HANDOFF_2026-09-28_waechter_330.md").write_text("handoff\n", encoding="utf-8")
    (srv / "docs" / "agents" / "waechter_stand_330.md").write_text("stand\n", encoding="utf-8")
    alter_lokal_sha = _commit(srv, "alte waechter-staende")

    ausgabe = io.StringIO()
    code = einrichten.einrichten(srv, ausgabe=ausgabe)
    text = ausgabe.getvalue()
    assert code == 0, text
    assert _git(srv, "rev-parse", "HEAD") == origin_sha
    assert _getrackte_aenderungen(srv) == ""

    # Sicherungs-Bundle angelegt und nicht leer
    bundles = list((heim / "sicherung").glob(f"{srv.name}-vor-reset-*.bundle"))
    assert len(bundles) == 1 and bundles[0].stat().st_size > 0

    # Sicherungs-Ast zeigt auf den alten lokalen HEAD
    aeste = _git(srv, "branch", "--list", "sicherung/vor-reset-*").splitlines()
    assert len(aeste) == 1, aeste
    ast = aeste[0].strip().lstrip("* ")
    assert _git(srv, "rev-parse", ast) == alter_lokal_sha


def test_einrichten_bricht_bei_echtem_code_im_server_repo_ab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Enthalten eigene Commits im ``server_repo`` echten Code → Abbruch mit Hinweis, HEAD bleibt."""
    monkeypatch.delenv(arbeitsstand.TEST_OK_ENV, raising=False)
    welt = _server_repo_welt(tmp_path, monkeypatch)
    quelle, srv = welt["quelle"], welt["srv"]

    (quelle / "README.md").write_text("neu von origin\n", encoding="utf-8")
    _commit(quelle, "origin weiter")
    _git(quelle, "push", "-q", "origin", "master")

    (srv / "docs" / "agents" / "bau_log").mkdir(parents=True, exist_ok=True)
    (srv / "docs" / "agents" / "bau_log" / "1473.jsonl").write_text('{"typ":"start"}\n', encoding="utf-8")
    (srv / "app.py").write_text("print('echter code')\n", encoding="utf-8")
    alter_lokal_sha = _commit(srv, "echter code + log")

    ausgabe = io.StringIO()
    code = einrichten.einrichten(srv, ausgabe=ausgabe)
    text = ausgabe.getvalue()
    assert code != 0, text
    assert "app.py" in text, text
    assert _git(srv, "rev-parse", "HEAD") == alter_lokal_sha


def test_einrichten_bricht_bei_uncommitteten_getrackten_aenderungen_ab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uncommittete Änderungen an getrackten Dateien im ``server_repo`` verhindern den Reset."""
    monkeypatch.delenv(arbeitsstand.TEST_OK_ENV, raising=False)
    welt = _server_repo_welt(tmp_path, monkeypatch)
    quelle, srv = welt["quelle"], welt["srv"]

    (quelle / "README.md").write_text("neu von origin\n", encoding="utf-8")
    _commit(quelle, "origin weiter")
    _git(quelle, "push", "-q", "origin", "master")

    (srv / "docs" / "agents" / "bau_log").mkdir(parents=True, exist_ok=True)
    (srv / "docs" / "agents" / "bau_log" / "1473.jsonl").write_text('{"typ":"start"}\n', encoding="utf-8")
    alter_lokal_sha = _commit(srv, "nur log")
    (srv / "README.md").write_text("ungesicherte handaenderung\n", encoding="utf-8")

    ausgabe = io.StringIO()
    code = einrichten.einrichten(srv, ausgabe=ausgabe)
    assert code != 0, ausgabe.getvalue()
    assert _git(srv, "rev-parse", "HEAD") == alter_lokal_sha
    assert (srv / "README.md").read_text(encoding="utf-8") == "ungesicherte handaenderung\n"


# --- Punkt 3: Ungetrackte Konfig-Override-Datei ------------------------------


def test_konfig_lokal_override_ueberschreibt_ohne_config_json_zu_aendern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``.to-spawn/config.local.json`` überschreibt Werte, bleibt ungetrackt und lässt ``config.json`` sauber."""
    welt = _server_repo_welt(tmp_path, monkeypatch)
    srv = welt["srv"]
    config.sicherstellen(srv)

    lokal = srv / config.KONFIG_LOKAL_PFAD
    lokal.write_text(
        json.dumps({"max_sessions": 20, "effort": {"ticket": "low"}}, indent=2) + "\n",
        encoding="utf-8",
    )

    konfig = config.lade(srv)
    assert konfig["max_sessions"] == 20
    assert konfig["effort"]["ticket"] == "low"
    assert konfig["effort"]["aufseher"] == "high"
    assert _getrackte_aenderungen(srv) == ""
    assert _git(srv, "status", "--porcelain") == ""


def test_konfig_frisch_liest_lokal_override_neu_und_bleibt_bei_kaputtem_json_stabil(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """``config.frisch`` sieht Änderungen in ``config.local.json`` und hält bei kaputtem JSON den Stand."""
    welt = _server_repo_welt(tmp_path, monkeypatch)
    srv = welt["srv"]
    lokal = srv / config.KONFIG_LOKAL_PFAD
    lokal.write_text(json.dumps({"max_sessions": 12}) + "\n", encoding="utf-8")

    konfig = config.lade(srv)
    assert konfig["max_sessions"] == 12

    lokal.write_text(json.dumps({"max_sessions": 20}) + "\n", encoding="utf-8")
    neu = config.frisch(konfig)
    assert neu is not None and neu["max_sessions"] == 20

    lokal.write_text("{kaputtes json", encoding="utf-8")
    with caplog.at_level("WARNING"):
        stabil = config.frisch(neu)
    assert stabil is not None and stabil["max_sessions"] == 20
    assert "config.local.json" in caplog.text


def test_server_repo_python_github_bleibt_ohne_pruef_workflow_sauber(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Python-``server_repo`` mit GitHub-Origin bleibt bei ``einrichten`` / ``--pruefen`` ohne ``pruef.yml`` sauber (#1022)."""
    welt = _server_repo_welt(tmp_path, monkeypatch)
    quelle, srv = welt["quelle"], welt["srv"]

    (quelle / "pyproject.toml").write_text(
        '[project]\nname = "srv-app"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    _commit(quelle, "pyproject")
    _git(quelle, "push", "-q", "origin", "master")
    _git(srv, "pull", "-q", "origin", "master")
    _git(srv, "remote", "set-url", "origin", "https://github.com/test-org/srv-app.git")

    assert config.ist_server_repo(srv) is True

    aus_pruef_vor = io.StringIO()
    einrichten.einrichten(srv, pruefen=True, ausgabe=aus_pruef_vor)
    assert "github_pruef: da_aktuell" in aus_pruef_vor.getvalue(), aus_pruef_vor.getvalue()
    assert "github_pruef: weicht_ab" not in aus_pruef_vor.getvalue(), aus_pruef_vor.getvalue()

    aus_ein = io.StringIO()
    assert einrichten.einrichten(srv, ausgabe=aus_ein) == 0, aus_ein.getvalue()
    assert not (srv / ".github" / "workflows" / "pruef.yml").exists()
    assert _getrackte_aenderungen(srv) == ""
    assert _git(srv, "status", "--porcelain") == ""

    aus_pruef_nach = io.StringIO()
    assert einrichten.einrichten(srv, pruefen=True, ausgabe=aus_pruef_nach) == 0, aus_pruef_nach.getvalue()
    assert "github_pruef: da_aktuell" in aus_pruef_nach.getvalue(), aus_pruef_nach.getvalue()
