# Installs WinGet from the official Microsoft release on GitHub. The Microsoft Store is not needed.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$base = 'https://github.com/microsoft/winget-cli/releases/latest/download'
$bundleName = 'Microsoft.DesktopAppInstaller_8wekyb3d8bbwe.msixbundle'
# The folder is created under the system Temp with access for administrators only.
$work = Join-Path $env:SystemRoot "Temp\WinMate-$([Guid]::NewGuid().ToString('N'))"
$acl = New-Object Security.AccessControl.DirectorySecurity
$acl.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)')
[void][IO.Directory]::CreateDirectory($work, $acl)
function Get-Asset([string]$Name) {
	$target = Join-Path $work $Name
	Invoke-WebRequest -Uri "$base/$Name" -OutFile $target -UseBasicParsing
	return $target
}
function Assert-Microsoft([string]$File) {
	$signature = Get-AuthenticodeSignature -LiteralPath $File
	if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|, )O=Microsoft Corporation(,|$)') {
		throw "The Microsoft signature is not valid: $(Split-Path $File -Leaf)"
	}
}
try {
	Send-Step 'dependencies' 10
	$archive = Get-Asset 'DesktopAppInstaller_Dependencies.zip'
	Expand-Archive -LiteralPath $archive -DestinationPath "$work\deps" -Force
	if (Test-Cancelled) { return @{} }
	Send-Step 'download' 35
	$bundle = Get-Asset $bundleName
	if (Test-Cancelled) { return @{} }
	Send-Step 'verify' 70
	$dependencies = @(Get-ChildItem -LiteralPath "$work\deps\$($Params.arch)" -Filter *.appx | ForEach-Object { $_.FullName })
	foreach ($file in @($bundle) + $dependencies) { Assert-Microsoft $file }
	Send-Step 'install' 80
	# Provisioning serves every account, including the one NVDA runs under when another administrator signed in.
	$arguments = @{ Online = $true; PackagePath = $bundle; SkipLicense = $true }
	if ($dependencies.Count) { $arguments.DependencyPackagePath = $dependencies }
	Add-AppxProvisionedPackage @arguments | Out-Null
	@{ complete = $true }
} finally {
	Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
