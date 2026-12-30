# Shared part of every elevated WinMate script. $WmPipe and $WmCancel come from the bootstrap command.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Off
# Only system modules: a module planted in the user's profile must not be loaded as administrator.
$env:PSModulePath = "$env:ProgramFiles\WindowsPowerShell\Modules;$PSHOME\Modules"
$env:Path = "$env:SystemRoot\System32;$env:SystemRoot;$env:SystemRoot\System32\Wbem;$PSHOME"

function Send-Message($Message) {
	# NVDA may have been closed. The work still has to be finished properly.
	try {
		$json = ConvertTo-Json -InputObject $Message -Compress -Depth 5
		$bytes = (New-Object Text.UTF8Encoding($false)).GetBytes($json + "`n")
		$WmPipe.Write($bytes, 0, $bytes.Length)
		$WmPipe.Flush()
	} catch { }
}
function Send-Step([string]$Code, $Percent = $null) { Send-Message @{ t = 'step'; c = $Code; p = $Percent } }
function Send-Log([string]$Text) { if ($Text) { Send-Message @{ t = 'log'; m = $Text } } }
function Test-Cancelled { return $WmCancel.WaitOne(0) }

# Runs a console program and returns its exit code. Output goes to $OnLine, split at CR and LF.
function Invoke-Program([string]$File, [string]$Arguments, [Text.Encoding]$Encoding, [scriptblock]$OnLine) {
	$info = New-Object Diagnostics.ProcessStartInfo($File, $Arguments)
	$info.UseShellExecute = $false
	$info.CreateNoWindow = $true
	$info.RedirectStandardOutput = $true
	$info.StandardOutputEncoding = $Encoding
	$process = [Diagnostics.Process]::Start($info)
	$buffer = New-Object char[] 1024
	$line = New-Object Text.StringBuilder
	$read = $process.StandardOutput.ReadAsync($buffer, 0, $buffer.Length)
	while ($true) {
		if (Test-Cancelled) {
			if (-not $process.HasExited) { $process.Kill() }
			$process.WaitForExit()
			return $null
		}
		if (-not $read.Wait(200)) { continue }
		$count = $read.Result
		if ($count -eq 0) { break }
		for ($i = 0; $i -lt $count; $i++) {
			$char = $buffer[$i]
			if ($char -eq "`r" -or $char -eq "`n") {
				if ($line.Length) { & $OnLine $line.ToString(); [void]$line.Clear() }
			} elseif ($char -ne [char]0) { [void]$line.Append($char) }
		}
		$read = $process.StandardOutput.ReadAsync($buffer, 0, $buffer.Length)
	}
	if ($line.Length) { & $OnLine $line.ToString() }
	$process.WaitForExit()
	return $process.ExitCode
}

function Invoke-WinMate([scriptblock]$Body, [string]$Json) {
	$done = @{ t = 'done'; cancelled = $false; error = $null; data = @{} }
	try {
		$output = @(& $Body (ConvertFrom-Json $Json))
		$data = $output | Where-Object { $_ -is [Collections.IDictionary] } | Select-Object -Last 1
		if ($data) { $done.data = $data }
	} catch {
		$done.error = [string]$_.Exception.Message
	}
	$done.cancelled = [bool]((Test-Cancelled) -and -not $done.data.complete)
	Send-Message $done
	try { $WmPipe.WaitForPipeDrain() } catch { }
	$WmPipe.Dispose()
}
