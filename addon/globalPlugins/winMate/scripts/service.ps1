# Starts, stops, restarts a service or changes its start type. Dependent services are restored.
$service = Get-Service -Name $Params.name
$wait = [TimeSpan]::FromSeconds(45)
function Stop-Target {
	$script:dependents = @($service.DependentServices | Where-Object { $_.Status -eq 'Running' })
	$blocked = @($script:dependents | Where-Object { $Params.protected -contains $_.Name.ToLowerInvariant() })
	if ($blocked.Count) { throw "Protected dependent services: $(($blocked | ForEach-Object { $_.Name }) -join ', ')" }
	Stop-Service -InputObject $service -Force
	$service.WaitForStatus('Stopped', $wait)
}
function Start-Target {
	Start-Service -InputObject $service
	$service.WaitForStatus('Running', $wait)
}
switch ($Params.action) {
	'start' { Start-Target }
	'stop' { Stop-Target }
	'restart' {
		Stop-Target
		Start-Target
		foreach ($item in $dependents) {
			try { Start-Service -InputObject $item } catch { Send-Log "$($item.Name): $($_.Exception.Message)" }
		}
	}
	'startType' {
		$sc = Join-Path $env:SystemRoot 'System32\sc.exe'
		& $sc config $Params.name start= $Params.startType | ForEach-Object { Send-Log $_ }
		if ($LASTEXITCODE -ne 0) { throw "sc.exe: $LASTEXITCODE" }
	}
}
@{ complete = $true }
