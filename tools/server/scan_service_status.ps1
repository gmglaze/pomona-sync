<#
.SYNOPSIS
Shows how Pomona's scan service is doing on this computer, and what to do when it isn't running.

.DESCRIPTION
Run it on the server in a PowerShell started as administrator (the service's task, log and token are readable by
administrators and the service's account only):

    powershell -ExecutionPolicy Bypass -File tools\server\scan_service_status.ps1

It changes nothing. It shows the task (its state, and its last result explained), the service's account, whether the
service listens and answers with its token, refused logons for the account, and the end of the service's log. The
token is never shown.
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$TaskName = 'Pomona scan service',
    [string]$DataDir = (Join-Path $env:ProgramData 'PomonaScan'),
    [int]$Port = 47811,
    [int]$LogLines = 25
)

$ErrorActionPreference = 'Continue'
Set-StrictMode -Version 3

function Say([string]$Text) { Write-Host "Pomona scan service: $Text" }

# A task's last result, for the ones a service account's task ends with ({0} is the account)
$Results = @{
    '00000000' = 'it ran and stopped without an error (the service only stops when it is stopped)'
    '00041300' = 'ready to run'
    '00041301' = 'running'
    '00041303' = 'it has not run yet'
    '00041306' = 'it was stopped'
    '800710E0' = 'Windows refused to start it: its conditions or settings stop it'
    '8007052E' = "{0}'s password kept in the task is wrong: run setup_scan_service.ps1 again with the current password"
    '8007052F' = '{0} may not log on this way (a blank password, say): set one with net user, then run setup_scan_service.ps1 again'
    '80070530' = '{0} may not log on at this time of day'
    '80070532' = "{0}'s password has expired: set a new one, then run setup_scan_service.ps1 again"
    '80070533' = '{0} is disabled: net user with /active:yes'
    '80070569' = '{0} may not log on as a batch job: secpol.msc, Local Policies, User Rights Assignment, Log on as a batch job, add it'
}

# Why Windows refused a logon (a refused logon's status)
$Refusals = @{
    'C000015B' = 'the account may not log on this way: a task needs Log on as a batch job'
    'C000006D' = 'a wrong user name or password'
    'C000006A' = 'a wrong password'
    'C0000071' = 'its password has expired'
    'C0000072' = 'the account is disabled'
    'C000006F' = 'outside its logon hours'
    'C0000234' = 'the account is locked out'
}

# ---- the task -----------------------------------------------------------------------------------------------------
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
$user = ''
if (-not $task) {
    Say "there is no task named '$TaskName': run setup_scan_service.ps1"
} else {
    $user = [string]$task.Principal.UserId
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    $code = '{0:X8}' -f $info.LastTaskResult
    $why = $Results[$code]
    if ($why) { $why = $why -f $user } else { $why = "the service stopped with exit code $($info.LastTaskResult): its log below says why" }
    Say ("the task is {0}, as {1} ({2} logon), last run {3}" -f $task.State, $user, $task.Principal.LogonType, $info.LastRunTime)
    Say ("its last result is 0x{0}: {1}" -f $code, $why)
}

# ---- the account --------------------------------------------------------------------------------------------------
$name = ''
if ($user) { $name = $user.Split('\')[-1] }
$account = $null
if ($name) { $account = Get-LocalUser -Name $name -ErrorAction SilentlyContinue }
if ($account) {
    $sid = $account.SID.Value
    $profiles = @(Get-CimInstance Win32_UserProfile -ErrorAction SilentlyContinue | Where-Object { $_.SID -eq $sid })
    $where = 'none yet (it has never logged on)'
    if ($profiles.Count) { $where = $profiles[0].LocalPath }
    Say ("the account {0}: enabled {1}, password required {2}, password set {3}, profile {4}" -f $name, $account.Enabled, $account.PasswordRequired, $account.PasswordLastSet, $where)

    # Log on as a batch job, which a task that keeps a password logs on with (read from an export of the rights)
    $export = Join-Path $env:TEMP ('pomona-rights-' + [guid]::NewGuid().ToString('N') + '.inf')
    & secedit.exe /export /cfg $export /areas USER_RIGHTS /quiet | Out-Null
    if (Test-Path -LiteralPath $export) {
        $line = Select-String -LiteralPath $export -Pattern '^SeBatchLogonRight\s*=' | Select-Object -First 1
        $holders = @()
        if ($line) { $holders = @(($line.Line -split '=', 2)[1].Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
        # The account itself, or a group every signed-in account is in (Users, Authenticated Users)
        $has = @($holders | Where-Object { $_ -in @("*$sid", $name, $user, '*S-1-5-32-545', '*S-1-5-11') }).Count -gt 0
        Say ("{0} may log on as a batch job: {1}" -f $name, $has)
        if (-not $has) { Say 'its task needs that right to run: run setup_scan_service.ps1 again, which grants it' }
        Remove-Item -LiteralPath $export -Force -ErrorAction SilentlyContinue
    }

    # Logons Windows refused for the account in the last day (when failed logons are audited)
    try {
        $refused = @(Get-WinEvent -FilterHashtable @{ LogName = 'Security'; Id = 4625; StartTime = (Get-Date).AddDays(-1) } -MaxEvents 500 -ErrorAction Stop |
            Where-Object { $_.Properties.Count -gt 10 -and [string]$_.Properties[5].Value -eq $name } | Select-Object -First 5)
        foreach ($e in $refused) {
            $status = '{0:X8}' -f $e.Properties[7].Value
            $meaning = $Refusals[$status]
            if (-not $meaning) { $meaning = 'see the Security log' }
            Say ("a logon refused at {0}: logon type {1}, status 0x{2} ({3})" -f $e.TimeCreated, $e.Properties[10].Value, $status, $meaning)
        }
        if (-not $refused.Count) { Say "no refused logons for $name in the last day" }
    } catch {
        Say 'no refused logons recorded in the last day (or failed logons are not audited here)'
    }
}

# ---- the service --------------------------------------------------------------------------------------------------
$procs = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf('scan_service.py', [StringComparison]::OrdinalIgnoreCase) -ge 0 })
Say ("its processes: {0}" -f $(if ($procs.Count) { ($procs | ForEach-Object { "pid $($_.ProcessId) since $($_.CreationDate)" }) -join ', ' } else { 'none' }))

$listen = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
if ($listen.Count) {
    Say ("listening on port {0} ({1})" -f $Port, (($listen | ForEach-Object { $_.LocalAddress }) -join ', '))
} else {
    Say "nothing listens on port $Port"
}

$TokenFile = Join-Path $DataDir 'token.txt'
if ($listen.Count -and (Test-Path -LiteralPath $TokenFile)) {
    try {
        $tok = (Get-Content -LiteralPath $TokenFile -Raw).Trim()
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/health" -Headers @{ Authorization = "Bearer $tok" } -TimeoutSec 5 -UseBasicParsing
        Say ("it answers with its token: service {0}, worker script {1}, {2} queued, a step running: {3}" -f $h.service, $h.worker, $h.queued, $h.running)
    } catch {
        Say ("it didn't answer with its token: " + $_.Exception.Message)
    }
}

$fw = @(Get-NetFirewallRule -DisplayName $TaskName -ErrorAction SilentlyContinue)
Say ("the firewall rule '{0}': {1}" -f $TaskName, $(if ($fw.Count) { 'there, enabled ' + $fw[0].Enabled } else { 'not there' }))

$Log = Join-Path $DataDir 'work\scan_service.log'
if (Test-Path -LiteralPath $Log) {
    Say "the end of its log, ${Log}:"
    Get-Content -LiteralPath $Log -Tail $LogLines | ForEach-Object { "    $_" }
} else {
    Say "no log yet at ${Log}: the service hasn't started as its account"
}
