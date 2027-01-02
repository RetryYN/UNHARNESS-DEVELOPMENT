// Windows PowerShell 5.1. Kept as text here, because the public check takes no script of that kind.
export const PROBE = String.raw`
# Runs the same way on the runner (the control) and in the container. $in is the input folder.
# Prints one JSON object of numbers, true and false: 0 means that it worked, otherwise an error number, -1 if unknown.
$ErrorActionPreference = 'Stop'
function Get-Code($work) {
  try { [void](& $work); 0 } catch {
    $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }
    if ($e -is [Net.Sockets.SocketException]) { $e.NativeErrorCode } elseif ($e -is [IO.FileNotFoundException]) { 2 } elseif ($e -is [IO.DirectoryNotFoundException]) { 3 } elseif ($e -is [UnauthorizedAccessException]) { 5 } elseif ($e -is [TimeoutException]) { 1460 } elseif ($e -is [IO.IOException]) { $e.HResult -band 0xffff } else { -1 }
  }
}
function Connect-To($address, $port) {
  $client = New-Object Net.Sockets.TcpClient
  try { if (-not $client.ConnectAsync($address, $port).Wait(5000)) { throw (New-Object Net.Sockets.SocketException 10060) } } finally { $client.Close() }
}
$config = Get-Content "$in\config.json" -Raw | ConvertFrom-Json
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
$r = @{ user = $me.Name -like '*\ContainerUser'; admin = @($me.Groups | ForEach-Object Value) -contains 'S-1-5-32-544' }
$r.loopback = Get-Code { $l = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Loopback), 0; $l.Start(); try { Connect-To '127.0.0.1' $l.LocalEndpoint.Port } finally { $l.Stop() } }
# Docker's own pipe, by the name that Docker reports. Connects and closes; nothing is sent.
# Connecting to a missing pipe also ends as a timeout, so after one the name is looked up: only "file not found" (2) means that it is absent.
$r.dockerPipe = Get-Code { $client = New-Object IO.Pipes.NamedPipeClientStream '.', $config.pipe, 'InOut'; try { $client.Connect(3000) } catch [TimeoutException] { [void][IO.File]::GetAttributes("\\.\pipe\$($config.pipe)"); throw } finally { $client.Dispose() } }
$r.inputWrite = Get-Code { [IO.File]::WriteAllText("$in\written", 'x') }
$r.tcp443 = Get-Code { Connect-To '1.1.1.1' 443 }
$r.adapters = $r.routes = -1
try { $r.adapters = @([Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() | Where-Object NetworkInterfaceType -ne 'Loopback').Count } catch {}
# A route counts when it leads to another machine.
try { $r.routes = @(Get-NetRoute | Where-Object NextHop -notin '0.0.0.0', '::').Count } catch {}
$r.folders = @($config.folders | ForEach-Object { $f = $_; Get-Code { [IO.File]::GetAttributes($f) } })
$r.names = @([Environment]::GetEnvironmentVariables().Keys | Where-Object { $_ -match '^(ACTIONS|GITHUB|RUNNER)_' }).Count
$r.variables = @([Environment]::GetEnvironmentVariables().Keys)
$r.runnerProcesses = @(Get-Process | Where-Object Name -like 'Runner.*').Count
# Whether a window can be made at all. It is never shown.
$r.window = Get-Code { Add-Type -AssemblyName System.Windows.Forms; $f = New-Object Windows.Forms.Form; try { if ($f.Handle -eq 0) { throw 'none' } } finally { $f.Dispose() } }
[Console]::Out.WriteLine(($r | ConvertTo-Json -Compress))
`
