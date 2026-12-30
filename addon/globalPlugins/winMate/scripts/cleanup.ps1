# Cleans the system Temp folder and the Windows Update download cache.
# Links are never followed. Files that are in use stay where they are.
$total = @{ deleted = 0; skipped = 0; freed = [int64]0 }
$link = [IO.FileAttributes]::ReparsePoint
function Clear-Folder([string]$Path, [DateTime]$OlderThan) {
	$root = New-Object IO.DirectoryInfo($Path)
	if (-not $root.Exists -or ($root.Attributes -band $link)) { return }
	$stack = New-Object 'Collections.Generic.Stack[IO.DirectoryInfo]'
	$folders = New-Object 'Collections.Generic.List[IO.DirectoryInfo]'
	$stack.Push($root)
	while ($stack.Count -and -not (Test-Cancelled)) {
		$folder = $stack.Pop()
		try { $children = $folder.GetFileSystemInfos() } catch { $total.skipped++; continue }
		foreach ($child in $children) {
			if ($child.Attributes -band $link) { continue }
			if ($child -is [IO.DirectoryInfo]) { $stack.Push($child); $folders.Add($child); continue }
			if ($child.LastWriteTimeUtc -gt $OlderThan -or $child.CreationTimeUtc -gt $OlderThan) { continue }
			$size = $child.Length
			try { $child.Delete(); $total.deleted++; $total.freed += $size } catch { $total.skipped++ }
		}
	}
	# Children were added after their parents. Only empty folders can be deleted this way.
	for ($i = $folders.Count - 1; $i -ge 0; $i--) {
		if ($folders[$i].CreationTimeUtc -le $OlderThan) { try { $folders[$i].Delete($false) } catch { } }
	}
}
if ($Params.systemTemp) {
	Send-Step 'systemTemp'
	Clear-Folder (Join-Path $env:SystemRoot 'Temp') ([DateTime]::UtcNow.AddHours(-$Params.minAgeHours))
}
if ($Params.updateCache -and -not (Test-Cancelled)) {
	Send-Step 'updateCache'
	$running = @()
	try {
		foreach ($name in 'wuauserv', 'bits') {
			$service = Get-Service -Name $name
			if ($service.Status -ne 'Stopped') {
				$running += $name
				Stop-Service -InputObject $service -Force
				$service.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(45))
			}
		}
		Clear-Folder (Join-Path $env:SystemRoot 'SoftwareDistribution\Download') ([DateTime]::MaxValue)
	} catch { $total.updateError = [string]$_.Exception.Message }
	finally {
		foreach ($name in $running) { try { Start-Service -Name $name } catch { Send-Log "${name}: $($_.Exception.Message)" } }
	}
}
if (-not (Test-Cancelled)) { $total.complete = $true }
$total
