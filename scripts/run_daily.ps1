# Daily collection, for Windows Task Scheduler. Register it once with (adjust the time):
#   schtasks /Create /SC DAILY /ST 09:30 /TN "OutboxCollect" /TR "powershell -NoProfile -ExecutionPolicy Bypass -File \"D:\capgemini\linkedinScraping\scripts\run_daily.ps1\""
# Remove it with:
#   schtasks /Delete /TN "OutboxCollect" /F
Set-Location (Join-Path $PSScriptRoot "..")
New-Item -ItemType Directory -Force logs | Out-Null
python -m linkedin_bot collect *>> "logs\scheduler.log"
