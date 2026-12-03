# to-spawn Version 2 — Kern (vorläufig)

Python-Kern des Skills: Regularien-Prüfung, Bau-Log, Stop-/SubagentStop-Hooks und
die Staffel-Schleife. Die Terminal-Arbeit machen weiterhin `spawn_local.ps1`
(Windows Terminal) und `spawn_srv.ps1` (tmux auf dem Bau-Server) — der Kern ruft
sie nur auf.

## Befehle

Immer im Repo-Wurzelordner ausführen:

| Befehl | Wirkung |
|---|---|
| `python to_spawn.py spawn <S> [--ziel local\|srv] [--tickets a,b] [--dry-run]` | prüft die Regularien, fragt „lokal (1) oder Server (2)?" und startet das Terminal-Skript |
| `python to_spawn.py regularien <S> [--tickets a,b] [--ohne-github]` | nur die Regularien; Exit 0 = frei, **Exit 3 = Weigerung** (alter Name `pruefen <S>` leitet mit Warnung weiter) |
| `python to_spawn.py pruefen <basis> <ziel> [--repo P] [--vorpruefung] [--push-zeit ISO] [--weg staging\|lokal]` | Prüf-Werkzeugkasten (#99, #106, #982): erkennt Python/Node, prüft `ziel` (mit `--vorpruefung` Stufe 0–3 vor der Schlange, auch im Staging-Weg über `staging_schalter.vorpruefung_fuer_staging` / `vorpruefung.staging_vorpruefen`, nie App-Live), eine JSON-Zeile (samt `urteil_zeit` sowie optional `push_zeit`, `push_zu_urteil_s`, `weg`) auf stdout und in `.to-spawn/pruef/protokoll.jsonl`; **Exit 0 = grün, 1 = rot, 2 = Gate-Fehler** (Werkzeug fehlt/kaputt, nicht der Code); Abkürzung „nur Doku“ (keine Tests) nur, wenn das Repo seine Doku-Pfade in `.to-spawn/config.json` erklärt (`"pruefen": {"doku_pfade": ["docs/**", "README.md"]}`, `fnmatch`-Muster mit `/`; Erlaubnisliste: nur Dateien mit Doku-Endung oder -Namen (Konstanten `_DOKU_ENDUNGEN`/`_DOKU_NAMEN` in `to_spawn/pruef/sofort.py`, ohne Konfig-Ausnahmen `_KONFIG_NAMEN` und `regeln._R3_ORDNER`) und ohne Shebang (`#!`) in Zeile 1 können Doku sein, Unlesbares zählt als Code; trifft ein Muster Code-Dateien wie `**`, `*`, `*.py` oder eine geänderte Datei ohne Doku-Endung (etwa `app.py`, `run.sh`, `Makefile`, `tests/**`), gilt die ganze Liste nicht) und jede geänderte Datei (auch alter Pfad bei Umbenennung, gelöschte) darunter fällt und eine Doku-Endung hat, ohne Symlink — sonst immer volle Prüfung |
| `python to_spawn.py pruef-auswertung [--repo P] [--protokoll DATEI] [--tage N] [--weg alle\|staging\|lokal] [--json]` | Mehr-Tages-Auswertung für M9 (Push→Urteil < 5 min) und M13 (DuoPlus-Schwellen: Median ≤ 112 s, P90 ≤ 1213 s, Warte ≤ 900 s) aus `.to-spawn/pruef/protokoll.jsonl` (#982): Anzahl Läufe, Vorprüfungs-Abweisungen, Push→Urteil-Zeiten, Tages-Aufschlüsselung und ehrliche Schwellen-Prüfung (ohne Messwerte stets unbelegt) |
| `python to_spawn.py log <S>` | Gesamt-Tabelle aller Tickets der Spec (Schätzung, Ist, Sessions, Staffel, Subagenten, Dauer) |
| `python to_spawn.py lernstoff [--letzte 30]` | Zeilen für `/to-tickets` (Schätzung → Ist, Sessions, Faktor je Ticket + Faustregeln für den Schnitt) |
| `python to_spawn.py deploy-status [--datei P] [--ticket N] [--still-min 60]` | liest nur die Deploy-Statusdatei (Vorgabe `<Repo>/.deploy_status.jsonl`, sonst `DEPLOY_STATUS_DATEI`), schreibt jede neue Phase als `deploy_phase` ins Bau-Log des Repos, in dem die Datei liegt (ohne Doppel; Ticket aus `--ticket`, `BAU_TICKET` oder `wt-<N>`), Ausgabe ≤ 3 Zeilen; **Exit 0 = grün, 1 = rot (auch: Gate-Prozess laut PID tot ohne Ende-Zeile), 3 = läuft, 4 = still über der Grenze oder Zeitstempel unlesbar, 2 = keine Datei** |
| `python to_spawn.py hook-stop` | Stop-Hook, JSON auf stdin |
| `python to_spawn.py hook-subagent-stop` | SubagentStop-Hook, JSON auf stdin |
| `python to_spawn.py inventur [--json] [--abwahl a,b] [--anwahl a,b] [--schreiben] [--ausgabe PFAD] [--letzte 200] [--doctor] [--regeln] [--mit-ticket] [--trocken]` | Setup-Wizard Teil 2 + Bereitschafts-Prüfung („doctor“, #583): Werkzeug-Inventur (Skills, Plugin-Skills, Agenten, MCP-Server) nach 12 Kategorien, Standard alles an; Setup-Zeilen für fehlende Unterbauten, 5 Bereitschafts-Punkte (`BEREITSCHAFTS_PUNKTE`, Repo-Art aus #425), tote Winkel; `--schreiben` legt `.to-spawn/werkzeuge.json` an, `--regeln` regelt risikoarme Punkte selbst, `--mit-ticket` legt übrige Lücken als T0-Einrichtungs-Ticket an, `--doctor` = **Exit 3** bei Abweichung, unbekannter Name = **Exit 2** |
| `python to_spawn.py umzug <N> --handoff <pfad> [--dry-run]` | Bau-Session auf den Bau-Server umziehen (#212): Handoff prüfen (`Umzug: server`, auch `## Umzug: server`; kein `Staffel: weiter`; keine ungetrackten Dateien außer dem Handoff), committen + pushen, Referenz `<branch>@<sha>:<pfad>`, Server-Start per SSH, lokales Ende erst nach Beweis; **Exit 0 = umgezogen, 1 = Server nicht bewiesen / läuft dort schon (lokal läuft weiter), 3 = Weigerung**; Ergebnis zusätzlich in `<BAU_UMZUG_ANFRAGE>.laeuft`, falls vorhanden |
| `python to_spawn.py umzug-alle <S> [--ohne-wache] [--warte-max s] [--dry-run]` | Aufseher-Variante (im Hintergrund starten): alle Sessions der Spec streng nacheinander umziehen, Zustand je Ticket frisch gelesen, `wartet` → erst Server starten + beweisen, dann lokal beenden; Stopp bei `VERWAIST`/Zeitüberschreitung/Fehlschlag der Session, Anfrage-Datei wird immer aufgeräumt; zum Schluss Aufseher auf dem Server |
| `python to_spawn.py aufpasser [--trocken] [--tmux-socket NAME] [--zustand DIR] [--hang-min N] [--bau-vorlage "…"] [--wache-vorlage "…"] [--deploy-muster REGEX] [--repo P] [--cron-einrichten]` | Aufpasser/Hausmeister (#236, Cron alle 15 min, nur Linux/tmux; gleich wie `skripte/aufpasser.py`): prüft die Deploy-Wache immer VOR dem Hausmeister-Lauf und dem externen Wecker (#262), danach je tmux-Sitzung `spec-<S>` fehlende `bau <N>`-Fenster starten, Sessions geschlossener Tickets beenden (schmutziger Worktree vorher auf `sicherung/<N>` gesichert + gepusht; Eingabefeld leeren, dann `/exit`, nach 30 s Claude samt Kindern beenden — eine bau.py-Kette im Fenster läuft weiter, ohne Kette geht das Fenster gleich zu; Ticket zählt aus dem laufenden bau.py, nicht aus dem Fensternamen; läuft das Folge-Ticket der Kette schon woanders, endet das ganze Fenster — kein Doppel-Start), stille Fenster in drei Stufen wecken (anstupsen → sichern + Fenster per tmux-Respawn mit `--resume <Gesprächs-ID>` fortsetzen, Nachweis binnen 120 s → „braucht den Menschen“; Text ändert sich nach einem Eingriff ⇒ Stufe 0; gilt auch für `wache <S>` via `wache.py --resume`, `--wache-vorlage`); fehlende Fenster (auch `wache <S>`) und Panes mit nur noch einer Shell werden über `.to-spawn/sessions/<N>.json`/`wache-<S>.json` mit `--resume` fortgesetzt, sofern das Transkript liegt; jeder Eingriff = eigene Issue-Zeile, Meldungen ohne Eingriff einmal am Tag; mehr als 3 Anstupser je Fenster in 24 h ⇒ „braucht den Menschen“; Deploy-Wache noch einmal direkt vor jedem Eingriff; Start gilt erst nach 5 s Fenster-Nachweis; Gesprächs-ID + Zustand `busy`/`idle` aus `~/.claude/sessions/<pid>.json` (kein Transkript-Raten), `--hang-min` nie unter 61 (Wakeups ≤ 60 min); Sicherung ohne `.env`/`*zugang*`/`*.pem`/`*.key`, Hauptrepo nie; läuft ein echter Deploy (`--deploy-muster`, Vorgabe `safe_deploy_vps\.sh|deploy_schlange|staging_deploy\.sh|server_tuer\.sh` plus Skripte aus `.to-spawn/config.json`, Prozesse > 6 h = Waise; live/Staging, `--rebuild-runner`, `--to`), wird serverweit nichts angefasst (auch kein Hausmeister); Gate-/Prüfläufe (`pytest`, `safe_deploy_vps.sh --nur-gate`, `deploy_schlange.py`) sperren nur ihr eigenes Fenster (Fensterbaum oder Ticket-Worktree); Start-Regel: kein Start bei Label `ready-for-human`/`needs-info`/`wontfix`, höchstens 2 Starts je Ticket in 6 h; Zustand `~/.local/state/to-spawn/aufpasser/` (`stand.json`, `aufpasser.log`); jede Meldung als Kommentar im Spec-Issue, `--cron-einrichten` legt die Cron-Zeile an oder ersetzt sie; **Exit 0, 1 = unerwarteter Fehler (im Log)** |
| `python to_spawn.py wecker <setzen\|loeschen\|liste\|lauf\|einrichten>` | Externer Wecker für Leit-/Aufsichts-Sessions außerhalb der Session (#287, Linux: tmux + Cron, Windows: geplante Aufgabe per `schtasks`/`pythonw.exe` + Session-Anstoß über `claude --resume`): registriert Weckaufträge atomar unter `~/.local/state/to-spawn/wecker/` (`auftraege.json`, `wecker.jsonl`, `wecker.log`), erkennt gescheiterte Weckrufe am Wochen-/Sitzungs-Limit samt Reset-Zeitpunkt (mit Grund im Log), wartet das Limit ohne Spam ab und weckt die Session nach dem Reset ohne Eingriff weiter; `einrichten` legt Cron-Zeile bzw. Windows-Aufgabe idempotent an (Vorgabe alle 5 min), unter Linux läuft der Wecker zusätzlich als Sicherheitsnetz im Aufpasser-Lauf nach der Deploy-Wache; **Wochen-Limit (L7):** Windows-PC und Bau-Server nutzen dasselbe Claude.ai-Konto/dieselbe Organisation und teilen daher dasselbe 5-Stunden- und Wochen-Limit |
| `python to_spawn.py speicher [--staffel] [--sitzung spec-<S>]` | Speicher-Schutz (#257, #284, `to_spawn/speicher.py`, Linux und Windows): druckt den Stand („Speicher frei: … / Speicher knapp: … / schon N Claude-Sessions in spec-<S> / Rechner voll: …“); Linux liest `/proc/meminfo` und `/proc`, Windows nutzt `GlobalMemoryStatusEx` und die Kernel-Prozessliste (`prozessbaum.prozesse`); mit `--sitzung` (Linux/tmux) zählen gegen `max_sessions` nur Claude-Sessions dieser tmux-Sitzung, dazu gilt die Rechner-Grenze (12 je 16 GB Gesamtspeicher, unabhängig von `max_sessions`, #284), Gesamtgrenze 24 je 16 GB, **Exit 0 = frei, 5 = voll**; `--staffel` gibt nur die Pause in Sekunden zwischen zwei Fenster-Starts aus |
| `python to_spawn.py platz [--warte-max SEK] <voll\|gate\|browser> -- <befehl…>` | Parkhaus für teure Aktionen (#1035, #1038, `to_spawn/parkhaus.py`, Linux und Windows): startet den Befehl erst, wenn auf der Maschine genug Plätze frei sind (`gate` hat Eingangs-Vorrang im gemeinsamen Budget, sonst Warte-Zeile auf stderr), misst die Speicher-Spitze des Prozessbaums als Bedarf der Art; Exit = Exit des Befehls, 124 = Wartegrenze abgelaufen, 127 = nicht startbar. Lokale Prüfläufe der Prüf-Tür nehmen `voll` (komplett) bzw. `gate`, der GitHub-Lauf keinen Platz |
| `python to_spawn.py start-last [--repo P] [--spec S] [--ticket N] [--bau-transkript P] [--aufseher-transkript P] [--pruefen] [--json]` | Start-Last-Messung je Fenstertyp (#412, `to_spawn/start_last.py`, gleich wie `skripte/start_last.py`): misst den Kontext nach Start für `bau` und `aufseher` (Istwert aus Transkripten über `.to-spawn/sessions/` bzw. explizite Pfade plus Posten-Aufschlüsselung: Start-Prompt, aktive/abgeschaltete Skills, globale & Repo-Regeln, Kontext-Paket, aktive MCP-Server), prüft gegen die Ziel-Obergrenzen (Vorgabe Bau ≤ 50k, Aufseher ≤ 80k); **Exit 0 = ok, 1 = über Obergrenze (mit `--pruefen`), 2 = Eingabe unbrauchbar** |
| `python to_spawn.py hook-umzug` | Stop-Hook: liegt `.to-spawn/umzug-anfrage-<N>`, bekommt die Session die Umzug-Anweisung (einmal) |
| `python to_spawn.py abgleich <quelle> <ziel> [--angleichen] [--datei P] [--ausnahme M] [--ausnahmen-datei D] [--liste-ausnahmen] [--json]` | Abgleich von `~/.claude` zwischen zwei Verzeichnissen (#561): Standard nur lesen (**Exit 0 = gleich, 3 = Abweichung, 1 = Fehler**); feste Liste „gewollt verschieden“ an einer Stelle (`to_spawn/abgleich.py`); `--angleichen` sichert jede überschriebene Datei (`*.bak-*`) und schreibt `settings.json` atomar nach Gültigkeits-Prüfung; Werte unter `env` erscheinen nie in der Ausgabe |
| `python to_spawn.py warten <N> [--hintergrund\|--pruefen\|--abbruch] [--max-versuche 3] [--pause 30] [--name K] [--grund TEXT] [--neu] [-- <Befehl>]` | Abbruchfester Warte-Schritt (#286, #603, `to_spawn/warten.py`): Zustand atomar in `.to-spawn/warten/<N>.json`, entkoppelter fensterloser Läufer bei `--hintergrund`, Weckruf fragt mit `--pruefen` nach; bei Abbruch von außen (Signal/Speicherknappheit) oder SSH-Verbindungsabbruch (Exit 255 bei `ssh`-Befehlen) Eintrag mit Zeit + freiem Speicher im lokalen Geräte-Logbuch (`~/.local/state/to-spawn/geraete-logbuch/<geraet>.jsonl`, Env `TO_SPAWN_GERAETE_LOGBUCH`), automatischer Neustart nach Pause bis `--max-versuche`, danach `blockiert` im Bau-Log für den Aufseher (0 Fragen an den Nutzer); **Exit 0 = fertig, 1 = regulär fehlgeschlagen, 2 = kein Zustand, 3 = läuft / neu gestartet, 4 = blockiert, 5 = Aufruf falsch** |
| `python to_spawn.py ssh-beobachten [--ziel H] [--pause 15] [--takt 0] [--timeout S] [--max-neuverbindungen N] [--max-frist S] [--max-runden N] [--bis-muster REGEX] -- <Fern-Befehl>` | Aussetzerfeste SSH-Beobachtung zum Bau-Server (#603, `to_spawn/ssh_beobachten.py`): stehende Verbindung (Warten auf Urteil) oder Takt-Schleife (`--takt > 0`, Status lesen) mit `BatchMode=yes`, `ConnectTimeout` und `ServerAliveInterval`/`ServerAliveCountMax`; verbindet bei SSH-Aussetzer (Exit 255 / Zeitüberschreitung) mit Log-Zeile automatisch neu statt abzubrechen; reguläre Fern-Exits (1–254) werden sofort zurückgegeben |
| `python to_spawn.py regeln-pruefen [--wurzel <Pfad>] [--datei <Pfad>…] [--skill-repo] [--json]` | Prüft Regeldateien außerhalb des Skills (`CLAUDE.md`, `AGENTS.md`, `.claude/rules/*.md`, `.to-spawn/kette.md`, `kette/global/*.md`, `kette/skills/*/SKILL.md`) auf doppelte `to-spawn`-Ablauf-Texte (#584, E20/E21, `to_spawn/regel_pruefung.py`); **Exit 0 = sauber, 1 = Funde, 2 = Eingabefehler** |
| `python to_spawn.py taktgeber <S> [--repo-dir P] [--gh-repo slug] [--dry-run]` | Zustandsloser Taktgeber (#906, App #1402, `to_spawn/taktgeber.py`): liest nur GitHub-Stand + Prüfer ohne eigene Zustandsdatei, schließt bei 4 erfüllten Regeln (nie `checkpoint:human`), setzt bei nur Staging `staging:fertig`, weckt wiedereröffnete Tickets über `to_spawn/startstelle.py` und protokolliert jede Handlung über `bau_log.schreibe()` |
| `python to_spawn.py taktgeber-einrichten <S> [--repo-dir P] [--trocken]` | Richtet den zustandslosen Taktgeber alle 5 min idempotent als Cron-Zeile (`# to-spawn-taktgeber #<S>`) neben dem Aufseher-Takt ein (nur Linux-Bau-Server) |

`--ziel` überspringt die Frage; ohne Angabe gilt `ziel_default` aus der Konfig.

## Regularien (Weigerung, Exit 3)

Gelesen wird `docs/agents/manifests/spec-<S>.json`. `regularien <S> [--tickets a,b] [--ohne-github]`
läuft automatisch vor jedem Spawn (`spawn`, `scripts/spawn_srv.sh`,
`spawn_local.ps1`); Exit 0 = frei, **Exit 3 = Weigerung**, nichts wird gestartet,
jede Fehlerzeile nennt ihre Abhilfe. Davor legt es bei fehlender Prüfung oder fehlendem
Staging (außer `staging.ohne: true`) einmal das **Einrichtungs-Ticket** an, auf das alle
Tickets der Spec warten (`to_spawn/einrichtungs_ticket.py`, #410).

**Weigerung (Exit 3) bei:**
- Pflichtfeld fehlt: `schaetzung_k` (Zahl, Tausend Token, > 0 und < `staffel.grenze_k`,
  Vorgabe 200) oder `umfang` (Klartext, was das Ticket umfasst)
- Schätzung ≥ `staffel.grenze_k`
- Ticket-Schlüssel doppelt im Manifest
- gewähltes Ticket (`--tickets`) steht nicht im Manifest — die Auswahl läuft immer
  durch die Prüfung (`spawn`, `spawn_srv.sh`, `spawn_local.ps1` reichen sie durch),
  die Regeln gelten trotzdem fürs ganze Manifest
- offenes Ticket steht zusätzlich in einer anderen `spec-*.json` (jede außer der
  eigenen Datei, auch `spec-149-ticket-179.json`); mit `--ohne-github` zählt der
  unbekannte Zustand wie offen („Zustand ohne GitHub unbekannt“)
- Ticket-Text nennt „Blocked by #X“ ohne native Kante
  (`gh api repos/<owner>/<repo>/issues/<N>/dependencies/blocked_by`), und X ist ein
  Ticket der Spec **oder** offen (Zustand nicht abfragbar = auch Weigerung; je Nummer
  eine Abfrage) — die Fehlermeldung nennt den passenden `gh api`-Befehl zum Setzen.
  Erkannt: Überschriften `#`–`######` und fett `**Blocked by:**` (Groß/Klein egal,
  Doppelpunkt optional), Verweise `#12` oder `…/issues/12`; „None“/„Keine“/„-“ = kein
  Verweis. Abschnitt endet an der nächsten Überschrift; die Fett-Form gilt für den Rest
  der Zeile, ist der leer, bis zur nächsten Leerzeile
- kein Ticket der Spec trägt das Label `checkpoint:human` (Name aus Konfig-Schlüssel
  `regularien.checkpoint_label`); solange andere Tickets offen sind, muss das
  Checkpoint-Ticket offen sein und mindestens eine native Kante haben
- GitHub nicht abfragbar (fail-closed) — außer bewusst ohne, per `--ohne-github`

**Nur Warnung (kein Abbruch):**
- Blocker-Verweis auf eine geschlossene Nummer außerhalb der Spec (Entwurfs-Nummer?)
- kein Ticket der Spec hat überhaupt eine Kante
- offenes Ticket hat schon einen Assignee (läuft woanders eine Session? sonst
  Wiederaufnahme)

Für Tests kennt der Stub (`gh_stub.py`, über `TO_SPAWN_GH_STUB`) `GH_STUB_DATEN`
— eine JSON-Datei mit `labels`/`body`/`assignees` je Ticket, damit die Regularien
ohne echtes GitHub geprüft werden können — dazu `GH_STUB_KAPUTT` (diese Nummern
scheitern) und `GH_STUB_PROTOKOLL` (jeder Aufruf als Zeile in eine Datei).

## Bau-Log

Eine Datei je Ticket: `docs/agents/bau_log/<N>.jsonl`, **nur anhängen** (so wandert
sie konfliktfrei über Git). Eine Zeile je Ereignis:

```json
{"ts":"2026-09-18T00:12:03+02:00","typ":"session_ende","ticket":"901","session_id":"…",
 "staffel":1,"modell":"claude-opus-5","effort":"medium","runner":"claude",
 "tokens":{"input":105,"cache_read":200,"cache_creation":30,"output":47,"gesamt":382},
 "dauer_s":3120,"text":"Kern gebaut, Tests grün."}
```

Typen: `auftrag` · `session_start` · `entscheidung` · `deploy_phase` · `handoff` ·
`session_ende` · `subagent_ende` (zusätzlich `eltern_session`) · `staffel_limit`.
Zahlen schreiben ausschließlich die Hooks, Worte schreibt die Session.

Die Ticket-Nummer holt sich der Hook aus `TO_SPAWN_TICKET` (setzt die
Staffel-Schleife) oder aus einem Worktree-Pfad `wt-<N>`. Findet er keine, schreibt
er nichts.

## Hook-Einträge für `settings.json`

Von Hand eintragen (dieser Kern ändert `settings.json` **nicht**):

```json
{
  "hooks": {
    "Stop": [
      {"hooks": [{"type": "command",
        "command": "python ~/.claude/skills/to-spawn/to_spawn.py hook-stop"}]}
    ],
    "SubagentStop": [
      {"hooks": [{"type": "command",
        "command": "python ~/.claude/skills/to-spawn/to_spawn.py hook-subagent-stop"}]}
    ]
  }
}
```

## Staffel (Smart Zone, 200k)

Die Session schreibt bei 200k einen Handoff nach `docs/handoffs/HANDOFF_<datum>_<N>.md`
und endet. `to_spawn/bau_loop.py:run_ticket()` sieht den Exit, prüft per
`gh issue view`, ob das Ticket noch offen ist, findet die frische Handoff-Datei,
schreibt die Zeile `handoff` und startet dieselbe Session erneut — der Handoff-Text
hängt als Startkontext am Prompt. Höchstens `staffel.max_staffeln` (3) Läufe, danach
Zeile `staffel_limit` und Stopp.

Zwei Wege, Schalter `staffel.modus`:

- **`eltern` (Vorgabe, funktioniert):** Der Stop-Hook legt die Marker-Datei
  `.to-spawn/stop-<N>` an; die Schleife überwacht sie und beendet den Kindprozess.
- **`hook` (Ausweichweg, unsicher):** Der Stop-Hook gibt zusätzlich
  `{"continue": false, "stopReason": "…"}` aus.

Grund für die Vorgabe: die Hook-Doku (`code.claude.com/docs/en/hooks`) kennt für
Stop/SubagentStop nur `decision: "block"` (hält Claude am Laufen, Gegenteil eines
Endes) und `hookSpecificOutput.additionalContext`. Das allgemeine Feld `continue:
false` heißt „Claude stops processing entirely after the hook runs" — das beendet
die Runde, nicht den Prozess. Ein Hook kann den Claude-Prozess also nicht beenden;
der Elternprozess muss es tun.

## Pflicht-MCP context-mode (#237)

Jede Session, die to-spawn startet, hat das Plugin-MCP `context-mode` (Token-Sparer). `bau.py`
und `wache.py` starten mit `--strict-mcp-config`, das sperrt fremde und Plugin-MCPs aus — deshalb
tragen beide den Server selbst in ihre `mcp.json` ein (`to_spawn/context_mode.py`, gemeinsame Filter-Quelle
`to_spawn/sitzung_filter.py`, #412), unter dem Plugin-Namen `plugin_context-mode_context-mode`, damit die
Werkzeuge weiter `mcp__plugin_context-mode_context-mode__ctx_*` heißen. Ebenso schalten beide alle
ungenutzten Skills per `--settings` (`skillOverrides`) ab. Der Pfad kommt aus
`~/.claude/plugins/installed_plugins.json`, sonst aus der neuesten Version im Plugin-Cache — nie aus einer
festen Versionsnummer. Kein Manifest kann den Eintrag abwählen. `wache.py` prüft zusätzlich streng, dass
Registry und Aktivierung sauber sind (`context_mode.pruefen(streng=True)`).
Fehlt das Plugin: `bau`/`wache` enden mit **Exit 2** und nennen `claude plugin install context-mode@context-mode`;
`setup --zeige` trägt eine Zeile `context-mode … bereit — <Pfad>` bzw. `FEHLT`.
Beleg je Session: `sessions` zeigt in der Spalte `ctx` ✓/✗ (start.mjs-Kindprozess unter der Claude-Session).

## Probesitz (#214) — die Checkliste, die das Setup selbst führt

`python to_spawn.py probesitz` fährt 7 echte Prüfungen und merkt sich den Stand je
Maschine + Repo (`~/.claude/to-spawn/waechter/probesitz/<owner_repo>.json`, Ordner
über `TO_SPAWN_WAECHTER_ORDNER`). `setup --zeigen` und jedes Setup-Ende hängen den
Block „Probesitz (7 Punkte)“ an. Rot = Grund + „fehlt noch: …“, nie nur ein Kreuz.

| # | Punkt | Prüfung |
|---|---|---|
| 1 | Login trägt | `claude auth status` → `loggedIn` |
| 2 | Wegwerf-Session: Mini-Commit + Push | Wegwerf-Ticket per `gh issue create`, Worktree `wt-<N>`, `bau.py <N> --probesitz` (claude -p, Sonnet), Zweig `probesitz-<N>` auf origin mit Commit `(#N)` |
| 3 | Playwright gegen Staging | `staging.url` (oder `adresse=` aus `staging.zugang_datei`) + `/login` antwortet 200; Zugang `nutzer=`/`passwort=` oder `user:pass` |
| 4 | Sandbox sperrt außerhalb Worktree | `srt --settings … -- touch` innen Exit 0, außen ≠ 0 und keine Datei (`sandbox.modus aus` ist nur ein Hinweis) |
| 5 | Bau-Log-Zeile mit Token | aus dem Wegwerf-Lauf: `session_ende` mit `tokens.gesamt > 0` |
| 6 | Künstlicher Handoff startet Folge-Session | aus dem Wegwerf-Lauf: `handoff` + `session_start` mit `staffel = 2` (Hook `scripts/hooks/staffel_stop.py` im Repo, fehlt er, greift die Skill-eigene Kopie `skripte/hooks/staffel_stop.py` — die Repo-Kopie hat Vorrang) |
| 7 | Mail „Probesitz grün“ | nur wenn 1–6 grün; Art `probesitz_gruen` über `mail.befehl`, geht auch bei `nur_kritisch` |

- Punkte 2/5/6 sind EIN Lauf (bis 15 min). Ticket, Fern-Zweig, Worktree und lokale
  Zweige werden immer aufgeräumt (`gh issue close`, `git push --delete`, `worktree remove`),
  auch bei Fehlern.
- `--punkt N` (mehrfach) prüft nur diese Punkte, `--zeigen` zeigt nur den Stand,
  `--modell` wählt das Modell der Wegwerf-Session, `--runner claude|agy` wählt das Werkzeug (#660;
  für `agy` prüft Punkt 1 `agy models` und Punkt 5/6 nutzen das `agy`-Transkript bzw. die
  `bau.py`-Staffel-Übergabe).
- Exit 0 = 7/7 ✓ · 1 = mindestens ein ✗ · 2 = Konfig/Repo unlesbar.
- Jeder Lauf trägt eine Lauf-Kennung; Punkt 7 geht nur raus, wenn 1–6 im SELBEN Lauf grün
  waren (`--punkt 7` allein = Rot „Punkte aus älterem Lauf“). Die Wegwerf-Session bekommt
  `claude -p --allowedTools "Bash(git *)" "Bash(mkdir *)" Write Edit Read` — auch ohne
  `bypassPermissions`. Aufräum-Fehlschläge (Ticket offen, Zweig bleibt) stehen im Beleg von Punkt 2.
- Konfig: `"staging": {"url": "", "zugang_datei": ""}` (Staging-Nest #211).

## Konfig `.to-spawn/config.json`

Fehlt die Datei, gelten die Vorgaben aus `to_spawn/config.py`:

```json
{
  "ziel_default": "srv",
  "terminal": "wt",
  "ssh_ziel": "bau-server",
  "runner": "claude",
  "modelle": {"ticket": "claude-opus-5", "ticket_leicht": "claude-sonnet-5",
              "waechter": "claude-fable-5-1"},
  "effort": {"ticket": "medium", "ticket_leicht": "low", "waechter": "low"},
  "staffel": {"modus": "eltern", "grenze_k": 240, "max_staffeln": 3},
  "mail": {"ziel": "", "nur_kritisch": true},
  "staging": {"url": "", "zugang_datei": ""},
  "speicher": {"min_frei_mib": 2048, "max_sessions": 6, "staffel_s": 20}
}
```

`runner` wählt das Werkzeug für Bau-Sessions in `skripte/bau.py` (`"claude"` Vorgabe oder `"agy"`
für Antigravity; auch per `to_spawn.py setup --runner claude|agy`, `to_spawn.py probesitz --runner …`
und `skripte/bau.py --runner …` setzbar; Standardmodell bei `"agy"` ist `gemini-4-neon-high`, sofern
`modelle.ticket` kein eigenes Nicht-Claude-Modell setzt oder `--model` übergeben wird — einzige Stelle:
`to_spawn/werkzeug.py`, #660). Auf Linux und Windows lesen `sessions_stand.py`, `aufseher_stand.py`, `leiter.py` und
`bau.py` den Spitzen-Kontext und die Token-Zahlen von `agy`-Sessions aus
`~/.gemini/antigravity-cli/conversation_summaries.db` und `brain/<id>/.system_generated/logs/transcript.jsonl`.
`staffel.grenze_k` ist nur der Ticket-Schnitt (Planungs-Grenze je Ticket), keine Ablöse-Grenze:
die Ablösung einer laufenden Session hängt allein an `~/.claude/smart-zone.json` (#417).

### Fremdes Repo: diese Schlüssel setzen (L1 Etappe 1)

Die heutigen Werte des ersten App-Repos stehen nur in `to_spawn/vorgaben.py`; jedes andere
Modul liest sie über `config.lade` / `config.pfad` / `config.maschine`. Ein fremdes Repo
überschreibt, was bei ihm anders ist — fehlende Schlüssel gelten als Vorgabe.

- Repo (`.to-spawn/config.json`): `pfade.{manifeste,bau_log,agenten}`,
  `deploy.skripte[]` (`name`, `art` live/pruef, `pruef_schalter`, `fern`),
  `staging.schalter`, `befehle.wirkungskreis`, `vps.staging_log`, `worktree_basis`, `hauptzweig`.
- Maschine (`~/.config/to-spawn/maschine.json`, Env `TO_SPAWN_MASCHINE`): `rolle`
  (`"server"`/`"pc"`, optional; auf dem Bau-Server wird `--ziel srv` wie `--ziel local`
  behandelt, #408), `repos[]`
  (`slug`, `pfad`, `ticket_repo`, `worktree_basis`, optional `zweig_ticket_repo`), `staging_sperren[]`,
  `hausmeister.{wurzeln,ordner_praefixe}` und `hausmeister.geschuetzte_ordner` — Letzteres
  schützt nur zusätzlich, die eingebaute Liste bleibt immer gültig. Wurzeln mit verstecktem
  Ordner (`~/.ssh/*`) lehnt der Hausmeister ab.
  `ticket_repo` sagt, in welchem Repo die Nummer eines Helfer-Ordners mit diesem `origin` ein
  Ticket ist; die Vorgabe gibt jedem Repo seine eigenen Tickets (Skill-Ordner fragen das
  Skill-Repo, #235). Optionales `zweig_ticket_repo` je Repo (`{praefix: "<besitzer>/<name>" | ""}`,
  Klartext-Präfixe, längster Präfix gewinnt, #347) lenkt einzelne Zweig-Formen (z. B. `fix/`,
  `wip/`, `ticket/14`) auf ein anderes Ticket-Repo um oder schaltet sie mit `""` fail-closed ab;
  ungültige oder widersprüchliche Einträge halten Zweige und Ordner sicher fest. Bekannte veraltete Vorgaben zieht der Einrichter (und der Installer per
  `to_spawn.py ticket-repo --nachziehen`) selbst nach; einzelne Einträge lassen sich über
  `to_spawn.py ticket-repo <eintrag> <ticket_repo>` ausdrücklich ändern (#261). Die Nummer liest der
  Hausmeister aus Ordnername und Zweig (`ticket/<N>-…`, `l<Etappe>/<N>[a-z]-…`, Formen nur in
  `hausmeister._ZWEIG_FORMEN`; Zweig + origin → Ticket-Repo + Nummer nur über
  `hausmeister.zweig_zu_ticket`); Ordner ohne Nummer räumt er erst, wenn 24 h nichts geändert
  wurde und alles auf `origin` liegt.

Der Prüf-Test `tests/test_feste_namen_l1.py` bricht den Build, sobald im Skill-Code ein
fester Name oder Pfad auftaucht (`duoplus`, `Shavy72/`, `docs/agents/manifests`,
`docs/agents/bau_log`, `scripts/bau.py`/`wache.py`, Heim-Pfade). Muster und Ausnahmen
stehen nur dort; jede Ausnahme nennt Datei, Muster, Höchstzahl der Zeilen und Grund.

## Speicher (#257 Paket B)

Lehre aus dem OOM-Absturz 21.09. (16 GB, kein Swap, 12 Sessions): `to_spawn/speicher.py`
misst freien/gesamten Arbeitsspeicher hinter der gemeinsamen Schnittstelle
`system_speicher_mib` (Linux `/proc/meminfo`, Windows `GlobalMemoryStatusEx`, #284) und
zählt laufende Bau-Sessions (`claude`/`agy`, Linux über `/proc`, Windows über
`prozessbaum.prozesse`).
Vor jedem Claude-Start fragen `bau.py`/`wache.py` (`speicher.platz_frei_hier`, eigene
tmux-Sitzung aus `TMUX`), `spawn_srv.sh` (`to_spawn.py speicher --sitzung spec-<S>`) und der
Aufpasser (`speicher.platz_frei(konfig, sitzung=…)`); voll → kein Start, Exit 5 (Skripte) bzw.
Fenster in diesem Tick ausgelassen (Aufpasser, nächster Tick prüft neu). Gegen `max_sessions`
zählen nur Claude-Sessions der eigenen Spec-Sitzung (#409); zusätzlich gilt die Rechner-Grenze
12 je 16 GB `MemTotal` über alle arbeitenden Claude-Sessions (kein Konfig-Wert, unabhängig
von `max_sessions`, #284), insgesamt (still + arbeitend) 24 je 16 GB. Ohne Sitzung oder wenn tmux nicht antwortet, zählt der ganze Rechner gegen
`max_sessions`. Grenzen im Konfig-Feld `speicher`:
`min_frei_mib` (2 GB Mindestmaß, maschinenweit), `max_sessions` (Obergrenze 6 je Spec-Sitzung und 16 GB), `staffel_s`
(20 s Pause zwischen zwei Fenster-Starts, `to_spawn.py speicher --staffel`). Messung
nicht verfügbar oder `/proc` unlesbar = kein Urteil = frei. Test-Tür: `TO_SPAWN_SPEICHER_MEMINFO` /
`TO_SPAWN_SPEICHER_PROC` zeigen auf Attrappen (die Suite setzt sie in `conftest.py` auf
„immer frei“). Das Nest legt dazu Swap (4 GiB, Lehre #887 / App #1184), `tmux-bau.service`
und `ssh.service` mit `OOMScoreAdjust=-900`, getrennte cgroup-Slices (`bau-sessions.slice`
mit `MemoryHigh=10G`/`MemoryMax=12G` + `systemd-oomd` vs. `bau-gate.slice` mit `MemoryMax=6G`)
sowie `bau-wiederaufnahme.service` (`to_spawn/wiederaufnahme.py`) an — Abschnitt 5b in
`nest_server.sh` (Details & Abnahme-Messprotokoll: `docs/BAU_SERVER_SPEICHERSCHUTZ.md`).
Bau-Sessions laufen auf Linux über `speicher.slice_praefix` in `bau-sessions.slice` mit
`choom -n 300` (einmaliger Rückfall ohne Slice bei sofortigem Fehlstart).

## Test

Volle Suite: `bash skripte/suite.sh` (einziger Standard-Aufruf: auf Linux `-n <4..8>` nach
CPU-Kernen — 8 Worker auf dem 8-Kern-Bau-Server, überschreibbar per `TO_SPAWN_SUITE_WORKER` oder
`-n <N>` — mit `--dist worksteal`, Exit-Code von pytest; weitere Argumente wie `--durations=25`
gehen an pytest). Tests mit echtem angemeldetem `claude`-Login tragen den Marker
`@pytest.mark.braucht_claude_login` (im Standard-Lauf sauber übersprungen, gezielt zuschaltbar
über `TO_SPAWN_MIT_ECHTEM_CLAUDE=1`, #353). Auf Linux setzt das Skript ohne vorgegebenes `TMPDIR`
die Variablen `TMPDIR`/`TEMP`/`TMP` aus der einen Konfig-Stelle (`to_spawn.temp_ordner`, Vorgabe
`~/tmp-bau` auf der Platte statt RAM-`tmpfs`), `tests/conftest.py` isoliert `TMPDIR`/`tempfile.tempdir`
je Test im eigenen `pt-*`-Baum, räumt grüne `tmp_path`- und Autouse-Hilfsordner sofort sowie in der
Suite (`TO_SPAWN_SUITE_BASETEMP_RAEUMEN=1`) den eigenen `pt-*`-Ordner auch nach Exit != 0 ab, und
der Hausmeister räumt im Takt auch tote markierte `pt-*`-Reste (#355/#353). Nur im Klon: sie sammelt `tests/`, `review/` und
`skripte/test_*.py`; im installierten Skill fehlt die Wurzel-`conftest.py`, dort bricht sie mit
Exit 64 ab. Weg-Test gegen ein Wegwerf-Repo mit Bare-Remote. Gestellt sind nur zwei Programme:

1. `claude` (`tests/hilfen/fake_claude.py`) — die Session selbst.
2. `gh` (`tests/hilfen/gh_stub.py`, über `TO_SPAWN_GH_STUB`) — GitHub ist ein
   externer Dienst; ohne diese Variable läuft echtes `gh`.

Alles andere (CLI, Manifest-Prüfung, Bau-Log, Hooks, Staffel-Schleife, Git) läuft echt.

## Offene Punkte

- Setup-Wizard, Werkzeug-Inventur, Nest-Bau, Staging, Mail und
  Remote Control fehlen (bewusst, eigene Tickets der Spec #202).
- Deploy-Statusdatei: `safe_deploy_vps.sh` (DuoPlus-Repo) schreibt sie, `deploy-status`
  überträgt sie als `deploy_phase` ins Bau-Log (#207). Andere Repos brauchen dafür ein
  eigenes Deploy-Skript mit demselben Zeilenformat.
- `spawn` ist nur Delegation; `spawn_srv.ps1`/`spawn_local.ps1` kennen die Staffel
  noch nicht — sie starten `bau <N>` des Repos, nicht `bau_loop.run_ticket`.
- Token im Bau-Log (#238): `kontext.spitze` = größter Kontext eines Aufrufs
  (input + cache_read + cache_creation), `ist_k` = Summe dieser Spitzen je
  Hauptsession (eine Session = ihre Spitze), `spitze_k` = größte Einzelspitze
  (Spalte „Token“ in `sessions`), `sub_spitze_k` = größte Subagenten-Spitze.
  `verbrauch_k` summiert alle `usage`-Felder inkl. Cache-Lesen — ein Verbrauchsmaß,
  nie eine Kontextgröße. Alte Zeilen ohne `kontext` zählen nicht; `to_spawn.py
  umrechnen --ticket <N>` hängt den Wert aus dem Transkript an.
- Marker-Weg braucht den echten Beweis mit laufender Claude-Session (Probesitz).
