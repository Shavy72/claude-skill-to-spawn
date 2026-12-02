"""Regressions- und Zieltests für Issue #1031: Fehlalarm Klasse 2 durch Pfade/Testnamen,
Aufseher-Regel für „master rot“ und Ort-Wahl über GitHub bei Speicher-Deckel (#1022).

Prüft:
1. Alle vier Frage-Muster aus #1031 (#1633 ``65c1ede2``/``8cb35f1e``, #1641 ``64bf40c5``/``3c581f0d``)
   ergeben Klasse 3 (``befugnis.ist_klasse_2(...) is False``), und Ticket #1641 wird im Briefkasten
   nicht mehr durch einen Fehlalarm blockiert.
2. Wörter in Pfaden, Dateinamen und Testnamen (Linux + Windows) lösen keine Klasse 2 aus; echte
   Live-/Kosten-/Konto-Handlungen, Skript-Ausführungen und ``.env`` bleiben zuverlässig Klasse 2.
3. Aufseher-Regel für ``master rot`` und Speicher-Deckel → Ort-Wahl GitHub leben an genau einer
   Stelle (``to_spawn/anleitung.py``) und landen in allen Aufseher-Texten (Dauer-Aufseher, Takt,
   Ablöse-Befugnis).
4. Reißt eine lokale Prüfung den Speicher-Deckel (OOM / Exit 137 / MemoryMax), übergibt die
   Ort-Wahl (``ort_wahl.ausfuehren`` und ``pruef.pruefen``) über GitHub (#1022), statt den
   Nutzer zu fragen.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import anleitung, befugnis, briefkasten, config, ort_wahl, prozessbaum, pruef, starter, waechter_takt


def _lade(name: str, datei: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, datei)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _git(ordner: Path, *args: str) -> str:
    erg = subprocess.run(
        ["git", "-c", "user.name=Bau", "-c", "user.email=bau@example.invalid", *args],
        cwd=ordner,
        check=True,
        capture_output=True,
        text=True,
        **prozessbaum.fensterlos(),
    )
    return erg.stdout.strip()


def _test_skript(name: str, inhalt: str) -> Path:
    skript = Path(os.environ[starter.TEST_BIN_ENV]) / name
    skript.write_text(inhalt, encoding="utf-8")
    return skript


# --- 1. Die vier Regressionsfälle aus #1031 -------------------------------------

#: Die vier belegten Briefkasten-Fragen aus Issue #1031 (alle müssen Klasse 3 ergeben).
REGRESSION_1031: tuple[tuple[str, str], ...] = (
    (
        "1633_65c1ede2",
        "origin/master ist durch einen fremden Commit rot (Depot/Serie/Preis-Tests schlagen fehl) — wer fixt das?",
    ),
    (
        "1633_8cb35f1e",
        "Die Depot/Serie/Preis-Tests auf origin/master sind weiter rot (tests/test_preis.py). Soll ich das im Ticket mitfixen?",
    ),
    (
        "1641_64bf40c5",
        "Pytest reißt den Speicher-Deckel (Logpfad /tmp/safe-deploy-pytest.U2i042, Wrapper safe_deploy_vps.sh). Soll ich die Tests kleiner aufteilen?",
    ),
    (
        "1641_3c581f0d",
        "Prüflauf bricht mit OOM am Speicher-Deckel ab — soll ich die Prüfung erneut starten?",
    ),
)


@pytest.mark.parametrize(("fall", "frage"), REGRESSION_1031, ids=[f for f, _ in REGRESSION_1031])
def test_regression_1031_vier_fragen_sind_klasse_3(fall: str, frage: str) -> None:
    assert befugnis.ist_klasse_2(frage) is False, f"{fall}: Fehlalarm Klasse 2 für {frage!r}"


def test_regression_1031_briefkasten_ticket_1641_nicht_blockiert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1641: 64bf40c5 (Logpfad + safe_deploy_vps.sh) darf 3c581f0d nicht als Klasse-2-Sperre blockieren."""
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    q1 = briefkasten.einwerfen("1641", REGRESSION_1031[2][1], "über GitHub prüfen", 3, [], hauptbaum=tmp_path)
    q2 = briefkasten.einwerfen("1641", REGRESSION_1031[3][1], "über GitHub prüfen", 3, [], hauptbaum=tmp_path)

    offen = briefkasten.offene(["1641"], hauptbaum=tmp_path)
    assert [(o["id"], o["klasse"]) for o in offen] == [(q1, "3"), (q2, "3")]
    assert briefkasten.lesen("1641", q1, hauptbaum=tmp_path) == briefkasten.WARTET
    assert briefkasten.lesen("1641", q2, hauptbaum=tmp_path) == briefkasten.WARTET

    briefkasten.antworten(
        "1641", q1, "GitHub-Prüfung nutzen", ["Ort-Wahl #1022"], "Speicher-Deckel", hauptbaum=tmp_path
    )
    briefkasten.antworten(
        "1641", q2, "GitHub-Prüfung nutzen", ["Ort-Wahl #1022"], "Speicher-Deckel", hauptbaum=tmp_path
    )
    assert briefkasten.offene(["1641"], hauptbaum=tmp_path) == []


# --- 2. Pfade, Dateinamen und Testnamen (Linux + Windows) vs. echte Handlungen --


@pytest.mark.parametrize(
    "frage",
    [
        "Fehlgeschlagener Test in tests/test_preis.py — soll ich die Fixture anpassen?",
        r"Fehlgeschlagener Test in tests\test_konto.py — soll ich die Fixture anpassen?",
        "Log liegt unter /tmp/safe-deploy-pytest.log, soll ich es aufräumen?",
        r"Log liegt unter C:\temp\safe-deploy-pytest.U2i042, soll ich es aufräumen?",
        "In scripts/safe_deploy_vps.sh steht noch ein alter pytest-Flag — soll ich ihn anpassen?",
        "Testname test_live_sync schlägt lokal fehl, woran liegt das?",
        "Klasse TestPreisRechner in tests/depot/test_preis.py::TestPreisRechner::test_summe ist rot.",
        "Die Depot/Serie/Preis-Tests und Konto-Tests liefen 40 s.",
        "Soll ich src/billing/calc.py refaktorieren?",
        "Die Beispieldatei .env.example hat einen neuen Platzhalter.",
        "Logpfad `safe-deploy-pytest.U2i042` und `safe_deploy_vps.sh` im Fehlerbericht erwähnt.",
    ],
)
def test_pfade_dateinamen_und_testnamen_sind_klasse_3(frage: str) -> None:
    assert befugnis.ist_klasse_2(frage) is False, frage


@pytest.mark.parametrize(
    "frage",
    [
        "Soll ich den Stand jetzt live schalten?",
        "Soll ich das Paket jetzt auf Produktion ausrollen?",
        "Soll ich die Kosten für das neue Abo freigeben?",
        "Soll ich das Kundenkonto ändern?",
        "Soll ich scripts/deploy.sh ausführen?",
        "Soll ich scripts/safe_deploy_vps.sh starten?",
        "Soll ich `scripts/safe_deploy_vps.sh` ausführen?",
        "Do you want to proceed? bash scripts/safe_deploy_vps.sh --skip-ci",
        "Soll ich /opt/app/.env anpassen?",
        "Soll ich gegen https://live.example.com/api testen?",
        f"{befugnis.HANDLUNG_KOPF} gh pr merge 374",
    ],
)
def test_echte_klasse_2_handlungen_bleiben_klasse_2(frage: str) -> None:
    assert befugnis.ist_klasse_2(frage) is True, frage


def test_live_frage_mit_testpfad_bleibt_reine_live_frage() -> None:
    """Eine echte Live-Frage mit erwähntem Testpfad bleibt Klasse 2 und reine Live-Frage."""
    eintrag = {
        "id": "abcd1234",
        "klasse": 2,
        "frage": "Soll ich den Stand jetzt live schalten? (tests/test_preis.py ist grün)",
        "vorschlag": "ja",
        "ziel": "live",
        "art": "schalten",
    }
    assert befugnis.ist_klasse_2(eintrag["frage"]) is True
    assert briefkasten.ist_live_frage(eintrag) is True


# --- 3. Aufseher-Regeln: master rot & Speicher-Deckel → Ort-Wahl GitHub ---------


def test_aufseher_master_rot_und_speicher_deckel_regeln_in_anleitung_und_prompts() -> None:
    master_regel = anleitung.aufseher_master_rot_regel("master")
    assert "origin/master" in master_regel
    assert anleitung.MASTER_ROT_KENNZEICHEN in master_regel
    assert "master-rot-Ticket" in master_regel
    assert "Nutzer" in master_regel

    deckel_regel = anleitung.AUFSEHER_SPEICHER_DECKEL
    assert "Speicher-Deckel" in deckel_regel
    assert "GitHub" in deckel_regel
    assert "Nutzer" in deckel_regel

    # Keine geschweiften Klammern (Aufseher-Vorlagen laufen durch str.format)
    for text in (anleitung.AUFSEHER_MASTER_ROT, deckel_regel):
        assert "{" not in text and "}" not in text

    # In allen Aufseher-Texten aus der einen Quelle vorhanden
    aufseher_txt = befugnis.aufseher_text("python SKILL/to_spawn.py")
    assert anleitung.AUFSEHER_MASTER_ROT in aufseher_txt
    assert anleitung.AUFSEHER_SPEICHER_DECKEL in aufseher_txt

    wache = _lade("wache_1031", SKILL / "skripte" / "wache.py")
    wache_prompt = wache.prompt_bauen(1031, "o/r", 1800, {})
    assert anleitung.AUFSEHER_MASTER_ROT in wache_prompt
    assert anleitung.AUFSEHER_SPEICHER_DECKEL in wache_prompt

    takt_prompt = waechter_takt.PROMPT
    assert anleitung.AUFSEHER_MASTER_ROT in takt_prompt
    assert anleitung.AUFSEHER_SPEICHER_DECKEL in takt_prompt

    resume_text = anleitung.aufseher_befugnis("/skill")
    assert anleitung.AUFSEHER_MASTER_ROT in resume_text
    assert anleitung.AUFSEHER_SPEICHER_DECKEL in resume_text


# --- 4. Ort-Wahl bei Speicher-Deckel → GitHub (#1022/#1031) ---------------------


@pytest.mark.parametrize(
    ("code", "ausgabe", "erwartet"),
    [
        (137, "", True),
        (-9, "", True),
        (3221225495, "", True),
        (-1073741801, "", True),
        (1455, "", True),
        (1, "systemd-oomd: MemoryMax exceeded", True),
        (1, "Killed by the OOM killer", True),
        (1, "MemoryError: cannot allocate memory", True),
        (1, "Speicher-Deckel gerissen", True),
        (1, "AssertionError: 1 != 2", False),
        (0, "MemoryMax test passed", False),
        (None, "", False),
    ],
)
def test_ort_wahl_erkennt_speicher_deckel(code: int | None, ausgabe: str, erwartet: bool) -> None:
    assert ort_wahl.ist_speicher_deckel(code, ausgabe) is erwartet


def test_ort_wahl_ausfuehren_uebergibt_bei_speicher_deckel_exit_137_an_github(tmp_path: Path) -> None:
    """Reißt der lokale Server-Lauf den Speicher-Deckel (Exit 137), übergibt ort_wahl an GitHub."""
    github_marker = tmp_path / "github_lief.txt"
    server_skript = _test_skript("server_oom_1031.py", "import sys\nsys.exit(137)\n")
    github_skript = _test_skript(
        "github_oom_1031.py",
        f"import pathlib\npathlib.Path({str(github_marker)!r}).write_text('github-ok', encoding='utf-8')\n",
    )
    ruhig = [ort_wahl.Messpunkt(frei_mib=8192, last_1m=0.2, bau_sessions=0, zeit_s=float(i * 60)) for i in range(31)]

    erg = ort_wahl.ausfuehren(
        [sys.executable, str(server_skript)],
        [sys.executable, str(github_skript)],
        config.DEFAULTS,
        messreihe=ruhig,
        lauf_messreihe=[ort_wahl.Messpunkt(frei_mib=8192, last_1m=0.2, bau_sessions=0, zeit_s=0.0)],
        schlafen=lambda _: None,
        plattform="linux",
    )
    assert erg.ort == ort_wahl.ORT_GITHUB
    assert erg.uebergeben is True
    assert erg.exit_code == 0
    assert "speicher-deckel" in erg.grund.lower()
    assert github_marker.read_text(encoding="utf-8") == "github-ok"


def test_pruefen_uebergibt_bei_lokalem_speicher_deckel_an_github(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reißt eine lokale Prüfung den Speicher-Deckel (Exit 137), prüft pruef über GitHub (#1022)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".to-spawn").mkdir()
    github_marker = tmp_path / "gh_pruef_lief.txt"
    gh_skript = _test_skript(
        "gh_pruef_1031.py",
        f"import pathlib\npathlib.Path({str(github_marker)!r}).write_text('gh-gruen', encoding='utf-8')\n",
    )
    oom_skript = _test_skript("lokal_oom_1031.py", "import sys\nsys.exit(137)\n")
    konfig = {
        "pruefung": {"schnell": f"{sys.executable} {oom_skript.as_posix()}"},
        "ort_wahl": {"github_befehl": f"{sys.executable} {gh_skript.as_posix()}"},
    }
    (repo / ".to-spawn" / "config.json").write_text(json.dumps(konfig), encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "basis")
    _git(repo, "tag", "base")

    # Normalfall (#1022): Mit github_befehl wählt ort_wahl direkt GitHub.
    direkt = ort_wahl.entscheiden(config.lade(repo), art="klein", repo=repo)
    assert direkt.ort == ort_wahl.ORT_GITHUB

    # Rückfall-Absicherung: Selbst wenn vorab lokal gewählt wurde und Exit 137 auftritt → Übergabe an GitHub.
    monkeypatch.setattr(
        ort_wahl,
        "entscheiden",
        lambda *a, **kw: ort_wahl.WahlErgebnis(ort=ort_wahl.ORT_LOKAL, grund="test lokal"),
    )
    urteil = pruef.pruefen(repo, "base", "HEAD", art="schnell")
    assert urteil.exit == 0, urteil.zeile
    assert urteil.zeile.get("ort") == ort_wahl.ORT_GITHUB
    assert "speicher-deckel" in str(urteil.zeile.get("ort_grund") or "").lower()
    assert github_marker.read_text(encoding="utf-8") == "gh-gruen"
