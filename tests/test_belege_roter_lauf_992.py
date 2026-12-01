"""Rot-Beweis-Dateien, live-bereit-Abwägung und bildlose Rundschau-Tickets (#992).

Prüft alle drei Funde aus Probe-Lauf 9 auf echten Dateien (Linux + Windows):
1. ``belege._ROT_DATEI`` und ``schliess_pruefer._ROT_DATEI`` erkennen flektierte
   Rot-Beweis-Dateinamen wie ``31-roter-lauf.txt`` ohne Fehlgriffe auf ``protokoll``/``route``.
2. ``thermo_lauf.live_bereit_sammeln`` wägt ein ausdrückliches Lese-Prüfer-Urteil
   (``luecken: []`` + geprüfte Abnahme-Belege) sinnvoll gegen die automatische
   Vorprüfung ab, ohne fehlende oder tatsächlich rote Belege zu verschlucken.
3. ``rundschau_deck.pruefe`` / ``erzeuge`` akzeptieren Offenes-Folien und
   ausdrücklich als bildlos/Test-Ticket markierte Teil-2-Folien mit Klick-Schritten
   als gültigen Ticket-Nachweis, während die allgemeine Bild-Pflicht scharf bleibt.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from rundschau_beispiel import png as _png

from to_spawn import belege, prozessbaum, schliess_pruefer
from to_spawn import rundschau_deck as rd

SKILL = Path(__file__).resolve().parent.parent
SKRIPTE = SKILL / "skripte"
if str(SKRIPTE) not in sys.path:
    sys.path.insert(0, str(SKRIPTE))


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged = {**os.environ, **(env or {})}
    fertig = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=merged,
        timeout=30,
        check=True,
        **prozessbaum.fensterlos(),
    )
    return fertig.stdout.strip()


def _init_repo(pfad: Path) -> Path:
    pfad.mkdir(parents=True, exist_ok=True)
    _git(pfad, "init", "-q")
    _git(pfad, "config", "user.email", "test@example.invalid")
    _git(pfad, "config", "user.name", "Test")
    return pfad


# --- 1. belege.py + schliess_pruefer.py: _ROT_DATEI -----------------------------


def test_roter_lauf_neuer_als_gruener_testlauf_ergibt_gruen_und_rot_beweis(tmp_path: Path) -> None:
    """Kern-Fehler #992: 31-roter-lauf.txt neuer als 31_testlauf.txt → grün + rot_beweis=True."""
    repo = _init_repo(tmp_path / "repo")
    vh = repo / "docs" / "verify-hard"
    vh.mkdir(parents=True)

    gruen = vh / "31_testlauf.txt"
    gruen.write_text("pytest tests/test_31.py\n5 passed in 0.42s\n", encoding="utf-8")
    _git(repo, "add", "docs/verify-hard/31_testlauf.txt")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "feat: grüner Testlauf (#31)",
        env={"GIT_AUTHOR_DATE": "2026-11-25T10:00:00+01:00", "GIT_COMMITTER_DATE": "2026-11-25T10:00:00+01:00"},
    )

    rot = vh / "31-roter-lauf.txt"
    rot.write_text("pytest tests/test_31.py\n1 failed, 4 passed in 0.31s\n", encoding="utf-8")
    _git(repo, "add", "docs/verify-hard/31-roter-lauf.txt")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "docs: Rot-Beweis nachgereicht (#31)",
        env={"GIT_AUTHOR_DATE": "2026-11-25T10:05:00+01:00", "GIT_COMMITTER_DATE": "2026-11-25T10:05:00+01:00"},
    )

    ausw = belege.auswerten(vh, "31")
    assert ausw.status == "gruen", f"erwartet gruen, bekam {ausw.status} (lauf={ausw.lauf})"
    assert ausw.rot_beweis is True
    assert ausw.lauf is not None
    assert ausw.lauf.datei == "31_testlauf.txt"
    assert ausw.lauf.failed == 0 and ausw.lauf.passed == 5


@pytest.mark.parametrize(
    "name",
    [
        "31-roter-lauf.txt",
        "31_rote_probe.txt",
        "31-rotes-ergebnis.txt",
        "31-roten-lauf.txt",
        "31_rot.txt",
        "31/roter/lauf.txt",
        "31-ROTER-LAUF.txt",
    ],
)
def test_rot_datei_erkennt_flektierte_namen_konsistent(tmp_path: Path, name: str) -> None:
    assert belege._ROT_DATEI.search(name) is not None
    assert schliess_pruefer._ROT_DATEI.search(name) is not None

    vh = tmp_path / "verify-hard"
    vh.mkdir(parents=True, exist_ok=True)
    ziel = vh / name
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_text("2 failed in 0.1s\n", encoding="utf-8")
    gruen = vh / "31_testlauf.txt"
    gruen.write_text("4 passed in 0.2s\n", encoding="utf-8")
    os.utime(gruen, (1_700_000_000, 1_700_000_000))
    os.utime(ziel, (1_700_000_600, 1_700_000_600))

    ausw = belege.auswerten(vh, "31")
    assert ausw.rot_beweis is True
    assert ausw.status == "gruen"
    assert ausw.lauf is not None and ausw.lauf.datei == "31_testlauf.txt"


@pytest.mark.parametrize(
    "name",
    [
        "31_protokoll.txt",
        "31_route.txt",
        "31_rotation.txt",
        "31_rotieren.txt",
        "31_brot.txt",
        "31_schrott.txt",
    ],
)
def test_rot_datei_keine_fehlgriffe_auf_aehnliche_woerter(tmp_path: Path, name: str) -> None:
    assert belege._ROT_DATEI.search(name) is None
    assert schliess_pruefer._ROT_DATEI.search(name) is None

    vh = tmp_path / "verify-hard"
    vh.mkdir(parents=True, exist_ok=True)
    datei = vh / name
    datei.write_text("1 failed, 2 passed in 0.2s\n", encoding="utf-8")
    ausw = belege.auswerten(vh, "31")
    assert ausw.rot_beweis is False
    assert ausw.status == "rot"


def test_schliess_pruefer_ignoriert_flektierte_rot_beweis_md(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo_sp")
    vh = repo / "docs" / "verify-hard"
    vh.mkdir(parents=True)
    (vh / "31-roter-lauf.md").write_text("# Rot-Beweis vor Fix\n", encoding="utf-8")
    _git(repo, "add", "docs/verify-hard/31-roter-lauf.md")
    _git(repo, "commit", "-q", "-m", "feat: Rot-Beweis (#31)")

    eigene = schliess_pruefer.ticket_commits(schliess_pruefer.alle_commits(repo, "HEAD"), 31)
    grund = schliess_pruefer.regel_beweis(repo, "HEAD", 31, eigene, "docs/verify-hard")
    assert grund is not None
    assert grund.regel == "beleg_form"
    assert "Markdown-Belegseite" in grund.text


# --- 2. skripte/thermo_lauf.py: live-bereit sammeln Abwägung --------------------


def _spec_repo_anlegen(tmp_path: Path, spec: int = 992) -> Path:
    repo = _init_repo(tmp_path / f"spec_{spec}")
    (repo / ".to-spawn").mkdir()
    (repo / ".to-spawn" / "config.json").write_text(json.dumps({}), encoding="utf-8")
    (repo / "docs" / "agents" / "manifests").mkdir(parents=True)
    manifest_daten = {
        "spec": spec,
        "tickets": {
            "30": {"title": "Normales Bau-Ticket"},
            "31": {"title": "Ticket mit Sonder-Beleg"},
            "32": {"title": "Abnahme durch Nutzer"},
        },
    }
    (repo / "docs" / "agents" / "manifests" / f"spec-{spec}.json").write_text(
        json.dumps(manifest_daten), encoding="utf-8"
    )
    vh = repo / "docs" / "verify-hard"
    vh.mkdir(parents=True)
    (vh / "30_testlauf.txt").write_text("5 passed in 0.2s\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "chore: Basis")
    return repo


def _antwort_schreiben(
    repo: Path, spec: int, abnahme_beleg: str, *, luecken: list[dict[str, Any]] | None = None
) -> None:
    import thermo_lauf

    ordner = thermo_lauf.live_bereit_ordner(repo, spec)
    ordner.mkdir(parents=True, exist_ok=True)
    (ordner / "lauf.json").write_text(
        json.dumps({"spec": spec, "basis": "aaa1111", "kopf": "bbb2222"}), encoding="utf-8"
    )
    antwort = {
        "teil": "live_bereit",
        "fragen": {
            "entscheidungen": {"ok": True, "beleg": "Alle Entscheidungen geprüft."},
            "live_daten": {"ok": True, "aendert_live_daten": False, "beleg": "Keine Live-Daten betroffen."},
            "abnahme_belege": {"ok": True, "beleg": abnahme_beleg},
        },
        "luecken": luecken if luecken is not None else [],
    }
    (ordner / f"teil-{thermo_lauf.LIVE_BEREIT_TEIL}.json").write_text(
        json.dumps(antwort, ensure_ascii=False), encoding="utf-8"
    )


def test_live_bereit_sammeln_waegt_geprueften_offenen_beleg_gegen_vorpruefung_ab(tmp_path: Path) -> None:
    """Vorhandener, nicht-roter Beleg + explizit bestätigendes Lese-Prüfer-Urteil → BEREIT (Exit 0)."""
    import thermo_lauf

    repo = _spec_repo_anlegen(tmp_path, 992)
    # Belegseite ohne pytest-Zeile / ohne ABNAHME-Schlüsselwort → automatische Vorprüfung meldet „offen“.
    (repo / "docs" / "verify-hard" / "31_beleg.md").write_text(
        "# Nachweis #31\n\nAlle Prüfpunkte manuell auf Staging nachgewiesen.\n", encoding="utf-8"
    )
    _antwort_schreiben(
        repo,
        992,
        abnahme_beleg="#30 (30_testlauf.txt, 5 passed) und #31 (31_beleg.md vollständig geprüft, keine Lücken).",
    )

    code = thermo_lauf.live_bereit_sammeln(repo, 992, ohne_github=True)
    assert code == 0
    marker = (repo / "docs" / "agents" / "live_bereit_992.md").read_text(encoding="utf-8")
    assert "Ergebnis: BEREIT" in marker


def test_live_bereit_sammeln_meldet_weiterhin_echt_fehlenden_und_echt_roten_beleg(tmp_path: Path) -> None:
    """Echte Lücken (fehlend oder tatsächlich rot) dürfen nie verschluckt werden."""
    import thermo_lauf

    # Fall A: Beleg fehlt komplett für #31
    repo_fehlend = _spec_repo_anlegen(tmp_path / "fehlend", 992)
    _antwort_schreiben(
        repo_fehlend,
        992,
        abnahme_beleg="#30 (30_testlauf.txt) und #31 angeblich vorhanden.",
    )
    assert thermo_lauf.live_bereit_sammeln(repo_fehlend, 992, ohne_github=True) == 2
    assert "NICHT BEREIT" in (repo_fehlend / "docs" / "agents" / "live_bereit_992.md").read_text(encoding="utf-8")

    # Fall B: Tatsächlich roter Testlauf für #31
    repo_rot = _spec_repo_anlegen(tmp_path / "rot", 992)
    (repo_rot / "docs" / "verify-hard" / "31_testlauf.txt").write_text("2 failed, 3 passed in 0.2s\n", encoding="utf-8")
    _antwort_schreiben(
        repo_rot,
        992,
        abnahme_beleg="#30 (30_testlauf.txt) und #31 (31_testlauf.txt) gesehen.",
    )
    assert thermo_lauf.live_bereit_sammeln(repo_rot, 992, ohne_github=True) == 2
    assert "NICHT BEREIT" in (repo_rot / "docs" / "agents" / "live_bereit_992.md").read_text(encoding="utf-8")

    # Fall C: Offener Beleg, aber Lese-Prüfer nennt #31 / Datei nicht konkret (pauschale Behauptung)
    repo_pauschal = _spec_repo_anlegen(tmp_path / "pauschal", 992)
    (repo_pauschal / "docs" / "verify-hard" / "31_beleg.md").write_text("# Notiz #31\n", encoding="utf-8")
    _antwort_schreiben(repo_pauschal, 992, abnahme_beleg="Sieht gut aus.")
    assert thermo_lauf.live_bereit_sammeln(repo_pauschal, 992, ohne_github=True) == 2


def test_live_bereit_sammeln_probe9_roter_lauf_neuer_als_testlauf_ist_bereit(tmp_path: Path) -> None:
    """Gesamtkette Probe-Lauf 9: 31-roter-lauf.txt neuer als 31_testlauf.txt → sammeln Exit 0."""
    import thermo_lauf

    repo = _spec_repo_anlegen(tmp_path / "probe9", 992)
    vh = repo / "docs" / "verify-hard"
    gruen = vh / "31_testlauf.txt"
    gruen.write_text("6 passed in 0.3s\n", encoding="utf-8")
    rot = vh / "31-roter-lauf.txt"
    rot.write_text("1 failed, 5 passed in 0.2s\n", encoding="utf-8")
    os.utime(gruen, (1_700_000_000, 1_700_000_000))
    os.utime(rot, (1_700_000_500, 1_700_000_500))
    _antwort_schreiben(
        repo,
        992,
        abnahme_beleg="#30 (30_testlauf.txt) und #31 (31_testlauf.txt grün, 31-roter-lauf.txt Rot-Beweis).",
    )

    assert thermo_lauf.live_bereit_sammeln(repo, 992, ohne_github=True) == 0


# --- 3. to_spawn/rundschau_deck.py: Offenes-/Test-Ticket-Ausnahme ---------------


def test_rundschau_offenes_folie_mit_klickschritten_zaehlt_fuer_ticket_ohne_bild(tmp_path: Path) -> None:
    """Offenes-Folie (data-art='offenes') mit Klick-Schritten deckt Ticket ohne zeigbaren Zustand (#31) ab."""
    bild = tmp_path / "b.png"
    bild.write_bytes(_png())
    texte = {
        "titel": "Spec 23",
        "teil1": [{"titel": "Neu", "kern": "Alles läuft sauber.", "bild": str(bild)}],
        "teil2": [
            {
                "titel": "Ticket #10 — Ansicht",
                "kern": "Neue Ansicht auf Staging.",
                "bild": str(bild),
                "ticket": "10",
                "klickschritte": ["Ansicht öffnen", "Zustand prüfen"],
            },
            {
                "titel": "Offenes & #31 ohne zeigbaren Zustand",
                "kern": "Ticket #31 hat keinen sichtbaren Bildschirmzustand.",
                "art": "offenes",
                "klickschritte": ["Belegseite #31 prüfen", "CLI-Ausgabe kontrollieren"],
            },
        ],
    }
    deck = rd.erzeuge(texte, [])
    assert rd.pruefe(deck, [], tickets=["10", "31"]) == []


def test_rundschau_test_ticket_und_bildlos_folie_mit_klickschritten_ohne_bild(tmp_path: Path) -> None:
    """Reine Test-Tickets (#21) mit ausdrücklich markierter Teil-2-Folie + Klick-Schritten bestehen ohne Bild."""
    bild = tmp_path / "b.png"
    bild.write_bytes(_png())
    for art in ("test", "test-ticket", "bildlos"):
        texte = {
            "titel": "Spec 23",
            "teil1": [{"titel": "Neu", "kern": "Alles läuft sauber.", "bild": str(bild)}],
            "teil2": [
                {
                    "titel": "Ticket #10 — Ansicht",
                    "kern": "Neue Ansicht auf Staging.",
                    "bild": str(bild),
                    "ticket": "10",
                    "klickschritte": ["Ansicht öffnen", "Zustand prüfen"],
                },
                {
                    "titel": "Ticket #21 — Reine Test-Absicherung",
                    "kern": "Nur automatisierte Tests ohne UI.",
                    "art": art,
                    "ticket": "21",
                    "klickschritte": ["Testlauf #21 öffnen", "Grüne Zusammenfassung prüfen"],
                },
                {"titel": "Offenes", "kern": "Nichts offen.", "art": "offenes"},
            ],
        }
        deck = rd.erzeuge(texte, [])
        assert rd.pruefe(deck, [], tickets=["10", "21"]) == [], f"gescheitert für art={art}"


def test_rundschau_bild_pflicht_bleibt_scharf_fuer_normale_folien_und_ohne_klickschritte(tmp_path: Path) -> None:
    """Normale Inhaltsfolien brauchen weiter ein Bild; Offenes/Test-Folien ohne Klick-Schritte zählen nicht."""
    bild = tmp_path / "b.png"
    bild.write_bytes(_png())

    # 1. Offenes-Folie nennt #31, hat aber KEINE Klick-Schritte → Mangel für #31!
    texte_ohne_klick = {
        "titel": "Spec 23",
        "teil1": [{"titel": "Neu", "kern": "Alles läuft sauber.", "bild": str(bild)}],
        "teil2": [
            {
                "titel": "Ticket #10 — Ansicht",
                "kern": "Ansicht läuft.",
                "bild": str(bild),
                "ticket": "10",
                "klickschritte": ["Ansicht öffnen"],
            },
            {"titel": "Offenes", "kern": "Ticket #31 noch ohne Schritte.", "art": "offenes"},
        ],
    }
    maengel_offen = rd.pruefe(rd.erzeuge(texte_ohne_klick, []), [], tickets=["10", "31"])
    assert any("#31" in m and "Klick-Schritte" in m for m in maengel_offen), maengel_offen
    assert any("#31" in m and "Bild" in m for m in maengel_offen), maengel_offen

    # 2. Test-Ticket-Folie ohne Klick-Schritte → Mangel für #21!
    texte_test_ohne_klick = {
        "titel": "Spec 23",
        "teil1": [{"titel": "Neu", "kern": "Alles läuft sauber.", "bild": str(bild)}],
        "teil2": [
            {
                "titel": "Ticket #21 — Nur Tests",
                "kern": "Keine Klick-Schritte eingetragen.",
                "art": "test",
                "ticket": "21",
            },
            {"titel": "Offenes", "kern": "Nichts.", "art": "offenes"},
        ],
    }
    maengel_test = rd.pruefe(rd.erzeuge(texte_test_ohne_klick, []), [], tickets=["21"])
    assert any("#21" in m and "Klick-Schritte" in m for m in maengel_test), maengel_test

    # 3. Normale Teil-2-Inhaltsfolie ohne Bild → weiterhin ValueError in erzeuge()
    texte_normal_ohne_bild = {
        "titel": "Spec 23",
        "teil1": [{"titel": "Neu", "kern": "Alles läuft sauber.", "bild": str(bild)}],
        "teil2": [
            {
                "titel": "Ticket #10 — Ansicht",
                "kern": "Ohne Bild.",
                "ticket": "10",
                "klickschritte": ["Klick"],
            },
            {"titel": "Offenes", "kern": "Nichts.", "art": "offenes"},
        ],
    }
    with pytest.raises(ValueError, match="Bild"):
        rd.erzeuge(texte_normal_ohne_bild, [])

    # 4. Teil-1-Folie ohne Bild (selbst mit data-art="bildlos") → bleibt unzulässig in pruefe()
    deck_teil1 = rd.erzeuge(
        {
            "titel": "Spec 23",
            "teil1": [{"titel": "Neu", "kern": "Kurz.", "bild": str(bild)}],
            "teil2": [{"titel": "Offenes", "kern": "Nichts.", "art": "offenes"}],
        },
        [],
    )
    a = deck_teil1.index("<h2>Neu</h2>")
    b = deck_teil1.index("<figure>", a)
    c = deck_teil1.index("</figure>", a) + len("</figure>")
    deck_teil1_ohne_bild = (deck_teil1[:b] + deck_teil1[c:]).replace(
        '<section class="folie" data-teil="1" data-label=',
        '<section class="folie" data-teil="1" data-art="bildlos" data-label=',
        1,
    )
    maengel_t1 = rd.pruefe(deck_teil1_ohne_bild, [])
    assert any("Bild" in m for m in maengel_t1), maengel_t1
