# Ends processes. The start time is compared so that a reused process ID is never hit.
$left = @()
foreach ($item in $Params.items) {
	$process = Get-Process -Id $item.pid -ErrorAction SilentlyContinue
	if (-not $process) { continue }
	if ($process.StartTime.ToFileTimeUtc() -ne [int64]$item.created) { continue }
	try { $process.Kill(); if (-not $process.WaitForExit(8000)) { $left += $item.pid } }
	catch { Send-Log "$($process.ProcessName): $($_.Exception.Message)"; $left += $item.pid }
}
@{ complete = $true; left = @($left) }
