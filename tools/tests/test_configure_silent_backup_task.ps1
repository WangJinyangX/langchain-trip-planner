# Pure mocked Task Scheduler test. Never registers, runs, starts or stops a task.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$migration = Join-Path $root 'tools\configure_silent_backup_task.ps1'
$pythonw = & python -c "from pathlib import Path; import sys; print(Path(sys.executable).with_name('pythonw.exe'))"
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw 'The active Python installation needs pythonw.exe.' }
$private = (Get-Item -LiteralPath $PSScriptRoot).FullName
$backup = Join-Path $root 'backups\private copies'
$plan = & $migration -PythonPath $pythonw -BackupRoot ($backup + '\') -PrivateConfigDir $private
if ($plan.Installed -or -not $plan.Arguments.Contains('windows_backup_runner.pyw" backup --execute --private-config-dir "' + $private + '" --backup-root "' + $backup + '"')) { throw 'Incomplete installation preview.' }
$rejected = $false
try { & $migration -PythonPath $pythonw -BackupRoot $root -PrivateConfigDir $private | Out-Null } catch { $rejected=$true }
if (-not $rejected) { throw 'Outside backup target accepted.' }
$legacy = Join-Path $root 'backend\scripts\automated_maintenance.py'
$tail = ' backup --execute --project langchain-trip-planner --backup-root "' + $backup + '" --output "' + $backup + '\last-run.json"'
$global:TripSilentTaskFixture = [pscustomobject]@{ Actions=@([pscustomobject]@{ Execute=$pythonw; Arguments=('"'+$legacy+'"'+$tail); WorkingDirectory=$root }) }
$global:TripSilentTaskSetCalls = 0
function Get-ScheduledTask { param($TaskName,$TaskPath); $global:TripSilentTaskFixture }
function Export-ScheduledTask { param($TaskName,$TaskPath); '<Task><Principals><Principal><UserId>fixture-user</UserId><RunLevel>LeastPrivilege</RunLevel><LogonType>InteractiveToken</LogonType></Principal></Principals><Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy></Settings><Triggers><CalendarTrigger><StartBoundary>2026-10-27T03:00:00</StartBoundary></CalendarTrigger></Triggers></Task>' }
function New-ScheduledTaskAction { param($Execute,$Argument,$WorkingDirectory); [pscustomobject]@{Execute=$Execute;Arguments=$Argument;WorkingDirectory=$WorkingDirectory} }
function Set-ScheduledTask {
  param($TaskName,$TaskPath,$Action)
  if (@($PSBoundParameters.Keys | Where-Object {$_ -notin @('TaskName','TaskPath','Action')}).Count) { throw 'Unexpected mutation parameter' }
  $global:TripSilentTaskSetCalls++;$global:TripSilentTaskFixture.Actions=@($Action);$global:TripSilentTaskFixture
}
$rejected = $false
try { & $migration -UpdateExistingAction | Out-Null } catch { $rejected = $true }
if (-not $rejected -or $global:TripSilentTaskSetCalls -ne 0) { throw 'Missing configuration allowed a migration.' }
$global:TripSilentTaskFixture.Actions[0].Arguments = '"' + $legacy + '"' + $tail.Replace($backup,$root)
$rejected = $false
try { & $migration -PrivateConfigDir $private -UpdateExistingAction | Out-Null } catch { $rejected=$true }
if (-not $rejected -or $global:TripSilentTaskSetCalls -ne 0) { throw 'Outside backup destination was silently accepted.' }
$global:TripSilentTaskFixture.Actions[0].Arguments = '"' + $legacy + '"' + $tail
$global:TripSilentTaskFixture.Actions[0].WorkingDirectory = $PSScriptRoot
foreach ($option in @(' --replica-root .\mirror',' --private-config-dir E:relative',' --output ".\report with spaces.json"')) {
  $global:TripSilentTaskFixture.Actions[0].Arguments = '"' + $legacy + '"' + $tail + $option
  $rejected = $false
  try { & $migration -PrivateConfigDir $private -UpdateExistingAction | Out-Null } catch { $rejected = $_.Exception.Message -like '*relative paths*' }
  if (-not $rejected -or $global:TripSilentTaskSetCalls -ne 0) { throw 'Relative destination changed.' }
}
$global:TripSilentTaskFixture.Actions[0].WorkingDirectory = $root
$global:TripSilentTaskFixture.Actions[0].Arguments = '"' + $legacy + '"' + $tail
$preview = & $migration -PrivateConfigDir $private
$tail += ' --private-config-dir "' + $private + '"'
if ($global:TripSilentTaskSetCalls -ne 0 -or $preview.Applied) { throw 'Default preview mutated the task.' }
if (-not $preview.ProposedArguments.EndsWith($tail,[StringComparison]::Ordinal)) { throw 'Original argument tail changed.' }
$applied = & $migration -PrivateConfigDir $private -UpdateExistingAction
if ($global:TripSilentTaskSetCalls -ne 1 -or -not $applied.Applied -or $global:TripSilentTaskFixture.Actions[0].Execute -cne $pythonw) { throw 'Action-only migration failed.' }
if (-not $global:TripSilentTaskFixture.Actions[0].Arguments.EndsWith($tail,[StringComparison]::Ordinal)) { throw 'Backup arguments changed.' }
$again = & $migration
if ($again.ProposedArguments -cne $applied.ProposedArguments) { throw 'Existing configuration argument was not preserved.' }
$rejected = $false
try { & $migration -PrivateConfigDir $private -UpdateExistingAction | Out-Null } catch { $rejected = $true }
if (-not $rejected -or $global:TripSilentTaskSetCalls -ne 1) { throw 'An existing configuration was silently replaced.' }
$global:TripSilentTaskFixture.Actions[0].Arguments = '"C:\other\maintenance.py"' + $tail
$rejected = $false
try { & $migration -UpdateExistingAction | Out-Null } catch { $rejected=$true }
if (-not $rejected -or $global:TripSilentTaskSetCalls -ne 1) { throw 'Unreviewed script was not rejected before mutation.' }
[pscustomobject]@{passed=$true;cases=12;taskSchedulerMocked=$true;realTaskMutations=0;dockerCalls=0}
