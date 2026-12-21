# Locks the ngrok tunnel down to BillyBob's API only. Run in an ADMIN PowerShell (it restarts the ngrok service).
#   powershell -ExecutionPolicy Bypass -File "$HOME\BillyBob\ngrok_lockdown.ps1"
# Undo:
#   powershell -ExecutionPolicy Bypass -File "$HOME\BillyBob\ngrok_lockdown.ps1" -Rollback
param([switch]$Rollback)
$ErrorActionPreference = "Continue"
$cfg    = "C:\ngrok\ngrok.yml"
$backup = "C:\ngrok\ngrok.yml.before-lockdown"
$ngrok  = "C:\ngrok\ngrok.exe"
$py     = "$HOME\BillyBob\HandsFree\.venv\Scripts\python.exe"
$public = $env:BILLYBOB_TUNNEL_URL          # your tunnel address, e.g. https://your-tunnel.ngrok-free.app

function Restart-Ngrok {
    Write-Host "Restarting the ngrok service..."
    Restart-Service ngrok -ErrorAction Stop
    Start-Sleep -Seconds 8
    (Get-Service ngrok).Status
}

function Probe($path, $withKey) {
    $h = @{ "ngrok-skip-browser-warning" = "1" }
    if ($withKey) {
        $k = & $py -c "import keyring; print(keyring.get_password('BillyBob','openwebui_api_key') or '')"
        $h["Authorization"] = "Bearer $k"
    }
    try { return (Invoke-WebRequest "$public$path" -Headers $h -UseBasicParsing -TimeoutSec 20).StatusCode }
    catch { if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode } else { return "no answer" } }
}

if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Please run this in an ADMIN PowerShell (right-click PowerShell > Run as administrator)." -ForegroundColor Red; exit 1
}

if ($Rollback) {
    Copy-Item $backup $cfg -Force
    Restart-Ngrok
    Write-Host "ROLLED BACK to the original ngrok config." -ForegroundColor Green
    exit
}

# 1. Backup
if (-not (Test-Path $backup)) { Copy-Item $cfg $backup }
Write-Host "Backed up ngrok config -> $backup" -ForegroundColor Green

# 2. Edit (token carried over, never shown)
& $py -m pip install --quiet pyyaml
& $py "$HOME\BillyBob\ngrok_lockdown.py" $cfg
if ($LASTEXITCODE -ne 0) { Write-Host "Nothing was changed." -ForegroundColor Red; exit 1 }

# 3. Validate before using it
& $ngrok config check --config $cfg
if ($LASTEXITCODE -ne 0) {
    Copy-Item $backup $cfg -Force
    Write-Host "ngrok didn't accept the new config, so I put the original back. Tell Claude." -ForegroundColor Red; exit 1
}

# 4. Restart and prove it
Restart-Ngrok
$home_  = Probe "/" $false
$login  = Probe "/auth" $false
$api    = Probe "/api/models" $true
$health = Probe "/health" $false
Write-Host "`nFrom the internet:"
Write-Host "  Web app home page  -> $home_   (want 403 = blocked)"
Write-Host "  Login page         -> $login   (want 403 = blocked)"
Write-Host "  BillyBob API + key -> $api   (want 200 = works for n8n)"
Write-Host "  Health check       -> $health   (want 200)"
if ($home_ -eq 403 -and $login -eq 403 -and $api -eq 200) {
    Write-Host "`nLOCKED DOWN. n8n still works; the web app is no longer public." -ForegroundColor Green
} else {
    Write-Host "`nSomething's off. Tell Claude these four numbers (or run with -Rollback)." -ForegroundColor Yellow
}
