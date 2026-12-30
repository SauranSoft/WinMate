# Resets Winsock and TCP/IP. The real exit codes are reported.
$netsh = Join-Path $env:SystemRoot 'System32\netsh.exe'
$codes = @{}
& $netsh winsock reset | Out-Null
$codes.winsock = $LASTEXITCODE
& $netsh int ip reset | Out-Null
$codes.ip = $LASTEXITCODE
@{ complete = $true; winsock = $codes.winsock; ip = $codes.ip }
