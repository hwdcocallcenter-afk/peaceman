# One-time setup (Windows PowerShell): venv, dependencies, face models, .env, frontend build.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location "$root\backend"
if (-not (Test-Path .venv)) {
  if (Get-Command uv -ErrorAction SilentlyContinue) { uv venv --python 3.12 .venv }
  elseif (Get-Command python -ErrorAction SilentlyContinue) { python -m venv .venv }
  else { throw "Install Python 3.10-3.13 (or uv) first." }
}
$py = ".\.venv\Scripts\python.exe"
if (Get-Command uv -ErrorAction SilentlyContinue) { uv pip install --python $py -r requirements-dev.txt }
else { & $py -m pip install -r requirements-dev.txt }
& $py scripts\download_models.py
if ($LASTEXITCODE) { throw "Model download failed (see message above)." }
if (-not (Test-Path "$root\.env")) {
  $pw = -join ((48..57 + 65..90 + 97..122) | Get-Random -Count 14 | ForEach-Object { [char]$_ })
  $sec = -join ((48..57 + 97..102) | Get-Random -Count 48 | ForEach-Object { [char]$_ })
  (Get-Content "$root\.env.example") -replace "^ADMIN_PASSWORD=.*", "ADMIN_PASSWORD=$pw" -replace "^SESSION_SECRET=.*", "SESSION_SECRET=$sec" | Set-Content -Encoding utf8 "$root\.env"
  Write-Host "Created .env. Admin login: admin / $pw"
}
Set-Location "$root\frontend"
npm install
npm run build
Write-Host "Setup complete. Run .\start.ps1"
