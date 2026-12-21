# Installs BillyBob hands-free (say "BillyBob, ...") and makes it start at login.
# Run in a NORMAL PowerShell window:
#   powershell -ExecutionPolicy Bypass -File "$HOME\BillyBob\install_handsfree.ps1"
$ErrorActionPreference = "Stop"
$bb    = "$HOME\BillyBob"
$hdir  = "$bb\HandsFree"
$py311 = "$HOME\AppData\Local\Programs\Python\Python311\python.exe"
$py    = "$hdir\.venv\Scripts\python.exe"
$app   = "$hdir\billybob_handsfree.py"

# 1. Python environment + packages (all free, open-source)
if (-not (Test-Path $py)) { Write-Host "Creating Python environment..."; & $py311 -m venv "$hdir\.venv" }
Write-Host "Installing packages (a few minutes)..."
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet openwakeword faster-whisper sounddevice soundfile numpy requests keyring scipy
if ($LASTEXITCODE -ne 0) { Write-Host "Install failed. Stop here and tell Claude." -ForegroundColor Red; exit 1 }

# 2. Download the wake word + speech recognition models
Write-Host "Downloading voice detector..."
& $py -c "import openwakeword.utils as u; u.download_models(model_names=['hey_jarvis'])"  # also fetches the Silero voice detector
Write-Host "Downloading speech recognition model (about 250 MB)..."
& $py -c "from faster_whisper import WhisperModel; WhisperModel('small.en', device='cpu', compute_type='int8'); print('ok')"
if ($LASTEXITCODE -ne 0) { Write-Host "Model download failed. Tell Claude." -ForegroundColor Red; exit 1 }

# 3. API key (stored in Windows Credential Manager, never in a file)
$has = & $py -c "import keyring; print('yes' if keyring.get_password('BillyBob','openwebui_api_key') else 'no')"
if ($has -ne "yes") {
    Write-Host "`nOne-time setup: COPY your Open WebUI API key (starts with sk-), then press Enter here." -ForegroundColor Yellow
    Write-Host "(Open WebUI: your initials bottom-left > Settings > Account > API Keys.)"
    Read-Host | Out-Null
    & $py $app --setup
    if ($LASTEXITCODE -ne 0) { exit 1 }
}

# 4. Launcher + auto-start at login (90 s after login, after the voice server)
@"
Set-Location "$hdir"
Start-Sleep -Seconds 90
& "$py" -u "$app" *> "$bb\handsfree_console.log"
"@ | Set-Content "$hdir\start-handsfree.ps1" -Encoding UTF8

$action  = New-ScheduledTaskAction -Execute "conhost.exe" -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$hdir\start-handsfree.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$set     = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "BillyBob Hands-Free" -Action $action -Trigger $trigger -Settings $set -Force | Out-Null
Write-Host "Auto-start task created: BillyBob Hands-Free"

# 5. Start it now (skip the 90 s login delay)
Start-Process -WindowStyle Hidden -FilePath $py -ArgumentList "-u `"$app`"" -WorkingDirectory $hdir
Write-Host "Starting... (about 15 seconds)"
for ($i = 0; $i -lt 24; $i++) {
    Start-Sleep -Seconds 5
    if ((Test-Path "$bb\handsfree.log") -and (Select-String -Path "$bb\handsfree.log" -Pattern "Hands-free ready" -Quiet)) {
        Write-Host "`nHANDS-FREE IS READY. Say: `"BillyBob, what's the weather?`"" -ForegroundColor Green
        exit
    }
}
Write-Host "Not ready yet. Tell Claude 'done' and I'll check the log." -ForegroundColor Yellow
