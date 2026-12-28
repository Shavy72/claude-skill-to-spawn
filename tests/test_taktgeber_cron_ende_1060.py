"""Taktgeber-Ende (#1060): eigene Cron-Zeile entfernen, aktive Specs auflisten, Lauf bei geschlossener Spec beenden.

Die Crontab ist hier immer eine Attrappe (``CrontabAttrappe``); die echte wird nie angefasst.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from to_spawn import aufpasser, capo, taktgeber, ticket_zustand, waechter_takt  # noqa: E402


class CrontabAttrappe:
    """Crontab im Speicher; ``lese_code``/``schreib_code`` ungleich 0 stellen Fehler nach."""

    def __init__(self, inhalt: str = "", *, lese_code: int = 0, schreib_code: int = 0) -> None:
        self.inhalt = inhalt
        self.lese_code = lese_code
        self.schreib_code = schreib_code
        self.schreib_aufrufe = 0

    def __call__(self, *args: str, eingabe: str | None = None) -> subprocess.CompletedProcess[str]:
        if args == ("-l",):
            text = self.inhalt if self.lese_code == 0 else ""
            return subprocess.CompletedProcess(["crontab", "-l"], self.lese_code, text, "")
        assert args == ("-",) and eingabe is not None
        self.schreib_aufrufe += 1
        if self.schreib_code == 0:
            self.inhalt = eingabe
        return subprocess.CompletedProcess(["crontab", "-"], self.schreib_code, "", "kaputt")


def _zeile(spec: int) -> str:
    return f"*/5 * * * * python3 to_spawn.py taktgeber {spec}  {taktgeber.cron_marke(spec)}"


FREMD_VORN = "# Kopf mit  Leerzeichen  \n\n0 3 * * * /usr/local/bin/backup\t\n"
FREMD_HINTEN = (
    f"{_zeile(1745)}\n"
    f"# {_zeile(174)}\n"
    f"*/5 * * * * python3 to_spawn.py takt 174  {waechter_takt.cron_marke(174)}\n"
    "5 4 * * * echo 'Zeichen \x0c und \u2028 bleiben'\n"
)


@pytest.fixture
def log_ordner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ordner = tmp_path / "taktgeber-logs"
    monkeypatch.setenv("TO_SPAWN_TAKTGEBER_LOG", str(ordner))
    return ordner


def _setze(monkeypatch: pytest.MonkeyPatch, attrappe: Any) -> Any:
    monkeypatch.setattr(aufpasser, "_crontab", attrappe)
    return attrappe


def test_entfernt_nur_die_eigene_zeile_byte_genau(log_ordner: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vorher = f"{FREMD_VORN}{_zeile(174)}\n{FREMD_HINTEN}"
    crontab = _setze(monkeypatch, CrontabAttrappe(vorher))

    assert taktgeber.cron_entfernen(174) is True
    assert crontab.inhalt == FREMD_VORN + FREMD_HINTEN
    sicherungen = list(log_ordner.glob("crontab.vorher.*"))
    assert [s.read_text(encoding="utf-8") for s in sicherungen] == [vorher]

    # Zweiter Aufruf: nichts mehr da, also kein Schreiben
    assert taktgeber.cron_entfernen(174) is False
    assert crontab.schreib_aufrufe == 1


def test_letzte_zeile_hinterlaesst_leere_crontab(log_ordner: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    crontab = _setze(monkeypatch, CrontabAttrappe(_zeile(174) + "\n"))
    assert taktgeber.cron_entfernen(174) is True
    assert crontab.inhalt == ""


def test_zwei_specs_in_derselben_sekunde_behalten_beide_sicherungen(
    log_ordner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(taktgeber.time, "strftime", lambda *_a: "20261228-120000")
    _setze(monkeypatch, CrontabAttrappe(f"{_zeile(174)}\n{_zeile(1745)}\n"))
    assert taktgeber.cron_entfernen(174) is True
    assert taktgeber.cron_entfernen(1745) is True
    assert len(list(log_ordner.glob("crontab.vorher.*"))) == 2


@pytest.mark.parametrize(
    "crontab",
    [
        CrontabAttrappe(f"{_zeile(1745)}\n# {_zeile(174)}\n"),
        CrontabAttrappe(f"{_zeile(174)}\n", lese_code=1),
    ],
    ids=["keine-passende-zeile", "nicht-lesbar"],
)
def test_ohne_treffer_oder_unlesbar_wird_nichts_geschrieben(
    crontab: CrontabAttrappe, log_ordner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setze(monkeypatch, crontab)
    assert taktgeber.cron_entfernen(174) is False
    assert crontab.schreib_aufrufe == 0
    assert not log_ordner.exists()


def test_schreibfehler_meldet_false(log_ordner: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    crontab = _setze(monkeypatch, CrontabAttrappe(_zeile(174) + "\n", schreib_code=1))
    assert taktgeber.cron_entfernen(174) is False
    assert crontab.schreib_aufrufe == 1


def test_ohne_crontab_programm_sauber_false_und_leer(log_ordner: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fehlt(*_args: str, eingabe: str | None = None) -> subprocess.CompletedProcess[str]:
        raise RuntimeError("crontab nicht installiert")

    _setze(monkeypatch, fehlt)
    assert taktgeber.cron_entfernen(174) is False
    assert taktgeber.cron_specs() == []


def test_cron_specs_nur_aktive_taktgeber_zeilen(monkeypatch: pytest.MonkeyPatch) -> None:
    _setze(monkeypatch, CrontabAttrappe(f"{FREMD_VORN}{FREMD_HINTEN}{_zeile(293)}\n{_zeile(293)}\n  # {_zeile(9)}\n"))
    assert taktgeber.cron_specs() == [293, 1745]


def test_eingerichtete_zeile_wird_gefunden_und_entfernt(
    tmp_path: Path, log_ordner: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    crontab = _setze(monkeypatch, CrontabAttrappe("0 3 * * * /usr/local/bin/backup\n"))
    taktgeber.cron_einrichten(293, tmp_path)
    assert taktgeber.cron_specs() == [293]
    assert taktgeber.cron_entfernen(293) is True
    assert crontab.inhalt == "0 3 * * * /usr/local/bin/backup\n"


# --- Lauf bei geschlossener Spec ------------------------------------------------


def _lauf_welt(monkeypatch: pytest.MonkeyPatch, spec_stand: dict[str, Any] | None) -> list[int]:
    """Spec-Stand vorgeben; zurück kommt die Liste der Specs, deren Unter-Tickets gelesen wurden."""
    gelesen: list[int] = []

    def kinder(_gh_repo: str, spec: int) -> None:
        gelesen.append(spec)

    monkeypatch.setattr(ticket_zustand, "lesen", lambda *_a, **_k: spec_stand)
    monkeypatch.setattr(capo, "kinder", kinder)
    return gelesen


@pytest.mark.parametrize("grund", ["COMPLETED", "NOT_PLANNED"])
def test_lauf_endet_sofort_bei_geschlossener_spec(
    grund: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    gelesen = _lauf_welt(monkeypatch, {"state": "CLOSED", "stateReason": grund, "labels": []})
    crontab = _setze(monkeypatch, CrontabAttrappe(_zeile(293) + "\n"))
    monkeypatch.setattr(taktgeber.pc_fenster, "am_pc", lambda: False)

    argumente = taktgeber.argparse.Namespace(
        befehl="taktgeber", spec=293, dry_run=False, repo_dir=str(tmp_path), gh_repo="test-org/beispiel-app"
    )
    with caplog.at_level("INFO", logger="to_spawn.taktgeber"):
        assert taktgeber.cli_lauf(argumente) == 0
    assert gelesen == []
    zeilen = caplog.messages
    assert len(zeilen) == 1 and "#293" in zeilen[0] and "geschlossen" in zeilen[0]
    # Die Cron-Zeile räumt der Aufpasser weg, nie der Taktgeber selbst.
    assert crontab.schreib_aufrufe == 0


@pytest.mark.parametrize(
    "stand",
    [None, {"state": "OPEN", "labels": []}, {"state": "OPEN", "labels": [{"name": "staging:fertig"}]}],
    ids=["nicht-lesbar", "offen", "nur-staging-fertig"],
)
def test_lauf_arbeitet_weiter_wenn_spec_nicht_belegt_zu(
    stand: dict[str, Any] | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gelesen = _lauf_welt(monkeypatch, stand)
    erg = taktgeber.lauf(tmp_path, 293, "test-org/beispiel-app", konfig={})
    assert gelesen == [293]
    assert erg.ok is False and "nicht lesbar" in erg.fehler
