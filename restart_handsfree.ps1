# Restart BillyBob hands-free (picks up code changes).
#   powershell -ExecutionPolicy Bypass -File "$HOME\BillyBob\restart_handsfree.ps1"
$hdir = "$HOME\BillyBob\HandsFree"
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*billybob_handsfree.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Seconds 2
$log = "$HOME\BillyBob\handsfree.log"
$before = if (Test-Path $log) { (Get-Content $log).Count } else { 0 }
Start-Process -WindowStyle Hidden -FilePath "$hdir\.venv\Scripts\python.exe" -ArgumentList "-u `"$hdir\billybob_handsfree.py`"" -WorkingDirectory $hdir
for ($i = 0; $i -lt 24; $i++) {
    Start-Sleep -Seconds 5
    if ((Get-Content $log | Select-Object -Skip $before) -match "Hands-free ready") {
        Write-Host "HANDS-FREE IS READY. Say: `"BillyBob, tell me a joke.`"" -ForegroundColor Green; exit
    }
}
Write-Host "Not ready yet. Tell Claude." -ForegroundColor Yellow
