# Marks a machine-wide startup entry as enabled or disabled, exactly as Task Manager does.
$base = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
$key = $base.CreateSubKey($Params.key)
$key.SetValue($Params.name, [byte[]]@($Params.bytes), 'Binary')
$key.Close()
@{ complete = $true }
