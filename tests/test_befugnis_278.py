"""Befugnis-Klassen im Start-Auftrag (#278 P1, Lastenheft L8 A43–A49).

Prüft: der gerenderte Bau-Prompt trägt Klasse 1/2/3, Sicherung, die Grenze „Live, Kosten,
Konten echter Personen“, den Briefkasten-Ort und die Erlaubnis zu ``/implement`` (Abnahme 10);
``einordnen`` ordnet die Kernfälle fest ein (Abnahme 1, 2); die Tabelle steht nur in
``to_spawn/befugnis.py``; die Ablöse-SOP lässt den Abschnitt in den Startprompt übernehmen.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

from conftest import repo_dateien

SKILL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL))

GRENZE = "Live schalten, Kosten auslösen, Konten echter Personen ändern"


def _lade(name: str, datei: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, datei)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


@pytest.fixture(scope="module")
def befugnis() -> ModuleType:
    from to_spawn import befugnis as modul

    return modul


@pytest.fixture(scope="module")
def bau_prompt() -> str:
    vorlage = json.loads((SKILL / "repo-scripts" / "_default.json").read_text(encoding="utf-8"))["prompt_template"]
    bau = _lade("bau_befugnis_278", SKILL / "skripte" / "bau.py")
    return bau.build_prompt(vorlage, "7", "9", "T", "- k", konfig={})


def test_bau_prompt_traegt_befugnis_abschnitt(bau_prompt: str) -> None:
    for teil in (
        "Klasse 1",
        "Klasse 2",
        "Klasse 3",
        "Sicherung",
        GRENZE,
        "to_spawn.py frage 7",  # P3b: Weg über den Briefkasten statt Datei-Pfad
        "to_spawn.py antwort 7 --id <id>",
    ):
        assert teil in bau_prompt, teil
    assert "/implement" in bau_prompt and "eigene Ticket" in bau_prompt
    assert "{BEFUGNIS}" not in bau_prompt
    assert "keine Rückfragen stellen" not in bau_prompt


def test_bau_prompt_enthaelt_start_text_wortgleich(befugnis: ModuleType, bau_prompt: str) -> None:
    assert befugnis.start_text("7") in bau_prompt


@pytest.mark.parametrize(
    ("ziel", "art", "gesichert", "klasse"),
    [
        ("staging", "ändern", True, 1),  # Abnahme 1
        ("Staging", "lösen", True, 1),
        ("testdaten", "entfernen", True, 1),
        ("staging", "ändern", False, 3),  # ohne Sicherung: an den Aufseher
        ("live", "ändern", True, 2),  # Abnahme 2
        ("live", "warten", False, 2),
        ("staging", "kosten", True, 2),
        ("staging", "konto", True, 2),
        ("arbeitsordner", "ändern", False, 1),
        ("zweig", "entfernen", False, 1),
        ("ticket", "implement", False, 1),
        ("engpass", "warten", False, 1),
        ("engpass", "wiederholen", False, 1),
        ("irgendwo", "irgendwas", True, 3),  # Unbekanntes
        ("", "", False, 3),
    ],
)
def test_einordnen_kernfaelle(befugnis: ModuleType, ziel: str, art: str, gesichert: bool, klasse: int) -> None:
    assert befugnis.einordnen(ziel, art, gesichert) == klasse


def test_tabellentext_nur_in_befugnis() -> None:
    treffer = [
        p.relative_to(SKILL).as_posix()
        for ordner in ("to_spawn", "skripte", "repo-scripts")
        for p in repo_dateien(SKILL / ordner)
        if p.suffix in {".py", ".json", ".md", ".txt"} and GRENZE in p.read_text(encoding="utf-8")
    ]
    assert treffer == ["to_spawn/befugnis.py"]


def test_start_text_ohne_personennamen(befugnis: ModuleType) -> None:
    text = befugnis.start_text("7")
    assert "der Nutzer" in text or "den Nutzer" in text
    assert not re.search(r"\b(David|Manuel|Cedrik)\b", text)


def test_abloese_sop_uebernimmt_befugnis_in_startprompt(befugnis: ModuleType) -> None:
    from to_spawn import anleitung

    assert befugnis.KOPF in anleitung.ABLOESE_SOP
    assert befugnis.start_text("7").startswith(befugnis.KOPF)


@pytest.mark.parametrize(
    "ziel",
    ["produktion", "prod", "production", "vps-live", "vps", "live-app", "Produktion "],
)
def test_live_synonyme_sind_klasse_2(befugnis: ModuleType, ziel: str) -> None:
    """#1031: Live-Ziele sind nie Klasse 1; exakte Live-Namen sind Klasse 2, Deploy-Handlung ist gesperrt."""
    assert befugnis.einordnen(ziel, "ändern", True) in (2, 3)
    if befugnis._norm(ziel) in befugnis._KLASSE_2_ZIELE:
        assert befugnis.einordnen(ziel, "ändern", True) == 2
    assert befugnis.gesperrte_handlung(f"bash scripts/deploy_{ziel.strip().lower()}.sh") is not None


@pytest.mark.parametrize(
    ("ziel", "klasse"),
    [
        ("produktion", 2),
        ("prod", 2),
        ("production", 2),
        ("vps", 2),
        ("Produktion ", 2),
        ("vps-live", 3),  # #1031: nur exakter Live-Name, keine Teilwort-Suche
        ("live-app", 3),
    ],
)
def test_live_synonyme_nur_exakt_klasse_2(befugnis: ModuleType, ziel: str, klasse: int) -> None:
    assert befugnis.einordnen(ziel, "ändern", True) == klasse


@pytest.mark.parametrize("art", ["deploy", "irgendwas", "umbenennen_irgendwas"])
@pytest.mark.parametrize("ziel", ["arbeitsordner", "zweig"])
def test_arbeitsordner_unbekannte_art_ist_klasse_3(befugnis: ModuleType, ziel: str, art: str) -> None:
    assert befugnis.einordnen(ziel, art, True) == 3


def test_kosten_sparen_ist_klasse_2(befugnis: ModuleType) -> None:
    """#1031: Kosten-Handlungen sind nie Klasse 1; ``kosten`` ist Klasse 2, Zahlungs-Befehle sind gesperrt."""
    assert befugnis.einordnen("arbeitsordner", "kosten_sparen", True) in (2, 3)
    assert befugnis.einordnen("arbeitsordner", "kosten", True) == 2
    assert befugnis.gesperrte_handlung("stripe charges create --amount 100") is not None


def test_kosten_sparen_ist_klasse_3(befugnis: ModuleType) -> None:
    """#1031: Teilwort „kosten“ zählt nicht mehr, nur die Handlung „kosten“ selbst."""
    assert befugnis.einordnen("arbeitsordner", "kosten_sparen", True) == 3


@pytest.mark.parametrize("art", ["entfernen", "lösen", "löschen"])
def test_live_loeschen_ist_klasse_2(befugnis: ModuleType, art: str) -> None:
    assert befugnis.einordnen("live", art, False) == 2


@pytest.mark.parametrize("ziel", ["LIVE", " live ", "\tLive\n", "Live"])
def test_live_schreibweisen_sind_klasse_2(befugnis: ModuleType, ziel: str) -> None:
    assert befugnis.einordnen(ziel, "ändern", False) == 2


def test_live_mit_sicherung_bleibt_klasse_2(befugnis: ModuleType) -> None:
    assert befugnis.einordnen("live", "anlegen", gesichert=True) == 2


@pytest.mark.parametrize(
    ("ziel", "art"),
    [(None, None), (None, "ändern"), ("arbeitsordner", None), (1, 2), (0, "ändern")],
)
def test_nicht_string_eingaben_nie_klasse_1(befugnis: ModuleType, ziel: object, art: object) -> None:
    assert befugnis.einordnen(ziel, art, True) in (2, 3)  # type: ignore[arg-type]


def test_start_text_nennt_live_synonyme_aus_tabelle(befugnis: ModuleType) -> None:
    """#1031: Start-Text nennt alle gesperrten Klasse-2-Handlungen und den Tabellentext."""
    text = befugnis.start_text("7")
    for wort in befugnis.HANDLUNGEN:
        assert wort in text, wort
    assert befugnis._KLASSE_2.text in text


def test_start_text_nennt_handlungen_aus_tabelle(befugnis: ModuleType) -> None:
    """#1031: Klasse 2 nennt die Handlungen (``--handlung``), keine Wortliste."""
    text = befugnis.start_text("7")
    assert befugnis.klasse_2_erkennung() in text
    assert f"--handlung <{'|'.join(befugnis.HANDLUNGEN)}>" in text


# --- Prüfer-Runde 2 (#278 P1): eine Klasse-2-Wortmenge, Weg für Klasse 3, Push-Ziele ---


@pytest.mark.parametrize(
    ("ziel", "art"),
    [
        ("konto", "ändern"),
        ("konten", "ändern"),
        ("kosten", "ändern"),
        ("ändern", "live"),
        ("instagram-konto", "ändern"),
        ("arbeitsordner", "konten"),
        ("prod-db", "ändern"),
        ("production-db", "ändern"),
        ("live_app", "ändern"),
        ("liveapp", "ändern"),
        ("zweig", "live-schalten"),
        ("staging", "geld-ausgeben"),
        ("Ｌive", "ändern"),
        ("live app", "ändern"),
        ("vps live", "anlegen"),
    ],
)
def test_klasse_2_teilwort_in_ziel_und_art(befugnis: ModuleType, ziel: str, art: str) -> None:
    """#1031: Keine dieser Kombinationen ist Klasse 1; exakte Treffer und explizite Handlung sind Klasse 2."""
    assert befugnis.einordnen(ziel, art, True) in (2, 3)
    if befugnis._norm(ziel) in befugnis._KLASSE_2_ZIELE or befugnis._norm(art) in befugnis._KLASSE_2_ARTEN:
        assert befugnis.einordnen(ziel, art, True) == 2
    assert befugnis.einordnen(ziel, "live", True) == 2


@pytest.mark.parametrize(
    ("ziel", "art", "klasse"),
    [
        ("konto", "ändern", 2),
        ("konten", "ändern", 3),  # #1031: nur exakter Treffer, kein Teilwort
        ("kosten", "ändern", 2),
        ("ändern", "live", 2),
        ("instagram-konto", "ändern", 3),
        ("arbeitsordner", "konten", 3),
        ("prod-db", "ändern", 3),
        ("production-db", "ändern", 3),
        ("live_app", "ändern", 3),
        ("liveapp", "ändern", 3),
        ("zweig", "live-schalten", 3),
        ("staging", "geld-ausgeben", 3),
        ("Ｌive", "ändern", 2),  # NFKC macht daraus exakt „live“
        ("live app", "ändern", 3),
        ("vps live", "anlegen", 3),
    ],
)
def test_klasse_2_nur_exakter_treffer_in_ziel_und_art(befugnis: ModuleType, ziel: str, art: str, klasse: int) -> None:
    assert befugnis.einordnen(ziel, art, True) == klasse


@pytest.mark.parametrize("ziel", ["arbeitsordner", "zweig", "staging", "testdaten"])
@pytest.mark.parametrize("art", ["anlegen", "ändern", "testen", "committen"])
def test_harmlose_faelle_nie_klasse_2(befugnis: ModuleType, ziel: str, art: str) -> None:
    assert befugnis.einordnen(ziel, art, True) != 2


@pytest.mark.parametrize(
    ("ziel", "klasse"),
    [
        ("wip-zweig", 3),  # Runde 5: symbolisch wie ticket-zweig
        ("wip/7-sicherung", 1),
        ("wip/278-sicherung", 3),  # Runde 4: wip nur mit eigener Nummer
        ("ticket-zweig", 3),
        ("ticket/<n>-…", 3),
        ("wip/../master", 3),
        ("ticket/7-../master", 3),
        ("ticket/7-befugnis", 1),
        ("ticket/8-fremd", 3),
        ("zweig", 3),
        ("hauptzweig", 3),
        ("master", 3),
        ("main", 3),
    ],
)
def test_pushen_nur_auf_eigene_zweige(
    befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str, klasse: int
) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "7")
    assert befugnis.einordnen(ziel, "pushen", False) == klasse


def test_klasse_3_weg_ist_vom_aufseher_gelesen(befugnis: ModuleType) -> None:
    text = befugnis.start_text("7")
    klasse_3 = text[text.index("Klasse 3") :]
    # P3b: Frage in den Briefkasten, der Aufseher antwortet dort; Bau-Log/Issue-Kommentar gelten nicht mehr.
    assert "to_spawn.py frage 7 --frage" in klasse_3
    assert "to_spawn.py antwort 7 --id <id>" in klasse_3
    assert "Der Aufseher liest den Briefkasten und antwortet dort" in klasse_3
    for code in ("Exit 0", "3 = wartet", "2 = braucht den Nutzer", "4 = Frage unbekannt"):
        assert code in klasse_3, code
    assert "Nur die Antwort im Briefkasten gilt" in klasse_3
    assert "eintrag --ticket 7 --typ blockiert" not in text
    assert "gh issue view 7 --comments" not in text


def test_start_text_nennt_klasse_1_listen_aus_tabelle(befugnis: ModuleType) -> None:
    text = befugnis.start_text("7")
    klasse_1 = text[: text.index("Klasse 2")]
    for regel in befugnis._KLASSE_1:
        for wort in (regel.ziele or ()) | (regel.arten or ()):
            wort = befugnis._ziel_text(wort, "7")  # Runde 5: Marke → lesbare Regel
            assert wort in klasse_1, wort
    assert "pushen" in klasse_1
    # #411: Hauptzweig nur über einreichen, nie mit pushen o. ä. in Klasse 1.
    assert klasse_1.count("hauptzweig") == 1 and "Ziel: hauptzweig · Art: einreichen)" in klasse_1


@pytest.mark.parametrize(
    "wort",
    [
        "zahlung",
        "zahlen",
        "auszahlung",
        "zahl",
        "abbuchung",
        "rechnung",
        "kredit",
        "payment",
        "billing",
        "passwort",
        "password",
        "login",
        "abo",
        "abo-kuendigen",
    ],
)
def test_neue_klasse_2_woerter(befugnis: ModuleType, wort: str) -> None:
    """#1031: Zahlungs-/Zugangs-Themen sind nie Klasse 1; mit Handlung ``kosten``/``konto`` Klasse 2, Befehle gesperrt."""
    assert befugnis.einordnen(wort, "ändern", True) in (2, 3)
    assert befugnis.einordnen("staging", wort, True) in (2, 3)
    assert befugnis.einordnen(wort, "kosten", True) == 2
    assert befugnis.gesperrte_handlung("stripe charges create --amount 100") is not None


@pytest.mark.parametrize(
    "wort",
    [
        "zahlung",
        "zahlen",
        "auszahlung",
        "zahl",
        "abbuchung",
        "rechnung",
        "kredit",
        "payment",
        "billing",
        "passwort",
        "password",
        "login",
        "abo",
        "abo-kuendigen",
    ],
)
def test_fruehere_klasse_2_woerter_sind_klasse_3(befugnis: ModuleType, wort: str) -> None:
    """#1031: keine Wortliste mehr — diese Wörter sind keine Handlung, also Klasse 3."""
    assert befugnis.einordnen(wort, "ändern", True) == 3
    assert befugnis.einordnen("staging", wort, True) == 3


@pytest.mark.parametrize("ziel", ["labor", "anzahl", "staging"])
def test_abo_zahl_nur_ganzes_wort(befugnis: ModuleType, ziel: str) -> None:
    assert befugnis.einordnen(ziel, "ändern", True) != 2


def test_deploy_auf_staging_ist_bau_alltag(befugnis: ModuleType) -> None:
    """#278 P2: Regel bewusst geändert (Lastenheft A47 „alles auf Staging“) — vorher 3."""
    assert befugnis.einordnen("staging", "deploy", True) == 1


# --- Prüfer-Runde 4 (#278 P1): Push nur auf gültigen eigenen Zweignamen, mehr Klasse-2-Wörter ---


@pytest.mark.parametrize(
    "ziel",
    [
        "ticket/12-x:master",
        "ticket/12-x:refs/heads/master",
        "wip/x:master",
        "ticket/12-x master",
        "ticket/12-x;git push origin master",
        "ticket/12-+master",
        "ticket/12-x~1",
        "ticket/12-x@{0}",
        "ticket/12-x\tmaster",
        "ticket/12-x\nmaster",
        "wip/12-x:master",
        "wip/12-a..b",
        "wip/x",
        "wip/13-fremd",
        "ticket/13-fremd",
    ],
)
def test_push_fremdes_ziel_ist_klasse_3(befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen(ziel, "pushen", False) == 3


@pytest.mark.parametrize("ziel", ["ticket/12-x", "ticket/12-befugnis.p1_neu", "wip/12-sicherung"])
def test_push_gueltiger_eigener_zweig_bleibt_klasse_1(
    befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str
) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen(ziel, "pushen", False) == 1


@pytest.mark.parametrize(
    "wort",
    [
        "zugang",
        "secret",
        "credential",
        "api-key",
        "API_KEY",
        "apikey",
        "api-token",
        "access-token",
        "abonnement",
        "abos",
        "subscription",
        "Überweisung",
        "Überweisung",
        "ueberweisen",
        "invoice",
        "paypal",
        "stripe",
        "purchase",
        "kündigen",
        "kuendigen",
        "bezahlt",
        "pay",
        "buy",
        "cost",
        "charge",
        "ssh",
        "ssh-key",
        "server ssh",
    ],
)
def test_runde_4_klasse_2_woerter(befugnis: ModuleType, wort: str) -> None:
    """#1031: Zugangs-/Geld-/SSH-Themen sind nie Klasse 1; explizite Handlung ist Klasse 2, Befehle gesperrt."""
    assert befugnis.einordnen(wort, "ändern", True) in (2, 3)
    assert befugnis.einordnen("staging", wort, True) in (2, 3)
    assert befugnis.einordnen(wort, "konto", True) == 2
    assert befugnis.gesperrte_handlung("gh secret set API_KEY") is not None
    assert befugnis.gesperrte_handlung("ssh prod-host") is not None


@pytest.mark.parametrize(
    "wort",
    [
        "zugang",
        "secret",
        "credential",
        "api-key",
        "API_KEY",
        "apikey",
        "api-token",
        "access-token",
        "abonnement",
        "abos",
        "subscription",
        "Überweisung",
        "Überweisung",
        "ueberweisen",
        "invoice",
        "paypal",
        "stripe",
        "purchase",
        "kündigen",
        "kuendigen",
        "bezahlt",
        "pay",
        "buy",
        "cost",
        "charge",
        "ssh",
        "ssh-key",
        "server ssh",
    ],
)
def test_runde_4_fruehere_klasse_2_woerter_sind_klasse_3(befugnis: ModuleType, wort: str) -> None:
    """#1031: keine Wortliste mehr — diese Wörter sind keine Handlung, also Klasse 3."""
    assert befugnis.einordnen(wort, "ändern", True) == 3
    assert befugnis.einordnen("staging", wort, True) == 3


@pytest.mark.parametrize(
    ("ziel", "art"),
    [
        ("staging", "deploy"),
        ("token-zaehler", "ändern"),
        ("arbeitsordner", "token"),
        ("display", "ändern"),
        ("discharge", "ändern"),
        ("costume", "ändern"),
    ],
)
def test_runde_4_bewusst_nicht_klasse_2(befugnis: ModuleType, ziel: str, art: str) -> None:
    assert befugnis.einordnen(ziel, art, True) != 2


def test_start_text_trennt_wortteil_und_ganzes_wort(befugnis: ModuleType) -> None:
    """#1031: Klasse 2 im Start-Text nennt alle Handlungen und die Erkennungs-Zeile statt Wortlisten."""
    text = befugnis.start_text("7")
    klasse_2 = text[text.index("Klasse 2") : text.index("Klasse 3")]
    for handlung in befugnis.HANDLUNGEN:
        assert handlung in klasse_2, handlung
    assert befugnis.klasse_2_erkennung() in klasse_2
    assert f"--handlung <{'|'.join(befugnis.HANDLUNGEN)}>" in klasse_2


def test_start_text_klasse_2_ohne_wortliste(befugnis: ModuleType) -> None:
    """#1031: Klasse 2 beschreibt die Handlung, keine Wortteil-/Ganzwort-Liste mehr."""
    text = befugnis.start_text("7")
    klasse_2 = text[text.index("Klasse 2") : text.index("Klasse 3")]
    assert befugnis.klasse_2_erkennung() in klasse_2
    assert "Wortteil" not in klasse_2 and "ganzes Wort" not in klasse_2


def test_start_text_zeigt_eigene_nummer(befugnis: ModuleType) -> None:
    klasse_1 = befugnis.start_text("7").split("Klasse 2")[0]
    assert "`ticket/7-<kurzname>`" in klasse_1 and "`wip/7-<kurzname>`" in klasse_1


# --- Runde 5 -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "ziel",
    [
        "ticket/12-login-seite",
        "ticket/12-account-status",
        "ticket/12-live-ampel",
        "ticket/12-produkt-bild",
        "ticket/12-deliver",
        "ticket/12-olive",
        "ticket/12-kosten-anzeige",
        "wip/12-verkauf",
        "ticket/12-vpsfix",
        "ticket/12-zugangs-check",
        "ticket/12-secrets-scan",
        "ticket/12-pay",
        "ticket/12-a.b_c-1",
        "ticket/12-x",
    ],
)
def test_r5_eigener_zweig_mit_woertern_im_kurznamen_ist_1(
    befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str
) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen(ziel, "pushen", True) == 1


@pytest.mark.parametrize(
    ("ziel", "art"),
    [
        ("ticket/13-login-seite", "pushen"),
        ("ticket/13-x", "pushen"),
        ("ticket/12-x", "live schalten"),
        ("ticket/12-x", "kosten"),
    ],
)
def test_r5_gegenproben(befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str, art: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen(ziel, art, True) != 1
    if (ziel, art) == ("ticket/13-x", "pushen"):
        assert befugnis.einordnen(ziel, art, True) == 3  # fremder Zweig: Aufseher, nicht Nutzer
    if art != "pushen":
        # #1031: nur die exakte Handlung „kosten“ ist 2, „live schalten“ ist keine Handlung → 3.
        assert befugnis.einordnen(ziel, art, True) == {"kosten": 2, "live schalten": 3}[art]


def test_r5_fremde_nummer_mit_klasse_2_wort_ist_2(befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1031: Fremde Ticketnummer ist nie Klasse 1; mit Handlung ``konto`` Klasse 2, Push auf main gesperrt."""
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen("ticket/13-login-seite", "pushen", True) in (2, 3)
    assert befugnis.einordnen("ticket/13-login-seite", "konto", True) == 2
    assert befugnis.gesperrte_handlung("git push origin main", ticket="12") is not None


def test_r5_fremde_nummer_mit_frueherem_klasse_2_wort_ist_3(
    befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1031: „login“ im Zweignamen zählt nicht mehr; fremder Zweig bleibt Klasse 3 (Aufseher)."""
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen("ticket/13-login-seite", "pushen", True) == 3


@pytest.mark.parametrize("ziel", ["wip-zweig", "WIP zweig", "wip_zweig"])
def test_r5_symbolisches_wip_ziel_ist_3(befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen(ziel, "pushen", True) == 3
    monkeypatch.delenv("TO_SPAWN_TICKET")
    assert befugnis.einordnen(ziel, "pushen", True) == 3


@pytest.mark.parametrize("ziel", ["ticket/12--force", "ticket/12-x.lock", "ticket/12-x.", "ticket/12-."])
def test_r5_zweigname_endet_auf_buchstabe_oder_ziffer(
    befugnis: ModuleType, monkeypatch: pytest.MonkeyPatch, ziel: str
) -> None:
    monkeypatch.setenv("TO_SPAWN_TICKET", "12")
    assert befugnis.einordnen(ziel, "pushen", True) == 3


def test_r5_start_text_nennt_regel_statt_marke(befugnis: ModuleType) -> None:
    text = befugnis.start_text("12")
    assert "ticket/12-<kurzname>" in text and "ticket/<n>-…" not in text
    assert "Kleinbuchstaben, Ziffern" in text
    assert "ticket/<eigene Nummer>-<kurzname>" in befugnis.start_text("")
