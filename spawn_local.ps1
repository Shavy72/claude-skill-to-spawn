# /to-spawn local — alle Ticket-Sessions einer Spec auf einmal starten (Windows Terminal, ein Fenster).
# Aufruf (Repo-Wurzel):  pwsh -File ~/.claude/skills/to-spawn/spawn_local.ps1 -Spec 182 [-Tickets "188,189,190"] [-OhneWache] [-Window 1] [-DryRun]
# Liest docs/agents/manifests/spec-<S>.json (Ticket-Nummern), öffnet je Ticket einen Tab `bau <N>` und
# (sofern nicht -OhneWache) zuerst einen Tab `wache <S>` und einen Tab `leitstand <S>` (Schalter leitstand.aktiv). Prüft danach per scripts/sessions_stand.py.
param(
    [Parameter(Mandatory = $true, Position = 0)][int]$Spec,   # nur Spec ist positional (#285), sonst landet die zweite Zahl einer Leerzeichen-Liste in $Window
    $Tickets = @(),   # bewusst ohne Typ (#37/#285): nie als Zahlenliste lesen lassen — unten an einer Stelle selbst zerlegt
    [switch]$OhneWache,
    [int]$Window = -1,      # -1 = neues Fenster, sonst wt-Fenster-ID (z. B. 1 = bestehendes erstes Fenster)
    [switch]$DryRun,
    [switch]$NurListe,   # #285: erkannte Ticket-Nummern ausgeben und enden (startet nichts)
    [Parameter(ValueFromRemainingArguments = $true)]$Rest = @()   # weitere Zahlen nach -Tickets (Leerzeichen-Schreibweise)
)
$ErrorActionPreference = "Stop"

# Ticket-Liste (#37, #285): die eine Stelle, die den Text in Zahlen zerlegt. Als Zahlenliste getippt
# läse die Landeseinstellung (de-DE) "1476,1477" als Tausenderzahl 14761477 (Git Bash, -File).
# Trenner: Komma, Leerraum, Semikolon; alles andere ist ein Fehler.
$Tickets = @(@($Tickets) + @($Rest) | ForEach-Object { "$_" -split '[,;\s]+' } | Where-Object { $_ -ne "" })
foreach ($t in $Tickets) {
    if ($t -notmatch '^\d+$') {
        Write-Host "FEHLER: -Tickets erwartet Zahlen, bekam '$t' (richtig: -Tickets ""51,52"")." -ForegroundColor Red
        exit 2
    }
}
$Tickets = @($Tickets | ForEach-Object { [int]$_ })  # untypisiert: bleiben Zahlen
if ($NurListe) { Write-Host ("Tickets: " + ($Tickets -join ",")); exit 0 }

# Regularien zuerst (#206): bei Weigerung startet kein einziger Tab. Eine Auswahl
# (-Tickets) geht mit in die Prüfung — jede Nummer muss im Manifest stehen.
# Kein 2>&1: unter PowerShell 5.1 mit ErrorActionPreference Stop bricht eine
# stderr-Zeile sonst das Skript ab. stderr läuft direkt durch, EAP nur hier locker.
$py = if (Get-Command python -ErrorAction SilentlyContinue) { "python" } else { "python3" }
# Arbeitsordner-Stand zuerst (#283): Manifest, Vorlage und Skripte kommen aus diesem Ordner.
# Hinter origin/<Hauptzweig> → nachziehen (nur fast-forward) oder Abbruch mit Zeile; fetch-Fehler und
# Ticket-Zweig melden nur (Exit 0, Regel in to_spawn/arbeitsstand.py); -DryRun prüft nur.
$standArgs = @("$PSScriptRoot/to_spawn.py", "arbeitsstand")
if ($DryRun) { $standArgs += "--pruefen" }
$eapVorher = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$rc = 1   # bleibt gesetzt, falls der Aufruf scheitert (sonst exit $null = 0)
try {
    & $py @standArgs
    $rc = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $eapVorher
}
if ($rc -ne 0 -and -not $DryRun) { Write-Host "Arbeitsordner nicht auf Hauptzweig-Stand — nichts gestartet." -ForegroundColor Red; exit $rc }
$pruefArgs = @("$PSScriptRoot/to_spawn.py", "regularien", "$Spec")
if ($Tickets.Count -gt 0) { $pruefArgs += @("--tickets", ($Tickets -join ",")) }
# Probelauf legt kein Einrichtungs-Ticket an (#410).
if ($DryRun) { $pruefArgs += "--dry-run" }
$eapVorher = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & $py @pruefArgs
    $rc = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $eapVorher
}
if ($rc -eq 3) { Write-Host "WEIGERUNG — nichts gestartet." -ForegroundColor Red; exit 3 }
if ($rc -ne 0) { Write-Host "Regularien-Prüfer brach ab (Exit $rc) — nichts gestartet." -ForegroundColor Red; exit $rc }

$repo = (Get-Location).Path
$manifest = Join-Path $repo "docs/agents/manifests/spec-$Spec.json"
# Manifest-Ordner aus der Repo-Konfig (pfade.manifeste, L1 P4b); scheitert der Aufruf, bleibt der Wert oben.
$ErrorActionPreference = "Continue"
$manOrdner = & $py -c 'import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from to_spawn import config; print(config.pfad(config.lade(Path(sys.argv[2])), sys.argv[3]))' $PSScriptRoot $repo manifeste
$manRc = $LASTEXITCODE
$ErrorActionPreference = $eapVorher
if ($manRc -eq 0 -and $manOrdner) { $manifest = Join-Path ("$manOrdner".Trim()) "spec-$Spec.json" }
# Ohne Repo-Weiterleitung startet bau/wache das Skill-Skript (L1 P4b, Rückfall in den Profil-Funktionen).
if (-not (Test-Path "./scripts/bau.py") -and -not (Test-Path "$PSScriptRoot/skripte/bau.py")) { throw "Kein ./scripts/bau.py — im Repo-Wurzelordner ausführen." }
if (-not (Get-Command wt -ErrorAction SilentlyContinue)) { throw "wt (Windows Terminal) nicht gefunden." }

$hatTicketAuswahl = $Tickets.Count -gt 0
if ($Tickets.Count -eq 0) {
    if (-not (Test-Path $manifest)) { throw "Manifest fehlt: $manifest — erst /to-tickets." }
    $m = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    $Tickets = if ($m -and $m.tickets) { @($m.tickets.PSObject.Properties | ForEach-Object { [int]$_.Name } | Sort-Object) } else { @() }
}

# Schon laufende Prozesse nie doppelt starten (Duplikat auf demselben Worktree = Gefahr, 17.09.2026 #187).
# Repo-Zuordnung schützt bei mehreren Repos am selben PC (z. B. Spec #1 in Repo A blockiert nicht Spec #1 in Repo B).
function _Norm-Pfad([string]$pfad) {
    if (-not $pfad) { return "" }
    $sauber = $pfad.Trim()
    if ($sauber.Length -ge 2 -and (($sauber.StartsWith("'") -and $sauber.EndsWith("'")) -or ($sauber.StartsWith('"') -and $sauber.EndsWith('"')))) {
        $zitat = $sauber[0]
        $sauber = $sauber.Substring(1, $sauber.Length - 2)
        if ($zitat -eq "'") { $sauber = $sauber -replace "''", "'" }
    }
    if ($sauber -match '^(?:\\\\\?\\|//\?/)UNC[\\/](.+)$') { $sauber = '\\' + $Matches[1] }
    elseif ($sauber -match '^(?:\\\\\?\\|//\?/)(.+)$') { $sauber = $Matches[1] }
    try {
        if ($sauber -and (Test-Path -LiteralPath $sauber)) {
            $aufgeloest = (Resolve-Path -LiteralPath $sauber).ProviderPath
            if ($aufgeloest -match '^(?:\\\\\?\\|//\?/)UNC[\\/](.+)$') { $aufgeloest = '\\' + $Matches[1] }
            elseif ($aufgeloest -match '^(?:\\\\\?\\|//\?/)(.+)$') { $aufgeloest = $Matches[1] }
            $sauber = $aufgeloest
        }
    } catch {}
    $sauber = ($sauber -replace '/', '\')
    while ($sauber.Length -gt 3 -and $sauber.EndsWith('\')) { $sauber = $sauber.Substring(0, $sauber.Length - 1) }
    return $sauber.ToLowerInvariant()
}

function _Repo-Aus-Zeile([string]$cmd) {
    if (-not $cmd) { return $null }
    $gescannt = [regex]::Replace($cmd, '(?i)(?:^|\s)--auftrag(?:\s+|=)(?:''(?:[^'']|'''')*''(?=$|[\s"&|;])|"(?:\\.|[^"\\])*"(?=$|[\s"''&|;])|\\"(?:\\[^"]|[^"\\])*\\"(?=$|[\s"&|;])|\S+)', ' ')
    if ($gescannt -match '--repo(?:\s+|=)(?:''((?:[^'']|'''')+)''|"([^"]+)"|([^\s"''&|;]+(?:''[^\s"''&|;]+)*))') {
        $wert = if ($Matches[1]) { $Matches[1] -replace "''", "'" } elseif ($Matches[2]) { $Matches[2] } else { $Matches[3] }
        if ($wert) { return $wert }
    }
    if ($gescannt -match '''([A-Za-z]:[\\/](?:[^'':<>|*?\r\n]|'''')*?)[\\/]scripts[\\/](?:bau|wache)\.py''') {
        if ($Matches[1]) { return ($Matches[1] -replace "''", "'") }
    }
    if ($gescannt -match '"([A-Za-z]:[\\/][^":<>|*?\r\n]*?)[\\/]scripts[\\/](?:bau|wache)\.py"') {
        if ($Matches[1]) { return $Matches[1] }
    }
    if ($gescannt -match '(?:^|[\s"&|;])([A-Za-z]:[\\/][^\s"&|;:<>|*?\r\n]*?)[\\/]scripts[\\/](?:bau|wache)\.py(?=$|[\s"''&|;])') {
        if ($Matches[1]) { return $Matches[1] }
    }
    if ($gescannt -match '(?i)(?:Set-Item\s+(?:-(?:Literal)?Path\s+)?Env:TO_SPAWN_REPO(?:\s+-Value)?\s+|\$env:TO_SPAWN_REPO\s*=\s*|(?:^|[\s;&|])TO_SPAWN_REPO=)(?:''((?:[^'']|'''')+)''|"([^"]+)"|([^\s"''&|;]+(?:''[^\s"''&|;]+)*))') {
        $wert = if ($Matches[1]) { $Matches[1] -replace "''", "'" } elseif ($Matches[2]) { $Matches[2] } else { $Matches[3] }
        if ($wert) { return $wert }
    }
    if ($gescannt -match '(?i)Set-Item\s+-Value\s+(?:''((?:[^'']|'''')+)''|"([^"]+)"|([^\s"''&|;]+(?:''[^\s"''&|;]+)*))\s+(?:-(?:Literal)?Path\s+)?Env:TO_SPAWN_REPO(?=$|[\s"&|;])') {
        $wert = if ($Matches[1]) { $Matches[1] -replace "''", "'" } elseif ($Matches[2]) { $Matches[2] } else { $Matches[3] }
        if ($wert) { return $wert }
    }
    return $null
}

function _Worktree-Repo([string]$cmd) {
    if (-not $cmd) { return $null }
    $muster = '''([A-Za-z]:[\\/](?:[^'':<>|*?\r\n]|'''')*?[\\/]wt-\d+)(?=[\\/]|'')|"([A-Za-z]:[\\/][^":<>|*?\r\n]*?[\\/]wt-\d+)(?=[\\/]|")|(?:^|[\s"&|;=])([A-Za-z]:[\\/][^\s"&|;:<>|*?\r\n]*?[\\/]wt-\d+)(?=$|[\s"''&|;\\/])'
    foreach ($treffer in [regex]::Matches($cmd, $muster, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)) {
        $wtKandidaten = if ($treffer.Groups[1].Success) {
            @($treffer.Groups[1].Value -replace "''", "'")
        } elseif ($treffer.Groups[2].Success) {
            @($treffer.Groups[2].Value)
        } else {
            $rohWt = $treffer.Groups[3].Value
            if ($rohWt -like "*''*") { @($rohWt, ($rohWt -replace "''", "'")) } else { @($rohWt) }
        }
        foreach ($wt in $wtKandidaten) {
            if (-not $wt) { continue }
            try {
                $gitDatei = Join-Path $wt ".git"
                if (Test-Path -LiteralPath $gitDatei -PathType Leaf) {
                    $zeile = (Get-Content -LiteralPath $gitDatei -TotalCount 1 -Encoding UTF8).Trim()
                    if ($zeile -match '(?i)^gitdir:\s*(.+)$') {
                        $gitdir = $Matches[1].Trim()
                        if (-not [System.IO.Path]::IsPathRooted($gitdir)) { $gitdir = Join-Path $wt $gitdir }
                        $commonDatei = Join-Path $gitdir "commondir"
                        if (Test-Path -LiteralPath $commonDatei -PathType Leaf) {
                            $commonRel = (Get-Content -LiteralPath $commonDatei -TotalCount 1 -Encoding UTF8).Trim()
                            $common = if ([System.IO.Path]::IsPathRooted($commonRel)) { $commonRel } else { Join-Path $gitdir $commonRel }
                            $commonVoll = [System.IO.Path]::GetFullPath($common)
                            if ((Split-Path -Leaf $commonVoll).ToLowerInvariant() -eq ".git") {
                                return (Split-Path -Parent $commonVoll)
                            }
                        }
                    }
                }
            } catch {}
        }
    }
    return $null
}

function _Prozess-Passt-Zu-Repo($proc, [string]$zielNorm, [hashtable]$procById) {
    $aktuell = $proc
    $besucht = @{}
    for ($i = 0; $i -lt 12 -and $null -ne $aktuell; $i++) {
        $pidWert = [int]$aktuell.ProcessId
        if ($besucht.ContainsKey($pidWert)) { break }
        $besucht[$pidWert] = $true
        if ($aktuell.Name -ine 'claude.exe' -and $aktuell.Name -ine 'agy.exe' -and $aktuell.Name -ine 'node.exe') {
            $gefunden = _Repo-Aus-Zeile $aktuell.CommandLine
            if ($gefunden) { return ((_Norm-Pfad $gefunden) -eq $zielNorm) }
        }
        $ppid = [int]$aktuell.ParentProcessId
        if ($ppid -le 0 -or -not $procById.ContainsKey($ppid)) { break }
        $eltern = $procById[$ppid]
        if ($null -ne $eltern.CreationDate -and $null -ne $aktuell.CreationDate -and $eltern.CreationDate -gt $aktuell.CreationDate) {
            break
        }
        $aktuell = $eltern
    }
    $wtRepo = _Worktree-Repo $proc.CommandLine
    if ($wtRepo) { return ((_Norm-Pfad $wtRepo) -eq $zielNorm) }
    return $true
}

$repoNorm = _Norm-Pfad $repo
$alleProzesse = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='py.exe' OR Name='claude.exe' OR Name='agy.exe' OR Name='pwsh.exe' OR Name='powershell.exe' OR Name='cmd.exe' OR Name='node.exe'")
$procById = @{}
foreach ($p in $alleProzesse) { $procById[[int]$p.ProcessId] = $p }
# Worktree-Name wt-<N> wie config.worktree_pfad (L1 P7b, #79).
$laufend = @($alleProzesse |
    Where-Object {
        ($_.Name -ieq 'python.exe' -or $_.Name -ieq 'claude.exe' -or $_.Name -ieq 'agy.exe') -and
        ($_.CommandLine -match 'bau\.py["'']?\s+(\d+)|wache\.py["'']?\s+(\d+)|[\\/]wt-(\d+)\b') -and
        (_Prozess-Passt-Zu-Repo $_ $repoNorm $procById)
    } |
    ForEach-Object {
        if ($_.CommandLine -match 'bau\.py["'']?\s+(\d+)|wache\.py["'']?\s+(\d+)|[\\/]wt-(\d+)\b') {
            [int]($Matches[1] + $Matches[2] + $Matches[3])
        }
    } | Sort-Object -Unique)
# Fertig gebaute Tickets nicht mehr starten (bau.py würde sofort enden, der Tab bliebe als Leiche).
# Regel nur in to_spawn/ticket_zustand.py (#279): `zu-bauen` nennt, was noch zu bauen ist; unbekannter Stand fehlt dort.
$ErrorActionPreference = "Continue"
$zuBauen = @(& $py "$PSScriptRoot/to_spawn.py" "zu-bauen" "$Spec" | ForEach-Object { [int]$_ })
$zuBauenRc = $LASTEXITCODE
if ($zuBauenRc -ne 0) {
    # GitHub kurz weg: genau ein Wiederholversuch nach 5 s.
    Start-Sleep -Seconds 5
    $zuBauen = @(& $py "$PSScriptRoot/to_spawn.py" "zu-bauen" "$Spec" | ForEach-Object { [int]$_ })
    $zuBauenRc = $LASTEXITCODE
}
$ErrorActionPreference = $eapVorher
if ($zuBauenRc -ne 0 -and $zuBauen.Count -eq 0) {
    Write-Host "Ticket-Stand nicht bestimmbar (gh-Fehler) — keine Tabs geöffnet." -ForegroundColor Red
    exit 2
}
if ($zuBauenRc -ne 0) { Write-Host "Ticket-Stand nicht für alle Tickets bestimmbar — diese werden nicht gestartet." -ForegroundColor Yellow }
$cmds = @()
if (-not $OhneWache -and ($laufend -notcontains $Spec)) { $cmds += "wache $Spec" }
# Bau-Leitstand (Live-Seite): Tab `leitstand <S>` (Profil-Funktion → skripte/leitstand.py <S> sitzung),
# nur mit Aufseher, bei leitstand.aktiv an (Exit 0) und wenn noch keine Leitstand-Session der Spec läuft.
if (-not $OhneWache) {
    $ErrorActionPreference = "Continue"
    & $py "$PSScriptRoot/skripte/leitstand.py" "$Spec" aktiv | Out-Null
    $lsAktiv = $LASTEXITCODE
    $ErrorActionPreference = $eapVorher
    $lsLaeuft = @($alleProzesse |
        Where-Object {
            $_.Name -eq 'python.exe' -and
            ($_.CommandLine -match ('leitstand\.py["'']?\s+{0}\s+sitzung' -f $Spec)) -and
            (_Prozess-Passt-Zu-Repo $_ $repoNorm $procById)
        })
    if ($lsAktiv -eq 0 -and -not $lsLaeuft) { $cmds += "leitstand $Spec" }
    elseif ($lsLaeuft) { Write-Host "leitstand $Spec läuft schon — übersprungen" -ForegroundColor Yellow }
}
foreach ($n in $Tickets) {
    if ($zuBauen -notcontains $n) { Write-Host "#$n fertig gebaut oder Stand unbekannt — übersprungen" -ForegroundColor DarkGray; continue }
    if ($laufend -contains $n) { Write-Host "#$n läuft schon — übersprungen" -ForegroundColor Yellow; continue }
    $cmds += "bau $n"
}
# Teil-Start-Auswahl je Spec und Rechner merken (#271); Trockenlauf ändert nichts.
if (-not $DryRun) {
    $auswahlArgs = @("$PSScriptRoot/to_spawn.py", "auswahl", "$Spec")
    if ($hatTicketAuswahl) { $auswahlArgs += @("--tickets", ($Tickets -join ",")) }
    if ($OhneWache) { $auswahlArgs += "--ohne-wache" }
    $ErrorActionPreference = "Continue"
    try {
        & $py @auswahlArgs
    } finally {
        $ErrorActionPreference = $eapVorher
    }
}
if ($cmds.Count -eq 0) { Write-Host "Nichts zu starten."; exit 0 }

# Direkter Python-Start je Tab (nie über fragile Shell-Profil-Funktionen bau/wache/leitstand).
# Wie Linux spawn_srv.sh und aufpasser.pc_wache_wt_befehl: Repo-Weiterleitung falls vorhanden,
# sonst Skill-Skript direkt mit Set-Item Env:TO_SPAWN_REPO (ohne ';', weil wt Tabs an ';' trennt).
function _PsQuote([string]$wert) {
    return "'" + ($wert -replace "'", "''") + "'"
}

function _Skript-Pfad([string]$name) {
    $imRepo = Join-Path (Join-Path $repo "scripts") $name
    if (Test-Path -LiteralPath $imRepo) { return @{ Pfad = $imRepo; IstRepo = $true } }
    return @{ Pfad = (Join-Path (Join-Path $PSScriptRoot "skripte") $name); IstRepo = $false }
}

function _Tab-Befehl([string]$titel) {
    $teile = @()
    if ($titel -match '^wache\s+(\d+)$') {
        $nr = $Matches[1]
        $ziel = _Skript-Pfad "wache.py"
        $aufruf = "$py $(_PsQuote $ziel.Pfad) $nr --repo $(_PsQuote $repo)"
        if (-not $ziel.IstRepo) { $teile += "Set-Item Env:TO_SPAWN_REPO $(_PsQuote $repo)" }
    } elseif ($titel -match '^leitstand\s+(\d+)$') {
        $nr = $Matches[1]
        $skript = Join-Path (Join-Path $PSScriptRoot "skripte") "leitstand.py"
        $aufruf = "$py $(_PsQuote $skript) $nr sitzung"
        $teile += "Set-Item Env:PYTHONIOENCODING 'utf-8'"
        $teile += "Set-Item Env:TO_SPAWN_REPO $(_PsQuote $repo)"
    } elseif ($titel -match '^bau\s+(\d+)$') {
        $nr = $Matches[1]
        $ziel = _Skript-Pfad "bau.py"
        $aufruf = "$py $(_PsQuote $ziel.Pfad) $nr --repo $(_PsQuote $repo)"
        if (-not $ziel.IstRepo) { $teile += "Set-Item Env:TO_SPAWN_REPO $(_PsQuote $repo)" }
    } else {
        throw "Unbekannter Tab-Eintrag: $titel"
    }
    if ($env:TO_SPAWN_HOME -and $env:TO_SPAWN_HOME.Trim()) { $teile += "Set-Item Env:TO_SPAWN_HOME $(_PsQuote $env:TO_SPAWN_HOME.Trim())" }
    if ($env:TO_SPAWN_MASCHINE -and $env:TO_SPAWN_MASCHINE.Trim()) { $teile += "Set-Item Env:TO_SPAWN_MASCHINE $(_PsQuote $env:TO_SPAWN_MASCHINE.Trim())" }
    $teile += $aufruf
    return ($teile -join " && ")
}

# WICHTIG: keine ';' in den -Command-Text (wt liest ';' als Tab-Trenner).
# Teil C (#282): bei Exit 0 (z. B. „nichts zu tun“) schließt der Tab von selbst; bei Fehler bleibt -NoExit offen.
$parts = @()
foreach ($c in $cmds) {
    $tabBefehl = _Tab-Befehl $c
    $parts += @("new-tab", "--title", "`"$c`"", "-d", "`"$repo`"", "pwsh", "-NoExit", "-Command", "`"$tabBefehl && & { if (`$LASTEXITCODE -eq 0) { exit 0 } }`"")
    $parts += ";"
}
$parts = $parts[0..($parts.Count - 2)]
$argLine = ($parts -join " ")
if ($Window -ge 0) { $argLine = "-w $Window " + $argLine }

Write-Host ("Starte {0} Tabs: {1}" -f $cmds.Count, ($cmds -join ", "))
if ($DryRun) { Write-Host "wt $argLine"; exit 0 }
Start-Process wt -ArgumentList $argLine
Start-Sleep -Seconds 10
$env:PYTHONIOENCODING = "utf-8"
if (-not (Test-Path "./scripts/sessions_stand.py")) { & $py "$PSScriptRoot/skripte/sessions_stand.py" $Spec; exit 0 }
& $py ./scripts/sessions_stand.py $Spec
