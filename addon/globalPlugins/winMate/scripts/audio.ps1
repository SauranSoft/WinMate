# Restarts the Windows audio services. Whatever happens, both are started again.
$wait = [TimeSpan]::FromSeconds(30)
$builder = Get-Service -Name AudioEndpointBuilder
$audio = Get-Service -Name Audiosrv
$failure = $null
try {
	Stop-Service -InputObject $audio -Force
	$audio.WaitForStatus('Stopped', $wait)
	Stop-Service -InputObject $builder -Force
	$builder.WaitForStatus('Stopped', $wait)
} catch { $failure = $_.Exception.Message; Send-Log $failure }
foreach ($service in $builder, $audio) {
	for ($try = 1; $try -le 3; $try++) {
		try { Start-Service -InputObject $service; $service.WaitForStatus('Running', $wait); break }
		catch { if ($try -eq 3) { throw }; Start-Sleep -Seconds 1 }
	}
}
@{ complete = $true; restarted = ($null -eq $failure) }
