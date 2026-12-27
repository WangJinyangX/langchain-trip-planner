[CmdletBinding(DefaultParameterSetName='Existing')]
param(
  [Parameter(ParameterSetName='Existing')][string]$TaskName = 'TripPlanner-AutomatedBackup',
  [Parameter(ParameterSetName='Existing')][string]$TaskPath = '\',
  [Parameter(ParameterSetName='Existing')][switch]$UpdateExistingAction,
  [Parameter(ParameterSetName='New', Mandatory=$true)][string]$PythonPath,
  [Parameter(ParameterSetName='New')][string]$BackupRoot = "$PSScriptRoot\..\backups",
  [Parameter(ParameterSetName='New')][string]$ReplicaRoot,
  [Parameter(ParameterSetName='New')][string]$At = "03:00",
  [Parameter(ParameterSetName='New')][switch]$Install,
  [Parameter(ParameterSetName='New', Mandatory=$true)]
  [Parameter(ParameterSetName='Existing')][string]$PrivateConfigDir
)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath "$PSScriptRoot\..").Path
$legacy = [IO.Path]::GetFullPath((Join-Path $projectRoot 'backend\scripts\automated_maintenance.py'))
$runner = [IO.Path]::GetFullPath((Join-Path $projectRoot 'tools\windows_backup_runner.pyw'))
if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) { throw 'Silent runner is unavailable.' }

function Resolve-TripBackupDirectory([string]$Path) {
  $base = Join-Path $projectRoot 'backups'
  $full = [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
  if ($full -ne $base -and -not $full.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Silent backups require the private backups directory of this project.'
  }
  return $full
}

if ($PrivateConfigDir) {
  $privateResolved = (Get-Item -LiteralPath $PrivateConfigDir -ErrorAction Stop).FullName.TrimEnd('\', '/')
  if (-not (Test-Path -LiteralPath $privateResolved -PathType Container)) { throw 'Expected a private configuration directory.' }
}

if ($PSCmdlet.ParameterSetName -eq 'New') {
  $pythonResolved = (Resolve-Path -LiteralPath $PythonPath).Path
  if ([IO.Path]::GetFileName($pythonResolved) -ine 'pythonw.exe') { throw 'Use pythonw.exe with the project backup dependencies.' }
  $backupResolved = Resolve-TripBackupDirectory ($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($BackupRoot))
  $lastRunReport = Join-Path $backupResolved 'last-run.json'
  $arguments = '"' + $runner + '" backup --execute --private-config-dir "' + $privateResolved + '" --backup-root "' + $backupResolved + '" --output "' + $lastRunReport + '"'
  if ($ReplicaRoot) {
    $replica = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ReplicaRoot)
    if ($replica.TrimEnd('\', '/') -eq [IO.Path]::GetPathRoot($replica).TrimEnd('\', '/')) { throw 'Use a dedicated replica directory.' }
    $arguments += ' --replica-root "' + $replica.TrimEnd('\', '/') + '"'
  }
  $taskName = 'TripPlanner-AutomatedBackup'
  if (-not $Install) { [pscustomobject]@{ Task=$taskName; Executable=$pythonResolved; Arguments=$arguments; LastRunReport=$lastRunReport; At=$At; Installed=$false }; return }
  if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) { throw 'Existing task must be reviewed; this installer never overwrites it.' }
  $action = New-ScheduledTaskAction -Execute $pythonResolved -Argument $arguments -WorkingDirectory $projectRoot
  $trigger = New-ScheduledTaskTrigger -Daily -At $At
  $principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
  $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Select-Object TaskName,State
  return
}

$tasks = @(Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath)
if ($tasks.Count -ne 1 -or $null -eq $tasks[0]) { throw 'Migration requires exactly one existing task.' }
$task = $tasks[0]
$actions = @($task.Actions)
if ($actions.Count -ne 1 -or $null -eq $actions[0]) { throw 'Migration requires exactly one reviewed existing Action.' }
$existing = $actions[0]
if ([IO.Path]::GetFileName($existing.Execute).ToLowerInvariant() -ne 'pythonw.exe') {
  throw 'Existing Action must already use the reviewed pythonw.exe; executable migration is not authorized.'
}
if (-not (Test-Path -LiteralPath $existing.Execute -PathType Leaf)) { throw 'Existing pythonw executable is unavailable.' }
$match = [regex]::Match($existing.Arguments, '^(?<prefix>\s*)(?:"(?<script>[^"]+)"|(?<script>\S+))(?<tail>\s+backup(?:\s.*)?)$', [Text.RegularExpressions.RegexOptions]::Singleline)
if (-not $match.Success) { throw 'Existing Action is not the reviewed backup command shape.' }
$script = [IO.Path]::GetFullPath($match.Groups['script'].Value)
if (-not ([string]::Equals($script, $legacy, [StringComparison]::OrdinalIgnoreCase) -or
          [string]::Equals($script, $runner, [StringComparison]::OrdinalIgnoreCase))) {
  throw 'Existing script is outside this project''s reviewed maintenance/runner paths.'
}
$tail = $match.Groups['tail'].Value
if ($tail -notmatch '(?<!\S)--execute(?!\S)') { throw 'Existing backup Action lacks the reviewed execute flag.' }
$roots = [regex]::Matches($tail, '(?<!\S)--backup-root(?:=|\s+)(?:"([^"]+)"|(\S+))')
if ($roots.Count -gt 1) { throw 'Multiple backup roots require manual review.' }
if ($roots.Count -eq 1) {
  $target = $roots[0].Groups[1].Value + $roots[0].Groups[2].Value
  if ($target -notmatch '^(?:[a-zA-Z]:[\\/]|\\\\)') { throw 'Review the existing relative backup root before changing working directories.' }
  [void](Resolve-TripBackupDirectory $target)
}
if ($existing.WorkingDirectory -ne $projectRoot) {
  $paths = [regex]::Matches($tail, '(?<!\S)--(?:replica-root|output|private-config-dir)(?:=|\s+)(?:"([^"]+)"|(\S+))')
  foreach ($item in $paths) {
    if (($item.Groups[1].Value + $item.Groups[2].Value) -notmatch '^(?:[a-zA-Z]:[\\/]|\\\\)') {
      throw 'Review relative paths before changing the working directory.'
    }
  }
}
$hasConfig = $tail -match '(?<!\S)--private-config-dir(?:=|\s)'
if ($PrivateConfigDir) {
  if ($hasConfig) { throw 'An explicit private configuration argument already exists. Review the existing task.' }
  $tail += ' --private-config-dir "' + $privateResolved + '"'
} elseif (-not $hasConfig) {
  throw 'Specify -PrivateConfigDir for the current two-database deployment.'
}
$arguments = $match.Groups['prefix'].Value + '"' + $runner + '"' + $tail
$preview = [pscustomobject]@{ TaskName=$TaskName; TaskPath=$TaskPath; Executable=$existing.Execute;
  ExistingArguments=$existing.Arguments; ProposedArguments=$arguments;
  ExistingWorkingDirectory=$existing.WorkingDirectory; ProposedWorkingDirectory=$projectRoot;
  ChangesOnly='Action script, working directory and explicitly supplied configuration directory only';
  Applied=$false }
if (-not $UpdateExistingAction) { $preview; return }
$before = [xml](Export-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath)
$preserved = @{}
foreach ($name in @('Principals','Settings','Triggers')) {
  $preserved[$name] = $before.DocumentElement.SelectSingleNode("*[local-name()='$name']").OuterXml
}
$action = New-ScheduledTaskAction -Execute $existing.Execute -Argument $arguments -WorkingDirectory $projectRoot
# No credentials, principal, settings, trigger, schedule, registration or run call.
Set-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath -Action $action | Out-Null
$after = [xml](Export-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath)
foreach ($name in $preserved.Keys) {
  if ($after.DocumentElement.SelectSingleNode("*[local-name()='$name']").OuterXml -cne $preserved[$name]) {
    throw "Task $name changed unexpectedly; preserve the evidence and review before running."
  }
}
$preview.Applied = $true
$preview
