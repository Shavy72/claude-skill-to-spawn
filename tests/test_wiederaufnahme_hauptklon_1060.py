"""#1060: Wiederaufnahme im Hauptklon, stiller Aufseher beim Warten auf den Menschen, Blick auf Antworten."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from test_anleitung_500 import wache  # noqa: F401 — Fixture
from test_kommentar_weckt_sofort_528 import (  # noqa: F401 — Fixtures
    _getippt,
    _komm,
    _wecker,
    github,
    welt,
)

from to_spawn import gh, spec_lage, ticket_zustand, wiederaufnahme

URSPRUNG = "https://github.com/o/projekt.git"


def _ordner(heim: Path, name: str, *specs: int, ursprung: str = URSPRUNG) -> Path:
    """Git-Ordner unter ``heim`` mit einer Aufseher-Datei je Spec."""
    ordner = heim / name
    sessions = ordner / ".to-spawn" / "sessions"
    sessions.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(ordner)], check=True)
    subprocess.run(["git", "-C", str(ordner), "remote", "add", "origin", ursprung], check=True)
    for spec in specs:
        (sessions / f"wache-{spec}.json").write_text("{}", encoding="utf-8")
    return ordner


class Welt:
    """GitHub-Liste offener Issues und Spec-Lagen; zählt die Abfragen."""

    def __init__(self) -> None:
        self.offen: list[int] | None = []
        self.lagen: dict[int, str] = {}
        self.listen = 0
        self.gefragt: list[int] = []

    def json_lauf(self, args: list[str], *_a: Any, **_k: Any) -> Any:
        assert args[:2] == ["issue", "list"], args
        self.listen += 1
        return None if self.offen is None else [{"number": n} for n in self.offen]

    def lage(self, _repo: Path, spec: int) -> spec_lage.SpecLage:
        self.gefragt.append(spec)
        return spec_lage.SpecLage(self.lagen[spec], "Test")  # type: ignore[arg-type]


@pytest.fixture
def lagen(monkeypatch: pytest.MonkeyPatch) -> Welt:
    z = Welt()
    monkeypatch.setattr(gh, "json_lauf", z.json_lauf)
    monkeypatch.setattr(spec_lage, "lage", z.lage)
    monkeypatch.setattr(ticket_zustand, "lesen", lambda *_a, **_k: {"state": "OPEN", "labels": []})
    return z


def test_hauptklon_nur_arbeit_wird_gestartet(tmp_path: Path, lagen: Welt, caplog: pytest.LogCaptureFixture) -> None:
    haupt = _ordner(tmp_path, "projekt", 10, 11, 12, 13)
    lagen.offen = [10, 11, 12, 13]
    lagen.lagen = {10: "arbeit", 11: "mensch", 12: "zu", 13: "unklar"}
    unlesbar: list[str] = []
    assert wiederaufnahme.offene_specs(tmp_path, unlesbar=unlesbar) == [("10", haupt)]
    assert unlesbar == ["13"]
    assert "#13" in caplog.text


def test_hauptklon_alte_dateien_kosten_nur_eine_abfrage(tmp_path: Path, lagen: Welt) -> None:
    haupt = _ordner(tmp_path, "projekt", 59, 149, 1745, 1800)
    (haupt / ".to-spawn" / "sessions" / "wache-x.json").write_text("{}", encoding="utf-8")
    (haupt / ".to-spawn" / "sessions" / "1801.json").write_text("{}", encoding="utf-8")
    lagen.offen = [1800, 1801]
    lagen.lagen = {1800: "arbeit"}
    assert wiederaufnahme.offene_specs(tmp_path) == [("1800", haupt)]
    assert (lagen.listen, lagen.gefragt) == (1, [1800])


def test_hauptklon_volle_liste_sortiert_nichts_aus(
    tmp_path: Path, lagen: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eine abgeschnittene Liste beweist nicht, dass eine Spec zu ist."""
    monkeypatch.setattr(wiederaufnahme, "LISTE_MAX", 1)
    haupt = _ordner(tmp_path, "projekt", 10)
    lagen.offen = [99]
    lagen.lagen = {10: "arbeit"}
    assert wiederaufnahme.offene_specs(tmp_path) == [("10", haupt)]


def test_hauptklon_github_erst_unlesbar_wird_wiederholt(tmp_path: Path, lagen: Welt) -> None:
    haupt = _ordner(tmp_path, "projekt", 10, 11)
    lagen.offen = None
    lagen.lagen = {10: "arbeit", 11: "mensch"}

    def schlafen(_s: float) -> None:
        assert lagen.listen == 1, "je Runde eine Abfrage, nicht je Spec"
        lagen.offen = [10, 11]

    assert wiederaufnahme.offene_specs(tmp_path, versuche=2, schlafen=schlafen) == [("10", haupt)]


def test_klon_und_hauptklon_nicht_doppelt(tmp_path: Path, lagen: Welt) -> None:
    _ordner(tmp_path, "projekt", 10)
    klon = _ordner(tmp_path, "anders-10", 10, ursprung="git@github.com:o/projekt.git")
    lagen.offen = [10]
    lagen.lagen = {10: "arbeit"}
    assert wiederaufnahme.offene_specs(tmp_path) == [("10", klon)]


def test_eigener_klon_folgt_der_spec_lage(tmp_path: Path, lagen: Welt) -> None:
    """``mensch`` und ``zu`` starten nicht; bei ``unklar`` zählt wie bisher das offene Spec-Issue."""
    klone = {n: _ordner(tmp_path, f"projekt-{n}", n) for n in (10, 11, 12, 13)}
    lagen.lagen = {10: "arbeit", 11: "mensch", 12: "zu", 13: "unklar"}
    unlesbar: list[str] = []
    assert wiederaufnahme.offene_specs(tmp_path, unlesbar=unlesbar) == [("10", klone[10]), ("13", klone[13])]
    assert unlesbar == []


def test_eigener_klon_geschlossen_kostet_keine_lage(tmp_path: Path, lagen: Welt) -> None:
    _ordner(tmp_path, "projekt-10", 10)
    assert wiederaufnahme.offene_specs(tmp_path, lambda _s, _k: False) == []
    assert lagen.gefragt == []


def test_gleiche_nummer_in_anderem_repo_bleibt(tmp_path: Path, lagen: Welt) -> None:
    haupt = _ordner(tmp_path, "projekt", 10)
    klon = _ordner(tmp_path, "zweites-10", 10, ursprung="https://github.com/o/zweites.git")
    lagen.offen = [10]
    lagen.lagen = {10: "arbeit"}
    assert wiederaufnahme.offene_specs(tmp_path) == [("10", haupt), ("10", klon)]


def test_zwei_hauptklone_juengste_datei_gewinnt(tmp_path: Path, lagen: Welt) -> None:
    alt = _ordner(tmp_path, "a", 10)
    neu = _ordner(tmp_path, "b", 10)
    os.utime(alt / ".to-spawn" / "sessions" / "wache-10.json", (1, 1))
    lagen.offen = [10]
    lagen.lagen = {10: "arbeit"}
    assert wiederaufnahme.offene_specs(tmp_path) == [("10", neu)]


@pytest.mark.parametrize("meldung", ["🧪 Deploy-Dienst: auf Staging", "Aufpasser: Fenster neu gestartet"])
def test_automatik_meldung_verdeckt_antwort_nicht(
    welt: dict[str, Path],  # noqa: F811
    github: dict[str, Any],  # noqa: F811
    meldung: str,
) -> None:
    github["kommentare"] = [_komm(1, "Aufseher: bereit"), _komm(2, "passt"), _komm(3, meldung)]
    _wecker(welt).einmal()
    assert len(_getippt(welt)) == 2


def test_automatik_meldung_allein_weckt_nicht(
    welt: dict[str, Path],  # noqa: F811
    github: dict[str, Any],  # noqa: F811
) -> None:
    github["kommentare"] = [_komm(1, "Aufseher: bereit"), _komm(2, "🧪 Deploy-Dienst: auf Staging")]
    _wecker(welt).einmal()
    assert _getippt(welt) == []


def test_prompt_still_beim_warten_auf_den_menschen(wache: Any) -> None:  # noqa: F811
    text = wache.prompt_bauen(900, "o/r", 1800, {})
    takt = next(z for z in text.splitlines() if z.startswith("6. Takt:"))
    assert "ScheduleWakeup 3600" not in text
    assert "kein ScheduleWakeup" in takt
    assert "Aufpasser beendet dich und weckt dich" in takt
    assert "im betroffenen Ticket kommentieren („Aufseher: …“)" in takt
    assert "Beleg nachholen" in takt
    assert "abgelehnt" in takt
