# Tagesrecap — wird von der Aufgabe "MacroDashboard Tagesrecap" bei der Anmeldung gestartet.
# Startet den daily-recap-Agenten ohne Rückfragen; erlaubt sind nur die Werkzeuge,
# die SKILL.md vorsieht. Ergebnis: data/recap/<datum>.md und eine Zeile in verlauf.log.

$ErrorActionPreference = 'Continue'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..\..')
Set-Location $root
New-Item -ItemType Directory -Force (Join-Path $root 'data\recap') | Out-Null
$verlauf = Join-Path $root 'data\recap\verlauf.log'

$claude = Join-Path $env:USERPROFILE '.local\bin\claude.exe'
$ausgabe = & $claude -p 'Tagesrecap ausfuehren.' --agent daily-recap `
    --allowedTools 'Read' 'Glob' 'Write(data/recap/**)' 'Edit(data/recap/**)' `
        'Bash(py .claude/skills/daily-recap/pruefen.py)' `
        'Bash(curl -s -m 600 -X POST http://127.0.0.1:8501/signals/lauf/manuell)' 2>&1

$zeile = ($ausgabe | Where-Object { $_ -match 'Tagesrecap' } | Select-Object -Last 1)
if (-not $zeile) { $zeile = "Tagesrecap FEHLER: Agent ohne Abschlusszeile (Exit $LASTEXITCODE)" }
Add-Content -Path $verlauf -Encoding utf8 -Value ("{0:yyyy-MM-dd HH:mm}  {1}" -f (Get-Date), $zeile)
