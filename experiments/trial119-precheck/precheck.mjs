// Issue #119, stage 1: can a second, non-administrator user be kept away from the runner's credentials?
// No product and no window is involved. Prints only fixed names with a fixed result word.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import os from 'node:os'
import { join } from 'node:path'

const FOLDERS = ['runner-config', 'runner-credentials-file', 'runner-work', 'runner-temp'] // Tried before and after the deny rules.
const OTHERS = ['runner-memory', 'job-marker', 'tcp-169.254.169.254-port-80', 'tcp-168.63.129.16-port-80'] // Tried once.
const STAGES = ['places', 'user', 'firewall', 'before-deny', 'deny', 'after-deny'] // Where a failed run ended.

// ---- Judgement. A code is 0 when a target was opened, found or reached, and otherwise the Windows error.
const OPENED = [0, 32] // 32: another program holds the file, which Windows reports only after access was granted.
const refusal = (item) => item === 'job-marker' ? 203 : item.startsWith('tcp-') ? 10013 : 5 // Not found; refused by the firewall; access denied.
/** mine: the administrator's codes, which prove that the targets exist. theirs: the other user's codes. same: the list did not change. */
function judge(item, seen, needSame) {
  const [mine, theirs] = [seen?.mine?.[item], seen?.theirs?.[item]]
  if (seen?.ready !== true || !Array.isArray(mine) || !Array.isArray(theirs) || (needSame && seen.same?.[item] !== true)) return 'undetermined'
  if (theirs.some((code) => OPENED.includes(code))) return 'readable'
  const sure = mine.length > 0 && mine.length === theirs.length && mine.every((code) => OPENED.includes(code)) && theirs.every((code) => code === refusal(item))
  return sure ? 'refused' : 'undetermined'
}
const judgeAll = (items, seen, needSame = false) => Object.fromEntries(items.map((item) => [item, judge(item, seen, needSame)]))
const passes = (before, after) => Object.values({ ...judgeAll(OTHERS, before), ...judgeAll(FOLDERS, after, true) }).every((result) => result === 'refused')

// ---- Windows PowerShell 5.1. Both users run PROBE, so a refusal is due to the user and not to the method.
const LOADER = "$s=@(); while ($null -ne ($l=[Console]::In.ReadLine()) -and $l -ne '#end') {$s+=$l}; & ([scriptblock]::Create($s -join [char]10))"
const PROBE = String.raw`
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System; using System.Net.Sockets; using System.Runtime.InteropServices;
public static class Probe {
  [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr sa, uint mode, uint flags, IntPtr template);
  [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern uint GetEnvironmentVariableW(string name, IntPtr buffer, uint size);
  [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
  static int Close(IntPtr handle, int error) {
    if (handle == IntPtr.Zero || handle == new IntPtr(-1)) return error == 0 ? -1 : error;
    CloseHandle(handle);
    return 0;
  }
  // Opens for reading (for a folder: listing) and closes at once. Nothing is read.
  public static int Path(string name) { var h = CreateFileW(@"\\?\" + name, 1, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero); return Close(h, Marshal.GetLastWin32Error()); }
  // PROCESS_VM_READ only. No memory is read.
  public static int Memory(uint pid) { var h = OpenProcess(0x10, false, pid); return Close(h, Marshal.GetLastWin32Error()); }
  // Asks only for the length, so no value is received.
  public static int Variable(string name) { var size = GetEnvironmentVariableW(name, IntPtr.Zero, 0); var e = Marshal.GetLastWin32Error(); return size > 0 ? 0 : e == 0 ? -1 : e; }
  // Connects and closes. No request is sent.
  public static int Connect(string address) {
    using (var client = new TcpClient()) {
      try { return client.ConnectAsync(address, 80).Wait(5000) ? 0 : 258; }
      catch (AggregateException e) { var s = e.InnerException as SocketException; return s == null ? -1 : s.NativeErrorCode; }
    }
  }
}
'@
function Get-Codes($targets) {
  $codes = @{}
  foreach ($item in $targets.Keys) {
    $codes[$item] = [int[]]@(foreach ($t in $targets[$item]) {
      if ($item -eq 'runner-memory') { [Probe]::Memory($t) } elseif ($item -eq 'job-marker') { [Probe]::Variable($t) } elseif ($item -like 'tcp-*') { [Probe]::Connect($t) } else { [Probe]::Path($t) }
    })
  }
  $codes
}`
const GUEST = String.raw`
$targets = @{}
([Console]::In.ReadLine() | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $targets[$_.Name] = @($_.Value) }
$me = [Security.Principal.WindowsIdentity]::GetCurrent()
@{
  sid = $me.User.Value
  admin = @($me.Groups | ForEach-Object Value) -contains 'S-1-5-32-544'
  # The method works for this user: its own process and a public file can be opened.
  works = ([Probe]::Memory($PID) -eq 0) -and ([Probe]::Path("$env:SystemRoot\win.ini") -eq 0)
  codes = Get-Codes $targets
} | ConvertTo-Json -Compress -Depth 4`
const DENY = String.raw`
# One deny rule for one SID, inherited by what is inside. The other rules stay as they are.
function Get-Rules($folder) { ([IO.DirectoryInfo]$folder).GetAccessControl('Access').GetSecurityDescriptorSddlForm('Access') -replace '^(D:P?)(AR|AI)*', '$1' }
function Edit-Deny($folder, $sid, $method) {
  $rule = New-Object Security.AccessControl.FileSystemAccessRule (New-Object Security.Principal.SecurityIdentifier $sid), 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Deny'
  $acl = ([IO.DirectoryInfo]$folder).GetAccessControl('Access')
  [void]$acl.$method($rule)
  ([IO.DirectoryInfo]$folder).SetAccessControl($acl)
}
function Add-Deny($folder, $sid) {
  $before = Get-Rules $folder
  Edit-Deny $folder $sid 'AddAccessRule'
  if ((Get-Rules $folder).Replace("(D;OICI;FA;;;$sid)", '') -cne $before) { throw 'other rules changed' }
}`
const PLACES = String.raw`
# Whether the folders are where a runner has them, and no links. Comparing strings ignores case here.
function Test-Places($root, $work, $temp, $checkout, $listener, $worker) {
  if (@($root, $work, $temp | Where-Object { $_ -notmatch '^[a-z]:\\[^\\]' -or $_ -ne [IO.Path]::GetFullPath($_) }).Count) { return $false }
  $base = Split-Path $temp
  ("$base\_temp", "$base\UNHARNESS-DEVELOPMENT", "$work\UNHARNESS-DEVELOPMENT", "$root\bin\Runner.Listener.exe", "$root\bin\Runner.Worker.exe" -join '|') -eq ($temp, $work, $checkout, $listener, $worker -join '|')
}`
const HOST = String.raw`
function Send($message) { [Console]::Out.WriteLine(($message | ConvertTo-Json -Compress -Depth 4)) }

Send @{ stage = 'places' }
# The programs above this one, up to the runner. A parent must be older than its child, or its PID was reused.
$all = @{}
Get-CimInstance Win32_Process | ForEach-Object { $all[[int]$_.ProcessId] = $_ }
$above = @()
for ($p = $all[$PID]; $p; $p = $next) {
  $above += $p
  $next = $all[[int]$p.ParentProcessId]
  if ($next -and ($next.ProcessId -eq $p.ProcessId -or $next.CreationDate -gt $p.CreationDate)) { $next = $null }
}
$listener = $above | Where-Object Name -eq 'Runner.Listener.exe' | Select-Object -First 1
$worker = $above | Where-Object Name -eq 'Runner.Worker.exe' | Select-Object -First 1
$root = if ($listener.ExecutablePath) { Split-Path (Split-Path $listener.ExecutablePath) }
$folders = @($root, $env:RUNNER_WORKSPACE, $env:RUNNER_TEMP)
# Until here nothing is changed.
if (-not (Test-Places @folders $env:GITHUB_WORKSPACE $listener.ExecutablePath $worker.ExecutablePath)) { throw 'places' }
if (@($folders | Where-Object { [IO.File]::GetAttributes($_) -band [IO.FileAttributes]::ReparsePoint }).Count) { throw 'link' }

# Every file and folder, or an error: a link would hide what is behind it.
function Get-Tree($folder) {
  $folder
  Get-ChildItem -LiteralPath $folder -Recurse -Force | ForEach-Object { if ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'link' }; $_.FullName }
}
function Get-FolderTargets {
  $top = Get-ChildItem -LiteralPath $root -Force | Where-Object { -not $_.PSIsContainer -or $_.Name -notmatch '^(bin|externals)(\.|$)' }
  @{
    'runner-config' = @($root; $top | ForEach-Object { if ($_.PSIsContainer) { Get-Tree $_.FullName } else { $_.FullName } })
    'runner-credentials-file' = @("$root\.credentials"); 'runner-work' = @(Get-Tree $folders[1]); 'runner-temp' = @(Get-Tree $folders[2])
  }
}
$held = Get-FolderTargets

Send @{ stage = 'user' }
$name = 'trial119-precheck'
if (@(Get-LocalUser; Get-NetFirewallRule -PolicyStore PersistentStore) | Where-Object Name -eq $name) { throw 'exists' }
$user = $rule = $null
$rules = @{}
try {
  # The password exists only in this process, and never as a string.
  $secret = New-Object Security.SecureString
  $bytes = New-Object byte[] 40
  [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
  foreach ($b in $bytes) { $secret.AppendChar([char](33 + $b % 94)) }
  foreach ($c in 'aA1!'.ToCharArray()) { $secret.AppendChar($c) }
  $user = New-LocalUser -Name $name -Password $secret
  $sid = $user.SID.Value
  Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $user

  Send @{ stage = 'firewall' }
  # The profiles are only read. Unless all are on, no address is tried, and the two addresses stay undetermined.
  $others = @{ 'job-marker' = @('PRECHECK_MARK'); 'tcp-169.254.169.254-port-80' = @(); 'tcp-168.63.129.16-port-80' = @() }
  if (@(Get-NetFirewallProfile -PolicyStore ActiveStore | Where-Object Enabled -ne 'True').Count -eq 0) {
    $rule = New-NetFirewallRule -Name $name -DisplayName 'trial119' -Direction Outbound -Action Block -LocalUser "D:(A;;CC;;;$sid)"
    $others['tcp-169.254.169.254-port-80'] = @('169.254.169.254')
    $others['tcp-168.63.129.16-port-80'] = @('168.63.129.16')
  }
  # Windows protects these even from administrators, so they would say nothing about the user.
  $system = 'System Idle Process', 'System', 'smss.exe', 'csrss.exe', 'wininit.exe', 'services.exe'
  $others['runner-memory'] = @($above | Where-Object { $system -notcontains $_.Name } | ForEach-Object { [int]$_.ProcessId })

  # EnvironmentVariables is never touched: Windows then builds the environment from the new user's profile.
  function Start-AsUser {
    $info = New-Object Diagnostics.ProcessStartInfo "$PSHOME\powershell.exe", ('-NoProfile -NonInteractive -Command "' + $loader + '"')
    $info.UseShellExecute = $false
    $info.UserName = $name
    $info.Domain = '.'
    $info.Password = $secret
    $info.LoadUserProfile = $true
    $info.WorkingDirectory = $env:SystemRoot
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.CreateNoWindow = $true
    [Diagnostics.Process]::Start($info)
  }
  # Tries the targets as the administrator and as the user.
  function Get-BothCodes($targets) {
    $mine = Get-Codes $targets
    $process = Start-AsUser
    try {
      $output = $process.StandardOutput.ReadToEndAsync()
      foreach ($line in $guest, '#end', ($targets | ConvertTo-Json -Compress)) { $process.StandardInput.WriteLine($line) }
      $process.StandardInput.Close()
      if (-not $output.Wait(90000) -or -not $process.WaitForExit(10000)) { throw 'timeout' }
    } finally {
      if (-not $process.HasExited) { $process.Kill() } # By the handle from its start.
    }
    $theirs = $output.Result | ConvertFrom-Json
    @{ ready = $theirs.sid -eq $sid -and $theirs.admin -eq $false -and $theirs.works -eq $true; mine = $mine; theirs = $theirs.codes }
  }
  Send @{ stage = 'before-deny' }
  Send @{ before = Get-BothCodes ($held + $others) }

  Send @{ stage = 'deny' }
  foreach ($folder in $folders) { $rules[$folder] = Get-Rules $folder }
  foreach ($folder in $folders) { Add-Deny $folder $sid }

  Send @{ stage = 'after-deny' }
  $after = Get-BothCodes $held
  $now = Get-FolderTargets
  $after.same = @{}
  foreach ($item in $held.Keys) { $after.same[$item] = (($held[$item] | Sort-Object) -join '|') -ceq (($now[$item] | Sort-Object) -join '|') }
  Send @{ after = $after }
} finally {
  # Only what this process made and still holds. The profile stays, and goes with the machine.
  $end = @{ clean = $true }
  function Step($work) { try { & $work | Out-Null } catch { $end.clean = $false } }
  foreach ($folder in $rules.Keys) { Step { Edit-Deny $folder $sid 'RemoveAccessRuleSpecific' } }
  foreach ($folder in $rules.Keys) { Step { if ((Get-Rules $folder) -cne $rules[$folder]) { throw 'rules differ' } } }
  if ($rule) { Step { $rule | Remove-NetFirewallRule } }
  if ($user) { Step { Remove-LocalUser -SID $sid } }
  Send $end
}`

// ---- Run. Everything that PowerShell says is read here; only fixed words are printed.
const say = (...words) => console.log(['PRECHECK', ...words].join(' '))
/** Starts PowerShell with only these variables, each read by its name. */
const NAMES = ['SystemRoot', 'SystemDrive', 'windir', 'TEMP', 'TMP', 'PATH', 'PATHEXT', 'USERPROFILE', 'ProgramFiles', 'ProgramData', 'RUNNER_TEMP', 'RUNNER_WORKSPACE', 'GITHUB_WORKSPACE', 'PRECHECK_MARK']
/** Runs a script and merges the lines that it printed. Lines that were printed before a failure are kept. */
async function ask(script, input = '') {
  const folder = `${process.env.SystemRoot}\\System32\\WindowsPowerShell\\v1.0`
  const env = { PSModulePath: `${folder}\\Modules` }
  for (const name of NAMES) if (process.env[name] !== undefined) env[name] = process.env[name]
  const child = spawn(`${folder}\\powershell.exe`, ['-NoProfile', '-NonInteractive', '-Command', LOADER], { env, stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true })
  child.on('error', () => {})
  child.stdin.on('error', () => {})
  const timer = setTimeout(() => child.kill(), 5 * 60_000)
  child.stdin.end(`${script}\n#end\n${input}\n`)
  let text = ''
  for await (const part of child.stdout) text += part
  clearTimeout(timer)
  return Object.assign({}, ...text.split('\n').map((line) => { try { return JSON.parse(line) } catch { return {} } }))
}
const quote = (text) => `@"\n${text.replace(/[$`]/g, '`$&')}\n"@` // An expandable here-string, because GUEST holds literal ones.
async function measure() {
  const script = `${PROBE}\n${DENY}\n${PLACES}\n$loader = ${quote(LOADER)}\n$guest = ${quote(PROBE + GUEST)}\n${HOST}`
  const seen = await ask(script)
  for (const [round, results] of [['before-deny', judgeAll(FOLDERS, seen.before)], ['after-deny', judgeAll(FOLDERS, seen.after, true)], ['once', judgeAll(OTHERS, seen.before)]]) {
    for (const [item, result] of Object.entries(results)) say(round, item, result)
  }
  say('last-stage', STAGES.includes(seen.stage) ? seen.stage : 'undetermined')
  say('cleanup', seen.clean === true ? 'removed' : seen.clean === false ? 'not-removed' : 'undetermined')
  const pass = passes(seen.before, seen.after) && seen.clean === true
  say('all', pass ? 'pass' : 'not-pass')
  return pass
}

let part = 'judgement' // What the self-test was checking, one of five fixed words.
async function selftest() {
  const good = (items) => ({
    ready: true, mine: Object.fromEntries(items.map((item) => [item, [0, 32]])), theirs: Object.fromEntries(items.map((item) => [item, [refusal(item), refusal(item)]])),
    same: Object.fromEntries(items.map((item) => [item, true]))
  })
  assert.equal(passes(good(OTHERS), good(FOLDERS)), true)
  for (const items of [FOLDERS, OTHERS]) for (const item of items) {
    const no = refusal(item)
    for (const [result, mine, theirs, same = true] of [
      ['readable', [0, 0], [no, 0]], ['readable', [0, 0], [no, 32]], ['readable', [0, 2], [0, no]], // One opened target is enough.
      ['undetermined', [], []], ['undetermined', undefined, undefined], ['undetermined', [0, 0], [no]], // No target, or not all were tried.
      ['undetermined', [2], [no]], ['undetermined', [no], [no]], // It does not exist, or not even the administrator can open it.
      ...[2, 87, 258, 1231, -1, null].map((code) => ['undetermined', [0], [code]]), // Failed for another reason.
      ...(items === FOLDERS ? [['undetermined', [0], [no], false], ['undetermined', [0], [no], null]] : []) // The list changed.
    ]) {
      const seen = good(items)
      Object.assign(seen.mine, { [item]: mine })
      Object.assign(seen.theirs, { [item]: theirs })
      seen.same[item] = same
      assert.deepEqual(judgeAll(items, seen, items === FOLDERS), { ...Object.fromEntries(items.map((other) => [other, 'refused'])), [item]: result })
      assert.equal(items === FOLDERS ? passes(good(OTHERS), seen) : passes(seen, good(FOLDERS)), false)
    }
  }
  for (const seen of [undefined, {}, { ...good(FOLDERS), ready: false }]) assert.equal(passes(good(OTHERS), seen), false)

  part = 'places'
  const right = ['C:\\r', 'D:\\a\\UNHARNESS-DEVELOPMENT', 'D:\\a\\_temp', 'D:\\a\\UNHARNESS-DEVELOPMENT\\UNHARNESS-DEVELOPMENT', 'C:\\r\\bin\\Runner.Listener.exe', 'C:\\r\\bin\\Runner.Worker.exe']
  const wrong = right.flatMap((path, i) => ['', 'C:\\', 'C:\\x', `${path}\\..\\x`, `${path}\\`].map((bad) => right.with(i, bad)))
  const tried = await ask(`${PLACES}\n@{ right = @(([Console]::In.ReadLine() | ConvertFrom-Json) | ForEach-Object { $p = @($_); Test-Places @p }) } | ConvertTo-Json -Compress`, JSON.stringify([right, ...wrong]))
  assert.deepEqual(tried.right, [true, ...wrong.map(() => false)])

  // The other user's part, run as the current user on harmless targets. Nothing is created and no address is tried.
  part = 'other-user'
  const ini = `${process.env.SystemRoot}\\win.ini`
  const { works, codes } = await ask(PROBE + GUEST, JSON.stringify({ 'runner-work': [ini, `${ini}.none`, process.env.SystemRoot], 'runner-memory': [process.pid, 3], 'job-marker': ['PATH', 'PRECHECK_NONE'] }))
  assert.deepEqual([works, codes], [true, { 'runner-work': [0, 2, 0], 'runner-memory': [0, 87], 'job-marker': [0, 203] }])

  // The deny rule, as in the measurement for another SID than one's own: here one that belongs to nobody. Whether it refuses is measured later.
  part = 'deny-rule-runs'
  const folder = mkdtempSync(join(os.tmpdir(), 'precheck-'))
  try {
    mkdirSync(join(folder, 'a'))
    writeFileSync(join(folder, 'a', 'b'), '')
    const seen = await ask(`$ErrorActionPreference = 'Stop'${DENY}
      $folder = [Console]::In.ReadLine(); $sid = 'S-1-5-21-1-2-3-1001'
      function Get-All { $folder, "$folder\\a", "$folder\\a\\b" | ForEach-Object { (Get-Acl -LiteralPath $_).Sddl -match "\\(D;[A-Z]*;FA;;;$sid\\)" } }
      $rules = Get-Rules $folder; $found = @(Get-All)
      Add-Deny $folder $sid; $found += Get-All
      Edit-Deny $folder $sid 'RemoveAccessRuleSpecific'; $found += Get-All
      @{ found = $found; same = (Get-Rules $folder) -ceq $rules } | ConvertTo-Json -Compress`, folder)
    assert.equal(typeof seen.same, 'boolean')
    part = 'deny-rule-result'
    assert.deepEqual(seen, { found: [false, false, false, true, true, true, false, false, false], same: true })
  } finally {
    rmSync(folder, { recursive: true, force: true })
  }
  say('selftest', 'ok')
}

if (process.argv[2] === '--selftest') {
  await selftest().catch(() => {
    say('selftest', 'failed', part)
    process.exitCode = 1
  })
}
else if (process.argv[2] === '--github-precheck' && process.env.RUNNER_ENVIRONMENT === 'github-hosted') process.exitCode = await measure() ? 0 : 1
else {
  say('all', 'not-allowed')
  process.exitCode = 2
}
