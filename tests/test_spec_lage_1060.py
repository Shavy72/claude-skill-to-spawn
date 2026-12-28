"""Spec-Lage: braucht die Spec eine Maschine, nur noch den Menschen oder nichts mehr? (#1060)

Attrappe ist nur der ``gh``-Aufruf; Manifest und Briefkasten sind echte Dateien in ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from to_spawn import briefkasten, capo, gh, spec_lage

SPEC = 100
DIENST = "Deploy-Dienst:"
SCHLANGE = "Deploy-Schlange:"
BEREIT = "Aufseher: Teilabnahme bereit: https://staging.example + Klickweg"
ABGELEHNT = f"🚫 {SCHLANGE} `ticket/1-x` (abc) vom Prüfer abgelehnt"


class GitHub:
    """Antwortet auf ``gh api`` je Issue; ``stumm`` = Pfade mit Fehler."""

    def __init__(self) -> None:
        self.issues: dict[int, dict[str, Any]] = {}
        self.kinder: list[int] = []
        self.kommentare: dict[int, list[dict[str, Any]]] = {}
        self.blocker: dict[int, list[int]] = {}
        self.staging_minute: dict[int, int] = {}
        self.stumm: set[str] = set()

    def issue(self, n: int, *labels: str, state: str = "open") -> None:
        self.issues[n] = {"number": n, "state": state, "labels": [{"name": x} for x in labels]}

    def ticket(self, n: int, *labels: str, state: str = "open") -> None:
        self.issue(n, *labels, state=state)
        self.kinder.append(n)

    def kommentar(self, n: int, minute: int, text: str) -> None:
        self.kommentare.setdefault(n, []).append(
            {"body": text, "created_at": f"2030-01-01T10:{minute:02}:00Z", "author_association": "OWNER"}
        )

    def json_lauf(self, args: list[str], cwd: Path | None = None, timeout: float | None = None) -> Any:
        pfad = args[1].split("?")[0].removeprefix("repos/o/r/issues/")
        if pfad in self.stumm:
            return None
        nummer, _, teil = pfad.partition("/")
        if teil == "sub_issues":
            return [self.issues[k] for k in self.kinder]
        if teil == "comments":
            return [self.kommentare.get(int(nummer), [])]
        if teil == "events":
            zeit = f"2030-01-01T10:{self.staging_minute.get(int(nummer), 0):02}:00Z"
            return [[{"event": "labeled", "label": {"name": "staging:fertig"}, "created_at": zeit}]]
        if teil == "dependencies/blocked_by":
            return [self.issues[k] for k in self.blocker.get(int(nummer), [])]
        return self.issues.get(int(nummer))


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    g = GitHub()
    g.issue(SPEC)
    monkeypatch.setattr(gh, "json_lauf", g.json_lauf)
    monkeypatch.setattr(gh, "repo_aus_origin", lambda *_a, **_k: "o/r")
    return g


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _manifest(tmp_path)
    return tmp_path


def _manifest(repo: Path, *tickets: int) -> None:
    datei = repo / "docs" / "agents" / "manifests" / f"spec-{SPEC}.json"
    datei.parent.mkdir(parents=True, exist_ok=True)
    datei.write_text(json.dumps({"tickets": {str(t): {} for t in tickets}}), encoding="utf-8")


def _frage(repo: Path, n: int, klasse: int = 2, antwort: dict[str, Any] | None = None) -> None:
    datei = repo / briefkasten.datei_relativ(n)
    datei.parent.mkdir(parents=True, exist_ok=True)
    frage = {"id": "f1", "klasse": klasse, "frage": "Welche Farbe?", "ts": "2030-01-01T09:00:00+00:00"}
    datei.write_text(json.dumps({"fragen": [{**frage, "antwort": antwort}]}), encoding="utf-8")


def _zustand(repo: Path) -> str:
    ergebnis = spec_lage.lage(repo, SPEC)
    assert ergebnis.grund
    return ergebnis.zustand


def test_spec_zu(repo: Path, github: GitHub) -> None:
    github.issue(SPEC, state="closed")
    github.ticket(1)
    assert _zustand(repo) == "zu"


def test_normales_ticket_ist_arbeit(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "ready-for-agent")
    assert _zustand(repo) == "arbeit"


def test_ticket_nur_im_manifest_zaehlt(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.issue(7)
    _manifest(repo, 7)
    assert _zustand(repo) == "arbeit"


def test_alle_tickets_zu_spec_offen_ist_arbeit(repo: Path, github: GitHub) -> None:
    github.ticket(1, state="closed")
    assert _zustand(repo) == "arbeit"


def test_checkpoint_und_staging_erst_nach_der_frage_mensch(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "staging:fertig")
    github.ticket(3, state="closed")
    ergebnis = spec_lage.lage(repo, SPEC)
    assert (ergebnis.zustand, "noch nicht vorbereitet" in ergebnis.grund) == ("arbeit", True)
    github.kommentar(1, 1, BEREIT)
    assert _zustand(repo) == "mensch"


@pytest.mark.parametrize("ort", [1, SPEC])
@pytest.mark.parametrize("frage", [BEREIT, "Aufseher: braucht den Nutzer: Schalter setzen?"])
def test_eine_frage_reicht_fuer_alle_staging_tickets(repo: Path, github: GitHub, ort: int, frage: str) -> None:
    """Neue Sammelstände (🧪) anderer Specs entwerten die Frage nicht."""
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "staging:fertig")
    github.ticket(3, "staging:fertig")
    github.kommentar(ort, 5, frage)
    github.kommentar(2, 6, f"🧪 {DIENST} Stand abc liegt auf Staging (Gate grün)")
    assert _zustand(repo) == "mensch"


def test_staging_fertig_nach_der_frage_ist_arbeit(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "staging:fertig")
    github.kommentar(1, 5, BEREIT)
    github.staging_minute[2] = 6
    assert _zustand(repo) == "arbeit"


def test_frage_an_geschlossenem_ticket_zaehlt_nicht(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human", state="closed")
    github.ticket(2, "staging:fertig")
    github.kommentar(1, 5, BEREIT)
    assert _zustand(repo) == "arbeit"


@pytest.mark.parametrize("ablehnung", [ABGELEHNT, f"🔴 {SCHLANGE} Gate rot", f"🧩 {SCHLANGE} lässt sich nicht setzen"])
def test_ablehnung_nach_staging_fertig_ist_arbeit(repo: Path, github: GitHub, ablehnung: str) -> None:
    """Der Sammelstand (🧪) nennt das Ticket weiter, obwohl der neue Zweig abgelehnt ist."""
    github.ticket(1, "staging:fertig")
    github.kommentar(1, 1, f"🟢 {SCHLANGE} grün auf master")
    github.kommentar(1, 2, BEREIT)
    github.kommentar(1, 3, ablehnung)
    github.kommentar(1, 4, f"🧭 {DIENST} Wirkungskreis-Nachtrag")
    github.kommentar(1, 5, f"🧪 {DIENST} Stand abc liegt auf Staging (Gate grün)")
    assert _zustand(repo) == "arbeit"


def test_frage_nach_der_ablehnung_hebt_sie_auf(repo: Path, github: GitHub) -> None:
    """Der Aufseher kennt die Ablehnung und fragt trotzdem: Jetzt ist der Mensch dran."""
    github.ticket(1, "staging:fertig")
    github.kommentar(1, 1, ABGELEHNT)
    github.kommentar(1, 2, f"🧪 {DIENST} Stand abc liegt auf Staging (Gate grün)")
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 3, BEREIT)
    assert _zustand(repo) == "mensch"


def test_rotes_gate_des_sammelstands_zaehlt_nicht(repo: Path, github: GitHub) -> None:
    """Der Dienst meldet Rot für den ganzen Stand, nicht für dieses Ticket."""
    github.ticket(1, "staging:fertig")
    github.kommentar(1, 1, f"🟢 {SCHLANGE} grün auf master")
    github.kommentar(1, 2, BEREIT)
    github.kommentar(1, 3, f"🔴 {DIENST} Gate rot")
    assert _zustand(repo) == "mensch"


def test_ablehnung_mit_neuerem_gruen_braucht_neue_frage(repo: Path, github: GitHub) -> None:
    github.ticket(1, "staging:fertig")
    github.kommentar(1, 1, BEREIT)
    github.kommentar(1, 2, ABGELEHNT)
    github.kommentar(1, 3, f"🟢 {SCHLANGE} grün auf master")
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 4, BEREIT)
    assert _zustand(repo) == "mensch"


@pytest.mark.parametrize("ort", [1, SPEC])
def test_abnahme_erteilt_bleibt_arbeit_auch_nach_quittung(repo: Path, github: GitHub, ort: int) -> None:
    """Abgenommen, aber Live oder Abschluss fehlt: Arbeit bis zur nächsten Frage."""
    github.ticket(1, "checkpoint:human")
    github.kommentar(ort, 1, BEREIT)
    github.kommentar(ort, 2, "passt")
    github.kommentar(ort, 3, "Aufseher: übernommen")
    assert _zustand(repo) == "arbeit"
    github.kommentar(ort, 4, "Aufseher: braucht den Nutzer: bitte Schalter setzen")
    assert _zustand(repo) == "mensch"


def test_beantwortete_frage_entwertet_alte_teilabnahme(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.kommentar(1, 1, BEREIT)
    github.kommentar(1, 2, "Aufseher: braucht den Nutzer: Farbe?")
    github.kommentar(1, 3, "blau")
    github.kommentar(1, 4, "Aufseher: läuft")
    assert _zustand(repo) == "arbeit"


def test_live_gemeldet_und_ticket_offen_ist_arbeit(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "staging:fertig")
    github.kommentar(1, 1, BEREIT)
    github.kommentar(2, 2, f"🚀 {DIENST} Stand abc ist live")
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 3, "Aufseher: braucht den Nutzer: Schalter einschalten")
    assert _zustand(repo) == "mensch"


def test_mensch_kommentar_am_spec_issue_ist_arbeit(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.kommentar(1, 1, BEREIT)
    github.kommentar(SPEC, 2, "Bitte den Knopf größer machen")
    assert _zustand(repo) == "arbeit"
    github.kommentar(SPEC, 3, "Aufseher: Folge-Ticket angelegt")
    assert _zustand(repo) == "mensch"


def test_hinter_wartendem_checkpoint_blockiert_ist_mensch(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "ready-for-agent")
    github.ticket(3, "checkpoint:human")
    github.blocker = {2: [1], 3: [2]}
    github.kommentar(1, 1, BEREIT)
    assert _zustand(repo) == "mensch"
    github.issue(50)
    github.blocker[2] = [1, 50]
    assert _zustand(repo) == "arbeit"


def test_blocker_nur_im_kreis_ist_arbeit(repo: Path, github: GitHub) -> None:
    github.ticket(1)
    github.ticket(2)
    github.blocker = {1: [2], 2: [1]}
    assert _zustand(repo) == "arbeit"


@pytest.mark.parametrize("label", ["ready-for-human", "needs-info"])
def test_menschen_label_ist_mensch(repo: Path, github: GitHub, label: str) -> None:
    github.ticket(1, label)
    assert _zustand(repo) == "mensch"
    github.kommentar(1, 1, "Farbe: blau")
    assert _zustand(repo) == "arbeit"


@pytest.mark.parametrize(
    "text",
    [
        f"🧪 {DIENST} x",
        f"🧭 {DIENST} x",
        f"⚠️ {DIENST} x",
        f"🚫 {SCHLANGE} x",
        f"🟢 {SCHLANGE} x",
        "Bau-Session: x",
        "Aufseher: x",
        "Aufseher: braucht den Nutzer: x",
        "Aufpasser: x",
    ],
)
def test_maschinen_kommentar_weckt_nicht(repo: Path, github: GitHub, text: str) -> None:
    github.ticket(1, "checkpoint:human")
    github.kommentar(1, 1, BEREIT)
    github.kommentar(1, 2, text)
    assert _zustand(repo) == "mensch"
    assert text.startswith((*capo.EIGENE_KOEPFE, capo.SESSION_KOPF))


def test_mensch_kommentar_weckt_bis_zur_eigenen_antwort(repo: Path, github: GitHub) -> None:
    """Der Deploy-Dienst bearbeitet keine Antwort: sein Kommentar verschluckt den des Menschen nicht."""
    github.ticket(1, "checkpoint:human")
    github.kommentar(1, 1, BEREIT)
    github.kommentar(1, 2, "> Aufseher: Teilabnahme bereit\n\nKnopf ist zu klein")
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 3, f"🧭 {DIENST} Nachtrag")
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 4, "Aufseher: übernommen")
    assert _zustand(repo) == "mensch"


def test_offene_frage_erst_nach_weitergabe_mensch(repo: Path, github: GitHub) -> None:
    github.ticket(1)
    _frage(repo, 1)
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 1, "Aufseher: braucht den Nutzer: Briefkasten-Frage `f1`")
    assert _zustand(repo) == "mensch"


def test_offene_klasse_3_frage_braucht_den_aufseher(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.kommentar(1, 1, BEREIT)
    _frage(repo, 1, klasse=3)
    assert _zustand(repo) == "arbeit"


def test_beantwortete_frage_ist_arbeit_bis_zur_neuen_frage(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    github.kommentar(1, 1, "Aufseher: braucht den Nutzer: `f1`")
    _frage(repo, 1, antwort={"wahl": "blau", "von": briefkasten.NUTZER_VON, "ts": "2030-01-01T10:02:00+00:00"})
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 3, "Bau-Session: erledigt")
    assert _zustand(repo) == "arbeit"
    github.kommentar(1, 4, BEREIT)
    assert _zustand(repo) == "mensch"


@pytest.mark.parametrize(
    "stumm",
    [str(SPEC), f"{SPEC}/sub_issues", f"{SPEC}/comments", "1/comments", "2/events", "3/dependencies/blocked_by", "7"],
)
def test_github_unlesbar_ist_unklar(repo: Path, github: GitHub, stumm: str) -> None:
    github.ticket(1, "checkpoint:human")
    github.ticket(2, "staging:fertig")
    github.ticket(3)
    github.blocker = {3: [1]}
    github.issue(7, "checkpoint:human")
    _manifest(repo, 7)
    github.kommentar(7, 1, BEREIT)
    assert _zustand(repo) == "mensch"
    github.stumm = {stumm}
    assert _zustand(repo) == "unklar"


def test_manifest_oder_briefkasten_kaputt_ist_unklar(repo: Path, github: GitHub) -> None:
    github.ticket(1, "checkpoint:human")
    briefe = repo / briefkasten.datei_relativ(1)
    briefe.parent.mkdir(parents=True, exist_ok=True)
    briefe.write_text("{halb", encoding="utf-8")
    assert _zustand(repo) == "unklar"
    briefe.unlink()
    (repo / "docs" / "agents" / "manifests" / f"spec-{SPEC}.json").write_text("{halb", encoding="utf-8")
    assert _zustand(repo) == "unklar"


def test_ohne_repo_slug_unklar(repo: Path, github: GitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gh, "repo_aus_origin", lambda *_a, **_k: "")
    assert _zustand(repo) == "unklar"
