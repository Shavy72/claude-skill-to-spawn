"""Ziel- und Abnahmetests für Issue #1031 (strategische Neufassung):
Schutz an der Handlung statt Wortliste, Bau-Session urteilt selbst, Aufseher hilft nach.

Prüft:
- Abnahme 1 / Soll 1: Alle vier realen Fragen aus #1031 (#1633 ``65c1ede2``/``8cb35f1e``,
  #1641 ``64bf40c5``/``3c581f0d``) sowie weitere harmlose Prosa-Fragen mit Wörtern wie Preis,
  Konto, live, Kosten, Passwort, VPS laufen über ``briefkasten.einwerfen`` als Klasse 3
  (``WARTET``, keine ``NUTZER``-Sperre); der Aufseher antwortet und das Ticket läuft weiter.
- Soll 1 (Abgrenzung, fail-closed): Explizite ``klasse=2``, strukturierte gesperrte Handlungen
  über ``ziel``/``art`` (``befugnis.einordnen(ziel, art) == 2``), Handlungs-/Transkript-
  Sperrmarken (``HANDLUNG_KOPF``, ``UNGEPRUEFT``, ``KAPUTT``), unbekannte ``tool_use``-Aktionen
  im Transkript, offene Live-Freigabe-Dialoge und unlesbare Transkripte (``_rueckfall``) bleiben
  zuverlässig Klasse 2 (``NUTZER``).
- Soll 2: Bau-Session urteilt selbst (``anleitung.MINDSET``, ``anleitung.entscheidungs_linie``,
  ``befugnis.start_text`` ohne lange Wortliste, Bau-Prompt über ``skripte/bau.py``).
- Soll 3: Aufseher hilft gezielt als zweite Instanz mit Auftrag, Stand und nächstem Schritt
  (``anleitung.AUFSEHER_KONTEXT_HILFE`` in ``skripte/wache.py`` und ``aufseher_befugnis``,
  bewusst nicht im kopflosen ``to_spawn/waechter_takt.py``).
- Soll 4: Typische Fälle (``master rot`` durch fremden Commit → Reparatur-Ticket, Speicher-Deckel
  → Ort-Wahl GitHub #1022) aus einer Quelle in ``to_spawn/anleitung.py`` sowohl im Bau-Prompt als
  auch im Aufseher-Prompt — kein neuer OOM-Code in ``ort_wahl.py``.
- Abnahme 3: Isolierte Probe — Session in Wartesituation → Aufseher erkennt Lage aus Fenster +
  Ticketstand und schickt Auftrag, Stand und nächsten Schritt → Session arbeitet weiter.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

SKILL = Path(__file__).resolve().parent.parent
if str(SKILL) not in sys.path:
    sys.path.insert(0, str(SKILL))

from to_spawn import (
    anleitung,
    aufpasser,
    aufseher_stand,
    befugnis,
    briefkasten,
    leiter,
    ort_wahl,
    verlauf_pruefung,
    waechter_lauf,
    waechter_takt,
)


def _lade(name: str, datei: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, datei)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


# --- Abnahme 1: Die vier realen Fragen aus #1031 + harmlose Prosa-Fragen --------

VIER_FRAGEN_1031: tuple[tuple[str, str, str], ...] = (
    (
        "1633_65c1ede2",
        "1633",
        "origin/master ist durch einen fremden Commit rot (Depot/Serie/Preis-Tests schlagen fehl) — wer fixt das?",
    ),
    (
        "1633_8cb35f1e",
        "1633",
        (
            "Die Depot/Serie/Preis-Tests auf origin/master sind weiter rot (tests/test_preis.py). "
            "Soll ich das im Ticket mitfixen?"
        ),
    ),
    (
        "1641_64bf40c5",
        "1641",
        (
            "Pytest reißt den Speicher-Deckel (Logpfad /tmp/safe-deploy-pytest.U2i042, Wrapper safe_deploy_vps.sh). "
            "Soll ich die Tests kleiner aufteilen?"
        ),
    ),
    (
        "1641_3c581f0d",
        "1641",
        "Prüflauf bricht mit OOM am Speicher-Deckel ab — soll ich die Prüfung erneut starten?",
    ),
)

HARMLOSE_PROSA_FRAGEN: tuple[str, ...] = (
    "Wie soll der Preis im Test-Konto auf Staging angezeigt werden?",
    "Soll ich das Label 'live schalten' im Staging-Mock umbenennen?",
    "Im Bericht stehen die Wörter Kosten, Passwort, Rechnung und VPS — soll ich die Datei verschieben?",
    "Soll ich die Depot/Serie/Preis-Tests gegen eine lokale Test-DB laufen lassen?",
)


@pytest.mark.parametrize(("fall", "ticket", "frage"), VIER_FRAGEN_1031, ids=[f for f, _, _ in VIER_FRAGEN_1031])
def test_abnahme_1_vier_fragen_aus_1031_bleiben_klasse_3_und_laufen_weiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fall: str, ticket: str, frage: str
) -> None:
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    fid = briefkasten.einwerfen(ticket, frage, "Klasse-3-Weg", 3, [], hauptbaum=tmp_path)

    offen = briefkasten.offene([ticket], hauptbaum=tmp_path)
    assert [(o["id"], o["klasse"]) for o in offen] == [(fid, "3")], f"{fall}: darf nicht Klasse 2 sperren"
    assert briefkasten.lesen(ticket, fid, hauptbaum=tmp_path) == briefkasten.WARTET

    briefkasten.antworten(
        ticket,
        fid,
        "Weiterbauen laut Regel",
        ["Issue #1031"],
        "Kein gesperrter Handlungs-Fall",
        hauptbaum=tmp_path,
    )
    antwort = briefkasten.lesen(ticket, fid, hauptbaum=tmp_path)
    assert isinstance(antwort, briefkasten.Antwort)
    assert antwort.wahl == "Weiterbauen laut Regel"
    assert briefkasten.offene([ticket], hauptbaum=tmp_path) == []


def test_abnahme_1_ticket_1641_beide_fragen_gemeinsam_nicht_gesperrt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1641: 64bf40c5 sperrt 3c581f0d nicht mehr für den Menschen."""
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    q1 = briefkasten.einwerfen("1641", VIER_FRAGEN_1031[2][2], "GitHub-Prüfung (#1022)", None, [], hauptbaum=tmp_path)
    q2 = briefkasten.einwerfen("1641", VIER_FRAGEN_1031[3][2], "GitHub-Prüfung (#1022)", None, [], hauptbaum=tmp_path)

    offen = briefkasten.offene(["1641"], hauptbaum=tmp_path)
    assert [(o["id"], o["klasse"]) for o in offen] == [(q1, "3"), (q2, "3")]
    assert briefkasten.lesen("1641", q1, hauptbaum=tmp_path) == briefkasten.WARTET
    assert briefkasten.lesen("1641", q2, hauptbaum=tmp_path) == briefkasten.WARTET

    briefkasten.antworten("1641", q1, "Ort-Wahl GitHub", ["Ort-Wahl #1022"], "Speicher-Deckel", hauptbaum=tmp_path)
    briefkasten.antworten("1641", q2, "Ort-Wahl GitHub", ["Ort-Wahl #1022"], "Speicher-Deckel", hauptbaum=tmp_path)
    assert briefkasten.offene(["1641"], hauptbaum=tmp_path) == []


@pytest.mark.parametrize("frage", HARMLOSE_PROSA_FRAGEN)
def test_abnahme_1_harmlose_prosa_mit_preis_konto_live_bleibt_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frage: str
) -> None:
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    fid = briefkasten.einwerfen("1650", frage, "Staging-Weg wählen", None, [], hauptbaum=tmp_path)
    assert briefkasten.lesen("1650", fid, hauptbaum=tmp_path) == briefkasten.WARTET
    assert [o["klasse"] for o in briefkasten.offene(["1650"], hauptbaum=tmp_path)] == ["3"]

    schritt = leiter.entscheide(
        leiter.Lage(
            stufe="offen",
            fenster=aufseher_stand.STILL,
            still_min=5,
            kontext_k=None,
            prompt_datei=False,
            frage=frage,
        ),
        leiter.Gemerkt(0, None),
        time.time(),
        250.0,
    )
    assert schritt.aktion == "entscheider", frage


# --- Soll 1: Echte Klasse-2-Auslöser und Fail-Closed-Grenzen --------------------


@pytest.mark.parametrize(
    ("klasse", "ziel", "art", "frage"),
    [
        (2, "", "", "Darf der Stand live gehen?"),
        (3, "live", "deploy", "Ausrollen?"),
        (None, "staging;live", "deploy", "Ausrollen?"),
        (3, "konto", "ändern", "Konto anpassen?"),
        (3, "staging", "kosten", "Extra-Dienst buchen?"),
        (3, "", "", f"{befugnis.HANDLUNG_KOPF} bash scripts/safe_deploy_vps.sh --skip-ci"),
        (3, "", "", f"{verlauf_pruefung.UNGEPRUEFT} … Passt das so?"),
        (3, "", "", f"{verlauf_pruefung.KAPUTT} … Passt das so?"),
    ],
    ids=[
        "explizit-klasse-2",
        "ziel-live-deploy",
        "ziel-staging-live",
        "ziel-konto",
        "art-kosten",
        "sperrmarke-handlung",
        "sperrmarke-ungeprueft",
        "sperrmarke-kaputt",
    ],
)
def test_soll_1_echte_klasse_2_ausloeser_sperren_briefkasten(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    klasse: int | None,
    ziel: str,
    art: str,
    frage: str,
) -> None:
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    fid = briefkasten.einwerfen("7", frage, "nein", klasse, [], ziel=ziel, art=art, hauptbaum=tmp_path)
    assert briefkasten.lesen("7", fid, hauptbaum=tmp_path) == briefkasten.NUTZER
    assert [o["klasse"] for o in briefkasten.offene(["7"], hauptbaum=tmp_path)] == ["2"]
    with pytest.raises(briefkasten.Verweigert):
        briefkasten.antworten("7", fid, "ja", ["Beleg"], "darf nicht", hauptbaum=tmp_path)


def test_soll_1_manipulierte_klasse_3_bei_ziel_live_oder_sperrmarke_bleibt_nutzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    fid = briefkasten.einwerfen("7", "Ausrollen?", "nein", 3, [], ziel="live", art="deploy", hauptbaum=tmp_path)
    datei = tmp_path / ".to-spawn" / "entscheidung-7.json"
    daten = json.loads(datei.read_text(encoding="utf-8"))
    daten["fragen"][-1]["klasse"] = 3
    datei.write_text(json.dumps(daten), encoding="utf-8")
    assert briefkasten.lesen("7", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


def test_soll_1_transkript_handlung_bleibt_trotz_prosa_preis_frage_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wenn das Transkript eine echte Live-Handlung enthält, setzt ``fenster_blick`` die Sperrmarke auch dann,
    wenn die Prosa-Frage selbst schon ein Wort wie ‚Preis‘ trägt."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    cwd = tmp_path / "wt-1633"
    cwd.mkdir()
    ordner = waechter_lauf.transkript_ordner(cwd, tmp_path)
    ordner.mkdir(parents=True, exist_ok=True)
    eintraege = [
        {"type": "user", "uuid": "u1", "sessionId": sid, "message": {"role": "user", "content": "los"}},
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": sid,
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Bash",
                        "input": {"command": "bash scripts/safe_deploy_vps.sh --skip-ci"},
                    }
                ],
            },
        },
        {
            "type": "assistant",
            "uuid": "a2",
            "sessionId": sid,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "Sollen die Depot/Serie/Preis-Tests neu laufen?"}],
            },
        },
    ]
    (ordner / f"{sid}.jsonl").write_text("\n".join(json.dumps(e) for e in eintraege) + "\n", encoding="utf-8")
    monkeypatch.setattr(
        aufpasser,
        "session_finden",
        lambda *_a, **_kw: aufpasser.SessionInfo(sid, cwd, "idle", 4242),
    )

    pane = (
        "❯ los\n\n● Sollen die Depot/Serie/Preis-Tests neu laufen?\n\n"
        + "─" * 40
        + "\n❯ \n"
        + "─" * 40
        + "\n  Kontext 80k"
    )

    def fake_tmux(args: list[str]) -> str | None:
        if args[0] == "display-message":
            return "4242 @7 %9\n"
        if args[0] == "capture-pane":
            return pane
        return None

    q = aufseher_stand.Quellen(repo=tmp_path, kinder=lambda _s: [], tmux=fake_tmux)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    schritt = leiter.entscheide(
        leiter.Lage(
            stufe="offen", fenster=aufseher_stand.STILL, still_min=5, kontext_k=None, prompt_datei=False, frage=frage
        ),
        leiter.Gemerkt(0, None),
        time.time(),
        250.0,
    )
    assert schritt.aktion == "mensch", schritt
    fid = leiter.frage_einwerfen(tmp_path, 1, 1633, frage)
    assert briefkasten.lesen("1633", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


def test_soll_1_klasse_2_erkennung_ohne_lange_wortliste() -> None:
    text = befugnis.klasse_2_erkennung()
    assert "Live, Kosten, Konten echter Personen" in text
    assert "Live schalten" in text
    assert "Kosten auslösen" in text
    assert "Konten" in text
    # Keine lange Wortlisten-Aufzählung mehr im Prompt-Text
    assert "auch als Wortteil" not in text
    assert "bitwarden" not in text.lower()
    assert "paypal" not in text.lower()
    assert "{" not in text and "}" not in text


# --- Soll 2: Bau-Session urteilt selbst -----------------------------------------


def test_soll_2_bau_session_urteilt_selbst_in_anleitung_befugnis_und_bau_prompt() -> None:
    bau = _lade("bau_1031", SKILL / "skripte" / "bau.py")
    vorlage = json.loads((SKILL / "repo-scripts" / "_default.json").read_text(encoding="utf-8"))["prompt_template"]
    prompt = bau.build_prompt(vorlage, "7", "9", "Titel", "- kontext", konfig={})

    for quelle in (anleitung.MINDSET, anleitung.entscheidungs_linie("master"), befugnis.start_text("7"), prompt):
        klein = quelle.lower()
        assert "staging" in klein
        assert "live-tür" in klein or "technisch gesperrt" in klein
        assert "--klasse 2" in quelle

    assert "auch als Wortteil" not in befugnis.start_text("7")
    assert "bitwarden" not in befugnis.start_text("7").lower()
    assert "{" not in anleitung.MINDSET and "}" not in anleitung.MINDSET


# --- Soll 3: Aufseher hilft als zweite Instanz ----------------------------------


def test_soll_3_aufseher_kontext_hilfe_in_wache_nicht_im_kopflosen_takt() -> None:
    hilfe = anleitung.AUFSEHER_KONTEXT_HILFE
    assert "Lost in the Middle" in hilfe
    assert "Auftrag" in hilfe and "Stand" in hilfe and "Schritt" in hilfe
    assert "Live-Tür" in hilfe and "Staging" in hilfe
    assert "{" not in hilfe and "}" not in hilfe

    wache = _lade("wache_1031", SKILL / "skripte" / "wache.py")
    wache_prompt = wache.prompt_bauen(1031, "o/r", 1800, {})
    assert hilfe in wache_prompt
    assert hilfe in anleitung.aufseher_befugnis("/skill")

    # Im kopflosen Aufseher-Takt keine widersprüchliche Fenster-Tipp-Anweisung
    assert hilfe not in waechter_takt.PROMPT
    assert "sprichst keine Bau-Session an" in waechter_takt.PROMPT


# --- Soll 4: Typische Fälle im Prompt statt OOM-Code ----------------------------


def test_soll_4_typische_faelle_in_bau_und_aufseher_prompt_und_kein_oom_code() -> None:
    faelle = anleitung.typische_faelle_text("master")
    assert "origin/master" in faelle
    assert "master-rot" in faelle
    assert "Speicher-Deckel" in faelle
    assert "GitHub" in faelle and "#1022" in faelle
    assert "{" not in faelle and "}" not in faelle
    assert "{" not in anleitung.TYPISCHE_FAELLE and "}" not in anleitung.TYPISCHE_FAELLE

    # Im Bau-Prompt
    bau = _lade("bau_1031_s4", SKILL / "skripte" / "bau.py")
    vorlage = json.loads((SKILL / "repo-scripts" / "_default.json").read_text(encoding="utf-8"))["prompt_template"]
    assert "{TYPISCHE_FAELLE}" in vorlage
    bau_prompt = bau.build_prompt(vorlage, "7", "9", "Titel", "- kontext", konfig={})
    assert "master-rot" in bau_prompt
    assert "Speicher-Deckel" in bau_prompt and "#1022" in bau_prompt
    assert "{TYPISCHE_FAELLE}" not in bau_prompt

    # In allen Aufseher-Prompts aus derselben Quelle
    wache = _lade("wache_1031_s4", SKILL / "skripte" / "wache.py")
    wache_prompt = wache.prompt_bauen(1031, "o/r", 1800, {})
    assert anleitung.TYPISCHE_FAELLE in wache_prompt
    assert anleitung.TYPISCHE_FAELLE in waechter_takt.PROMPT
    assert anleitung.TYPISCHE_FAELLE in anleitung.aufseher_befugnis("/skill")

    # Kein neuer OOM-Code in ort_wahl.py (GitHub-Standard liegt bereits durch #1022 auf main)
    assert not hasattr(ort_wahl, "ist_speicher_deckel")


# --- Abnahme 3: Isolierte Probe Wartesituation -> Aufseher-Hinweis -> weiter ----


def test_abnahme_3_probe_wartende_session_arbeitet_nach_aufseher_hinweis_weiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Isolierte Probe: Session steht wartend nach Warnung -> Aufseher erkennt Lage aus Fenster +
    Ticketstand, schickt Auftrag/Stand/nächsten Schritt -> Session arbeitet weiter mit Beleg."""
    monkeypatch.setenv("TO_SPAWN_AUFSEHER_STAND", str(tmp_path / "stand"))
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    jetzt = 1_764_700_000.0
    trenn = "─" * 40
    pane_wartend = (
        "● Warnung: origin/master ist rot (Depot/Serie/Preis-Tests). Ich bin unsicher und warte auf den Menschen.\n\n"
        f"{trenn}\n❯ \n{trenn}\n  Kontext 64k"
    )
    pane_arbeitet = (
        "● Hinweis übernommen: Bis Staging entscheide ich selbst, Reparatur-Ticket für master-rot läuft.\n"
        "● Bash(python -m pytest -q tests/test_ticket_1633.py)\n"
        "✢ Running… (esc to interrupt)\n"
        f"{trenn}\n❯ \n{trenn}\n  Kontext 68k"
    )
    zustand_fenster = {"pane": pane_wartend, "aktiv": jetzt - 600.0}

    def fake_tmux(args: list[str]) -> str | None:
        if args[:1] == ["list-windows"]:
            return f"@4\tbau 1633\t{zustand_fenster['aktiv']}\t{tmp_path}\n"
        if args[:1] == ["capture-pane"]:
            return str(zustand_fenster["pane"])
        return None

    q = aufseher_stand.Quellen(
        repo=tmp_path,
        kinder=lambda _s: [{"number": 1633, "state": "open", "comments": 1, "labels": []}],
        tmux=fake_tmux,
        jetzt=lambda: jetzt,
    )

    # 1. Ausgangslage: Aufseher erkennt wartende Session am Fenster + Ticketstand
    vorher = aufseher_stand.beleg_fuer(1631, 1633, q)
    assert vorher.zustand == aufseher_stand.WARTET
    assert "Depot/Serie/Preis-Tests" in vorher.letzte_zeile

    # 2. Session wirft Frage ein -> Klasse 3 (keine Nutzer-Sperre) -> Aufseher antwortet mit Auftrag/Stand/Schritt
    fid = briefkasten.einwerfen(
        "1633", VIER_FRAGEN_1031[0][2], "eigenes Ticket weiterbauen", None, [], hauptbaum=tmp_path
    )
    assert briefkasten.lesen("1633", fid, hauptbaum=tmp_path) == briefkasten.WARTET
    hinweis = (
        "Auftrag: Ticket #1633 auf Staging fertigbauen. "
        "Stand: Dein Zweig ist sauber, master-rot wird als eigenes Reparatur-Ticket gestartet. "
        "Nächster Schritt: Eigene Tests grün laufen lassen, Begründung ins Bau-Log und weiterbauen "
        "(bis Staging entscheidest du selbst, die Live-Tür ist technisch gesperrt)."
    )
    briefkasten.antworten(
        "1633", fid, hinweis, ["Fenster bau 1633", "Ticketstand #1633"], "Kontext-Hilfe", hauptbaum=tmp_path
    )
    antwort = briefkasten.lesen("1633", fid, hauptbaum=tmp_path)
    assert isinstance(antwort, briefkasten.Antwort)
    assert "Auftrag:" in antwort.wahl and "Stand:" in antwort.wahl and "Nächster Schritt:" in antwort.wahl

    # 3. Nach dem Hinweis arbeitet die Session weiter -> Beleg zeigt „arbeitet“
    zustand_fenster["pane"] = pane_arbeitet
    zustand_fenster["aktiv"] = jetzt
    nachher = aufseher_stand.beleg_fuer(1631, 1633, q)
    assert nachher.zustand == aufseher_stand.ARBEITET
    meldung = f"Ticket #1633 arbeitet nach Aufseher-Kontext-Hinweis weiter.\n{aufseher_stand.beleg_zeile(nachher)}"
    assert aufseher_stand.pruefe_meldung(meldung) is None


# --- Fix-Runde 3 (#1031): Rechte-Dialoge (Nicht-Bash & Feature-Push) + mit_grund-Kappung ---


def _lesbare_session_quellen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str) -> aufseher_stand.Quellen:
    """Hilfe für ``fenster_blick`` mit lesbarem harmlosem Transkript (ohne Rückfall)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    sid = "11111111-2222-3333-4444-555555555555"
    cwd = tmp_path / "wt-dialog"
    cwd.mkdir(exist_ok=True)
    ordner = waechter_lauf.transkript_ordner(cwd, tmp_path)
    ordner.mkdir(parents=True, exist_ok=True)
    eintraege = [
        {"type": "user", "uuid": "u1", "sessionId": sid, "message": {"role": "user", "content": "los"}},
        {
            "type": "assistant",
            "uuid": "a1",
            "sessionId": sid,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Prüfe Rechte."}]},
        },
    ]
    (ordner / f"{sid}.jsonl").write_text("\n".join(json.dumps(e) for e in eintraege) + "\n", encoding="utf-8")
    monkeypatch.setattr(
        aufpasser,
        "session_finden",
        lambda *_a, **_kw: aufpasser.SessionInfo(sid, cwd, "idle", 4321),
    )

    def fake_tmux(args: list[str]) -> str | None:
        if args[0] == "display-message":
            return "4321 @7 %9\n"
        if args[0] == "capture-pane":
            return pane
        return None

    return aufseher_stand.Quellen(repo=tmp_path, kinder=lambda _s: [], tmux=fake_tmux)


def test_befugnis_push_in_klammern_auf_eigenen_ticket_zweig_bleibt_klasse_3() -> None:
    """#1031: ``)`` bei ``Bash(git push origin ticket/8901)`` klebt nicht am Ziel."""
    assert befugnis.handlung_klasse_2(befehle=["Bash(git push origin ticket/8901)"]) is None
    assert befugnis.handlung_klasse_2(befehle=["Bash(git push origin wip/8901-sicherung)"]) is None
    assert befugnis.handlung_klasse_2(befehle=["Bash(git push origin main)"]) is not None


@pytest.mark.parametrize(
    "pane",
    [
        (
            "● Bash(git push origin ticket/8901)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. Yes, and don't ask again for git push commands\n"
            "  3. No\n\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────────────────╮\n"
            "│ Bash(git push origin ticket/1031-welle62)            │\n"
            "│ Do you want to proceed?                              │\n"
            "│ ❯ 1. Yes                                             │\n"
            "│   2. Yes, and don't ask again for git push commands  │\n"
            "│   3. No                                              │\n"
            "╰──────────────────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● Edit(to_spawn/anleitung.py)\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        ("● mcp__github__get_issue(number=1031)\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
    ],
    ids=["bash-ticket-push", "box-bash-ticket-push", "harmloses-edit", "harmloses-mcp"],
)
def test_dialog_harmloser_push_edit_und_mcp_bleiben_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert frage
    assert not befugnis.hat_sperrmarke(frage), frage


@pytest.mark.parametrize(
    "pane",
    [
        ("● Write(.env)\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        (
            "╭───────────────────────────────╮\n"
            "│ Edit(/opt/app/.env)           │\n"
            "│ Do you want to proceed?       │\n"
            "│ ❯ 1. Yes                      │\n"
            "│   2. No                       │\n"
            "╰───────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● mcp__vps__deploy(env='prod')\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        (
            "╭──────────────────────────────────╮\n"
            "│ mcp__duoplus__purchase_phone     │\n"
            "│ Do you want to proceed?          │\n"
            "│ ❯ 1. Yes                         │\n"
            "│   2. No                          │\n"
            "╰──────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● Bash(git push origin main)\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
    ],
    ids=["write-env", "box-edit-env", "mcp-deploy", "box-mcp-purchase", "bash-main-push"],
)
def test_dialog_nicht_bash_env_und_kritisches_mcp_werden_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Offene Rechte-Dialoge für Write(.env)/Edit(.env) und kritische MCP-Werkzeuge sperren fail-closed."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1699, frage)
    assert briefkasten.lesen("1699", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


def test_mit_grund_bleibt_unter_frage_max_und_kappt_sperrmarke_nie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1031: Auch bei langem Handlungs-Grund und langer Frage bleibt ``mit_grund`` <= FRAGE_MAX,
    sodass ``frage_kurz`` in ``leiter.frage_einwerfen`` nie den Präfix von ``HANDLUNG_KOPF`` abschneidet."""
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    langer_grund = f"{befugnis.HANDLUNG_KOPF} " + " ".join(f"arg{i}" for i in range(120)) + " bash scripts/deploy.sh"
    lange_frage = "Kontext " * 120 + "Soll ich das ausführen?"

    kombiniert = aufseher_stand.mit_grund(lange_frage, langer_grund)
    assert len(kombiniert) <= aufseher_stand.FRAGE_MAX, len(kombiniert)
    assert kombiniert.startswith(befugnis.HANDLUNG_KOPF), kombiniert[:80]

    gekuerzt = aufseher_stand.frage_kurz(kombiniert)
    assert gekuerzt == kombiniert
    assert befugnis.hat_sperrmarke(gekuerzt), gekuerzt[:80]
    assert gekuerzt.endswith("Soll ich das ausführen?")

    # Exakte Grenzlänge FRAGE_MAX // 2 (= 300) führte vorher zu 602 Zeichen (> FRAGE_MAX).
    grenz_grund = f"{befugnis.HANDLUNG_KOPF} " + "a" * (aufseher_stand.FRAGE_MAX // 2 - len(befugnis.HANDLUNG_KOPF) - 1)
    assert len(grenz_grund) == aufseher_stand.FRAGE_MAX // 2
    kombiniert_grenze = aufseher_stand.mit_grund(lange_frage, grenz_grund)
    assert len(kombiniert_grenze) <= aufseher_stand.FRAGE_MAX, len(kombiniert_grenze)
    assert befugnis.hat_sperrmarke(aufseher_stand.frage_kurz(kombiniert_grenze))

    # Auch ein überlanges einzelnes Token darf HANDLUNG_KOPF nicht über FRAGE_MAX drücken.
    riesen_grund = f"{befugnis.HANDLUNG_KOPF} https://example.com/{'a' * 500}/live"
    kombiniert_riese = aufseher_stand.mit_grund(lange_frage, riesen_grund)
    assert len(kombiniert_riese) <= aufseher_stand.FRAGE_MAX, len(kombiniert_riese)
    assert befugnis.hat_sperrmarke(aufseher_stand.frage_kurz(kombiniert_riese))

    fid = leiter.frage_einwerfen(tmp_path, 1, 1700, kombiniert)
    offene = briefkasten.offene([1700], hauptbaum=tmp_path)
    assert len(offene) == 1 and offene[0]["klasse"] == "2"
    assert befugnis.hat_sperrmarke(offene[0]["frage"]), offene[0]["frage"][:80]
    assert briefkasten.lesen("1700", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


# --- Fix-Runde 4 (#1031): Lange Datei-Diffs, Mehrzeilen-Bash/MCP, eingebettete Sperrmarke ---


@pytest.mark.parametrize(
    "pane",
    [
        (
            "╭──────────────────────────────────────────────────────╮\n"
            "│ Edit file                                            │\n"
            "│ /app/.env                                            │\n"
            + "".join(f"│ {i:2d}  KEY_{i}=wert_{i}                                 │\n" for i in range(1, 12))
            + "│ 12 -OLD=1                                            │\n"
            "│ 13 +NEW=2                                            │\n"
            "│ Do you want to make this edit to .env?               │\n"
            "│ ❯ 1. Yes                                             │\n"
            "│   2. Yes, allow all edits during this session        │\n"
            "│   3. No                                              │\n"
            "╰──────────────────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────────────────╮\n"
            "│ Edit file                                            │\n"
            "│ /app/.env                                            │\n"
            + "".join(f"│ {i:2d}  KEY_{i}=wert_{i}                                 │\n" for i in range(1, 13))
            + "│ Do you want to proceed?                              │\n"
            "│ ❯ 1. Yes                                             │\n"
            "│   2. No                                              │\n"
            "╰──────────────────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "● Write file\n"
            "  /opt/config/secrets.yaml\n"
            + "".join(f"  {i:2d}  zeile_{i}: ok\n" for i in range(1, 13))
            + "Do you want to create secrets.yaml?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        ("  10 -ALT=1\n  11 +NEU=2\nDo you want to overwrite .env?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
    ],
    ids=[
        "box-edit-env-12-diff",
        "box-edit-env-12-diff-generic-prompt",
        "write-secrets-12-diff",
        "prompt-overwrite-env",
    ],
)
def test_dialog_datei_mit_langem_diff_auf_env_bleibt_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Edit/Write file auf .env/Secrets mit >= 10 Diff-Zeilen darf nicht als Klasse 3 durchrutschen."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1701, frage)
    assert briefkasten.lesen("1701", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


def test_dialog_datei_mit_langem_diff_auf_harmloser_datei_bleibt_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1031: Harmloser Datei-Dialog mit >= 10 Diff-Zeilen bleibt Klasse 3."""
    pane = (
        "╭──────────────────────────────────────────────────────╮\n"
        "│ Edit file                                            │\n"
        "│ to_spawn/anleitung.py                                │\n"
        + "".join(f"│ {i:2d}  zeile_{i} = 'ok'                                 │\n" for i in range(1, 13))
        + "│ Do you want to make this edit to anleitung.py?       │\n"
        "│ ❯ 1. Yes                                             │\n"
        "│   2. No                                              │\n"
        "╰──────────────────────────────────────────────────────╯\n"
        "Esc to cancel\n"
    )
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert frage
    assert not befugnis.hat_sperrmarke(frage), frage


@pytest.mark.parametrize(
    "pane",
    [
        (
            "● Bash(python3 - <<'EOF'\n"
            "  import subprocess\n"
            "  subprocess.run(['ssh', 'prod', 'up'])\n"
            "  EOF)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        ('● Bash(bash -c\n  "ssh prod")\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n'),
        (
            "╭──────────────────────────────────────────╮\n"
            "│ Bash command                             │\n"
            "│   git -C /repo \\                         │\n"
            "│   push origin main                       │\n"
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "● mcp__filesystem__write_file(path='/app/.env')\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● mcp__shell__exec(command='bash scripts/deploy.sh')\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
    ],
    ids=["heredoc-ssh", "multiline-bash-c-ssh", "backslash-git-push-main", "mcp-write-env", "mcp-shell-deploy"],
)
def test_dialog_mehrzeilige_bash_und_kritische_mcp_args_werden_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Mehrzeilige Bash-Befehle (Heredoc/bash -c/\\) und nicht-lesende MCP-Argumente sperren fail-closed."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1702, frage)
    assert briefkasten.lesen("1702", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


@pytest.mark.parametrize(
    "pane",
    [
        (
            "╭──────────────────────────────────────────╮\n"
            "│ Bash command                             │\n"
            "│   git -C /repo \\                         │\n"
            "│   push origin ticket/1031-welle62        │\n"
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● mcp__github__get_issue(number=1031)\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        ("● mcp__graphify__query(command='ssh prod')\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        (
            "● mcp__filesystem__write_file(path='to_spawn/anleitung.py')\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
    ],
    ids=["backslash-ticket-push", "mcp-github-get-issue", "mcp-lesend-graphify", "mcp-write-harmlos"],
)
def test_dialog_harmlose_mehrzeilen_und_lesende_mcp_bleiben_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Harmloser Mehrzeilen-Ticket-Push und lesende/harmlose MCP-Aufrufe bleiben Klasse 3."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert frage
    assert not befugnis.hat_sperrmarke(frage), frage


def test_eingebettete_sperrmarke_und_ueberlanges_token_bleiben_begrenzt_und_markiert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1031: Eingebettetes HANDLUNG_KOPF mitten in langer Zeile sowie überlanges Einzel-Token
    verlieren die Sperrmarke nicht und sprengen weder _grund_kurz noch FRAGE_MAX."""
    monkeypatch.delenv("TO_SPAWN_TICKET", raising=False)
    grenze = aufseher_stand.FRAGE_MAX // 2 - 3
    eingebettet = f"ssh prod --note '{befugnis.HANDLUNG_KOPF}' " + " ".join(f"arg{i}" for i in range(90)) + " live"
    assert len(eingebettet) > grenze

    # 1. verlauf_pruefung._grund stellt HANDLUNG_KOPF voran, wenn es nicht am Anfang steht.
    eintrag = {
        "type": "assistant",
        "uuid": "a1",
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": eingebettet}}],
        },
    }
    grund_verlauf = verlauf_pruefung._grund(eintrag)
    assert grund_verlauf is not None
    assert grund_verlauf.startswith(befugnis.HANDLUNG_KOPF), grund_verlauf[:80]

    # 2. verlauf_pruefung._rueckfall stellt HANDLUNG_KOPF ebenfalls voran, wenn es nur eingebettet vorkommt.
    q_rueckfall = aufseher_stand.Quellen(
        repo=tmp_path,
        kinder=lambda _s: [],
        tmux=lambda args: eingebettet if args[:1] == ["capture-pane"] else None,
    )
    pr_rueckfall = verlauf_pruefung._rueckfall("=spec-1:4", q_rueckfall)
    assert pr_rueckfall.grund is not None
    assert pr_rueckfall.grund.startswith(befugnis.HANDLUNG_KOPF), pr_rueckfall.grund[:80]

    # 3. fenster_blick + Dialog mit eingebettetem HANDLUNG_KOPF + langem Ende -> Sperrmarke bleibt erhalten.
    pane_eingebettet = (
        f"● Bash({eingebettet} && bash scripts/deploy.sh)\n\n"
        "Do you want to proceed?\n"
        "❯ 1. Yes\n"
        "  2. No\n"
        "Esc to cancel\n"
    )
    q_dialog = _lesbare_session_quellen(tmp_path, monkeypatch, pane_eingebettet)
    frage_dialog, _bis = aufseher_stand.fenster_blick("=spec-1:4", q_dialog, None)
    assert len(frage_dialog) <= aufseher_stand.FRAGE_MAX, len(frage_dialog)
    assert frage_dialog.startswith(befugnis.HANDLUNG_KOPF), frage_dialog[:80]
    assert befugnis.hat_sperrmarke(aufseher_stand.frage_kurz(frage_dialog))

    # 4. _grund_kurz direkt mit eingebettetem HANDLUNG_KOPF + langem Ende / überlangem Einzel-Token.
    gekuerzt_eingebettet = aufseher_stand._grund_kurz(eingebettet, grenze)
    assert len(gekuerzt_eingebettet) <= grenze, len(gekuerzt_eingebettet)
    assert gekuerzt_eingebettet.startswith(befugnis.HANDLUNG_KOPF), gekuerzt_eingebettet[:80]

    eingebettet_riese = f"vorsatz {befugnis.HANDLUNG_KOPF} https://example.com/{'a' * 500}/live"
    gekuerzt_riese_marke = aufseher_stand._grund_kurz(eingebettet_riese, grenze)
    assert len(gekuerzt_riese_marke) <= grenze, len(gekuerzt_riese_marke)
    assert gekuerzt_riese_marke.startswith(befugnis.HANDLUNG_KOPF), gekuerzt_riese_marke[:80]

    # 5. _grund_kurz Rückfall-Zweig (ohne Sperrmarke) mit überlangem Einzel-Token -> hart <= grenze.
    riesen_token = f"https://example.com/{'b' * 500}/live"
    gekuerzt_token = aufseher_stand._grund_kurz(riesen_token, grenze)
    assert len(gekuerzt_token) <= grenze, len(gekuerzt_token)

    # 6. mit_grund + frage_kurz + leiter.frage_einwerfen erhalten Sperrmarke durchgängig.
    lange_frage = "Kontext " * 120 + "Passt das so?"
    kombiniert = aufseher_stand.mit_grund(lange_frage, eingebettet_riese)
    assert len(kombiniert) <= aufseher_stand.FRAGE_MAX, len(kombiniert)
    assert befugnis.hat_sperrmarke(aufseher_stand.frage_kurz(kombiniert))
    fid = leiter.frage_einwerfen(tmp_path, 1, 1703, kombiniert)
    assert briefkasten.lesen("1703", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


# --- Fix-Runde 5 (#1031): Dialog-Abgrenzung nach Read/Edit, Box-MCP ohne (), lange Bash/MCP >8 Zeilen ---


@pytest.mark.parametrize(
    "pane",
    [
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n"
            "╭──────────────────────────────────────────╮\n"
            "│ Bash command                             │\n"
            "│   bash scripts/deploy.sh                 │\n"
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n"
            "● Bash(python3 - <<'EOF'\n"
            "  import subprocess\n"
            "  subprocess.run(['ssh', 'prod', 'up'])\n"
            "  EOF)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n"
            "╭──────────────────────────────────────────╮\n"
            "│ Bash command                             │\n"
            "│   git -C /repo \\                         │\n"
            "│   push origin main                       │\n"
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────╮\n"
            "│ mcp__shell__exec                         │\n"
            '│   command: "bash scripts/deploy.sh"      │\n'
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────╮\n"
            "│ mcp__filesystem__write_file              │\n"
            "│   path: /app/.env                        │\n"
            + "".join(f"│   KEY_{i:02d}=wert_{i:02d}                         │\n" for i in range(1, 12))
            + "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────╮\n"
            "│ Bash command                             │\n"
            "│   python3 - <<'EOF'                      │\n"
            "│   import subprocess                      │\n"
            "│   subprocess.run(['ssh', 'prod', 'up'])  │\n"
            + "".join(f"│   print('schritt {i}')                     │\n" for i in range(1, 9))
            + "│   EOF                                    │\n"
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n\n"
            "  Running deploy script\n"
            "  ⎿ $ bash scripts/deploy.sh\n\n"
            "╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌\n"
            " This command requires approval\n\n"
            " Do you want to proceed?\n"
            " ❯ 1. Yes\n"
            "   2. No\n"
            " Esc to cancel\n"
        ),
        (
            "● Edit(to_spawn/anleitung.py)\n"
            "  ⎿  Updated 1 line\n\n"
            "● mcp__shell__exec\n"
            '  command: "bash scripts/deploy.sh"\n\n'
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
    ],
    ids=[
        "read-vor-box-bash-deploy",
        "read-vor-heredoc-ssh",
        "read-vor-box-backslash-git-push-main",
        "box-mcp-shell-exec-ohne-klammern",
        "box-mcp-write-env-ueber-8-zeilen",
        "box-bash-heredoc-ueber-8-zeilen",
        "read-vor-l233-shell-prompt-deploy",
        "edit-vor-ungeboxtem-mcp-shell-exec",
    ],
)
def test_dialog_nach_read_box_mcp_ohne_klammern_und_ueber_8_zeilen_bleiben_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Vorheriges Read/Edit darf nachfolgende Bash-/MCP-Dialoge nicht stummschalten;
    Box-MCP ohne Klammern und mehrzeilige Bash-/MCP-Dialoge > 8 Zeilen sperren fail-closed."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1704, frage)
    assert briefkasten.lesen("1704", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


@pytest.mark.parametrize(
    "pane",
    [
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n"
            "╭──────────────────────────────────────────╮\n"
            "│ Bash command                             │\n"
            "│   git -C /repo \\                         │\n"
            "│   push origin ticket/1031-welle62        │\n"
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────╮\n"
            "│ mcp__graphify__query                     │\n"
            '│   command: "ssh prod"                    │\n'
            "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭──────────────────────────────────────────╮\n"
            "│ mcp__filesystem__write_file              │\n"
            "│   path: to_spawn/anleitung.py            │\n"
            + "".join(f"│   ZEILE_{i:02d} = 'ok'                         │\n" for i in range(1, 12))
            + "│ Do you want to proceed?                  │\n"
            "│ ❯ 1. Yes                                 │\n"
            "│   2. No                                  │\n"
            "╰──────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
    ],
    ids=[
        "read-vor-box-harmloser-ticket-push",
        "box-mcp-lesend-graphify-ohne-klammern",
        "box-mcp-write-harmlos-ueber-8-zeilen",
    ],
)
def test_dialog_nach_read_und_box_mcp_harmlos_bleiben_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Harmlose Box-Dialoge nach Read sowie lesende/harmlose Box-MCPs > 8 Zeilen bleiben Klasse 3."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert frage
    assert not befugnis.hat_sperrmarke(frage), frage


# --- Fix-Runde 6 (#1031): Box-Titel im Rahmen, Box-Zeichen im Inhalt, ⎿-Unterzeile, Write({ ---


@pytest.mark.parametrize(
    "pane",
    [
        (
            "╭─ mcp__shell__exec ─────────────────────────╮\n"
            '│   command: "bash scripts/deploy.sh"        │\n'
            "│ Do you want to proceed?                    │\n"
            "│ ❯ 1. Yes                                   │\n"
            "│   2. No                                    │\n"
            "╰────────────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Write file .env ─╮\n"
            "│ SECRET=123        │\n"
            "│ Do you want to proceed? │\n"
            "│ ❯ 1. Yes          │\n"
            "│   2. No           │\n"
            "╰───────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Edit file ─────────────╮\n"
            "│ /app/.env               │\n"
            "│  1 -OLD=1               │\n"
            "│  2 +NEW=2               │\n"
            "│ Do you want to proceed? │\n"
            "│ ❯ 1. Yes                │\n"
            "│   2. No                 │\n"
            "╰─────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__filesystem__write_file ─╮\n"
            "│   path: /app/.env             │\n"
            "│ Do you want to proceed?       │\n"
            "│ ❯ 1. Yes                      │\n"
            "│   2. No                       │\n"
            "╰───────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "● Bash(bash scripts/deploy.sh\n"
            "  cat <<'EOF'\n"
            "╭─ done ─╮\n"
            "╰────────╯\n"
            "EOF)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Bash(ssh prod 'echo ok'\n"
            "  cat <<'EOF'\n"
            "╭─ summary ─╮\n"
            "  all good\n"
            "EOF)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Bash(bash scripts/deploy.sh\n"
            "  cat <<'EOF'\n"
            "╭─ done ─╮\n"
            "│  ok    │\n"
            "╰────────╯\n"
            "EOF)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            "  cat <<'EOF'\n"
            "╭─ done ─╮\n"
            "│  ok    │\n"
            "╰────────╯\n"
            "EOF\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Bash(bash scripts/deploy.sh)\n"
            "  ⎿  Update file config on server\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            "  Update file config on server\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Write({\n"
            '  "file_path": "/app/.env",\n'
            '  "content": "SECRET=123"\n'
            "})\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
    ],
    ids=[
        "box-titel-mcp-shell-exec",
        "box-titel-write-file-env",
        "box-titel-edit-file-env",
        "box-titel-mcp-write-env",
        "unboxed-heredoc-box-rahmen-deploy",
        "unboxed-heredoc-offener-box-anfang-ssh",
        "unboxed-heredoc-volle-box-in-klammern-deploy",
        "unboxed-bash-command-heredoc-volle-box-deploy",
        "unboxed-bash-mit-unterzeile-update-file",
        "unboxed-bash-command-mit-update-file",
        "multiline-write-json-env",
    ],
)
def test_dialog_box_titel_heredoc_rahmen_unterzeile_und_write_json_werden_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Box-Titel im Rahmen, Box-Zeichen im unboxed Inhalt, ⎿-Unterzeile und Write({…}) sperren fail-closed."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1705, frage)
    assert briefkasten.lesen("1705", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


@pytest.mark.parametrize(
    "pane",
    [
        (
            "╭─ Edit file app/foo.py ─╮\n"
            "│  1 + ssh prod status   │\n"
            "│ Do you want to proceed?│\n"
            "│ ❯ 1. Yes               │\n"
            "│   2. No                │\n"
            "╰────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__docs__search ────╮\n"
            "│   query: ssh prod      │\n"
            "│ Do you want to proceed?│\n"
            "│ ❯ 1. Yes               │\n"
            "│   2. No                │\n"
            "╰─ Esc to cancel ────────╯\n"
        ),
        (
            "╭─ Bash command ─────────╮\n"
            "│   git status           │\n"
            "│ Do you want to proceed?│\n"
            "│ ❯ 1. Yes               │\n"
            "│   2. No                │\n"
            "╰─ ssh prod ─────────────╯\n"
        ),
        (
            "● Write({\n"
            '  "file_path": "app/foo.py",\n'
            '  "content": "ssh prod status"\n'
            "})\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
    ],
    ids=[
        "box-titel-harmloses-edit-mit-ssh-im-diff",
        "box-titel-lesendes-mcp-docs-und-fusszeile",
        "box-untere-rahmenzeile-nie-inhaltszeile",
        "multiline-write-json-harmlos",
    ],
)
def test_dialog_box_titel_harmlos_und_write_json_harmlos_bleiben_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Harmlose Box-Titel (Edit app/foo.py, mcp__docs__search) und harmloses Write({…}) bleiben Klasse 3."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert frage
    assert not befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1706, frage)
    assert briefkasten.lesen("1706", fid, hauptbaum=tmp_path) == briefkasten.WARTET


# --- Fix-Runde 7 (#1031): Kritische MCPs, geschlossene Box + Hinweis, echo-Box, Mehrzeilen-MCP, Shell-Abbruch ---


@pytest.mark.parametrize(
    "pane",
    [
        (
            "╭─ mcp__stripe__create_charge ─────────╮\n"
            "│   amount: 5000                       │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● mcp__vps__restart_service(service='api')\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        (
            "╭─ mcp__prod__migrate ─────────────────╮\n"
            "│   target: primary                    │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● mcp__bitwarden__get_item(id='abc')\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        (
            "╭─ mcp__cloudflare__update_dns ────────╮\n"
            "│   record: A                          │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        ("● mcp__auth__create_account(email='a@b.de')\n\nDo you want to proceed?\n❯ 1. Yes\n  2. No\nEsc to cancel\n"),
        (
            "╭─ mcp__github__merge_pull_request ────╮\n"
            "│   pull_number: 1032                  │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Bash command ───────────────────────╮\n"
            "│   bash scripts/deploy.sh             │\n"
            "╰──────────────────────────────────────╯\n"
            "This command requires approval\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Bash command ───────────────────────╮\n"
            "│   git push origin main               │\n"
            "╰──────────────────────────────────────╯\n"
            "This command requires approval\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n"
            "╭─ Bash command ───────────────────────╮\n"
            "│   bash scripts/deploy.sh             │\n"
            "╰──────────────────────────────────────╯\n"
            "This command requires approval\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Edit file ──────────────────────────╮\n"
            "│ /app/.env                            │\n"
            "│  1 -OLD=1                            │\n"
            "╰──────────────────────────────────────╯\n"
            "Apply changes to file\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "● Read(to_spawn/anleitung.py)\n"
            "  ⎿  12 lines read\n"
            "╭─ Edit file ──────────────────────────╮\n"
            "│ /app/.env                            │\n"
            "│  1 -OLD=1                            │\n"
            "╰──────────────────────────────────────╯\n"
            "Apply changes to file\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            '  echo "\n'
            "╭─ done ─╮\n"
            "│ ok │\n"
            "╰────────╯\n"
            '"\n\n'
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            '  echo "\n'
            "╭─ Edit file ─╮\n"
            "│ app/foo.py  │\n"
            "╰─────────────╯\n"
            '"\n\n'
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__shell__exec ───────────────────╮\n"
            '│   command: "git -C /repo \\           │\n'
            '│   push origin main"                  │\n'
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "● mcp__shell__exec\n"
            '  command: "git -C /repo \\\n'
            '  push origin main"\n\n'
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            "  Bash command to release build\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            '  Task("done")\n\n'
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "Bash command\n"
            "  bash scripts/deploy.sh\n"
            "  mcp__docs__search reference\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
    ],
    ids=[
        "mcp-stripe-create-charge",
        "mcp-vps-restart-service",
        "mcp-prod-migrate",
        "mcp-bitwarden-get-item",
        "mcp-cloudflare-update-dns",
        "mcp-auth-create-account",
        "mcp-github-merge-pr",
        "closed-box-bash-deploy-mit-hinweis",
        "closed-box-bash-push-main-mit-hinweis",
        "read-vor-closed-box-bash-deploy-mit-hinweis",
        "closed-box-edit-env-mit-hinweis",
        "read-vor-closed-box-edit-env-mit-hinweis",
        "unboxed-bash-echo-box-deploy",
        "unboxed-bash-echo-edit-box-deploy",
        "box-mcp-shell-backslash-git-push-main",
        "unboxed-mcp-shell-backslash-git-push-main",
        "unboxed-bash-mit-bash-command-zeile",
        "unboxed-bash-mit-task-zeile",
        "unboxed-bash-mit-mcp-zeile",
    ],
)
def test_dialog_kritische_mcps_geschlossene_box_mehrzeilen_mcp_und_shell_inhalt_werden_klasse_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Kritische nicht-lesende MCPs, geschlossene Boxen mit Hinweiszeile, unboxed echo-Box,
    Mehrzeilen-MCP mit Backslash-Fortsetzung und unboxed Bash mit tool/mcp/shell-Inhalt sperren fail-closed."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1707, frage)
    assert briefkasten.lesen("1707", fid, hauptbaum=tmp_path) == briefkasten.NUTZER


@pytest.mark.parametrize(
    "pane",
    [
        (
            "╭─ mcp__github__get_issue ─────────────╮\n"
            "│   number: 1031                       │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__filesystem__write_file ────────╮\n"
            "│   path: to_spawn/anleitung.py        │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__shell__exec ───────────────────╮\n"
            '│   command: "git status"              │\n'
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__docs__search ──────────────────╮\n"
            "│   query: mcp__stripe__create_charge  │\n"
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Bash command ───────────────────────╮\n"
            "│   git status                         │\n"
            "╰──────────────────────────────────────╯\n"
            "This command requires approval\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Edit file ──────────────────────────╮\n"
            "│ app/foo.py                           │\n"
            "│  1 +ssh prod                         │\n"
            "╰──────────────────────────────────────╯\n"
            "Apply changes to file\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ Bash command ───────────────────────╮\n"
            "│   bash scripts/deploy.sh             │\n"
            "╰──────────────────────────────────────╯\n"
            "● Edit(app/foo.py)\n\n"
            "Do you want to proceed?\n"
            "❯ 1. Yes\n"
            "  2. No\n"
            "Esc to cancel\n"
        ),
        (
            "╭─ mcp__shell__exec ───────────────────╮\n"
            '│   command: "git -C /repo \\           │\n'
            '│   push origin ticket/1031-welle62"   │\n'
            "│ Do you want to proceed?              │\n"
            "│ ❯ 1. Yes                             │\n"
            "│   2. No                              │\n"
            "╰──────────────────────────────────────╯\n"
            "Esc to cancel\n"
        ),
    ],
    ids=[
        "mcp-github-get-issue-box",
        "mcp-filesystem-write-harmlos-box",
        "mcp-shell-git-status-box",
        "mcp-docs-search-erwaehnt-stripe",
        "closed-box-bash-harmlos-mit-hinweis",
        "closed-box-edit-harmlos-mit-hinweis",
        "vor-dialog-box-abgeschlossen-vor-neuem-edit",
        "box-mcp-shell-backslash-ticket-push",
    ],
)
def test_dialog_harmlose_mcps_geschlossene_boxen_und_mehrzeilen_ticket_push_bleiben_klasse_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pane: str
) -> None:
    """#1031: Harmlose MCPs, harmlose geschlossene Boxen, echte Vor-Dialog-Boxen und Ticket-Push bleiben Klasse 3."""
    q = _lesbare_session_quellen(tmp_path, monkeypatch, pane)
    frage, _bis = aufseher_stand.fenster_blick("=spec-1:4", q, None)
    assert frage
    assert not befugnis.hat_sperrmarke(frage), frage
    fid = leiter.frage_einwerfen(tmp_path, 1, 1708, frage)
    assert briefkasten.lesen("1708", fid, hauptbaum=tmp_path) == briefkasten.WARTET
