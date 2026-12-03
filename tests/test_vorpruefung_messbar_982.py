"""Tests für #982: Vorprüfung in Staging-Schlange messbar machen (M9/M13 DuoPlus-Teil).

Prüft echt:
1. Protokoll-Zeitstempel: ``push_zeit``, ``urteil_zeit``, ``push_zu_urteil_s``, ``weg`` und ``warte_s``
   in ``protokoll.zeile``, ``vorpruefung.vorpruefen``, ``pruef.pruefen`` und CLI ``pruefen``.
2. Mehr-Tages-Auswertung (M9/M13): ``protokoll.auswerten_m9_m13`` und CLI ``pruef-auswertung``
   (Anzahl Läufe, Vorprüfungs-Abweisungen, Dauer Push→Urteil, Tages-Aufschlüsselung, Schwellen,
   Filter ``--tage`` und ``--weg``, ehrliche Bewertung bei fehlenden Messwerten oder gerissenen Schwellen).
3. Staging-Vorprüfung: ``vorpruefung.staging_vorpruefen``, ``staging_schalter.vorpruefung_fuer_staging``
   und ``staging_schalter.schalte_an(..., vorpruefung_basis=...)`` greifen im Staging-Weg und
   schalten niemals Live.
"""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parents[1]
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

CLI = SKILL / "to_spawn.py"


def _git(ordner: Path, *args: str) -> str:
    erg = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=ordner,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return erg.stdout.strip()


def _probe_repo(ordner: Path) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    (ordner / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    (ordner / "rechnen.py").write_text(
        "def addiere(a: int, b: int) -> int:\n    return a + b\n",
        encoding="utf-8",
    )
    (ordner / "tests").mkdir(exist_ok=True)
    (ordner / "tests" / "test_rechnen.py").write_text(
        textwrap.dedent(
            """\
            import pathlib
            import sys

            sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
            from rechnen import addiere


            def test_addiere() -> None:
                assert addiere(2, 3) == 5
            """
        ),
        encoding="utf-8",
    )
    _git(ordner, "init", "-q")
    _git(ordner, "add", "-A")
    _git(ordner, "commit", "-qm", "base")
    _git(ordner, "tag", "base")
    return ordner


def _commit(ordner: Path, datei: str, inhalt: str, nachricht: str) -> str:
    ziel = ordner / datei
    ziel.parent.mkdir(parents=True, exist_ok=True)
    ziel.write_text(inhalt, encoding="utf-8")
    _git(ordner, "add", datei)
    _git(ordner, "commit", "-qm", nachricht)
    return _git(ordner, "rev-parse", "HEAD")


# --- 1. Protokoll-Zeitstempel (Push → Urteil) ------------------------------------------------


def test_protokoll_zeile_berechnet_push_zu_urteil_dauer() -> None:
    """``protokoll.zeile`` hält ``push_zeit``, ``urteil_zeit`` und ``push_zu_urteil_s`` fest."""
    from to_spawn.pruef import protokoll

    zeile = protokoll.zeile(
        basis="aaa",
        ziel="bbb",
        exit_code=0,
        stufen=[],
        werkzeug=[],
        fehler_kurz="",
        gesamt_s=4.2,
        push_zeit="2026-11-28T10:00:00Z",
        urteil_zeit="2026-11-28T10:01:35+00:00",
        weg="staging",
        warte_s=12.5,
    )
    assert zeile["push_zeit"] == "2026-11-28T10:00:00+00:00"
    assert zeile["urteil_zeit"] == "2026-11-28T10:01:35+00:00"
    assert zeile["zeit"] == "2026-11-28T10:01:35+00:00"
    assert zeile["push_zu_urteil_s"] == 95.0
    assert zeile["weg"] == "staging"
    assert zeile["warte_s"] == 12.5


def test_protokoll_zeile_verhindert_negative_push_zu_urteil_dauer() -> None:
    """Liegt ``push_zeit`` nach ``urteil_zeit``, entsteht keine negative Dauer."""
    from to_spawn.pruef import protokoll

    zeile = protokoll.zeile(
        basis="aaa",
        ziel="bbb",
        exit_code=0,
        stufen=[],
        werkzeug=[],
        fehler_kurz="",
        gesamt_s=1.0,
        push_zeit="2026-11-28T10:05:00+00:00",
        urteil_zeit="2026-11-28T10:01:00+00:00",
    )
    assert zeile["push_zeit"] == "2026-11-28T10:05:00+00:00"
    assert zeile["urteil_zeit"] == "2026-11-28T10:01:00+00:00"
    assert "push_zu_urteil_s" not in zeile


def test_vorpruefen_cli_schreibt_push_und_urteil_zeitstempel(tmp_path: Path) -> None:
    """CLI ``pruefen --vorpruefung --push-zeit ... --weg staging`` protokolliert Push→Urteil."""
    from to_spawn.pruef import protokoll

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a: int, b: int) -> int:\n    return a + b + 0\n", "ok")
    push_iso = (datetime.now(UTC) - timedelta(seconds=30)).isoformat(timespec="seconds")

    erg = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "pruefen",
            "base",
            "HEAD",
            "--vorpruefung",
            "--push-zeit",
            push_iso,
            "--weg",
            "staging",
            "--repo",
            str(repo),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert erg.returncode == 0, erg.stderr
    zeile = json.loads(erg.stdout.strip().splitlines()[-1])
    assert zeile["art"] == "vorpruefung"
    assert zeile["weg"] == "staging"
    assert zeile["push_zeit"] == push_iso
    assert "urteil_zeit" in zeile
    assert zeile["push_zu_urteil_s"] >= 25.0

    gelesen = protokoll.lies_alle(repo)
    assert len(gelesen) == 1
    assert gelesen[0]["push_zeit"] == push_iso
    assert gelesen[0]["weg"] == "staging"


# --- 2. Mehr-Tages-Auswertung (M9 / M13) -----------------------------------------------------


def _schreibe_protokoll(repo: Path, zeilen: list[dict[str, object]]) -> Path:
    from to_spawn.pruef import protokoll

    ordner = repo / protokoll.ORDNER
    ordner.mkdir(parents=True, exist_ok=True)
    datei = ordner / protokoll.DATEI
    datei.write_text("\n".join(json.dumps(z, ensure_ascii=False) for z in zeilen) + "\n", encoding="utf-8")
    return datei


def test_auswerten_m9_m13_ueber_mehrere_tage_und_filter(tmp_path: Path) -> None:
    """Mehr-Tages-Auswertung liefert M9/M13-Zahlen, Vorprüfungs-Abweisungen und Tages-Tabelle."""
    from to_spawn.pruef import protokoll

    repo = tmp_path / "repo"
    zeilen = [
        # Tag 1 (2026-11-27): Staging Vorprüfung abgewiesen (Syntax) — 10 s
        protokoll.zeile(
            basis="a",
            ziel="b",
            exit_code=1,
            stufen=[],
            werkzeug=[],
            fehler_kurz="SyntaxError",
            gesamt_s=1.5,
            push_zeit="2026-11-27T08:00:00+00:00",
            urteil_zeit="2026-11-27T08:00:10+00:00",
            weg="staging",
            warte_s=0.0,
        )
        | {"art": "vorpruefung"},
        # Tag 1 (2026-11-27): Staging Vorprüfung grün — 40 s
        protokoll.zeile(
            basis="a",
            ziel="c",
            exit_code=0,
            stufen=[],
            werkzeug=[],
            fehler_kurz="",
            gesamt_s=3.2,
            push_zeit="2026-11-27T09:00:00+00:00",
            urteil_zeit="2026-11-27T09:00:40+00:00",
            weg="staging",
            warte_s=5.0,
        )
        | {"art": "vorpruefung"},
        # Tag 2 (2026-11-28): Staging Vorprüfung grün — 100 s
        protokoll.zeile(
            basis="a",
            ziel="d",
            exit_code=0,
            stufen=[],
            werkzeug=[],
            fehler_kurz="",
            gesamt_s=4.0,
            push_zeit="2026-11-28T11:00:00+00:00",
            urteil_zeit="2026-11-28T11:01:40+00:00",
            weg="staging",
            warte_s=15.0,
        )
        | {"art": "vorpruefung"},
        # Tag 3 (2026-11-29): Lokaler Lauf — 200 s (wird bei weg="staging" ausgeblendet)
        protokoll.zeile(
            basis="a",
            ziel="e",
            exit_code=0,
            stufen=[],
            werkzeug=[],
            fehler_kurz="",
            gesamt_s=8.0,
            push_zeit="2026-11-29T12:00:00+00:00",
            urteil_zeit="2026-11-29T12:03:20+00:00",
            weg="lokal",
        )
        | {"art": "schnell"},
    ]
    _schreibe_protokoll(repo, zeilen)

    alle = protokoll.auswerten_m9_m13(repo)
    assert alle.laeufe_gesamt == 4
    assert alle.vorpruefungen_gesamt == 3
    assert alle.vorpruefung_abgewiesen == 1
    assert alle.vorpruefung_gruen == 2
    assert alle.staging_laeufe == 3
    assert alle.mit_push_zeit == 4
    assert alle.zeitraum_tage == 3
    assert alle.zeitraum_von == "2026-11-27"
    assert alle.zeitraum_bis == "2026-11-29"
    assert alle.push_zu_urteil_median_s == pytest.approx(70.0)
    assert alle.schwellen["m9_ok"] is True
    assert alle.schwellen["m13_ok"] is True
    assert alle.schwellen["belegt"] is True

    nur_staging = protokoll.auswerten_m9_m13(repo, weg="staging")
    assert nur_staging.laeufe_gesamt == 3
    assert nur_staging.zeitraum_tage == 2
    assert nur_staging.push_zu_urteil_max_s == pytest.approx(100.0)

    letzte_zwei = protokoll.auswerten_m9_m13(repo, tage=2, heute=datetime(2026, 11, 29, 15, 0, tzinfo=UTC))
    assert letzte_zwei.zeitraum_von == "2026-11-28"
    assert letzte_zwei.laeufe_gesamt == 2


def test_auswerten_m9_m13_ehrlich_bei_leer_und_gerissenen_schwellen(tmp_path: Path) -> None:
    """Ohne Messwerte oder bei gerissenen Schwellen bleiben ``m9_ok``/``m13_ok`` ehrlich ``False``."""
    from to_spawn.pruef import protokoll

    leer = protokoll.auswerten_m9_m13(tmp_path / "fehlt")
    assert leer.laeufe_gesamt == 0
    assert leer.schwellen["belegt"] is False
    assert leer.schwellen["m9_ok"] is False
    assert leer.schwellen["m13_ok"] is False

    repo = tmp_path / "gerissen"
    _schreibe_protokoll(
        repo,
        [
            protokoll.zeile(
                basis="a",
                ziel="b",
                exit_code=0,
                stufen=[],
                werkzeug=[],
                fehler_kurz="",
                gesamt_s=15.0,
                push_zeit="2026-11-28T10:00:00+00:00",
                urteil_zeit="2026-11-28T10:25:00+00:00",  # 1500 s > M9 (300 s) und > M13 P90 (1213 s)
                weg="staging",
                warte_s=950.0,  # > 900 s
            )
            | {"art": "vorpruefung"},
        ],
    )
    bericht = protokoll.auswerten_m9_m13(repo)
    assert bericht.schwellen["belegt"] is True
    assert bericht.schwellen["m9_ok"] is False
    assert bericht.schwellen["m13_median_ok"] is False
    assert bericht.schwellen["m13_p90_ok"] is False
    assert bericht.schwellen["m13_warte_ok"] is False
    assert bericht.schwellen["m13_ok"] is False


def test_cli_pruef_auswertung_json_und_klartext(tmp_path: Path) -> None:
    """CLI ``to_spawn.py pruef-auswertung`` liefert JSON und Klartext über mehrere Tage."""
    from to_spawn.pruef import protokoll

    repo = tmp_path / "repo"
    _schreibe_protokoll(
        repo,
        [
            protokoll.zeile(
                basis="a",
                ziel="b",
                exit_code=0,
                stufen=[],
                werkzeug=[],
                fehler_kurz="",
                gesamt_s=2.0,
                push_zeit="2026-11-28T10:00:00+00:00",
                urteil_zeit="2026-11-28T10:00:45+00:00",
                weg="staging",
            )
            | {"art": "vorpruefung"},
            protokoll.zeile(
                basis="a",
                ziel="c",
                exit_code=1,
                stufen=[],
                werkzeug=[],
                fehler_kurz="SyntaxError",
                gesamt_s=1.0,
                push_zeit="2026-11-29T10:00:00+00:00",
                urteil_zeit="2026-11-29T10:00:15+00:00",
                weg="staging",
            )
            | {"art": "vorpruefung"},
        ],
    )

    erg_json = subprocess.run(
        [sys.executable, str(CLI), "pruef-auswertung", "--repo", str(repo), "--weg", "staging", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert erg_json.returncode == 0, erg_json.stderr
    daten = json.loads(erg_json.stdout)
    assert daten["laeufe_gesamt"] == 2
    assert daten["vorpruefung_abgewiesen"] == 1
    assert daten["zeitraum_tage"] == 2
    assert daten["schwellen"]["m9_ok"] is True

    erg_text = subprocess.run(
        [sys.executable, str(CLI), "pruef-auswertung", "--repo", str(repo), "--weg", "staging"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert erg_text.returncode == 0, erg_text.stderr
    assert "M9" in erg_text.stdout
    assert "M13" in erg_text.stdout
    assert "2026-11-28" in erg_text.stdout
    assert "2026-11-29" in erg_text.stdout


# --- 3. Staging-Vorprüfung (#106 im Staging-Weg, nie App-Live) -------------------------------


def test_staging_vorpruefung_weist_syntaxfehler_ab_und_protokolliert_staging(tmp_path: Path) -> None:
    """Vorprüfung greift im Staging-Weg, weist Syntaxfehler ab und protokolliert ``weg='staging'``."""
    from to_spawn import staging_schalter
    from to_spawn.pruef import protokoll

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a, b)\n    return a + b\n", "kaputt")
    push_iso = (datetime.now(UTC) - timedelta(seconds=10)).isoformat(timespec="seconds")

    assert staging_schalter.ZIEL == "staging"
    urteil = staging_schalter.vorpruefung_fuer_staging(repo, "base", "HEAD", push_zeit=push_iso)
    assert urteil.zugelassen is False
    assert urteil.exit == 1
    assert urteil.zeile["weg"] == "staging"
    assert urteil.zeile["art"] == "vorpruefung"
    assert urteil.zeile["push_zeit"] == push_iso
    assert urteil.zeile["push_zu_urteil_s"] >= 5.0

    zeilen = protokoll.lies_alle(repo)
    assert len(zeilen) == 1
    assert zeilen[0]["weg"] == "staging"


def test_staging_schalter_blockiert_bei_roter_vorpruefung_und_schaltet_nie_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``schalte_an(..., vorpruefung_basis='base')`` blockiert bei roter Vorprüfung, ohne Schalter zu rufen."""
    from to_spawn import staging_schalter

    repo = _probe_repo(tmp_path / "repo")
    aufruf_log = tmp_path / "aufrufe.txt"
    (repo / "scripts").mkdir(exist_ok=True)
    (repo / "scripts" / "schalter.py").write_text(
        f"from pathlib import Path\nPath({str(aufruf_log)!r}).write_text('gerufen', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _commit(repo, "scripts/schalter.py", (repo / "scripts" / "schalter.py").read_text(encoding="utf-8"), "skript")
    _commit(repo, "rechnen.py", "def addiere(a, b)\n    return a + b\n", "kaputt")

    monkeypatch.setattr(
        staging_schalter,
        "_spec_text",
        lambda _gh, _spec: "## Hauptschalter\n\n- **Name des Hauptschalters:** `demo.an`\n",
    )
    erg = staging_schalter.schalte_an(
        repo,
        "owner/repo",
        999,
        dry_run=False,
        vorpruefung_basis="base",
        push_zeit=(datetime.now(UTC) - timedelta(seconds=5)).isoformat(timespec="seconds"),
    )
    assert erg.erledigt is False
    assert any("Staging-Vorprüfung" in z for z in erg.zeilen)
    assert not aufruf_log.exists()


def test_gate_pool_einlass_reicht_push_zeit_und_staging_weg_durch(tmp_path: Path) -> None:
    """``GatePool.einlass(..., weg='staging', push_zeit=...)`` protokolliert Staging-Schlange messbar."""
    from to_spawn.pruef import protokoll, vorpruefung

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a: int, b: int) -> int:\n    return a + b + 0\n", "sauber")
    push_iso = (datetime.now(UTC) - timedelta(seconds=15)).isoformat(timespec="seconds")

    pool = vorpruefung.GatePool(
        tmp_path / "sperren",
        bremse_faktor=1.34,
        frei_mib_fn=lambda: 8192,
        last_1m_fn=lambda: 1.0,
        bau_sessions_fn=lambda: 0,
    )
    with pool.einlass(repo, "base", "HEAD", push_zeit=push_iso, weg="staging") as einlass:
        assert einlass.zugelassen is True
        assert einlass.vorpruefung.zeile["weg"] == "staging"
        assert einlass.vorpruefung.zeile["push_zeit"] == push_iso
        assert einlass.vorpruefung.zeile["push_zu_urteil_s"] >= 10.0

    zeilen = protokoll.lies_alle(repo)
    assert len(zeilen) == 1
    assert zeilen[0]["weg"] == "staging"


# --- 4. Nachbesserung #982: ehrliches m13_warte_ok, GatePool warte_s, Fahrtenbuch-Schema -----


def test_auswerten_m9_m13_ohne_warte_s_nicht_ok(tmp_path: Path) -> None:
    """Ohne gemessene ``warte_s`` dürfen ``m13_warte_ok``, ``m13_ok`` und Klartext nicht OK melden."""
    from to_spawn.pruef import protokoll

    repo = tmp_path / "ohne_warte"
    _schreibe_protokoll(
        repo,
        [
            protokoll.zeile(
                basis="a",
                ziel="b",
                exit_code=0,
                stufen=[],
                werkzeug=[],
                fehler_kurz="",
                gesamt_s=2.0,
                push_zeit="2026-11-28T10:00:00+00:00",
                urteil_zeit="2026-11-28T10:00:30+00:00",
                weg="staging",
            )
            | {"art": "vorpruefung"},
        ],
    )

    bericht = protokoll.auswerten_m9_m13(repo, weg="staging")
    assert bericht.max_warte_s is None
    assert bericht.schwellen["m9_ok"] is True
    assert bericht.schwellen["m13_median_ok"] is True
    assert bericht.schwellen["m13_p90_ok"] is True
    assert bericht.schwellen["m13_warte_ok"] is False
    assert bericht.schwellen["m13_ok"] is False

    klartext = protokoll.formatiere_auswertung(bericht)
    m13_zeilen = [z for z in klartext.splitlines() if z.lstrip().startswith("M13 (")]
    assert len(m13_zeilen) == 1
    assert "NICHT ERFÜLLT/UNBELEGT" in m13_zeilen[0]
    assert ": OK " not in m13_zeilen[0]


def test_gate_pool_einlass_schreibt_warte_s_ins_protokoll(tmp_path: Path) -> None:
    """``GatePool.einlass()`` protokolliert ``warte_s`` in ``protokoll.jsonl`` für M13."""
    from to_spawn.pruef import protokoll, vorpruefung

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a: int, b: int) -> int:\n    return a + b + 0\n", "sauber")
    push_iso = (datetime.now(UTC) - timedelta(seconds=10)).isoformat(timespec="seconds")

    pool = vorpruefung.GatePool(
        tmp_path / "sperren",
        bremse_faktor=1.34,
        frei_mib_fn=lambda: 8192,
        last_1m_fn=lambda: 1.0,
        bau_sessions_fn=lambda: 0,
    )
    with pool.einlass(repo, "base", "HEAD", push_zeit=push_iso, weg="staging") as einlass:
        assert einlass.zugelassen is True
        assert "warte_s" in einlass.vorpruefung.zeile
        assert einlass.vorpruefung.zeile["warte_s"] == pytest.approx(einlass.warte_s)

    zeilen = protokoll.lies_alle(repo)
    assert len(zeilen) == 1
    assert "warte_s" in zeilen[0]
    assert zeilen[0]["warte_s"] == pytest.approx(einlass.warte_s)

    bericht = protokoll.auswerten_m9_m13(repo, weg="staging")
    assert bericht.max_warte_s is not None
    assert bericht.schwellen["m13_warte_ok"] is True
    assert bericht.schwellen["m13_ok"] is True


def test_pruef_auswertung_verarbeitet_fahrtenbuch_schema(tmp_path: Path) -> None:
    """``pruef-auswertung`` verarbeitet ``fahrtenbuch.jsonl``-Zeilen der Deploy-Schlange korrekt."""
    from to_spawn.pruef import protokoll

    fb = tmp_path / "fahrtenbuch.jsonl"
    zeilen = [
        {
            "zeit": "2026-11-28T08:00:10+00:00",
            "push_zeit": "2026-11-28T08:00:00+00:00",
            "ergebnis": "ticket-vorpruefung-rot",
            "gate_art": "VORPRUEFUNG",
            "weg": "staging",
            "warte_s": 0.0,
        },
        {
            "zeit": "2026-11-28T09:00:40+00:00",
            "push_zeit": "2026-11-28T09:00:00+00:00",
            "ergebnis": "ticket-gruen",
            "gate_art": "VORPRUEFUNG",
            "weg": "staging",
            "warte_s": 4.5,
        },
        {
            "zeit": "2026-11-29T10:01:00+00:00",
            "push_zeit": "2026-11-29T10:00:00+00:00",
            "ergebnis": "ticket-rot",
            "gate_art": "VORPRUEFUNG",
            "weg": "staging",
            "warte_s": 2.0,
        },
        {
            "zeit": "2026-11-29T11:01:30+00:00",
            "push_zeit": "2026-11-29T11:00:00+00:00",
            "ergebnis": "staging",
            "warte_s": 12.0,
        },
    ]
    fb.write_text("\n".join(json.dumps(z, ensure_ascii=False) for z in zeilen) + "\n", encoding="utf-8")

    bericht = protokoll.auswerten_m9_m13(fb, weg="staging")
    assert bericht.laeufe_gesamt == 4
    assert bericht.staging_laeufe == 4
    assert bericht.vorpruefungen_gesamt == 3
    assert bericht.vorpruefung_abgewiesen == 2
    assert bericht.vorpruefung_gruen == 1
    assert bericht.mit_push_zeit == 4
    assert bericht.zeitraum_tage == 2
    assert bericht.max_warte_s == pytest.approx(12.0)
    assert bericht.schwellen["m9_ok"] is True
    assert bericht.schwellen["m13_warte_ok"] is True
    assert bericht.schwellen["m13_ok"] is True
    assert bericht.tage_detail[0].vorpruefungen == 2
    assert bericht.tage_detail[0].vorpruefung_abgewiesen == 1
    assert bericht.tage_detail[1].vorpruefungen == 1
    assert bericht.tage_detail[1].vorpruefung_abgewiesen == 1

    erg = subprocess.run(
        [sys.executable, str(CLI), "pruef-auswertung", "--protokoll", str(fb), "--weg", "staging", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert erg.returncode == 0, erg.stderr
    daten = json.loads(erg.stdout)
    assert daten["laeufe_gesamt"] == 4
    assert daten["staging_laeufe"] == 4
    assert daten["vorpruefungen_gesamt"] == 3
    assert daten["vorpruefung_abgewiesen"] == 2
    assert daten["vorpruefung_gruen"] == 1
    assert daten["schwellen"]["m13_ok"] is True


# --- 5. Commit-Zeit-Rückfall und echtes Fahrtenbuch-Schema (warte_bis_master_s, Weg) ---------


def test_vorpruefen_und_pruefen_fallback_commit_zeit_ohne_push_zeit(tmp_path: Path) -> None:
    """Ohne explizites ``push_zeit`` nutzen ``vorpruefen`` und ``pruefen`` die Commit-Zeit des Ziels."""
    from to_spawn import pruef
    from to_spawn.pruef import protokoll, vorpruefung

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a: int, b: int) -> int:\n    return a + b + 0\n", "sauber")
    erwartete_commit_zeit = protokoll.commit_zeit(repo, "HEAD")
    assert erwartete_commit_zeit is not None

    vor = vorpruefung.vorpruefen(repo, "base", "HEAD")
    assert vor.exit == 0
    assert vor.zeile["push_zeit"] == erwartete_commit_zeit
    assert "urteil_zeit" in vor.zeile
    assert vor.zeile["push_zu_urteil_s"] >= 0.0

    voll = pruef.pruefen(repo, "base", "HEAD")
    assert voll.exit == 0
    assert voll.zeile["push_zeit"] == erwartete_commit_zeit
    assert voll.zeile["push_zu_urteil_s"] >= 0.0

    # Explizite push_zeit hat immer Vorrang vor der Commit-Zeit.
    explizit = (datetime.now(UTC) - timedelta(seconds=120)).isoformat(timespec="seconds")
    mit_explizit = vorpruefung.vorpruefen(repo, "base", "HEAD", push_zeit=explizit)
    assert mit_explizit.zeile["push_zeit"] == explizit
    assert mit_explizit.zeile["push_zu_urteil_s"] >= 115.0


def test_auswerten_m9_m13_fahrtenbuch_warte_bis_master_und_weg_ohne_explizites_weg(tmp_path: Path) -> None:
    """Fahrtenbuch ohne ``weg`` trennt staging/live sauber und zählt nur echte ``push_zeit``/``warte_s``."""
    from to_spawn.pruef import protokoll

    fb = tmp_path / "fahrtenbuch.jsonl"
    zeilen = [
        {
            "zeit": "2026-12-01T10:05:00+00:00",
            "ergebnis": "ticket-gruen",
            "gate_art": "AUSWAHL",
            "gate_s": 120.0,
            "warte_bis_master_s": 150.0,
            "ticket": "ticket/101-demo",
        },
        {
            "zeit": "2026-12-02T11:00:20+00:00",
            "ergebnis": "ticket-gruen",
            "gate_art": "SKIP",
            "gate_s": None,
            "warte_bis_master_s": 20.0,
            "ticket": "ticket/102-doku",
        },
        {
            "zeit": "2026-12-02T11:01:00+00:00",
            "ergebnis": "staging",
            "gate_s": None,
            "staging_rc": 0,
        },
        {
            "zeit": "2026-12-02T12:00:00+00:00",
            "ergebnis": "live",
            "push_zu_urteil_s": 9999.0,
            "warte_s": 9999.0,
        },
        {
            "zeit": "2026-12-03T08:00:10+00:00",
            "push_zeit": "2026-12-03T08:00:00+00:00",
            "ergebnis": "ticket-vorpruefung-rot",
            "gate_art": "VORPRUEFUNG",
            "warte_s": 0.0,
            "ticket": "ticket/103-syntax",
        },
    ]
    fb.write_text("\n".join(json.dumps(z, ensure_ascii=False) for z in zeilen) + "\n", encoding="utf-8")

    staging = protokoll.auswerten_m9_m13(fb, weg="staging")
    assert staging.laeufe_gesamt == 4
    assert staging.staging_laeufe == 4
    assert staging.vorpruefungen_gesamt == 1
    assert staging.vorpruefung_abgewiesen == 1
    assert staging.mit_push_zeit == 1
    assert staging.zeitraum_tage == 3
    assert staging.zeitraum_von == "2026-12-01"
    assert staging.zeitraum_bis == "2026-12-03"
    assert staging.push_zu_urteil_min_s == pytest.approx(10.0)
    assert staging.push_zu_urteil_median_s == pytest.approx(10.0)
    assert staging.push_zu_urteil_max_s == pytest.approx(10.0)
    assert staging.max_warte_s == pytest.approx(0.0)
    assert staging.schwellen["m9_ok"] is True
    assert staging.schwellen["m13_warte_ok"] is True
    assert staging.schwellen["m13_ok"] is True

    erg_live = subprocess.run(
        [sys.executable, str(CLI), "pruef-auswertung", "--protokoll", str(fb), "--weg", "live", "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert erg_live.returncode == 0, erg_live.stderr
    daten_live = json.loads(erg_live.stdout)
    assert daten_live["laeufe_gesamt"] == 1
    assert daten_live["staging_laeufe"] == 0


def test_auswerten_m9_m13_ordner_mit_fahrtenbuch_jsonl(tmp_path: Path) -> None:
    """Ein Schlangen-Ordner mit ``fahrtenbuch.jsonl`` lässt sich direkt auswerten."""
    from to_spawn.pruef import protokoll

    schlange = tmp_path / "deploy-schlange"
    schlange.mkdir()
    (schlange / "fahrtenbuch.jsonl").write_text(
        json.dumps(
            {
                "zeit": "2026-12-03T05:03:08+01:00",
                "push_zeit": "2026-12-03T05:02:23+01:00",
                "ergebnis": "ticket-gruen",
                "gate_art": "AUSWAHL",
                "gate_s": 30.0,
                "warte_s": 15.0,
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    bericht = protokoll.auswerten_m9_m13(schlange, weg="staging")
    assert bericht.laeufe_gesamt == 1
    assert bericht.mit_push_zeit == 1
    assert bericht.push_zu_urteil_median_s == pytest.approx(45.0)
    assert bericht.max_warte_s == pytest.approx(15.0)


# --- 6. Review-Nachbesserung PR #1039: echte Push→Urteil-Zeit, annotierte Tags, zentrale push_zeit ---


def test_auswerten_m9_m13_ignoriert_warte_bis_master_s_ohne_echte_push_zeit(tmp_path: Path) -> None:
    """Alt-Fahrtenbuch mit nur ``warte_bis_master_s``/``gate_s`` bleibt für M9/M13 ehrlich unbelegt."""
    from to_spawn.pruef import protokoll

    fb = tmp_path / "fahrtenbuch.jsonl"
    zeilen = [
        {
            "zeit": "2026-12-01T10:05:00+00:00",
            "ergebnis": "ticket-gruen",
            "gate_art": "AUSWAHL",
            "gate_s": 120.0,
            "warte_bis_master_s": 150.0,
            "ticket": "ticket/201-gruen",
        },
        {
            "zeit": "2026-12-02T11:00:20+00:00",
            "ergebnis": "ticket-gruen",
            "gate_art": "SKIP",
            "gate_s": None,
            "warte_bis_master_s": 19.1,
            "ticket": "ticket/202-doku",
        },
        {
            "zeit": "2026-12-02T12:00:00+00:00",
            "ergebnis": "ticket-rot",
            "gate_art": "AUSWAHL",
            "gate_s": 400.0,
            "ticket": "ticket/203-rot",
        },
    ]
    fb.write_text("\n".join(json.dumps(z, ensure_ascii=False) for z in zeilen) + "\n", encoding="utf-8")

    bericht = protokoll.auswerten_m9_m13(fb, weg="staging")
    assert bericht.laeufe_gesamt == 3
    assert bericht.staging_laeufe == 3
    assert bericht.mit_push_zeit == 0
    assert bericht.push_zu_urteil_min_s is None
    assert bericht.push_zu_urteil_median_s is None
    assert bericht.push_zu_urteil_p90_s is None
    assert bericht.push_zu_urteil_max_s is None
    assert bericht.max_warte_s is None
    assert bericht.schwellen["belegt"] is False
    assert bericht.schwellen["m9_ok"] is False
    assert bericht.schwellen["m13_median_ok"] is False
    assert bericht.schwellen["m13_p90_ok"] is False
    assert bericht.schwellen["m13_warte_ok"] is False
    assert bericht.schwellen["m13_ok"] is False


def test_commit_zeit_loest_annotierten_tag_auf(tmp_path: Path) -> None:
    """``protokoll.commit_zeit`` löst auch annotierte Tags auf die Committer-Zeit auf."""
    from to_spawn.pruef import protokoll, vorpruefung

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a: int, b: int) -> int:\n    return a + b + 0\n", "release")
    _git(repo, "tag", "-a", "v1", "-m", "Annotierter Tag v1")

    kopf_zeit = protokoll.commit_zeit(repo, "HEAD")
    tag_zeit = protokoll.commit_zeit(repo, "v1")
    assert kopf_zeit is not None
    assert tag_zeit == kopf_zeit

    urteil = vorpruefung.vorpruefen(repo, "base", "v1")
    assert urteil.exit == 0
    assert urteil.zeile["push_zeit"] == kopf_zeit
    assert urteil.zeile["push_zu_urteil_s"] >= 0.0


def test_leere_push_zeit_faellt_zentral_auf_commit_zeit_zurueck(tmp_path: Path) -> None:
    """Leere oder Whitespace-``push_zeit`` greift zentral auf ``commit_zeit`` zurück (Python & CLI)."""
    from to_spawn import pruef
    from to_spawn.pruef import protokoll, vorpruefung

    repo = _probe_repo(tmp_path / "repo")
    _commit(repo, "rechnen.py", "def addiere(a: int, b: int) -> int:\n    return a + b + 0\n", "sauber")
    erwartete = protokoll.commit_zeit(repo, "HEAD")
    assert erwartete is not None

    assert protokoll.loese_push_zeit(None, repo, "HEAD") == erwartete
    assert protokoll.loese_push_zeit("", repo, "HEAD") == erwartete
    assert protokoll.loese_push_zeit("   \t\n", repo, "HEAD") == erwartete
    assert protokoll.loese_push_zeit("2026-11-28T10:00:00Z", repo, "HEAD") == "2026-11-28T10:00:00+00:00"
    assert protokoll.loese_push_zeit("kein-zeitstempel", repo, "HEAD") is None

    vor_leer = vorpruefung.vorpruefen(repo, "base", "HEAD", push_zeit="")
    assert vor_leer.exit == 0
    assert vor_leer.zeile["push_zeit"] == erwartete
    assert vor_leer.zeile["push_zu_urteil_s"] >= 0.0

    vor_ws = vorpruefung.vorpruefen(repo, "base", "HEAD", push_zeit="   ")
    assert vor_ws.exit == 0
    assert vor_ws.zeile["push_zeit"] == erwartete
    assert vor_ws.zeile["push_zu_urteil_s"] >= 0.0

    voll_leer = pruef.pruefen(repo, "base", "HEAD", push_zeit="")
    assert voll_leer.exit == 0
    assert voll_leer.zeile["push_zeit"] == erwartete
    assert voll_leer.zeile["push_zu_urteil_s"] >= 0.0

    voll_ws = pruef.pruefen(repo, "base", "HEAD", push_zeit="  ")
    assert voll_ws.exit == 0
    assert voll_ws.zeile["push_zeit"] == erwartete
    assert voll_ws.zeile["push_zu_urteil_s"] >= 0.0

    erg = subprocess.run(
        [
            sys.executable,
            str(CLI),
            "pruefen",
            "base",
            "HEAD",
            "--vorpruefung",
            "--push-zeit",
            "",
            "--weg",
            "staging",
            "--repo",
            str(repo),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert erg.returncode == 0, erg.stderr
    zeile = json.loads(erg.stdout.strip().splitlines()[-1])
    assert zeile["push_zeit"] == erwartete
    assert zeile["push_zu_urteil_s"] >= 0.0
