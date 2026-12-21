$ErrorActionPreference = "Continue"

$Root = "$HOME\BillyBob"

Set-Location $HOME

$FFmpeg = "$HOME\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.1-full_build\bin"

if (Test-Path $FFmpeg) {
    $env:Path = "$FFmpeg;" + $env:Path
}

$WebUI = "$HOME\AppData\Local\Programs\Python\Python311\Scripts\open-webui.exe"
$Log = "$Root\openwebui.log"

if (-not (Test-Path $WebUI)) {
    exit 1
}

"Startup: $(Get-Date)" | Out-File $Log -Encoding UTF8

$Command = '""{0}" serve >> "{1}" 2>&1"' -f $WebUI, $Log

& cmd.exe /d /c $Command

$ExitCode = $LASTEXITCODE

"Exit code: $ExitCode" | Out-File $Log -Append

exit $ExitCode
