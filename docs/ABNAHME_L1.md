# Abnahme L1 USB-Stick — Belege

Stand 05.12.2026 11:20 (Europe/Berlin): Skill-main `0ca332c` (PRs `#1037`, `#1042`–`#1051`, alle 9/9 CI Linux + 4× Windows sowie `main`-CI 5/5 grün gemergt und ohne `--erzwingen` auf Bau-Server und Windows-PC installiert, `dirty: nein`). Sowohl die **Linux-Bau-Server-Seite** (**Probe-Lauf 10**, `-mit` mit `claude` + `-ohne` mit `agy`) als auch die **Windows-11-PC-Seite** (**Probe-Lauf 11C**, Spec A mit `agy` + Spec B mit `claude` im selben Repo) sind jetzt komplett live bewiesen: **M1, M2, M3, M4, M5 (Linux+Windows), M6 (Linux+Windows, 0 Reste inkl. Auto-Tab-Schließen), M7 (Linux+Windows), M10, M11, M12, M14, M15** vollständig **belegt**. Offen bleiben ausschließlich die getrennt geführten App-Repo-Abnahmen (`M8`, DuoPlus-Teil von `M9`/`M13`) sowie die 3 geparkten Nicht-Blocker-Issues (`#1041`, `#982`, `#875`).

Älterer Haltepunkt 22.11.2026 04:05 (Server-Uhr): Skill-main b4be778, auf dem Bau-Server installiert b4be778 (Install Exit 0),
volle Suite unter Linux 2779 passed, 66 skipped, 18 xfailed, 0 rot (`~/systemcheck-1119/main_voll_b4be778.txt`).
Der Bau ruht; die M-Urteile unten sind nicht neu bewertet, die Belege darunter stammen vom 21.11.
Offen am Haltepunkt: 250 (Issue 149 Rest, Fix-Runde 3), 233 und 265 (Linux-Lauf + Merge), 255 (im Review),
Issue 214 Teil B (Review-Hook: Teil A gemergt, #237).

Älterer Stand: 21.11.2026 21:25 (Server-Uhr), Skill-main aaaab24 (über c2f4c07: Doku + Mess-Skripte `messung/`), installiert
auf dem Bau-Server c2f4c07 (21.11. 21:06). Belegdateien liegen auf dem Bau-Server unter
`~/systemcheck-1119/` (Abnahme-Läufe in `~/systemcheck-1119/abnahme_l1/`).

Urteile: **belegt** · **teilweise** · **abweichend** (Soll anders erfüllt, mit Grund) · **offen** (mit Issue).

## Etappe 1 „Fertig“ (Messlatte: Schnitt Etappe 1, Abschnitt 4)

| # | Soll | Befehl | Beleg | Urteil |
|---|---|---|---|---|
| F1 | Prüf-Test „keine festen Namen“ grün | `python -m pytest tests/test_feste_namen_l1.py -q` | PR 78: rot 7 failed (`rot_l1_p6b.txt`), grün 18 passed (`gruen_l1_p6b.txt`), grün auf c2f4c07 (installiert). Auf main aaaab24 **rot**: 1 failed, 3 passed, EXIT 1 — `test_jeder_code_ordner_wird_gescannt`: `['messung'] == []` (Ordner `messung/*.py` aus PR 82 nicht im Scan). Dateiname weicht vom Schnitt ab (`test_feste_namen_l1.py`). | belegt für c2f4c07; main rot → #113 |
| F2 | Ganze Skill-Suite grün | `python -m pytest tests -q -n 4` auf c2f4c07 | Bisher nur Auswahl-Lauf: 956 passed, 10 skipped, 4 xfailed, EXIT 0, 362 s (`main_pruef_c2f4c07.txt`). Voll-Lauf 2026-11-21 auf af86b29: 2346 passed, 48 skipped, 17 xfailed, 0 failed, EXIT 0, 378 s (`~/systemcheck-1119/main_voll_af86b29.txt`). | erfüllt |
| F3 | Frischer DuoPlus-Klon: `einrichten` legt `stand.json` an, `--pruefen` Exit 0 „alles da und aktuell“, `git status` leer | `git clone --shared --no-tags ~/duoplus-leit ~/wt/probe-klon-l1`; `to_spawn.py einrichten`; `… einrichten --pruefen; echo $?`; `git status --short` | `einrichten` EXIT 0, `stand.json` angelegt (nur `!! .to-spawn/stand.json` ignoriert, `git status` leer). `--pruefen` **EXIT 3**: `weiterleitungen: grosse_luecke — veraltet (getrackt): scripts/_to_spawn_weiterleitung.py, scripts/capo.py`. Ursache: App-Fassung hat `lade_skript` (App 9764fe348, #583, Zeile 58–68, genutzt `scripts/wirkungskreis.py:581`), die Skill-Vorlage nicht; `capo.py` nur Docstring Zeile 1. Gegenprobe mit Vorlagen-Dateien: `--pruefen` EXIT 0 „alles da und aktuell“ (`einrichten_pruefen_gegenprobe.txt`). Label `checkpoint:human` nur mit GitHub-origin prüfbar (Klon von lokalem Pfad: Lücke; nach `remote set-url` da_aktuell). | offen → #111 |
| F4 | Zweiter `einrichten`-Lauf: alles `da_aktuell`, `stand.json` unverändert | `stat -c %Y .to-spawn/stand.json` vor/nach zweitem Lauf | Lauf 2 EXIT 0, mtime 1795292102 → 1795292102, sha256 gleich; mit GitHub-origin erneut: 1795292169 → 1795292169. Einzige Nicht-`da_aktuell`-Zeile: Weiterleitungen (F3). `stand.json.skill_stand` ist leer (installierte Kopie ohne `.git`, `einrichten.py:_skill_stand`). | belegt (skill_stand leer → #89) |
| F5 | Baustein-Version erhöht → nächster `spawn --dry-run` zieht nach | `stand.json` `gh: 1 → 0` (simuliert älteren Stand); `to_spawn.py spawn 969 --ziel local --dry-run`; danach `to_spawn.py einrichten` | Dry-run EXIT 0, meldet `gh: veraltet`, schreibt nichts (sha256 gleich). `einrichten` EXIT 0: `gh: nachgezogen`, nur dieser Baustein. Der echte `spawn` ruft genau dieses `einrichten` zuerst (`to_spawn.py:688-692`), der Probelauf nur prüfend (`to_spawn.py:685-687`). | abweichend: dry-run zeigt nur, Nachziehen beim echten spawn |
| F6 | Wegwerf-Repo ohne `scripts/` und `.to-spawn/`: `spawn <S> --ziel local\|srv --dry-run` bricht nicht wegen fehlender Weiterleitungen ab; Fern-Befehl nennt Skill-`spawn_srv.sh` | `~/wt/probe-leer-l1` (nur Manifest `spec-969.json`); `spawn 969 --ziel local --dry-run`; `… --ziel srv --dry-run` | local: EXIT 0, Befehl `bash ~/.claude/skills/to-spawn/skripte/spawn_srv.sh 969 --dry-run`, nichts geschrieben. srv: EXIT 2 `Ziel Server braucht server_repo in .to-spawn/config.json` (Konfig-Pflicht, keine Weiterleitung). Mit nur `{"server_repo": …}`: EXIT 0, Fern-Befehl `… else cd … && TO_SPAWN_REPO="$PWD" bash ~/.claude/skills/to-spawn/skripte/spawn_srv.sh 969 --dry-run`. Im DuoPlus-Klon `--ziel srv --dry-run` auf dem Bau-Server EXIT 3: App-`scripts/hooks/skill_stand_wache.py` fragt `ssh bau-server` (#44, #89). PC (`spawn_local.ps1 -DryRun`, `install.ps1`) nicht prüfbar vom Server. | teilweise (PC offen → #68; srv im App-Klon → #89) |
| F7 | `aufpasser --trocken` und `aufraeumen --trocken` = Entscheidungen von 7c1500c | Vorher/nachher-Läufe beim Install c2f4c07 | Install 0cafd14 → c2f4c07: 0 geänderte Entscheidungen (`install_c2f4c07_diff_aufraeumen.txt`, nur Zeit/Zahlen; aufpasser nur Umgebungs-Unterschiede). Gegen 7c1500c nicht anwendbar: #1536 ändert Hausmeister-Entscheidungen bewusst. Lücke: der echte Cron-Lauf 21:15 hatte `68 Fehler`, die der Trockenlauf nicht zeigt — Ursache war der Probe-Eintrag aus F3 in `~/.config/to-spawn/maschine.json` (`_ticket_repo()` mit Eintrag `None`, ohne `Shavy72/duoplus-management`); Eintrag entfernt. | abweichend → #112 |

## Windows (Issue 68)

| # | Soll | Beleg | Urteil |
|---|---|---|---|
| W1 | Suite sammelbar | `gruen_l1_p7a.txt` (Linux-Simulation), P7b 497 passed | belegt (Linux-Simulation) |
| W2 | Windows-Lauf am PC | 4-Shard-Windows-CI grün (`main 0ca332c`, Run `47501406231`) + echter lokaler Windows-11-PC-End-to-End-Durchlauf **Probe-Lauf 11C** (Spec A `agy` + Spec B `claude`, siehe unten) | **belegt** |

## Abnahme M1–M15

| # | Soll | Beleg | Urteil |
|---|---|---|---|
| M1 | Probe-Repo auf Bau-Server bis Staging, ohne Eingriff | **Probe-Lauf 10 (05.12.2026, Bau-Server, Skill `50c0261` → M6 `6af7965`, Abschnitt „Probe-Lauf 10“ unten):** `-mit` (`runner: claude`) und `-ohne` (`runner: agy`) komplett autonom von Ersteinrichtung (`einrichten --pruefen` Exit 0) bis Staging (bzw. `pruefen_komplett.py` 25/25 OK + Rauchtest in `3,48–3,59 s`, `0` `gate-fehler`) und nach „passt“ in `59–68 s` live — **0 Eingriffe, 0 System-Anomalien**. | **belegt** (Linux Bau-Server, `claude` + `agy`, mit & ohne Staging) |
| M2 | dasselbe am Windows-PC (`--ziel local`) | **Probe-Lauf 11C (05.12.2026, Windows-11-PC, Skill `4169622` → `0ca332c`, Abschnitt „Probe-Lauf 11C“ unten):** Spec A (`#1`, `runner: agy`, `mit-staging`) komplett autonom von uninitialisiertem Repo (`einrichten` + `spawn 1 --ziel local`) über `#2` → `#3` (inkl. M5-Absturz-Test) bis Staging `:18672` HTTP 200, Live `:18673` HTTP 200 (`+56 s` nach „passt“), volle Abschluss-Kette inkl. Folge-Ticket `#15` bis `spec-schliessen 1` (`CLOSED`). Spec B (`#25`, `runner: claude`, `mit-staging`) im selben Repo komplett autonom von `spawn 25 --ziel local` über `#26` (in `8 min 23 s`, Worktree `C:/dev/wt/to-spawn-probe-11-win/wt-26`) bis Staging `:18672` HTTP 200 (überlebt `sitzungsjob.py` nach `bau 26`-Ende!) und Live `:18673` HTTP 200 (`+2 min 22 s` nach „passt“) — **0 Eingriffe**, beide Runner (`agy` + `claude`) live am Windows-PC bewiesen. | **belegt** (Windows-11-PC, `agy` + `claude`, mit Staging) |
| M3 | zweite Spec: Einrichter „alles da“ | **Probe-Lauf 11C Spec B (05.12.2026, Windows-11-PC, Skill `0ca332c`):** Zweite Spec `#25` im bereits eingerichteten Repo `to-spawn-probe-11-win` nach Abschluss von Spec `#1`: `to_spawn.py spawn 25 --ziel local` Exit 0 (`58,77 s`), alle bestehenden Bausteine (`konfig`, `worktree_basis`, `manifest`, `checkpoint_label`, `maschinen_liste`, `gh`, `venv`, `skill_aktuell`, `aufpasser_aufgabe`, `push_deploy`) sofort `da_aktuell`, `Regularien Spec #25 · alles erfüllt`, 3 Tabs (`wache 25`, `leitstand 25`, `bau 26`) gestartet. (Vorstufe F4/30.11. ebenfalls `da_aktuell`, sha256 unverändert.) | **belegt** (echte 2. Spec im selben Repo) |
| M4 | Soll-Liste +1 Baustein → Spawn zieht nach | **Probe-Lauf 11C Spec B (05.12.2026, Windows-11-PC, Skill `0ca332c`):** In `.to-spawn/stand.json` Baustein `gitignore: 1 → 0` zurückgesetzt; der echte `to_spawn.py spawn 25 --ziel local` erkannte die Veraltung automatisch und meldete `gitignore: nachgezogen — Laufdateien ignoriert` (alle übrigen Bausteine `da_aktuell`), ohne Abbruch oder Handarbeit. (Vorstufe F5/30.11. dry-run + `einrichten` ebenfalls grün.) | **belegt** (echter `spawn` zieht nach) |
| M5 | Bau-Session + Aufseher beendet → Ablösung | **Linux (Probe-Lauf 10A, 05.12.2026, Bau-Server):** `00:35:28` beide tmux-Fenster `bau 4` + `wache 1` hart beendet (`0` Prozesse) → Linux-Aufpasser startete `wache 1` (`00:46`, `+10,5 min`) und `bau 4` (`00:47`, `+11,5 min <= 15 min`); ab PR `#1044` läuft Linux-Cron im `*/5`-Takt. **Windows (Probe-Lauf 11C Spec A, 05.12.2026, Windows-11-PC, Skill `4169622`):** `07:33:36` sowohl `wache 1` als auch `bau 3` + `agy` hart gekillt (`0` Prozesse) → geplante Windows-Aufgabe `to-spawn Aufpasser` (alle 5 min, ohne Admin) holte ohne Eingriff `wache 1` um `07:34:06` (**`+30 s`**), `bau 3` um `07:35:46` (**`+2 min 10 s`**) und `agy` mit vollem Handoff-Kontext um `07:36:09` (**`+2 min 33 s <= 15 min`**) zurück; `#3` schloss `07:44:14` sauber ab. | **belegt (Linux + Windows, <= 15 min)** |
| M6 | keine Reste nach Abschluss | **Linux (Probe-Lauf 10A + 10B, 05.12.2026, Skill `6af7965`, PR `#1045`):** `spec-schliessen 1` schloss `#1`, stoppte Übungs-Staging + Live, löschte `wt-4` + leeren Ordner `~/wt/to-spawn-probe-10-*`, löschte alle lokalen + Remote-`ticket/*`-Zweige und schloss tmux (`0` Fehler, `0` Reste). **Windows (Probe-Lauf 11C Spec A auf `4169622` + Spec B auf `0ca332c`, PRs `#1049`/`#1050`/`#1051`):** `to_spawn.py spec-schliessen 25` Exit 0 → Spec `#25` `CLOSED`, `1` Worktree (`wt-26`) + Basis-Ordner `C:/dev/wt/to-spawn-probe-11-win` vollständig weg, `1` lokaler + `2` Remote-`ticket/*`-Zweige gelöscht, `.to-spawn/sessions/` leer (`3` Laufzeit-Spuren weg), Übungs-Staging `:18672` + Live `:18673` gestoppt, **beide Windows-Tabs `leitstand 25` + `wache 25` automatisch geschlossen (`[59224, 36024]`)**, `0` Prozesse, `0` Fehler; `to-spawn Aufpasser` meldet für geschlossene Specs `Spec ist geschlossen — kein Neustart` (0 Zombie-Starts). | **belegt (Linux + Windows, 0 Reste)** |
| M7 | Abschluss-Paket, null Rückfragen | **Linux (Probe-Lauf 10A + 10B, 05.12.2026):** Vollständige Abschluss-Kette (Rundschau, Thermo-Review `0 hoch`, Rückblick, PRs `#18/#19/#20` bzw. `#11/#12/#13`, Schluss-Kommentar), `0` Rückfragen. **Windows (Probe-Lauf 11C Spec A, 05.12.2026, Skill `4169622`):** Vollständige autonome Abschluss-Kette (Abnahme-Belege PR `#12`, Rundschau PR `#13`/`#20`, KI-Selbstprüfung 10/10 + selbst gefundenes Folge-Ticket `#15` autonom durch `agy` gebaut/geschlossen PR `#18`, Selbstprüfung 13/13 PR `#21`, Live-bereit PR `#19`, Aufbau-Prüfung/Thermo PR `#22`, Rückblick PR `#23`, Abschluss-Paket PR `#24`, autonomes `spec-schliessen 1` `08:30:42`) — **0 Rückfragen** an den Menschen. | **belegt (Linux + Windows, 0 Rückfragen)** |
| M8 | DuoPlus echte Spec + roter App-Zweig hält Skill nicht auf | – (App-Repo + Bau-Server) | noch nicht geprüft |
| M9 | Prüftor-Zeit < 5 min; DuoPlus vorher/nachher | Probe-Teil Windows-PC 30.11.2026 (Skill `1f89610`, siehe Abschnitt „Windows-PC-Nachweis 30.11.2026“): `pruefen HEAD~1 HEAD` nach kleiner Änderung 2,8–10,9 s (Urteil, ohne Push/Schlange). DuoPlus vorher/nachher braucht App-Repo + Bau-Server-Schlange (siehe M13). | teilweise (Probe-Repo lokal < 5 min; Push→Urteil + DuoPlus offen). Probe-Lauf 8: 4 grüne Prüf-Läufe 8,4–8,6 s (`.to-spawn/pruef/protokoll.jsonl`), Push-Zeitpunkt nicht protokolliert |
| M10 | `pruefen` in Python- und Node-Probe, Server + Windows | Windows-PC 30.11.2026 (Skill `1f89610`, siehe Abschnitt „Windows-PC-Nachweis 30.11.2026“): je frisches Repo ohne Vorarbeit (`git init`, 1 Code-Commit). Python: `to_spawn.py pruefen HEAD~1 HEAD` Exit 0, Urteil `grün`, 10,9 s, Stufen `sofort` (ruff) → `auswahl` 1 betroffener Test, Protokoll `.to-spawn/pruef/protokoll.jsonl`. Node: Exit 0, Urteil `grün`, 4,8 s, `sofort` übersprungen „Werkzeug fehlt (eslint)“, `voll` über `npm test` („scripts.test ist nicht vitest“), Protokoll geschrieben. Bau-Server 30.11.2026 18:16 UTC (Skill installiert `1f89610`, `dirty: nein`; Python 3.13.5, Node v22.23.2, Last 1,97), je frisches Repo per `git init` unter `mktemp -d /tmp/m10-probe-XXXX`, 1 Code-Commit, danach gelöscht: Python `pruefen HEAD~1 HEAD` Exit 0, Urteil `grün`, 1,8 s, Stufen `sofort` (ruff E9/F63/F7/F82) → `auswahl` „1 betroffene Tests“, Ort `lokal` („genug Speicher … 9,7 GB frei“), Protokoll `.to-spawn/pruef/protokoll.jsonl`. Node: Exit 0, Urteil `grün`, 1,3 s (`gesamt_s 0,86`), `sofort` übersprungen „Werkzeug fehlt (eslint)“, `voll` über `/usr/bin/npm test` („scripts.test ist nicht vitest“), Protokoll geschrieben. | belegt (Windows + Bau-Server) |
| M11 | Kleinste Prüfung, drei Fälle | Windows-PC 30.11.2026 (Skill `1f89610`, siehe Abschnitt „Windows-PC-Nachweis 30.11.2026“), Python-Probe, je `pruefen HEAD~1 HEAD` Exit 0, Grund im Protokoll: (1) nur `README.md` → mit `pruefen.doku_pfade` in `.to-spawn/config.json`: kein Test, `voll` nicht gelaufen, Grund „nur Doku“, 2,8 s; ohne diese Angabe sicherer Voll-Lauf „R1: Nicht-Code-Datei geändert (README.md)“, 4,1 s. (2) kleine Code-Änderung `rechner/__init__.py` → `auswahl` 2 betroffene Tests, 4,6 s. (3) `requirements.txt` → `voll`, Grund „R3: Prüf-Konfig/Abhängigkeit geändert (requirements.txt)“, 4,3 s. | belegt (Doku-Fall braucht `pruefen.doku_pfade`, sonst bewusst voll) |
| M12 | ≥ 20 absichtliche Fehler, 0 übersehen (DuoPlus ggf. „nicht anwendbar, weil keine Auswahl läuft“, siehe Plan-Stand) | **Probe-Repo (Pflicht-Nachweis, 3b-2b #104, PR #955 / `f99a79e`):** zweite, vorher unbekannte Fehlerreihe (`messung/fehler_reihe_2.py`, 26 Fehler: 16 Python + 10 Node, alle 4 Pflicht-Klassen Daten-Datei, Template, dyn. Import, `mock.patch`-String) gegen eingefrorene Regeln `regeln@fd7e49f` → `26/26` voll rot ⇒ `26/26` `to_spawn.pruef.pruefen` rot, **0 übersehen** (Gegenprobe Auswahl roh: `11/26` übersehen; `docs/PRUEFTOR_VERGLEICH.md` Abschnitt 4.2, `tests/test_fehler_reihe_2_104.py`). **DuoPlus (3b-5 #105):** **nicht anwendbar, weil keine Auswahl läuft** — Mess-Vorstufe 3b-0 (#98, Commit `cf2561a`) hat über Abbruch-Kriterium (b) (`179/302 = 59,3 % >= 50 %` R1/R3-Voll-Quote) und (c) (`3` unbefangene Fehlgriffe `1ed5b52`, `61e877f`, `0cba2e3`) den Wechsel auf Variante 3 allein (schnellerer Voll-Lauf, keine Test-Auswahl) entschieden; laut Leit-Entscheidung 21.11. 21:05 (`docs/PLAN_L1_usb_stick.md`) entfällt der Fehler-Einbau im App-Repo (0 eingebaute Fehler, kein Schein-Nachweis). Siehe Abschnitt „Etappe 3b-5 (#105): M12 DuoPlus & Bremse bei 2 gleichzeitigen Gates“ unten. | belegt (Probe-Repo erfüllt; DuoPlus nicht anwendbar, weil keine Auswahl läuft) |
| M13 | `PRUEFTOR_VERGLEICH.md`, Tempo gemessen | **`PRUEFTOR_VERGLEICH.md` + Probe-Repo (3b-6 #106):** Vergleich liegt vor; Vorprüfung (Stufe 0–3, `to_spawn/pruef/vorpruefung.py`, CLI `to_spawn.py pruefen <basis> <ziel> --vorpruefung`) + Gate-Platz-Pool (2. Platz nur bei Bremse `<= 1,5` aus #105 mit RAM-/Last-/Session-Schutz) im Skill-Repo gebaut und geprüft (`tests/test_vorpruefung_schlange_106.py`). Realer 10-Ticket-Parallellauf im isolierten Probe-Repo (`messung/m13_vorpruefung_messung.py`, Last `0,79 < 12`): Rot-Beweis `2/2` Syntax-Fehler-Tickets in Stufe 1 abgewiesen (`1,37–1,38 s`) **ohne Gate-Platz**, `2/2` Nur-Doku ohne Gate, `6` gültige Tickets über max. `2` parallele Gate-Plätze (`Median 1,73 s`, `P90 2,42 s`, max. Wartezeit `0,311 s`, `MemAvailable min 8176 MiB`, Swap-Delta `+0 MiB`, kein RAM-Riss). **DuoPlus-Schlange (ehrlich):** Mit der real gemessenen 3b-5-Bremse (`1,29×–1,34× <= 1,5×`) und 5-s-Vorprüfung (50–80 % Fangquote) sinken Wartezeiten `> 15 min` im Fahrtenbuch von `9,5 %` auf `1,6–2,0 %` und Gate-Minuten um bis zu `31 %` (`8714 → 6006`), aber **Median `121–147 s` (`> 112 s`)**, **P90 `2063–2259 s` (`> 1213 s`)** und **10-Ticket-Probe `84–94 %` Runden `> 15 min` Warten** bleiben durch den Voll-Lauf (`T_voll` Median `1838 s`) über den M13-Zielen — **Erreichbarkeit im App-Repo bleibt unbelegt** (Einbindung in App-`scripts/deploy_schlange*` erst Staging, App-Live bleibt Entscheidung des Nutzers). Siehe Abschnitt „Etappe 3b-6 (#106)“ unten. | teilweise (Probe-Repo + Rot-Beweis + Bremse `<= 1,5` belegt; M13 DuoPlus-Schwellen unbelegt / nicht erreicht, App-Staging offen) |
| M14 | Aufräumen ohne den Menschen (L4): Reste im Probe-Lauf, Hausmeister räumt, kein Lösch-Auftrag an den Menschen | Beleg #136 + #177: `tests/test_temp_ordner_136.py` und `tests/test_temp_ordner_177.py` (Bau, Aufseher und Prüf-Tür legen je Ticket/Spec markierte Temp-Ordner `t<ticket>-…` über `temp_ordner.anlegen()` an; Hausmeister räumt echte markierte Temp-Reste geschlossener Tickets aller drei Aufrufer, schützt offene/frische/laufende/ungesicherte/kopierte/Hardlink-/Symlink-/TOCTOU-Reste, Prüf-Test „kein festes `/tmp`“ grün, Schutz-Hooks blocken `aufraeumen --alles --loeschen` nicht, A24-Übergabe-Regel in `to_spawn/anleitung.py`); Altbestand `/tmp`/`/tmp/claude-*` per `tmpfs`-Neustart entschieden (#178). Live-Beleg Probe-Lauf 5 (Bau-Server, 26.11.2026, Skill-Stand `f305a07`, `~/systemcheck-1119/probe_lauf_5.md:11`): alle Probe-5-Sitzungen (`-mit` Spec `#41`, `-ohne` Spec `#61`) sowie ein eigenständiger Prüf-Tür-Lauf (`to_spawn.py pruefen origin/main HEAD` in `wt-62`, Exit 0) legten markierte Ordner unter `~/tmp-bau` statt `/tmp` an (`von="wache"`, `von="bau"`, `von="pruef"`). Nach Altern (> 24 h) der geschlossenen Tickets `#42` (`t42-kb4bw2bg`, `t42-qi0g8eeq`) und `#62` (`t62-v2dud8mp`, `t62-mz9044p2`) löschte `to_spawn.py aufraeumen --alles --loeschen` alle 4 Ordner ohne Hook-Block (`~/.claude/to-spawn/hausmeister.jsonl:176417-176420`), während offene/frische Ordner (`t41-xycdlwzi`, `t43-bqms15yp`, `t61-nz419rxc`, `t71-v1kfx1u2`) erhalten blieben. Rest-Befund „Exit 1 wegen 4 fremder Alt-Worktree-Fehler (`skill-1433/1449/1505`, `duoplus-566`)“ in #136 behoben (`cli_befehle.py`: `aufraeumen --alles` meldet Einzelfehler auf stderr/Log, endet bei sauberem Rundgang mit Exit 0, belegt in `tests/test_temp_ordner_136.py`). | belegt |
| M15 | Kaltstart-Probe (L5) | Lauf 1 (21.11.2026 Bau-Server, frische Sonnet-Session): BESTANDEN, 0 verhindernde Lücken. Lauf 3 (25.11.2026 Bau-Server, frischer Prüfer-Subagent ohne Vorwissen nur mit `docs/WIEDEREINSTIEG.md` auf Stand `f3c85b1`): Ziel, Stand, offene Pull-Requests (659, 662, 250), nächste Schritte (624, 641, 68) und Einstieg auf frischer Maschine ohne privaten Tresor ohne Abweichung wiedergegeben, 0 Geheimnisse im Dokument; Detail-Hinweise (L10-Verweis, Glossar-Begriffe, Voraussetzungen) direkt eingearbeitet. Maschinen-Pfade Bau-Server (25.11.2026, #755): `~/.config/to-spawn/maschine.json` geprüft (`sicherung.dateien` auf Leit-Übergabe + Entscheidungs-Log, `sicherung.ziel` Vorgabe Notiz-Tresor `~/obsidian/to-spawn/sicherung/<Rechnername>/`, privat; `to_spawn.py sichern --pruefen` und `--trocken` Exit 0, aktive Sicherungen vorhanden). Maschinen-Pfade Windows-PC (25.11.2026, #756): `~/.config/to-spawn/maschine.json` angelegt (`rolle: "pc"`, Repo-Pfade, `sicherung.dateien` auf Ober-Aufsicht-Übergabe + Entscheidungs-Log, `sicherung.ziel` auf privaten Notiz-Tresor `~/<Notiz-Tresor>/to-spawn/sicherung/<Rechnername>/`, privat); `to_spawn.py sichern --pruefen` (mit und ohne `OBSIDIAN_VAULT`), `--trocken` sowie zwei echte Sicherungs-Läufe (idempotent: 68 Dateien / 0 Dateien, 0 Zweige) Exit 0, aktive Sicherungen vorhanden. Lauf 4 Windows-Kaltstart-Probe (25.11.2026 Windows-PC, #756, frischer Prüfer-Subagent ohne Vorwissen/Chat/Übergabe/Tresor nur mit `docs/WIEDEREINSTIEG.md` auf Stand `7005f9c`): BESTANDEN, 0 verhindernde Lücken, 0 Geheimnisse; Ziel, Fundorte, Stand, Prioritäten und Windows-Einstieg ohne Abweichung wiedergegeben; Detail-Hinweise (dauerhafter Klon-Pfad statt `$env:TEMP`, `$HOME` für gequotetes `~`, `Get-Content -Tail 200`, `skill_aktuell: weicht_ab`, `~`-Auflösung für CLI-Argumente in `to_spawn.py sichern`) direkt eingearbeitet. Lauf 5 Abschluss-Kaltstart-Probe „vor fertig“ (28.11.2026 Bau-Server, #755, frischer Prüfer-Subagent ohne Vorwissen/Chat/Übergabe/Tresor nur mit `docs/WIEDEREINSTIEG.md` auf Stand `4d1cd96`): BESTANDEN, 0 verhindernde Lücken, 0 Geheimnisse, 0 Personennamen/feste Benutzerpfade; Ziel, Fundorte, realer Stand (`4d1cd96`, offener PR 956, alle 10 offenen Issues, Abnahme-Stand M1–M15), nächste Schritte sowie Kaltstart auf frischer Linux-/Windows-Maschine ohne Abweichung wiedergegeben; Detail-Hinweise (Status-Formulierung `#755`/M15, geschlossene Sammel-Issues 49–53, `python3`-/Bash-Rückfall-Hinweis, Mitinstallation `~/.claude/review/`, Abgrenzung Eigentümer-Vorbehalte in Abschnitt 5) direkt eingearbeitet. `to_spawn.py sichern --pruefen` am 28.11.2026 Exit 0 (0 Frische-Hinweise, 2 Muster / 5 Quellen) und `TO_SPAWN_PRUEFE_STAND_FRISCHE=1 pytest tests/test_uebergabe_sichern_145.py` grün. | belegt |

## Windows-PC-Nachweis 30.11.2026

Umgebung: Windows 11 Home 10.0.26300, Python 3.13.15, Node v24.19.0, Git Bash. Installierte Skill-Kopie war `ffde6a2`
(1 Commit hinter `origin/main`); nachgezogen per `powershell -NoProfile -File install.ps1` aus dem Klon → Exit 0,
`STAND.json` `commit 1f896106dda8`, `dirty: nein`. Installations-Sperre: „GitHub Actions grün (Linux, Stand 1f896106dda8)“,
Hinweis „pytest (windows-latest) failure, Run 46425714342 — Linux-Lauf ist grün“ (Windows-Lauf auf main rot, siehe W2/#68).

Probe-Repos frisch per `git init` unter einem Wegwerf-Ordner, ohne GitHub-origin, danach gelöscht:
Python (`rechner/` + `tests/`, `requirements.txt`, `README.md`) und Node (`package.json` mit `"test": "node --test"`).
Befehle mit installiertem Skill: `python ~/.claude/skills/to-spawn/to_spawn.py pruefen HEAD~1 HEAD`, `… einrichten`,
`… einrichten --pruefen`, `… spawn 1 --ziel local --dry-run`. Ergebnisse in den Zeilen M3, M4, M9, M10, M11.

Taktgeber #907 (ohne Admin): bereits am 28.11.2026 auf diesem PC belegt (Issue 907, Kommentar „Echter, nicht-erhöhter
Windows-11-PC-Nachweis“: `pytest tests/test_taktgeber_pc_1404.py` 19 passed, `taktgeber-einrichten` idempotent,
`schtasks` ohne `HighestAvailable`), Issue geschlossen — nicht erneut gefahren.

Nicht am PC belegbar ohne Sessions/App: M2, M5–M7 (Probe-Lauf mit Bau-Sessions, erst auf Wort des Nutzers),
M8 + DuoPlus-Teil M9/M13 (App-Repo + Bau-Server-Schlange). Bau-Server-Hälfte M10 am 30.11.2026 nachgeholt (Zeile M10).

## Probe-Lauf 11C (05.12.2026, Windows-11-PC — `agy` Spec A + `claude` Spec B)

Umgebung: Windows 11 Home, Python 3.13, Windows Terminal (`wt`), geplante Aufgabe `to-spawn Aufpasser` (alle 5 min, ohne Admin), `11,4–12 GB` freier RAM. Alle Uhrzeiten Europe/Berlin. Repo `Shavy72/to-spawn-probe-11-win` (`mit-staging`, Ports `18671/18672/18673`), nach Abschluss archiviert und lokal + aus `~/.config/to-spawn/maschine.json` bereinigt.

- **Vorlauf-Fix PR `#1049` (`4169622`, 9/9 CI + Review grün):** Behob den im Realbetrieb gefundenen Windows-Zombie-Spec-Fehler (Aufpasser weckte geschlossene/historische Specs aus alten `.to-spawn`-Spurdateien): 3 Mauern — Spec-Status-Check vor Kind-Abfrage (`_pc_offene_tickets` + `ticket_zustand.lesen(gh_repo=...)`), 24-h-Frischegrenze (`PC_AKTIV_MAX_ALTER_S = 86400`) mit Transkript-Verlängerung + `ist_direktes_skript_ziel`-Härtung in `pc_aktive_specs`, sowie lokale `.to-spawn`-Spuren-Löschung in `hausmeister.spec_aufraeumen` inkl. Symlink-/Junction-Schutz.
- **Spec A (`#1`, Tickets `#2 → #3 → #4 Abnahme`, Skill `4169622`, `runner: agy`, `mit-staging`):**
  - `07:23:14`: `to_spawn.py spawn 1 --ziel local` im uninitialisierten Repo → automatisches `einrichten` (`skill_aktuell: da_aktuell`, `aufpasser_aufgabe: da_aktuell`), 4 sichtbare Tabs (`wache 1`, `leitstand 1`, `bau 2`, `bau 3`), `0` Profil-Schatten-, `0` Zombie-Fehler.
  - `07:30:23`: `#2` (`agy`) geschlossen (PR `#6`), `bau 2` beendete sich selbst; `+29 s` später (`07:30:52`) entsperrte sich `bau 3` automatisch.
  - **Windows-M5-Absturz-Test (`+2 min 33 s <= 15 min`):** `07:33:36` `wache 1` + `bau 3` + `agy` hart gekillt (`0` Prozesse) → `07:34:06` (`+30 s`) holte `to-spawn Aufpasser` `wache 1` mit `--resume` zurück → `07:35:46` (`+2 min 10 s`) startete `wache 1` `bau 3 --sofort --repo …` neu → `07:36:09` (`+2 min 33 s`) lief `agy` mit vollem Handoff-Kontext weiter → `07:44:14` `#3` geschlossen (PR `#9`).
  - `07:46:05`: `pruefen_komplett.py` grün (`7,46 s`), Staging `:18672` HTTP 200 (`/`, `/version`, `/api/ausleihen`, `/leihliste`); `07:47:16` Abnahme bereit auf `#4`.
  - `07:48:45`: „passt“ auf `#4` → `07:49:43` (`+56 s`) Live `:18673` HTTP 200, `#4` geschlossen.
  - **M7 (0 Rückfragen):** Vollständige autonome Abschluss-Kette (`PR #12` Abnahme-Belege, `#13`/`#20` Rundschau, KI-Selbstprüfung 10/10 + autonomes Folge-Ticket `#15` durch `agy` gebaut/geschlossen `PR #18`, `#19` Live-bereit, `#21` Selbstprüfung 13/13, `#22` Aufbau-Prüfung/Thermo, `#23` Rückblick, `#24` Abschluss-Paket) → `08:30:42` autonomes `spec-schliessen 1` (`Spec #1 CLOSED`, 0 Worktrees, 0 `ticket/*`-Zweige, 0 Ports, `.to-spawn/sessions/` leer); `08:34:09` meldete `Aufpasser`: `Spec ist geschlossen — kein Neustart`.
- **Zwei letzte Windows-Befunde aus Spec A direkt als PRs behoben (je 9/9 CI + unabhängiges Review grün):**
  - **PR `#1050` (`b8980af`):** Windows-Vorgabe `worktree_basis` von `C:/dev/<Repo>` (kollidierte mit Repos unter `C:/dev/<Repo>`) auf `C:/dev/wt/<Repo>` + Selbstkollisions-Schutz gegen `_hauptrepo_wurzel`; `probe/gemeinsam/skripte/ausrollen.py` startet Staging/Live auf Windows über `Win32_Process.Create` (`ShowWindow=0`), sodass Server das Schließen von `sitzungsjob.py` (`KILL_ON_JOB_CLOSE`) sauber überleben; `tests/test_sperre_e2.py` mit `PYTHONUTF8=1` gegen cp1252-`0xf6`-Wackler gehärtet.
  - **PR `#1051` (`0ca332c`):** `pc_fenster.spec_tabs_schliessen` (angebunden an `cli_befehle._spec_schliessen` und `capo._spec_fenster_wegraeumen`, tokenbasiertes Parsing in `prozessbaum.spec_skript_nummer`/`tab_shell_passt_zu_spec`, Multi-Repo fail-closed, fremde Tabs sofort via `prozessbaum.baum_beenden`, eigener Tab verzögert über `Win32_Process.Create` + PowerShell-Hashtable + FILETIME-Startzeit-Prüfung ±2 s gegen PID-Recycling).
- **Spec B (`#25`, Tickets `#26 → #27 Abnahme`, Skill `0ca332c`, `runner: claude`, `mit-staging`, im selben Repo):**
  - `10:10:25`: `to_spawn.py spawn 25 --ziel local` Exit 0 (`58,77 s`) — **M3** (alle übrigen Bausteine `da_aktuell`, `Regularien alles erfüllt`), **M4** (`gitignore: 1 → 0` → automatisch `gitignore: nachgezogen — Laufdateien ignoriert`), **PR `#1050`** (`worktree_basis` Vorgabe `C:/dev/wt/to-spawn-probe-11-win`).
  - `10:18:48` (`8 min 23 s`): **`claude`** auf Windows baute `GET /api/statistik` im Worktree `C:/dev/wt/to-spawn-probe-11-win/wt-26` (Hauptrepo `git status` leer!), mergte PR `#29`/`#30`, schloss `#26` und beendete `bau 26` sauber selbst.
  - **PR `#1050` Sitzungs-Job-Überleben live belegt:** Auch **nach** Ende von `bau 26` antwortete Staging `http://127.0.0.1:18672/api/statistik` weiter `HTTP 200` (`{"heute": "2026-12-05", "gesamt": 6, ..., "summe": "12,00 €"}`); `10:20:36` meldete `wache 25` `#27` bereit.
  - `10:21:39`: „passt“ auf `#27` → `10:24:01` (`+2 min 22 s`) Live `http://127.0.0.1:18673/api/statistik` `HTTP 200`, `#27 CLOSED` (`PR #32`).
  - `10:59:00`: Nach der regulären 15-min-`capo`-Karenz wachte `wache 25` autonom auf (`SPEC FERTIG`) und startete die Abschluss-Kette; um `11:03:00` erreichte das Anthropic-Konto sein Wochenlimit (`resets Dec 6, 11pm`, 36 h) — `wache.py` wechselte selbstständig auf `claude-sonnet-5`, erkannte das kontoweite Limit und stoppte sauber ohne Endlosschleife.
  - **PR `#1051` + Windows-M6 (100 % Null-Reste) live belegt (`11:14:05`):** Ein einziger `to_spawn.py spec-schliessen 25` (Exit 0) schloss Spec `#25` (`CLOSED`), stoppte Übungs-Staging `:18672` + Live `:18673`, entfernte `wt-26` + leeren Ordner `C:/dev/wt/to-spawn-probe-11-win`, löschte `1` lokalen + `2` Remote-`ticket/*`-Zweige, leerte `.to-spawn/sessions/` (`3` Spuren weg, offenes `wache_25.log` sauber toleriert) und **schloss beide Windows-Tabs `leitstand 25` (`59224`) + `wache 25` (`36024`) automatisch** (`0` Prozesse, `0` Tabs, `0` Worktrees, `0` Zweige, `0` Ports, `0` Fehler).

## Probe-Lauf 10 (05.12.2026, Bau-Server Linux + Windows-Fixes)

Skill-Stand zur Laufzeit: `50c0261` (inkl. PR `#1037` Handlungs-Sperre, `#1042` `auto_install`, `#1043` Ausführungs-Kopf-Parser für `claude` + `agy`), M6-Nachweis auf installiertem Stand `6af7965` (inkl. PR `#1044` + `#1045`), danach PR `#1046` (`7844f6a`, `--stdin` gegen `WinError 206`) und PR `#1047` (`de869e6`, Windows-Multi-Repo-Prozess-Zuordnung). Alle Uhrzeiten Europe/Berlin.

- **Probe 10A (`Shavy72/to-spawn-probe-10-mit`, Linux Bau-Server, `mit-staging`, `runner: claude`, Ports 18641/18642/18643):**
  - Ersteinrichtung `to_spawn.py einrichten` + `einrichten --pruefen` → Exit 0 „alles da und aktuell“; `regularien 1` → „alles erfüllt“.
  - Start `00:27:15`; `#2` zu `00:30` (PR `#7`), `#3` automatisch entsperrt und zu `00:34` (PR `#8`), `#4` gestartet `00:33`, fertige Fenster `bau 2`/`bau 3` schlossen sich sauber selbst.
  - **M5-Absturz-Test:** `00:35:28` beide tmux-Fenster `bau 4` + `wache 1` hart beendet (`0` Prozesse) → Linux-Aufpasser holte ohne Eingriff `wache 1` (`00:46`, `+10,5 min`) und `bau 4` (`00:47`, `+11,5 min <= 15 min`) zurück; `#4` schloss `00:49` ab.
  - Staging `:18642` HTTP 200 verifiziert; `pruefen_komplett.py` in `.to-spawn/pruef/protokoll.jsonl`: `3,48–3,51 s` (`grün`, `ort: lokal`, `11,3–11,4 GB` frei, `0` `gate-fehler`).
  - Kommentar „passt“ auf `#5` `00:53:03` → Live `:18643` HTTP 200 `00:54:02` (`+59 s`), `#5` geschlossen; Aufseher lief danach Rundschau, Thermo-Review, Rückblick (PRs `#18/#19/#20`).
  - **M6-Nachweis auf `6af7965` (PR `#1045`, `04:04`):** `to_spawn.py spec-schliessen 1` schloss Spec `#1` (`CLOSED`), stoppte Übungs-Staging `:18642` + Live `:18643`, entfernte `wt-4` + leeren Ordner `~/wt/to-spawn-probe-10-mit`, löschte `1` lokalen + `4` Remote-`ticket/*`-Zweige und schloss die tmux-Sitzung `spec-to-spawn-probe-10-mit-1` (`0` Fehler, `0` Reste). Repo anschließend archiviert und bereinigt.
- **Probe 10B (`Shavy72/to-spawn-probe-10-ohne`, Linux Bau-Server, `ohne-staging`, `runner: agy`, Ports 18651/-/18653):**
  - Ersteinrichtung `einrichten --pruefen` Exit 0 „alles da und aktuell“; Start `00:37:02`.
  - `agy` baute und schloss `#2` und `#3` in `14 min` komplett autonom (0 Eingriffe); `pruefen_komplett.py`: `3,59 s` (`grün`, `25/25 OK + Rauchtest OK`, `0` `gate-fehler`).
  - Kommentar „passt“ auf `#4` `00:56:29` → Live `:18653` HTTP 200 `00:57:37` (`+68 s`), `#4` geschlossen; Rundschau, Thermo (`0 hoch`), Rückblick (PRs `#11/#12/#13`), Spec `#1` `CLOSED`, `~/wt/to-spawn-probe-10-ohne` + alle `ticket/*`-Zweige und tmux restlos weg (`0` Fehler). Repo anschließend archiviert und bereinigt.
- **Probe 10C (`Shavy72/to-spawn-probe-10-win`, Windows-PC, `mit-staging`, `runner: agy`):**
  - Erster Startversuch deckte 4 echte Windows-Bugs auf, die alle als eigene PRs (jeweils 9/9 CI inkl. 4× Windows-Shards + unabhängiges Review grün) auf `main` behoben wurden:
    - PR `#1044` (`e3bb934`): `spawn_local.ps1` / `wt_tab_befehl` starten Python direkt (immun gegen PowerShell-Profil-Schatten), `install.ps1` aktualisiert `aufseher` per AST, `starter.stabiles_windows_python()` verhindert flüchtige `uv\cache`-Pfade in geplanten Aufgaben, Linux-Aufpasser-Cron auf `*/5`.
    - PR `#1045` (`6af7965`): `spec-schliessen` nach Live inkl. technischer Live-Schranke, `staging.aufraeumen` vor Worktree-Löschung, Entfernen leerer Repo-WT-Ordner (mit NTFS-Junction-Schutz), Cross-Spec-Branch-Filter + `--force-with-lease`, fail-closed Windows-Fangnetz.
    - PR `#1046` (`7844f6a`): `hausmeister` `rev-list`/`log` über `--stdin` gegen `[WinError 206]` bei Repos mit > 2.000 Remote-Branches.
    - PR `#1047` (`de869e6`): Multi-Repo-Prozess-Zuordnung (`--repo` + `prozessbaum.prozess_repo` + fail-closed bei `len(repos) > 1` + `spawn_local.ps1` PS 5.1/7 gegen Apostroph-Pfade und Prompt-Injection gehärtet).
  - Repo `to-spawn-probe-10-win` ist für den frischen lokalen Windows-End-to-End-Lauf (M2/M3/M4) auf Stand `de869e6` vorbereitet.

## Probe-Lauf 9 (01.12.2026, Windows-PC)

Spec A = #1, Spec B = #23 im Probe-Repo `Shavy72/to-spawn-probe-9-win`. Belege unter `C:/dev/probe9/lauf2/`. Aufräum-Stand (14:43): Übungs-Live gestoppt, Probe-Prozesse beendet, Skill-Worktree entfernt (M4-Commit `aa4bdce` nie gepusht), Probe-Repo archiviert; Live B 14:32:53 = 200 (Aufseher-Takt 60 min).

| M | Urteil | Uhrzeit | Beleg | Befund |
|---|---|---|---|---|
| M1 | rot | 07:22–13:36 | `protokoll.md`, `wache_1.log`, `wache_23.log` | Eingriffe E1–E10 nötig (A2 Weiterleitungen, A3 Speicher-Gate, A5 Vertrauens-Dialog) |
| M2 | rot | 07:22–13:36 | `protokoll.md`, `konsole_wache1*.txt`, `a4_specB_1150.txt` | PC-Besonderheiten: kein tmux/Wecker (A6), Sessions enden nicht (A4), alle Claude-Sessions im Gate (A3) |
| M3 | grün | 10:40:46 → 10:41:21 | `spawn_B.log` | erstes `bau`-Fenster 35 s nach Spawn |
| M4 | grün | 10:41 | `spawn_B.log` (Commit `aa4bdce`, nicht gepusht) | „gitignore: nachgezogen“, Baustein-Version 2 erkannt |
| M5 Spec A | rot | Kill 07:40:40 / 08:15:53 | `protokoll.md` Z. 30–53 | Bau #4: Neustart 08:04:24 (23:44 min, erst nach Eingriff E3); Aufseher: kein Neustart, E5 08:45:35 |
| M5 Spec B | rot | Kill 10:52:10 → Neustart 11:19:36 | `konsole_wache23_c.txt`, `protokoll.md` Z. 80–86 | ohne Eingriff, 27,5 min (Takt 1800 s), Ziel ≤ 15 min verfehlt; Ticket-Ende 11:23:17 |
| M6 Spec A | rot | 10:35:25 | `m6_1.txt` | Worktrees wt-2…wt-6, 6+6 `ticket/*`-Zweige, Bau-Prozesse laufen, #1 offen (WinError 206, Speicherdruck) |
| M6 Spec B | rot | 14:39:07 | `m6_23.txt`, `m6_23_prozesse.txt` | B11-Aufräumen brach erneut mit WinError 206 ab: Worktrees wt-19/20/21/31/38, 5+13 `ticket/*`-Zweige, #23 offen, wache/leitstand/Aufseher liefen (Eingriffe E9/E10 mitgewertet) |
| M7 | grün | 08:50:48 / 13:30:47 | `m7_1.txt`, `m7_23.txt`, `protokolle_1/`, `protokolle_23/` | 0 Rückfragen an den Menschen; `abschluss_23.md` vorhanden |
| M9 | grün | 07:30–12:57 | `m9.csv` | Push → Merge 3–5 s je PR (Ziel < 5 min) |

Grenzwerte: Konsolen-Höchststand 90 (Grundlinie 69, +21) um 10:04; RAM-Tiefststand frei 2,3 GB um 10:04.
Anomalien A1–A7 und Eingriffe E1–E10: siehe `C:/dev/probe9/BERICHT_PC.md`.

## Probe-Lauf 8 (29./30.11.2026, Bau-Server)

Quellen: Issues `Shavy72/to-spawn-probe-8-mit` und `-ohne` (Spec #1, Tickets #2–#10, Abnahme #11, Folge-Tickets bis #40),
Ereignis-Protokoll `origin/protokoll` (`bau_log/*.jsonl`) der Probe-Repos, `<repo>/.to-spawn/pruef/protokoll.jsonl`,
`~/.claude/to-spawn/hausmeister.jsonl`. Uhrzeiten Europe/Berlin. Skill-Stand zur Laufzeit nicht protokolliert
(letzter Skill-Commit davor `aa655a4`, 29.11. 22:44; heute installiert `1f89610`, nach den Fixes #965/#967).

- `-mit`: Issues angelegt 23:05, Tickets #2–#10 zu 23:12–23:53, Teilabnahme bereit 01:33, Kritik 01:41 → Folge-Ticket #40,
  Runde 2 02:03, „passt“ 02:05, live 02:06 (`/leihliste`, `/mahnungen`, `/statistik` je 200), Spec #1 zu 02:09. Kein Eingriff.
- `-ohne`: Teilabnahme 23:54, Kritik 00:02 → #31/#32, Runde 2 00:31, „passt“ 01:01; Live-Schritt erst nach
  „passt — Server-Werkzeug ist aktualisiert, bitte Live-Schritt jetzt ausführen“ (01:42) = 1 Eingriff; live 01:47, Spec zu 01:48.
- Anomalien: 5 Prüf-Läufe Urteil `gate-fehler` in 0,02 s, Grund „Ort-Wahl: github (… laufende Bau-Session(s), Obergrenze 0 /
  Systemlast zu hoch) — kein `ort_wahl.github_befehl` konfiguriert“ (`-mit` 00:02, 00:16, 00:50; `-ohne` 01:04, 01:31;
  behoben durch #980: fehlender `github_befehl` fällt sauber auf lokal zurück; ergänzt durch #1022: `to_spawn.github_lauf`
  als GitHub-Actions-Standard mit lokalem Rückfall nur bei Gate-Fehler);
  Neustarts `-mit` #29 (23:55), `-ohne` #31 (00:17), #32 (00:18); fehlende Session `-mit` #40 vom Aufpasser gestartet (01:49).
- Reste und Rückfragen: siehe Zeilen M6, M7. Kein Beleg für M3 (Einrichter-Ausgabe), M4 (Nachziehen beim echten Spawn), M5 (Ablösung).

## Probe-Lauf 3 (24./25.11.2026, Bau-Server)

Quelle: `~/systemcheck-1119/probe_leihliste_srv_3.md` (Server-Uhr). Probe-Inhalt auf Leihlisten-Niveau, zwei Varianten:
`-mit` (Repo `~/to-spawn-probe-3-mit`, Spec 1, Tickets 2–7, Abnahme 8) und `-ohne` (Repo `~/to-spawn-probe-3-ohne`, Spec 31,
Tickets 32–37, Abnahme 38). Installierter Skill war `5fb4af9` (nicht Skill-main `168176f`), die Fixes 616/619/620 waren
im Lauf also noch nicht wirksam. Messlatte (Leitziel des Nutzers, `LASTENHEFT.md` L10, A65–A69): bestanden = null System-Anomalien;
falsches Warten (Ticket wartet auf einen schon fertigen Vorgänger) zählt als Anomalie.

**Für M1 belegt**
- `-mit`: Start-Befehl 00:39:10, Tickets 2–7 zu bis 01:09:09, Bau fertig 01:39 (60 min ab Befehl). Keine Eingriffe der Leit-Session.
- `-ohne`: Start-Befehl 01:49:21, Bau fertig 03:00 (71 min, davon ca. 36 min System-Anomalien). Zwei Eingriffe der Leit-Session (02:50:45, 02:53:22).
- Wartezeiten durch Ticket-Abhängigkeit (2 → 3/4, 5 → 6 → 7, 36 zu → 38 arbeitet < 1 min) waren zulässig.
- Messlatte nicht bestanden: `-mit` 2 Anomalien, `-ohne` 3 Anomalien.

**Anomalien**
1. `-mit`, ca. 01:08–01:14 (Skill-Issue 624, Folge 460): `bau 21` (6 Wartezyklen à 60 s) und `bau 25` (4 Zyklen) warteten auf einen Platz.
   Gesamtgrenze 18 Claude-Sessions voll, weil fertige stille Fenster `bau 3/4/5` erst vom Cron-Aufpasser 01:15 geschlossen wurden; RAM war frei.
   Kein Eingriff, löste sich selbst (ca. 6 + 4 min Leerlauf).
2. `-ohne`-Start 01:44–01:46 gesperrt („schon 18 Claude-Sessions insgesamt“, RAM 5,9 GB frei), gleiche Ursache wie 1 (624), frei nach dem Cron-Aufpasser 01:45.
3. `-ohne`, Skill-Issue 641: `bau 35` startete nicht (`bau.py 35` 02:11:04 Exit 9, „WEIGERUNG (#499)“: `~/wt/wt-35` ist schon Worktree eines anderen Repos).
   Gleiche Ticket-Nummer in zwei Repos, Worktree-Ordner hängt nur an der Nummer. Der Aufseher heilte es selbst im Tick 02:24
   (`worktree_basis` lokal gesetzt, `bau 35` 02:26 neu gestartet). Verlust 02:11:04 → 02:26 = 15 min Stillstand.
4. `-ohne`, Skill-Issue 624 + Plätze: `bau 36` und `bau 37` warteten nach „35 zu“ (02:35:23) 16–19 min auf einen Platz, obwohl der Vorgänger fertig war;
   das fertige stille Fenster `bau 35` hielt selbst einen Platz. Eingriff 1 (02:50:45): `bau 35` per `/exit` beendet. Eingriff 2 (02:53:22):
   `speicher.max_sessions: 8` lokal gesetzt (Rechner-Grenze 12 / Gesamtgrenze 24, nicht committet). Fixes: 625 gemergt (nicht installiert), 650 (Plätze 12/24) in Prüfung, 641 offen.

**Abnahme durch den Nutzer, 25.11. 04:17** (gemessen von `leit 220`; Quelle: tmux `window_activity` im 10-s-Raster + `.to-spawn/wache_1.log`).
Kommentar „abgenommen“: Issue 8 (`-mit`) 04:17:44, Issue 38 (`-ohne`) 04:17:45.

| Lauf | Fenster | erste Regung nach Kommentar | Einordnung |
|---|---|---|---|
| `-mit` | `bau 8` | +24 s | in Ordnung |
| `-mit` | `wache 1` (Aufseher) | +45 s (Wecker-Log 04:18:29) | in Ordnung |
| `-ohne` | `wache 31` | +66 s | in Ordnung (≈ 1 min) |
| `-ohne` | `bau 38` | +66 s | Issue 38 war schon 04:13 zu (Aufseher-Annahme nach 70 min) |

- `-mit`: Aufseher trug 04:18:42 „Abnahme #8 bestätigt“ ein (PR 43) und wartete korrekt auf das Live-Ja des Nutzers (Kommentar im Ticket zählt dafür nicht).
  Live-Ja des Nutzers 04:22:14 (`entscheidung-8.json`, `von: nutzer`), Wecker an `bau 8` 04:22:35 (+21 s), Issue 8 geschlossen 04:23:36
  „abgenommen und live“ mit Live-Beleg (+82 s nach Ja).
- Auffällig: zweiter Wecker „Abnahme-Issue #8: neuer Kommentar des Menschen“ an `bau 8` erst 04:20:32 (+168 s). Die Regung im Fenster `bau 8` war schon bei +24 s;
  vermutlich doppelter Weckruf, keine Wartezeit. Offen: prüfen, ob der Wecker je Empfänger getaktet ist (ca. 2 min Abstand).
- Ergebnis für diesen Schritt: keine Wartezeit im Minuten-Takt, kein Eingriff nötig.

## Etappe 3b-5 (#105): M12 DuoPlus & Bremse bei 2 gleichzeitigen Gates (`-n 4`)

Stand: 2026-11-28 (Bau-Server Linux, 8 Kerne, 16 GiB RAM, 16 GiB Swap, Last durchgehend `< 12`, alle Läufe mit `nice -n 15`). Reproduzierbares Mess- und Auswerteskript: `messung/fehler_reihe_duoplus.py` (Tests: `tests/test_fehler_reihe_duoplus_105.py`).

### 1. M12 DuoPlus — ehrlicher Beleg nach 3b-0-Entscheidung (#98)

- **3b-0-Entscheidung (`docs/PRUEFTOR_VERGLEICH.md` 4.3, `cf2561a`):** Kriterium (b) `179/302 = 59,3 % >= 50 %` (Rückblick `30/50 = 60,0 %`) und Kriterium (c) `3` nicht von R1–R3 gefangene Fehlgriffe (`1ed5b52`, `61e877f`, `0cba2e3`) lösen den Wechsel auf **Variante 3 allein** für DuoPlus aus (schnellerer Voll-Lauf, keine Auswahl).
- **M12 DuoPlus:** **nicht anwendbar, weil keine Auswahl läuft** (Leit-Entscheidung 21.11. 21:05, `docs/PLAN_L1_usb_stick.md`, 0 eingebaute Fehler im App-Repo).
- **Pflicht-Nachweis M12 im Probe-Repo (#104, PR #955):** erfüllt (`26/26` unbekannte Fehler in `messung/fehler_reihe_2.py` bei eingefrorenen Regeln `regeln@fd7e49f`, `0` übersehen; Gegenprobe Auswahl roh `11/26` übersehen).

### 2. Bremse bei 2 gleichzeitigen Gates (je `-n 4`, gemessen statt Annahme `3,0×`)

Gemessen gegen zwei getrennte, isolierte Sparse-Kopien des DuoPlus-App-Klons (Stand `b5b23086c`, Quell-Klon unverändert, 60 gleichmäßig ausgewählte reale Testdateien, 2 abwechselnde Runden nach Aufwärmlauf, `nice -n 15`, Start-Last `< 12`) sowie als Gegenprobe gegen zwei isolierte Probe-Suiten (`24` Module / `288` Tests):

| Messreihe (`-n 4`, `nice -n 15`, 2 Runden) | Einzel-Gate Median | 2 Gates parallel (Gate-Mittel / Max-Wand) | **Bremse-Faktor** (Spitze) | RSS 1 Gate (je Worker) | Summe-RSS 2 Gates | RAM frei min / Swap-Delta | Last-Spitze (1 min) | Urteil Schwelle `<= 1,5×` |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| DuoPlus-Klon (60 Testdateien, `--dist worksteal`) | **126,93 s** (128,86 / 125,00) | **169,68 s** / 178,30 s (R1 176,72/178,30; R2 161,59/162,12) | **1,34×** (1,41×) | 1535,2 MiB (~383,8 MiB) | 2963,3 MiB | 6493 MiB / +3 MiB | 11,51 | **<= 1,5× (erfüllt)** |
| DuoPlus-Klon (60 Testdateien, `--dist loadfile`) | **122,18 s** (118,84 / 125,52) | **157,72 s** / 161,02 s (R1 151,65/157,47; R2 160,76/161,02) | **1,29×** (1,32×) | 1523,2 MiB (~380,8 MiB) | 2987,2 MiB | 6504 MiB / +0 MiB | 11,38 | **<= 1,5× (erfüllt)** |
| Probe-Suite (24 Module / 288 Tests, `--dist worksteal`) | **2,90 s** (2,90 / 2,89) | **3,19 s** / 3,36 s (R1 3,36/3,36; R2 3,02/3,02) | **1,10×** (1,16×) | 397,0 MiB (~99,2 MiB) | 793,4 MiB | 8309 MiB / +0 MiB | 9,33 | **<= 1,5× (erfüllt)** |

- **Ergebnis für 3b-6:** Die gemessene Bremse liegt auf dem 8-Kern-Bau-Server bei **`1,29×–1,34×`** (statt der früheren Annahme `3,0×`) und damit unter der Schwelle `<= 1,5×` für einen zweiten Gate-Platz. Die reale RAM-Spitze im App-Klon liegt bei **`~381–384 MiB` je Worker** (bestätigt `JE_WORKER_MIB = 512` in `to_spawn/pruef/ausfuehren.py` als konservativen Deckel).
- **Ehrliche Vorbehalte:** (1) 2 parallele Gates (`8` Worker gesamt) belegen rund `3,0 GiB` RSS und heben die 1-Minuten-Last allein bereits auf `10,7–11,5` — ein 2. Gate-Platz in 3b-6 braucht daher Last-/Speicher-Freigabe (keine gleichzeitige Kern-Überbuchung mit 3 aktiven Bau-Sessions, vgl. #290). (2) Im Sparse-Ausschnitt ohne `docs/` endeten Einzel- und Parallel-Läufe im App-Klon konsistent mit Exit `1` (einzelne Tests lesen Dateien aus `docs/`); beide Vergleichsläufe fuhren exakt denselben Testsatz. Ein voller 30-Minuten-Parallel-Lauf über alle `1.920` Testdateien wurde wegen Laufzeit/Lastgrenze nicht gestartet.

## Etappe 3b-6 (#106): Vorprüfung vor der Schlange, 2. Gate-Platz & M13 DuoPlus

Stand: 2026-11-28 (Bau-Server Linux, 8 Kerne, 16 GiB RAM, 16 GiB Swap, Last `0,79 < 12`). Umsetzung im Skill-Repo: `to_spawn/pruef/vorpruefung.py` (CLI: `to_spawn.py pruefen <basis> <ziel> --vorpruefung`), Tests: `tests/test_vorpruefung_schlange_106.py`, Mess- und Auswerteskript: `messung/m13_vorpruefung_messung.py`.

### 1. Umsetzung im Skill-Repo (Vorprüfung Stufe 0–3 + Gate-Platz-Schutz)

- **Vorprüfung (`to_spawn/pruef/vorpruefung.py`):** Führt vor Eintritt in die Schlange genau Stufe 0 (Cache), Stufe 1 (Sofort-Prüfung `ruff`/ESLint + `ast.parse`-Syntax-Netz bei fehlendem `ruff` + Beleg-Schlüssel-Sperre), Stufe 2 (`nur Doku`) und Stufe 3 (betroffene Tests) aus — **nie** Stufe 4 (voller Lauf). Fremde Stände (`ziel != HEAD`) werden in einem losgelösten Temp-Worktree geprüft und garantiert wieder abgeräumt. Rückfälle (R1–R3, LF, AB) übergeben sauber an das Gate (`weiter_an_gate=True`), statt voll zu laufen.
- **2. Gate-Platz (`GatePool` / `erlaubte_gate_plaetze`):** Nur aktiv, wenn die gemessene Bremse `<= 1,5×` vorliegt (in #105 mit `1,29×–1,34×` belegt) **und** `MemAvailable >= 4096 MiB`, 1-Minuten-Last `< 6,0` sowie höchstens `2` aktive Bau-Sessions laufen. Fällt eine Schutzbedingung weg, drosselt der Pool selbsttätig auf `1` Platz (bzw. `0` Plätze bei `< 2048 MiB` frei oder Last `>= 12,0`). Bündel bleiben auf höchstens `2` begrenzt, keine Spuren nach Ordner.
- **Rot-Beweis (`tests/test_vorpruefung_schlange_106.py`):** Ein Ticket mit Python-Syntax-Fehler wird in Stufe 1 abgewiesen (`Exit 1`, `urteil: "rot"`, `zugelassen: False`, `gate_platz_belegt: False`), sowohl mit `ruff` als auch ohne `ruff` im `PATH`, und belegt **0 Gate-Plätze** (auch bei bereits belegtem Platz 1 sofortige Abweisung ohne Wartezeit).

### 2. Reale 10-Ticket-Messung (isoliertes Probe-Repo, Last `< 12`)

Ausgeführt mit `python messung/m13_vorpruefung_messung.py` (10 gleichzeitige Tickets: 2× Syntax-Fehler, 2× Nur-Doku, 4× kleine Code-Änderung, 2× R3 `requirements.txt`, Bremse-Vorgabe `1,34× <= 1,5×` aus #105):

| Kennzahl (10 Tickets parallel, Probe-Repo) | Messwert | Schwelle M13 | Urteil |
|---|---:|---:|---|
| Rot-Beweis Syntax-Fehler abgewiesen ohne Gate-Platz | **2/2** (`0` Plätze, `1,37–1,38 s`) | abgewiesen ohne Platz | **erfüllt** |
| Nur-Doku ohne Gate-Belegung | **2/2** (`1,34–1,36 s`) | kein Test-/Gate-Lauf | **erfüllt** |
| Gate-Belegungen / Spitze parallel | `6` / **max. 2** | Deckel `2` | **erfüllt** |
| Push → Urteil Median / P90 / Max | **1,73 s** / **2,42 s** / 2,42 s | `< 120 s` (Probe) | **erfüllt** |
| Längste Wartezeit auf Gate-Platz | **0,311 s** | `<= 900 s` (15 min) | **erfüllt** |
| `MemAvailable min` / Swap-Delta / RAM-Riss | **8176 MiB** / **+0 MiB** / **nein** | kein RAM-Riss | **erfüllt** |
| 1-Minuten-Last vorher → Spitze | **0,79 → 0,79** | `< 12,0` | **erfüllt** |

### 3. M13 DuoPlus — Auswertung mit gemessener 3b-5-Bremse (`1,29×–1,34×`) und ehrlicher Stand

Reproduzierbare Fahrtenbuch-Auswertung (`messung/m13_vorpruefung_messung.py --schlange <schlange>`, gleicher 14-Tage-Zeitraum bis `2026-11-21 20:20`, `672` Tickets, `T_voll` Median `1838 s`, Rüstzeit `73 s`, Seed `2026`):

| Szenario (DuoPlus-Fahrtenbuch) | Push→Urteil Median (`<= 112 s`) | P90 (`<= 1213 s`) | Warte `> 15 min` | 10-Ticket-Probe `> 15 min` | Gate-Min | M13-Urteil |
|---|---:|---:|---:|---:|---:|---|
| Vorher [VZ] / S0 seriell Kontrolle [SIM] | 223 / 209 s | 2426 / 2611 s | 9,5 % | 99 % | 8714 | Ausgangslage |
| S0 + Vorprüfung `5 s` (Fangquote `50 %`) | 146 s | 2262 s | 7,5 % | 99 % | 6874 | nicht erreicht |
| 2 Gate-Plätze, Bremse `1,34×` (#105 `worksteal`) | 209 s | 2584 s | 2,7 % | 98 % | 9602 | nicht erreicht |
| 2 Gate-Plätze `1,34×` + Vorprüfung `5 s` (`50 %`) | 147 s | 2259 s | 2,0 % | 94 % | 7244 | nicht erreicht |
| 2 Gate-Plätze `1,34×` + Vorprüfung `5 s` (`80 %`) | **121 s** | **2063 s** | **1,6 %** | 86 % | 6029 | nicht erreicht |
| 2 Gate-Plätze `1,29×` (#105 `loadfile`) + V `5 s` (`80 %`) | **121 s** | **2063 s** | **1,6 %** | 84 % | 6006 | nicht erreicht |
| Sensitivität (unbelegt): 2 Plätze `1,34×` + V `5 s` (`80 %`) + Voll `−45 %` | 101 s | 1125 s | 0,0 % | 82 % | 3495 | **unbelegt** (10-Ticket weiter `> 15 min`) |

- **Ehrliches Urteil (Erreichbarkeit unbelegt):** Vorprüfung + 2. Gate-Platz bei gemessener Bremse `1,29×–1,34×` drücken die Wartezeit `> 15 min` im Normalbetrieb deutlich (`9,5 % → 1,6 %`) und sparen `~31 %` Gate-Minuten. Die M13-Ziele für DuoPlus (`Median <= 112 s`, `P90 <= 1213 s`, `10 Tickets gleichzeitig ohne Wartezeit > 15 min`) werden mit dem heutigen Voll-Lauf (`T_voll = 1838 s`) jedoch **nicht erreicht** und bleiben **unbelegt**.
- **Grenze Skill-Repo / App-Repo:** In diesem Paket wurde ausschließlich das Skill-Repo samt Messung gebaut. Die Einbindung in die App-Schlange (`scripts/deploy_schlange*`) erfolgt getrennt im App-Repo (Staging zuerst; App-Live bleibt ausdrückliche Entscheidung des Nutzers).
- **Klärung Vorprüfung (#106) im Staging- vs. Live-Weg (#982, lesend geprüft am Bau-Server 03.12.2026):** Im Modus `SCHLANGE_MODUS=tickets` (`SCHLANGE_VORPRUEFUNG=an`) greift die Vorprüfung (`to_spawn.pruef.vorpruefung.vorpruefen`) vor dem Gate und vor der Staging/Live-Weiche für beide Wege (Staging und Live) gleichermaßen; im Modus `SCHLANGE_MODUS=master` greift sie gar nicht. Live-Beleg Bau-Server (`~/deploy-schlange/aktiv` auf `c584e76`, installierter Skill `a0725c1`): `~/deploy-schlange/klon/.to-spawn/pruef/protokoll.jsonl` enthält **56 echte Vorprüfungs-Läufe** (02.12.: 35, 03.12.: 21; alle `urteil="grün"`, `gesamt_s` Median `11,15 s`, Min `6,27 s`, Max `224,78 s`; alle `weiter_an_gate=True`). Im Fahrtenbuch `~/deploy-schlange/fahrtenbuch.jsonl` (27.11.–03.12.2026, 157 Zeilen) liefen 46 `ticket-gruen` und 39 `staging` (0 `ticket-vorpruefung-rot`); `warte_bis_master_s` misst dort jedoch erst ab erstem Sichten im Poll-Takt und nur bei `ticket-gruen` (kein Push→Urteil) und bleibt daher in `auswerten_m9_m13()` unberücksichtigt (Alt-Zeilen ohne `push_zeit`/`warte_s` bleiben ehrlich unbelegt). Nach dem Commit-Zeit-Rückfall (`protokoll.loese_push_zeit` / `commit_zeit`) ist der Skill-Teil messbar; offen bleiben das App-Ticket `duoplus-management#1638` (Merge/Deploy der expliziten Messfelder `push_zeit`/`warte_s`) und die abschließende Mehr-Tages-Abnahme nach Installation.

## Offene Punkte

- Haltepunkt 22.11.: Windows-Seite (W2, M15 Windows) hängt an 233 und 265 (Linux-Lauf + Merge); die Prüf-Abnahmen
  (M9–M13) hängen an 250 (Fix-Runde 3) und der Prüf-Reihe danach; Review-Hook-Rest an Issue 214 Teil B.
- #113 main rot: `messung/` nicht im Scan der festen Namen → F1.
- #111 Weiterleitungs-Vorlage hinter App-Fassung → F3.
- #112 Probe-Eintrag in der Maschinen-Liste legt Hausmeister still, Trockenlauf zeigt es nicht → F7.
- #89 Skill-Stand-Stempel (`skill_stand` leer, `skill_stand_wache` per ssh) → F4, F6 srv.
- #68 Windows-Lauf am PC → F6, W2.
- F2 Voll-Lauf (Leit-Session).
- Probe-Ordner bleiben stehen: `~/wt/probe-klon-l1`, `~/wt/probe-leer-l1`.
