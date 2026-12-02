# Verify-Hard-Probe zu Issue #1031 (Fix-Runde 2)

**Datum:** 02.12.2026  
**Zweig:** `ticket/1031-welle62`  
**Umfang:** Isolierte End-to-End-Probe im Wegwerf-Temp-Verzeichnis (ohne Eingriff in fremde Repos, ohne laufende Sitzungen oder Live-Dienste) für Abnahme 3 sowie Zusammenfassung der Abnahme-Belege 1–3.

## Ausgangslage (Wartesituation im Fenster + Ticketstand)

Eine Bau-Session für Ticket `#1633` (Spec `#1631`) bleibt nach einer Warnung (`origin/master` rot durch fremde `Depot/Serie/Preis-Tests`) still am Eingabefeld stehen, weil sie unsicher ist, ob sie ohne den Nutzer weiterarbeiten darf.

### Aufseher-Stand und Fenster-Beleg vor dem Hinweis

```text
Aufseher-Stand Spec #1631 · 21:00 · 1 offen, 0 fertig gebaut, 0 zu · 0 arbeitet, 1 still, 0 Rückfrage
#1633 offen · still 12 min · Kontext — · Phase — · — · — neue Kommentare
Beleg #1633 · 21:00 · wartet · „● Warnung: origin/master ist rot (Depot/Serie/Preis-Tests schlagen fehl). Ich bin unsicher, ob ich ohne den Menschen weiterbauen darf, und warte.“
```

## Briefkasten-Einwurf der Bau-Session (Soll 1 / Abnahme 1)

Die Session wirft die reale Frage aus `#1031` über die CLI (`to_spawn.py frage 1633 ...`) ein. Trotz des Wortes „Preis“ im Testnamen wird die Prosa-Frage nicht mehr über eine Wortliste als Klasse 2 gesperrt:

```text
EXIT: 0
OUT: #1633: Frage eingeworfen, id d4920ead
OFFENE: #1633 · id d4920ead · Klasse 3 · origin/master ist durch einen fremden Commit rot (Depot/Serie/Preis-Tests schlagen fehl) — wer fixt das? · Vorschlag: eigenes Ticket weiterbauen
ANTWORT_VORHER: exit=3 #1633: WARTET
```

## Aufseher-Hinweis aus Fenster + Ticketstand (Soll 3 / Abnahme 3)

Der Aufseher erkennt aus Fenster (`still 12 min`, Warnung fehlinterpretiert) und Ticketstand (`#1633 offen`) die unnötige Wartesituation und sendet gezielt **Auftrag**, **aktuellen Stand** und **nächsten Schritt** (inkl. Hinweis „bis Staging selbst entscheiden, Live-Tür ist technisch gesperrt“) über `to_spawn.py antworten 1633`:

```text
EXIT: 0
OUT: #1633: Antwort geschrieben
```

### Empfang durch die Bau-Session und Ticket-/Bau-Log-Eintrag

```text
ANTWORT_NACHHER: exit=0 #1633: Antwort von aufseher: Auftrag: Ticket #1633 auf Staging fertigbauen. Stand: Zweig sauber, fremder master-rot-Befund wird als eigenes Reparatur-Ticket (master-rot) gestartet. Nächster Schritt: Eigene Tests grün prüfen, Begründung + Fundstelle ins Ticket/Bau-Log schreiben und weiterbauen (bis Staging entscheidest du selbst, die Live-Tür ist technisch gesperrt). (Grund: Gezielte Kontext-Hilfe statt Stillstand (#1031))
BAU_LOG_EINTRAG: exit=0 Bau-Log #1633: entscheidung → protokoll:bau_log/1633.jsonl
```

## Fenster- und Ticket-Beleg nach dem Hinweis

Die Bau-Session übernimmt den Hinweis, dokumentiert ihre Entscheidung im Bau-Log und führt ihre eigenen Tests weiter aus:

```text
Aufseher-Stand Spec #1631 · 21:00 · 1 offen, 0 fertig gebaut, 0 zu · 1 arbeitet, 0 still, 0 Rückfrage
#1633 offen · arbeitet · Kontext — · Phase Entscheidung · „Eigenes Ticket #1633 auf Staging weiterbauen“ · 0 neue Kommentare
Beleg #1633 · 21:00 · arbeitet · „✢ Running… (esc to interrupt)“
MELDUNG_PRUEFUNG: OK (None)
OFFENE_DANACH: []
```

## Automatische Wiederholbarkeit & Abgrenzung

- **Automatisiert in:** `tests/test_briefkasten_handlung_statt_wortliste_1031.py::test_abnahme_3_probe_wartende_session_arbeitet_nach_aufseher_hinweis_weiter`
- **Abgrenzung:** Die Probe nutzt echte CLI-Aufrufe (`to_spawn.py frage`, `offene`, `antwort`, `antworten`, `eintrag`) sowie die echten Module `aufseher_stand`, `briefkasten` und `bau_log` gegen ein isoliertes Temp-Verzeichnis mit simulierter tmux-/GitHub-Quelle. Falls zusätzlich eine Live-LLM-Probe mit laufender Claude-/agy-Session an einem separaten Probe-Repo gewünscht ist, bleibt diese explizit als optionaler Nachlauf unter „Offen“ vermerkt.
