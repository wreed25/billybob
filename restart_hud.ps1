# Restarts just the HUD window (BillyBob keeps running).
#   powershell -ExecutionPolicy Bypass -File "$HOME\BillyBob\restart_hud.ps1"
$hdir = "$HOME\BillyBob\HandsFree"
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*hud_app.py*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Seconds 1
Start-Process -FilePath "$hdir\.venv\Scripts\pythonw.exe" -ArgumentList "`"$hdir\hud\hud_app.py`"" -WorkingDirectory $hdir
Start-Sleep -Seconds 6
Push-Location $hdir; $t = (& "$hdir\.venv\Scripts\python.exe" vision.py 2>&1 | Out-String).Trim(); Pop-Location
Write-Host "Eyes test: $t"
Write-Host "HUD restarted. It should sit fully in the bottom-right corner." -ForegroundColor Green
