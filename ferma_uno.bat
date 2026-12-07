@echo off
rem Ferma UNO: chiude i processi python/pythonw lanciati con "uno.main" o "uno-2-0".
powershell -NoProfile -Command ^
  "$p = Get-CimInstance Win32_Process | Where-Object { ($_.Name -match '^(pythonw?|uno-2-0)\.exe$') -and ($_.CommandLine -match 'uno\.main|uno-2-0') };" ^
  "if (-not $p) { Write-Host 'UNO non e'' acceso.'; exit 0 };" ^
  "$p | ForEach-Object { Write-Host ('Chiudo PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force };" ^
  "Write-Host 'UNO fermato.'"
ping -n 3 127.0.0.1 >nul
