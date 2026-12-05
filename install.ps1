# Installer für /to-spawn: Skill nach ~/.claude/skills/to-spawn (inkl. skripte/, to_spawn/, to_spawn.py),
# Alias-Skills (aliase/* → ~/.claude/skills/<alias>), Profil-Funktionen bau/aufseher/wache/sessions/leitstand,
# optional die Repo-Weiterleitungen (repo-scripts/ → <Repo>/scripts, nur fehlende) + .to-spawn/config.json.
# Jeder vorhandene Skill-Ordner (to-spawn, Alias, Kette) wird nie gelöscht, sondern nach <Skills>\_alt\<name>-<zeit> verschoben.
# Dazu die Kette: kette/skills/* → <Skills>/<name>, Regel-Blöcke kette/global/*.md → globale CLAUDE.md.
# Linux/macOS: install.sh.
# Aufruf: pwsh -File install.ps1 [-Repo <Pfad-zum-Repo>] [-Skills <Ordner>] [-ClaudeMd <Datei>] [-Profil <Datei>] [-Erzwingen]
#   -Skills    Zielordner der Skills (Vorgabe %USERPROFILE%\.claude\skills)
#   -ClaudeMd  globale CLAUDE.md für die Regel-Blöcke (Vorgabe %USERPROFILE%\.claude\CLAUDE.md)
#   -Profil    PowerShell-Profil für bau/wache/sessions (Vorgabe $PROFILE.CurrentUserAllHosts)
#   -Erzwingen Installations-Sperre bewusst überstimmen (roter/unbekannter Stand)
param([string]$Repo = "", [string]$Skills = "", [string]$ClaudeMd = "", [string]$Profil = "", [switch]$Erzwingen)
$ErrorActionPreference = "Stop"
# Ausgabe immer UTF-8 (Umlaute in Meldungen): sonst schreibt PowerShell umgeleitet in der OEM-Codepage.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$hier = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Skills) { $Skills = Join-Path $env:USERPROFILE ".claude\skills" }
if (-not $ClaudeMd) { $ClaudeMd = Join-Path $env:USERPROFILE ".claude\CLAUDE.md" }
$ziel = Join-Path $Skills "to-spawn"
$skills = $Skills
if ((Test-Path $ziel) -and ((Resolve-Path $ziel).Path -eq (Resolve-Path $hier).Path)) {
    throw "install.ps1 läuft aus dem Zielordner ($ziel) — aus dem Git-Klon starten."
}
# Python vor dem ersten Kopieren prüfen: sonst bliebe ein halber Stand (kein STAND.json, alte Alias-Skills).
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Abbruch: python fehlt — erst Python installieren, dann install.ps1 erneut starten (nichts kopiert)."
}
# Installations-Sperre vor jedem Tausch prüfen (#415, #577): GitHub Actions, sonst lokale Suite;
# rot/unbekannt → Abbruch ohne Änderung (+ Fehler-Log, bei Rot Ticket); -Erzwingen überstimmt bewusst.
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONPATH = $hier
$pruefArgs = @("-m", "to_spawn.install_pruefung", "pruefen", "--klon", $hier, "--python", (Get-Command python).Source)
if ($Erzwingen) { $pruefArgs += "--erzwingen" }
python @pruefArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

$zeit = Get-Date -Format "yyyyMMdd-HHmmss"
# Sichere-UndKopiere <name> <quellen>: kopiert erst vollständig in einen Staging-Ordner in <Skills>,
# bereinigt Caches, stempelt bei to-spawn STAND.json und tauscht danach atomar (#415).
# Ein vorhandener Ordner wird nie gelöscht, sondern nach _alt\<name>-<zeit> verschoben.
function Sichere-UndKopiere([string]$name, [string[]]$quellen) {
    $env:PYTHONIOENCODING = "utf-8"
    $env:PYTHONPATH = $hier
    $tauschArgs = @("-m", "to_spawn.install_pruefung", "tauschen", "--skills", $skills, "--name", $name, "--zeit", $zeit)
    if ($name -eq "to-spawn") { $tauschArgs += @("--klon", $hier) }
    $tauschArgs += $quellen
    python @tauschArgs
    if ($LASTEXITCODE -ne 0) { throw "Atomarer Tausch fehlgeschlagen: $name" }
}
$quellen = foreach ($f in @("SKILL.md", "README.md", "LICENSE", "to_spawn.py", "install.sh", "install.ps1", "spawn_local.ps1", "spawn_srv.ps1",
                           "to_spawn", "skripte", "repo-scripts", "aliase", "tests", "docs", "nest", "leitstand", "kette", "review-hook", "review", "review-dirigent", "probe")) { Join-Path $hier $f }
Sichere-UndKopiere "to-spawn" $quellen
Write-Host "Skill installiert: $ziel"
foreach ($aliasOrdner in Get-ChildItem (Join-Path $hier "aliase") -Directory) {
    Sichere-UndKopiere $aliasOrdner.Name @(Get-ChildItem $aliasOrdner.FullName -Force | ForEach-Object { $_.FullName })
    Write-Host "Alias installiert: $(Join-Path $skills $aliasOrdner.Name)"
}
# Kette: Skills (grill-with-docs, to-spec, ...) + globale Regel-Blöcke; alter Ordner nach _alt/, nie gelöscht.
foreach ($ketteOrdner in Get-ChildItem (Join-Path (Join-Path $hier "kette") "skills") -Directory) {
    Sichere-UndKopiere $ketteOrdner.Name @(Get-ChildItem $ketteOrdner.FullName -Force | ForEach-Object { $_.FullName })
    Write-Host "Kette-Skill installiert: $(Join-Path $skills $ketteOrdner.Name)"
}
$env:PYTHONIOENCODING = "utf-8"
python (Join-Path (Join-Path $ziel "to_spawn") "globale_regeln.py") --ziel $ClaudeMd
if ($LASTEXITCODE -ne 0) { throw "Regel-Blöcke nicht geschrieben: $ClaudeMd" }
# Ja-Sperre (PreToolUse-Hook in settings.json neben der CLAUDE.md) + Befehl `ja` nach bin/ daneben (#531)
$env:PYTHONPATH = $ziel
$jaPython = (Get-Command python).Source
$jaPythonStabil = python -c 'from to_spawn import starter; print(starter.stabiles_windows_python(konsole=True))'
if ($LASTEXITCODE -eq 0 -and $jaPythonStabil) { $jaPython = "$jaPythonStabil".Trim() }
python -m to_spawn.ja_einrichten --claude-dir (Split-Path -Parent $ClaudeMd) --python $jaPython --cli (Join-Path $ziel "to_spawn.py")
if ($LASTEXITCODE -ne 0) { throw "Ja-Sperre nicht eingetragen" }
# Review-Hook (review-hook/ → ~/.claude/hooks/review, #214) + Review-Werkzeug (review/ → ~/.claude/review, #329); Überschreib-Regel in to_spawn/review_hook.py.
python (Join-Path (Join-Path $ziel "to_spawn") "review_hook.py") --klon $hier  # Klon: nur versionierte Dateien
if ($LASTEXITCODE -ne 0) { throw "Review-Hook nicht installiert" }
# Review-Dirigent (review-dirigent/ → <Skills>/review-dirigent, #396); alter Ordner nach _alt/, nie gelöscht.
$dirigentOrdner = Join-Path $hier "review-dirigent"
if (Test-Path $dirigentOrdner) {
    Sichere-UndKopiere "review-dirigent" @(Get-ChildItem $dirigentOrdner -Force | ForEach-Object { $_.FullName })
    Write-Host "Review-Dirigent installiert: $(Join-Path $skills 'review-dirigent')"
}
# Grünen installierten SHA im Fehler-Log vermerken (#415)
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONPATH = $ziel
python -m to_spawn.install_pruefung verbuchen --klon $hier --ziel $ziel
if ($LASTEXITCODE -ne 0) { throw "Installations-Log nicht geschrieben: $ziel" }
# Maschinen-Liste: veraltete ticket_repo-Vorgaben nachziehen (#261, wiederholbar)
try {
    $tr = python (Join-Path $ziel "to_spawn.py") ticket-repo --nachziehen 2>&1
    if ($LASTEXITCODE -eq 0) { if ($tr) { Write-Host "$tr" } } else { Write-Warning "Maschinen-Liste nicht nachgezogen: $tr" }
} catch { Write-Warning "Maschinen-Liste nicht nachgezogen: $_" }

# PowerShell-Profil: bau / wache / sessions im Marker-Block (ersetzt bestehenden Marker-Block oder ältere Funktionen, idempotent; #1000)
$profilPfad = if ($Profil) { $Profil } else { $PROFILE.CurrentUserAllHosts }
if (-not (Test-Path $profilPfad)) { New-Item -ItemType File -Force $profilPfad | Out-Null }
$profil = Get-Content $profilPfad -Raw
if ($null -eq $profil) { $profil = "" }
$markerStart = "# >>> to-spawn >>>"
$markerEnde = "# <<< to-spawn <<<"
$block = @'
# >>> to-spawn >>>
# --- to-spawn (github.com/Shavy72/claude-skill-to-spawn): läuft in jedem Repo mit ./scripts/bau.py ---
function bau {
    # Rückfall ohne Repo-Weiterleitung: Skill-Skript direkt (L1 P4b).
    if (-not (Test-Path "./scripts/bau.py") -and (Test-Path "$env:USERPROFILE\.claude\skills\to-spawn\skripte\bau.py")) { python "$env:USERPROFILE\.claude\skills\to-spawn\skripte\bau.py" @args; return }
    if (-not (Test-Path "./scripts/bau.py")) { Write-Error "bau: kein ./scripts/bau.py im aktuellen Ordner"; return }
    if ($args.Count -eq 0) { Write-Host "Usage: bau <TicketNr> [--dry-run] [--model <m>] [--print-prompt] [--sofort] [--takt <s>]"; return }
    python "./scripts/bau.py" @args
}
function wache {
    # Rückfall ohne Repo-Weiterleitung: Skill-Skript direkt (L1 P4b).
    if (-not (Test-Path "./scripts/wache.py") -and (Test-Path "$env:USERPROFILE\.claude\skills\to-spawn\skripte\wache.py")) { python "$env:USERPROFILE\.claude\skills\to-spawn\skripte\wache.py" @args; return }
    if (-not (Test-Path "./scripts/wache.py")) { Write-Error "wache: kein ./scripts/wache.py im aktuellen Ordner"; return }
    if ($args.Count -eq 0) { Write-Host "Usage: wache <SpecNr> (Alias von aufseher) [--dry-run] [--print-prompt] [--model <m>] [--takt <s>]"; return }
    python "./scripts/wache.py" @args
}
function sessions {
    # Rückfall ohne Repo-Weiterleitung: Skill-Skript direkt (L1 P4b).
    if (-not (Test-Path "./scripts/sessions_stand.py") -and (Test-Path "$env:USERPROFILE\.claude\skills\to-spawn\skripte\sessions_stand.py")) { $env:PYTHONIOENCODING = "utf-8"; python "$env:USERPROFILE\.claude\skills\to-spawn\skripte\sessions_stand.py" @args; return }
    if (-not (Test-Path "./scripts/sessions_stand.py")) { Write-Error "sessions: kein ./scripts/sessions_stand.py im aktuellen Ordner"; return }
    $env:PYTHONIOENCODING = "utf-8"; python "./scripts/sessions_stand.py" @args
}
# <<< to-spawn <<<
'@
$markerMuster = "(?sm)^" + [regex]::Escape($markerStart) + "\r?\n.*?^" + [regex]::Escape($markerEnde)
if ([regex]::IsMatch($profil, $markerMuster)) {
    $profilNeu = [regex]::Replace($profil, $markerMuster, { param($m) $block })
    if ($profilNeu -ne $profil) {
        Set-Content -Path $profilPfad -Value $profilNeu -Encoding utf8 -NoNewline
        Write-Host "Profil aktualisiert (Marker-Block ersetzt): $profilPfad"
    } else {
        Write-Host "Profil aktuell (Marker-Block unverändert): $profilPfad"
    }
} else {
    # Ältere Profile ohne Marker-Block: vorhandene function bau/wache/sessions per PowerShell-AST entfernen,
    # fremder Profil-Inhalt bleibt unberührt.
    $ast = [System.Management.Automation.Language.Parser]::ParseInput($profil, [ref]$null, [ref]$null)
    $altFns = @($ast.FindAll({
        param($n)
        $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $n.Name -in @("bau", "wache", "sessions")
    }, $false)) | Sort-Object { $_.Extent.StartOffset } -Descending
    $bereinigt = $profil
    foreach ($fnAst in $altFns) {
        $start = $fnAst.Extent.StartOffset
        $ende = $fnAst.Extent.EndOffset
        if ($ende -lt $bereinigt.Length -and $bereinigt[$ende] -eq "`r") { $ende++ }
        if ($ende -lt $bereinigt.Length -and $bereinigt[$ende] -eq "`n") { $ende++ }
        $bereinigt = $bereinigt.Substring(0, $start) + $bereinigt.Substring($ende)
    }
    if ($altFns.Count -gt 0) {
        $bereinigt = [regex]::Replace($bereinigt, "(?m)^# --- to-spawn \([^\r\n]*\):[^\r\n]*\r?\n?", "")
        $bereinigt = [regex]::Replace($bereinigt, "(\r?\n){3,}", "`n`n")
    }
    $bereinigt = $bereinigt.TrimEnd("`r", "`n")
    if ($bereinigt.Length -gt 0) {
        $profilNeu = $bereinigt + "`n`n" + $block + "`n"
    } else {
        $profilNeu = $block + "`n"
    }
    Set-Content -Path $profilPfad -Value $profilNeu -Encoding utf8 -NoNewline
    if ($altFns.Count -gt 0) {
        Write-Host "Profil aktualisiert (ältere Funktionen auf Marker-Block umgestellt): $profilPfad"
    } else {
        Write-Host "Profil ergänzt (Marker-Block angehängt): $profilPfad"
    }
}
# aufseher <S>: startet den Aufseher der Spec (#428, gleiches Ziel wie wache — wache bleibt Alias).
# Eigener Block, weil Profile mit bau/wache/sessions sonst nichts Neues bekommen; veraltete
# function aufseher ohne Skill-Rückfall wird sauber per AST aktualisiert (idempotent).
$aufseherBlock = @'
# --- to-spawn Aufseher: aufseher <S> startet den Aufseher der Spec (wache <S> = alter Alias) ---
function aufseher {
    # Rückfall ohne Repo-Weiterleitung: Skill-Skript direkt (L1 P4b).
    if (-not (Test-Path "./scripts/wache.py") -and (Test-Path "$env:USERPROFILE\.claude\skills\to-spawn\skripte\wache.py")) { python "$env:USERPROFILE\.claude\skills\to-spawn\skripte\wache.py" @args; return }
    if (-not (Test-Path "./scripts/wache.py")) { Write-Error "aufseher: kein ./scripts/wache.py im aktuellen Ordner"; return }
    if ($args.Count -eq 0) { Write-Host "Usage: aufseher <SpecNr> [--dry-run] [--print-prompt] [--model <m>] [--takt <s>]"; return }
    python "./scripts/wache.py" @args
}
'@
$profil = Get-Content $profilPfad -Raw
if ($null -eq $profil) { $profil = "" }
$aufAst = [System.Management.Automation.Language.Parser]::ParseInput($profil, [ref]$null, [ref]$null)
$aufFns = @($aufAst.FindAll({
    param($n)
    $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq "aufseher"
}, $false) | Sort-Object { $_.Extent.StartOffset } -Descending)
if ($aufFns.Count -gt 0) {
    $aufBrauchtUpdate = $false
    foreach ($fnAst in $aufFns) {
        if ($fnAst.Extent.Text -notmatch 'to-spawn\\skripte\\wache\.py') { $aufBrauchtUpdate = $true }
    }
    if ($aufBrauchtUpdate) {
        $bereinigtAuf = $profil
        foreach ($fnAst in $aufFns) {
            $s = $fnAst.Extent.StartOffset
            $e = $fnAst.Extent.EndOffset
            if ($e -lt $bereinigtAuf.Length -and $bereinigtAuf[$e] -eq "`r") { $e++ }
            if ($e -lt $bereinigtAuf.Length -and $bereinigtAuf[$e] -eq "`n") { $e++ }
            $bereinigtAuf = $bereinigtAuf.Substring(0, $s) + $bereinigtAuf.Substring($e)
        }
        $bereinigtAuf = [regex]::Replace($bereinigtAuf, "(?m)^# --- to-spawn Aufseher:[^\r\n]*\r?\n?", "")
        $bereinigtAuf = [regex]::Replace($bereinigtAuf, "(\r?\n){3,}", "`n`n").TrimEnd("`r", "`n")
        $profilNeuAuf = if ($bereinigtAuf.Length -gt 0) { $bereinigtAuf + "`n`n" + $aufseherBlock + "`n" } else { $aufseherBlock + "`n" }
        Set-Content -Path $profilPfad -Value $profilNeuAuf -Encoding utf8 -NoNewline
        Write-Host "Profil aktualisiert (function aufseher auf Skill-Rückfall umgestellt): $profilPfad"
    } else {
        Write-Host "Profil: function aufseher existiert schon — unverändert"
    }
} else {
    $bereinigtAuf = $profil.TrimEnd("`r", "`n")
    $profilNeuAuf = if ($bereinigtAuf.Length -gt 0) { $bereinigtAuf + "`n`n" + $aufseherBlock + "`n" } else { $aufseherBlock + "`n" }
    Set-Content -Path $profilPfad -Value $profilNeuAuf -Encoding utf8 -NoNewline
    Write-Host "Profil ergänzt: function aufseher"
}
# leitstand <S> [unterbefehl]: Bau-Leitstand-Session der Spec in diesem Fenster (eigener Block, weil
# Profile mit bau/wache/sessions sonst nichts Neues bekommen).
$profil = Get-Content $profilPfad -Raw
if ($profil -match "function leitstand\b") {
    Write-Host "Profil: function leitstand existiert schon — unverändert"
} else {
    Add-Content -Path $profilPfad -Value @'

# --- to-spawn Bau-Leitstand: leitstand <S> startet die Leitstand-Session (Live-Seite) in diesem Fenster ---
function leitstand {
    if ($args.Count -eq 0) { Write-Host "Usage: leitstand <SpecNr> [sitzung|anweisung|url|mail|aktiv|...]"; return }
    $skill = if ($env:TO_SPAWN_HOME) { $env:TO_SPAWN_HOME } else { Join-Path $HOME ".claude/skills/to-spawn" }
    [string[]]$rest = @($args | Select-Object -Skip 1)
    if ($rest.Count -eq 0) { $rest = @("sitzung") }
    $env:PYTHONIOENCODING = "utf-8"; python (Join-Path $skill "skripte/leitstand.py") $args[0] @rest
}
'@
    Write-Host "Profil ergänzt: function leitstand"
}
# Schatten-Profil prüfen: $PROFILE.CurrentUserCurrentHost überschreibt $PROFILE.CurrentUserAllHosts.
# Enthält es veraltete bau/wache/aufseher/sessions-Funktionen ohne Skill-Rückfall, klar warnen (nie fremde Zeilen löschen).
$schattenProfil = if ($env:TO_SPAWN_SCHATTEN_PROFIL) { $env:TO_SPAWN_SCHATTEN_PROFIL } else { $PROFILE.CurrentUserCurrentHost }
if ($schattenProfil -and (Test-Path -LiteralPath $schattenProfil -PathType Leaf)) {
    $schattenVoll = (Resolve-Path -LiteralPath $schattenProfil).Path
    $profilVoll = (Resolve-Path -LiteralPath $profilPfad).Path
    if ($schattenVoll -ne $profilVoll) {
        $schattenText = Get-Content -LiteralPath $schattenVoll -Raw
        if ($schattenText) {
            $schattenAst = [System.Management.Automation.Language.Parser]::ParseInput($schattenText, [ref]$null, [ref]$null)
            $schattenFns = @($schattenAst.FindAll({
                param($n)
                $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
                $n.Name -in @("bau", "wache", "aufseher", "sessions")
            }, $false))
            $veraltet = @()
            foreach ($fnAst in $schattenFns) {
                $erwartetSkript = switch ($fnAst.Name) {
                    "bau" { 'to-spawn\\skripte\\bau\.py' }
                    "sessions" { 'to-spawn\\skripte\\sessions_stand\.py' }
                    default { 'to-spawn\\skripte\\wache\.py' }
                }
                if ($fnAst.Extent.Text -notmatch $erwartetSkript) {
                    $veraltet += $fnAst.Name
                }
            }
            $veraltet = @($veraltet | Sort-Object -Unique)
            if ($veraltet.Count -gt 0) {
                Write-Warning ("Schatten-Profil erkannt ($schattenVoll): veraltete Funktion(en) ohne Skill-Rückfall ($($veraltet -join ', ')) überschreiben $profilVoll — bitte dort entfernen oder aktualisieren.")
            }
        }
    }
}

# Repo-Weiterleitungen (die Logik bleibt im Skill unter skripte/)
if ($Repo) {
    $scripts = Join-Path (Resolve-Path $Repo) "scripts"
    New-Item -ItemType Directory -Force $scripts | Out-Null
    foreach ($f in Get-ChildItem (Join-Path $hier "repo-scripts") -File | Where-Object { $_.Name -ne "_default.json" }) {
        $zielDatei = Join-Path $scripts $f.Name
        if (Test-Path $zielDatei) { Write-Host "übersprungen (existiert): $zielDatei"; continue }
        Copy-Item $f.FullName $zielDatei
        Write-Host "kopiert: $zielDatei"
    }
    $man = Join-Path (Resolve-Path $Repo) "docs\agents\manifests"
    # Manifest-Ordner aus der Repo-Konfig (pfade.manifeste, L1 P4b); scheitert der Aufruf, bleibt der Wert oben.
    $manPy = 'import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from to_spawn import config; print(config.pfad(config.lade(Path(sys.argv[2])), sys.argv[3]))'
    $manOrdner = python -c $manPy $ziel (Resolve-Path $Repo).Path manifeste
    if ($LASTEXITCODE -eq 0 -and $manOrdner) { $man = "$manOrdner".Trim() }
    New-Item -ItemType Directory -Force $man | Out-Null
    # Keine Regel-Kopie _default.json: Start-Text kommt aus der Skill-Vorlage; Repo-Regeln über start_text.zusatz_datei (#274 P1).
    # Ohne doppelte Anführungszeichen im -c-Text: Windows PowerShell 5.1 würde sie beim Aufruf verschlucken.
    # Konfig anlegen (+ .gitignore-Block) und Checkpoint-Label im GitHub-Repo sicherstellen (#257).
    $py = 'import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from to_spawn import config, gh; r = Path(sys.argv[2]); print(config.sicherstellen(r)); l = str(config.lade(r).get("regularien", {}).get("checkpoint_label") or "checkpoint:human"); print("Label " + l + (": vorhanden" if gh.label_sicherstellen(r, l) else ": nicht angelegt - von Hand: gh label create " + l))'
    $konfig = python -c $py $ziel (Resolve-Path $Repo).Path
    Write-Host "Konfig: $konfig"
}
# Glocke: Claude Code schlägt am Zug-Ende die Terminal-Glocke → 🔔 am Tab, wenn eine Session fertig ist.
$cj = Join-Path $env:USERPROFILE ".claude.json"
if (Test-Path $cj) {
    try {
        $roh = Get-Content $cj -Raw
        if ($roh -notmatch '"preferredNotifChannel"\s*:\s*"terminal_bell"') {
            Copy-Item $cj "$cj.bak-to-spawn" -Force
            $obj = $roh | ConvertFrom-Json
            $obj | Add-Member -NotePropertyName "preferredNotifChannel" -NotePropertyValue "terminal_bell" -Force
            ($obj | ConvertTo-Json -Depth 50) | Set-Content $cj -Encoding utf8
            Write-Host "Glocke gesetzt: preferredNotifChannel = terminal_bell (Sicherung $cj.bak-to-spawn). Gilt für neue Sessions."
        } else { Write-Host "Glocke schon gesetzt." }
    } catch { Write-Warning "Glocke nicht gesetzt ($_) — von Hand: in einer Claude-Session /config → Notifications → terminal_bell" }
}
# Hausmeister (#1373): tägliche Windows-Aufgabe räumt fertige Arbeitsordner auf (idempotent).
# Fehler nur melden — die übrige Einrichtung bleibt gültig.
# try/catch: unter $ErrorActionPreference = "Stop" wirft PowerShell 5.1 bei stderr-Ausgabe mit 2>&1.
try {
    $hm = python (Join-Path $ziel "to_spawn.py") aufraeumen --aufgabe-einrichten 2>&1
    if ($LASTEXITCODE -eq 0) { Write-Host "$hm" } else { Write-Warning "Hausmeister-Aufgabe nicht eingerichtet: $hm" }
} catch { Write-Warning "Hausmeister-Aufgabe nicht eingerichtet: $_" }
Write-Host "Fertig. Neues Terminal öffnen (Profil neu laden), dann im Repo: /to-spawn <SpecNr> (fragt lokal/Server) · /to-spawn-local <S> · /to-spawn-remote <S>"
