# Runs SFC or DISM and reports the percentage. DISM is always asked for English, so its text can be read.
$system = Join-Path $env:SystemRoot 'System32'
$state = @{ last = -1; lines = New-Object 'Collections.Generic.List[string]' }
$onLine = {
	param($Text)
	if ($Text -match '(\d{1,3})(?:[.,]\d+)?\s*%') {
		$percent = [Math]::Min(100, [int]$Matches[1])
		if ($percent -ne $state.last) { $state.last = $percent; Send-Step 'percent' $percent }
	} elseif ($Text.Trim()) { $state.lines.Add($Text.Trim()) }
}
if ($Params.mode -eq 'sfc') {
	$code = Invoke-Program "$system\sfc.exe" '/scannow' ([Text.Encoding]::Unicode) $onLine
} else {
	$oem = [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.OEMCodePage)
	$code = Invoke-Program "$system\dism.exe" "/Online /English /Cleanup-Image /$($Params.mode)" $oem $onLine
}
if ($null -eq $code) { return @{} }
# SFC writes its verdict to the CBS log in English, whatever the language of Windows.
$verdict = @()
if ($Params.mode -eq 'sfc') {
	try {
		$stream = New-Object IO.FileStream("$env:SystemRoot\Logs\CBS\CBS.log", 'Open', 'Read', 'ReadWrite')
		[void]$stream.Seek(-[Math]::Min($stream.Length, 3MB), 'End')
		$reader = New-Object IO.StreamReader($stream)
		$since = [DateTime]::Now.AddHours(-3).ToString('yyyy-MM-dd HH:mm:ss')
		while ($null -ne ($entry = $reader.ReadLine())) {
			if ($entry -match '\[SR\]' -and $entry -match 'Cannot repair|Repairing \d+ comp|Verify complete' -and [string]::CompareOrdinal($entry, $since) -gt 0) { $verdict += $entry }
		}
		$reader.Close()
	} catch { }
}
@{ complete = $true; code = $code; output = ($state.lines -join "`n"); verdict = (@($verdict | Select-Object -Last 40) -join "`n") }
