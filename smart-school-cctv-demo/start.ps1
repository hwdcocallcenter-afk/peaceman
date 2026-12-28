# Start the demo (serves API + built frontend on http://127.0.0.1:8000)
#   .\start.ps1                 start the server
#   .\start.ps1 -Port 8010      on another port
#   .\start.ps1 -CheckOnly      only show the camera transport setting that would be used, then exit
param([int]$Port = 8000, [switch]$CheckOnly, [string]$EnvFile = "$PSScriptRoot\.env")

# RTSP transport for IP cameras (CAMERA_RTSP_TRANSPORT = auto | tcp | udp, in the window or in .env). The video decoder reads this only from the
# environment the server process STARTS with, so it is set here, before Python starts. "auto" keeps the decoder's own order (TCP, then UDP).
$transport = $env:CAMERA_RTSP_TRANSPORT
if (-not $transport -and (Test-Path $EnvFile)) {
  $line = Select-String -Path $EnvFile -Pattern '^\s*CAMERA_RTSP_TRANSPORT\s*=\s*(\S+)' | Select-Object -First 1
  if ($line) { $transport = $line.Matches[0].Groups[1].Value.Trim('"').Trim("'") }
}
if ($transport) { $transport = $transport.ToLower() }
if ($transport -in @("tcp", "udp") -and -not $env:OPENCV_FFMPEG_CAPTURE_OPTIONS) { $env:OPENCV_FFMPEG_CAPTURE_OPTIONS = "rtsp_transport;$transport" }
if ($CheckOnly) {
  Write-Output "CAMERA_RTSP_TRANSPORT=$transport"
  Write-Output "OPENCV_FFMPEG_CAPTURE_OPTIONS=$env:OPENCV_FFMPEG_CAPTURE_OPTIONS"
  return
}

Set-Location "$PSScriptRoot\backend"
if (-not (Test-Path ..\frontend\dist)) { Write-Warning "Frontend not built - run .\setup.ps1 first." }
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port $Port --timeout-graceful-shutdown 3
