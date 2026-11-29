# Jarvis setup: installs everything, saves your free Gemini key, and runs a self-check.
# Run it from this folder:   powershell -ExecutionPolicy Bypass -File .\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path .venv\Scripts\python.exe)) {
    Write-Host "Creating Python environment..." -ForegroundColor Cyan
    python -m venv .venv
}
Write-Host "Installing packages (first time takes a few minutes)..." -ForegroundColor Cyan
.\.venv\Scripts\python -m pip install --upgrade pip -q
.\.venv\Scripts\pip install -r requirements.txt -q

$envFile = Join-Path $PSScriptRoot ".env"
$hasKey = (Test-Path $envFile) -and ((Get-Content $envFile -Raw) -match "GEMINI_API_KEY=\S+")
if (-not $hasKey -or (Read-Host "A Gemini key is already saved. Replace it? (y/N)") -eq "y") {
    Write-Host ""
    Write-Host "Get a FREE Gemini key (no credit card):" -ForegroundColor Yellow
    Write-Host "  1. Open https://aistudio.google.com/apikey and sign in with Google"
    Write-Host "  2. Click 'Create API key' and copy it"
    Start-Process "https://aistudio.google.com/apikey"
    $key = Read-Host "Paste your key here"
    if ($key.Trim()) {
        "GEMINI_API_KEY=$($key.Trim())" | Set-Content -Encoding utf8 $envFile
        Write-Host "Saved to .env (this file stays on your laptop and is never committed)." -ForegroundColor Green
    }
}

if ((Read-Host "Start Jarvis automatically when Windows starts? (y/N)") -eq "y") {
    $startup = [Environment]::GetFolderPath("Startup")
    $ws = New-Object -ComObject WScript.Shell
    $lnk = $ws.CreateShortcut((Join-Path $startup "Jarvis.lnk"))
    $lnk.TargetPath = (Join-Path $PSScriptRoot ".venv\Scripts\pythonw.exe")
    $lnk.Arguments = "-m jarvis"
    $lnk.WorkingDirectory = $PSScriptRoot
    $lnk.Description = "Jarvis voice assistant"
    $lnk.Save()
    Write-Host "Added to Startup. Remove it any time from: $startup" -ForegroundColor Green
}

Write-Host "`nRunning the self-check..." -ForegroundColor Cyan
.\.venv\Scripts\python -m jarvis --check
Write-Host "`nStart Jarvis by double-clicking Start-Jarvis.bat" -ForegroundColor Green
