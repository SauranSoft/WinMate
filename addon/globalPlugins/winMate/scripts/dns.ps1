# Sets or resets the DNS servers of one adapter, or clears the DNS cache.
if ($Params.action -ne 'flush') {
	if ($Params.servers.Count) { Set-DnsClientServerAddress -InterfaceIndex $Params.index -ServerAddresses @($Params.servers) }
	else { Set-DnsClientServerAddress -InterfaceIndex $Params.index -ResetServerAddresses }
}
Clear-DnsClientCache
@{ complete = $true }
