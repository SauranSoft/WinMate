# Resets the WinGet source and downloads a fresh index.
$folder = Get-AppxPackage -AllUsers -Name Microsoft.DesktopAppInstaller | Sort-Object { [version]$_.Version } -Descending | Select-Object -First 1
$winget = if ($folder) { Join-Path $folder.InstallLocation 'winget.exe' }
if (-not $winget -or -not (Test-Path -LiteralPath $winget)) { throw 'winget.exe was not found.' }
Send-Step 'reset' 30
& $winget source reset --name winget --force --disable-interactivity | ForEach-Object { Send-Log $_ }
$reset = $LASTEXITCODE
Send-Step 'update' 70
& $winget source update --name winget --disable-interactivity | ForEach-Object { Send-Log $_ }
@{ complete = $true; reset = $reset; update = $LASTEXITCODE }
