<#
.SYNOPSIS
Sets up Pomona's scan service on this computer, the home server that runs Pomona's audio scan steps for it.

.DESCRIPTION
Run it on the server from a copy of Pomona's repository (a git clone, or the source zip of a release), in a
PowerShell started as administrator:

    powershell -ExecutionPolicy Bypass -File tools\server\setup_scan_service.ps1 -BinRoot 'D:\Tools' `
        -SharedRoot '\\your-nas\Music'

It does, in order, each step skipped when it is already done (so running it again repairs what is missing, takes
what a newer copy of the repository changed, and changes nothing else):

  1. The worker's environment: a venv made from Python 3.14, with the packages of Pomona's hash-pinned lock
     (pomona\plugins\explicit_content\workersetup\worker-lock.txt), installed the way Set up audio scan installs them
     (workersetup\packages.py): pip --require-hashes, wheels only, torch from the PyTorch CPU index.
  2. The models, from their authors' Hugging Face pages at the revisions Pomona pins (workersetup\models.py), each
     file checked against its pinned size and SHA-256 (fetch_models.py beside this script).
  3. The service folder: explicit_worker.py and scan_service.py copied from the repository, and the config.
  4. The token: a long random string in a file only the service's account and administrators can read.
  5. A Task Scheduler task that starts the service when the computer starts, as the account named, which must be
     able to read the music share; the account is allowed to log on as a batch job, which such a task needs. The service is
     started and asked whether it is healthy.

It never changes the firewall: it prints the rule to add (as administrator), limited to the home network and
NordVPN Meshnet. Nothing else on this computer is touched.

.PARAMETER BinRoot
The folder that holds the parts, laid out as:
    <BinRoot>\python\3.14\python.exe      a 64-bit Python 3.14 (there already: -Python names another)
    <BinRoot>\python\envs\pomona-worker   the worker's environment (-Venv)
    <BinRoot>\models                      the models (-Models)
    <BinRoot>\ffmpeg                      ffmpeg.exe and ffprobe.exe, or a bin folder with them (-Ffmpeg)
    <BinRoot>\pomona-scan                 the service: its scripts and config.json (-ServiceDir)

.PARAMETER SharedRoot
This computer's path of the music folder Pomona's PC reads as -LaptopPrefix (a UNC path such as \\your-nas\Music:
a task doesn't see mapped drive letters). Songs in it are read there, read only, not uploaded. Empty: every song is
uploaded for its scan.

.PARAMETER LaptopPrefix
The same folder as Pomona's PC names it (Settings, Explicit content, Folder the server reads itself).

.PARAMETER ServiceUser
The account the service runs as. Its password is asked for once, for Task Scheduler.

.PARAMETER NewToken
Make a new token even when there is one (Pomona's Settings then need the new one).

.PARAMETER RewriteConfig
Write the config again from these parameters even when there is one (edits made by hand are lost).
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [string]$BinRoot = 'C:\PomonaScan',
    [string]$Python = '',
    [string]$Venv = '',
    [string]$Models = '',
    [string]$Ffmpeg = '',
    [string]$ServiceDir = '',
    [string]$DataDir = (Join-Path $env:ProgramData 'PomonaScan'),
    [string]$SharedRoot = '',
    [string]$LaptopPrefix = 'M:\Music',
    [string]$Bind = '0.0.0.0',
    [int]$Port = 47811,
    [string]$ServiceUser = "$env:USERDOMAIN\$env:USERNAME",
    [string]$Lan = 'LocalSubnet',
    [string]$Meshnet = '100.64.0.0/10',
    [string]$TaskName = 'Pomona scan service',
    [switch]$NewToken,
    [switch]$RewriteConfig
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 3

# The layout under -BinRoot; each part may be named on its own instead
if (-not $Python) { $Python = Join-Path $BinRoot 'python\3.14\python.exe' }
if (-not $Venv) { $Venv = Join-Path $BinRoot 'python\envs\pomona-worker' }
if (-not $Models) { $Models = Join-Path $BinRoot 'models' }
if (-not $Ffmpeg) { $Ffmpeg = Join-Path $BinRoot 'ffmpeg' }
if (-not $ServiceDir) { $ServiceDir = Join-Path $BinRoot 'pomona-scan' }

function Say([string]$Text) { Write-Host "Pomona scan service: $Text" }

function Stop-Setup([string]$Text) {
    Write-Host "Pomona scan service: stopped: $Text" -ForegroundColor Red
    exit 1
}

# Log on as a batch job, which a task that keeps a password logs on with. Task Scheduler doesn't grant it, and an account
# made for the service doesn't have it (Administrators, Backup Operators and Performance Log Users do): Windows refuses
# the task's logon (0xC000015B) and the task never runs. Added through LSA, as Local Security Policy does; adding a
# right the account holds already changes nothing.
function Grant-BatchLogon([string]$Account) {
    $sid = (New-Object Security.Principal.NTAccount($Account)).Translate([Security.Principal.SecurityIdentifier])
    if (-not ('PomonaLsa' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class PomonaLsa {
    [StructLayout(LayoutKind.Sequential)]
    struct LsaString { public ushort Length; public ushort MaximumLength; public IntPtr Buffer; }
    [StructLayout(LayoutKind.Sequential)]
    struct LsaAttributes { public int Length; public IntPtr RootDirectory; public IntPtr ObjectName; public uint Attributes; public IntPtr SecurityDescriptor; public IntPtr SecurityQualityOfService; }
    [DllImport("advapi32.dll")] static extern uint LsaOpenPolicy(IntPtr system, ref LsaAttributes attributes, uint access, out IntPtr policy);
    [DllImport("advapi32.dll")] static extern uint LsaAddAccountRights(IntPtr policy, byte[] sid, LsaString[] rights, uint count);
    [DllImport("advapi32.dll")] static extern uint LsaClose(IntPtr policy);
    [DllImport("advapi32.dll")] static extern int LsaNtStatusToWinError(uint status);
    const uint PolicyCreateAccount = 0x10, PolicyLookupNames = 0x800;
    public static int Add(byte[] sid, string right) {
        LsaAttributes attributes = new LsaAttributes();
        attributes.Length = Marshal.SizeOf(typeof(LsaAttributes));
        IntPtr policy;
        uint status = LsaOpenPolicy(IntPtr.Zero, ref attributes, PolicyCreateAccount | PolicyLookupNames, out policy);
        if (status != 0) return LsaNtStatusToWinError(status);
        LsaString name = new LsaString();
        name.Buffer = Marshal.StringToHGlobalUni(right);
        name.Length = (ushort)(right.Length * 2);
        name.MaximumLength = (ushort)((right.Length + 1) * 2);
        try {
            status = LsaAddAccountRights(policy, sid, new LsaString[] { name }, 1);
            return status == 0 ? 0 : LsaNtStatusToWinError(status);
        } finally {
            Marshal.FreeHGlobal(name.Buffer);
            LsaClose(policy);
        }
    }
}
'@
    }
    $bytes = [byte[]]::new($sid.BinaryLength)
    $sid.GetBinaryForm($bytes, 0)
    return [PomonaLsa]::Add($bytes, 'SeBatchLogonRight')
}

# ---- what the repository provides ---------------------------------------------------------------------------------
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Lock = Join-Path $Repo 'pomona\plugins\explicit_content\workersetup\worker-lock.txt'
$ModelsPy = Join-Path $Repo 'pomona\plugins\explicit_content\workersetup\models.py'
$WorkerScript = Join-Path $Repo 'tools\explicit_worker.py'
$ServiceScript = Join-Path $Repo 'tools\scan_service.py'
$FetchModels = Join-Path $PSScriptRoot 'fetch_models.py'
foreach ($f in @($Lock, $ModelsPy, $WorkerScript, $ServiceScript, $FetchModels)) {
    if (-not (Test-Path -LiteralPath $f -PathType Leaf)) { Stop-Setup "$f is missing: run this from a whole copy of Pomona's repository" }
}

# ---- 1. the worker's environment and its packages -----------------------------------------------------------------
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { Stop-Setup "no Python at $Python (install Python 3.14, 64-bit, there)" }
$ok = & $Python -I -c "import sys, platform; print(sys.version_info[:2] == (3, 14) and platform.architecture()[0] == '64bit')"
if ($ok -ne 'True') { Stop-Setup "$Python is not a 64-bit Python 3.14 (the worker's packages need one)" }

$VenvPython = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    Say "making the worker's environment in $Venv"
    & $Python -I -m venv $Venv
    if ($LASTEXITCODE -ne 0) { Stop-Setup "the environment couldn't be made in $Venv" }
}

# The environment records the lock it got, as Set up audio scan's does (venv\pomona-packages.json), so this step is
# skipped until a newer copy of the repository has another lock.
$LockSha = (Get-FileHash -LiteralPath $Lock -Algorithm SHA256).Hash.ToLower()
$Mark = Join-Path $Venv 'pomona-packages.json'
$Installed = ''
if (Test-Path -LiteralPath $Mark) {
    try { $Installed = (Get-Content -LiteralPath $Mark -Raw | ConvertFrom-Json).lock_sha256 } catch { $Installed = '' }
}
if ($Installed -eq $LockSha) {
    Say "the worker's packages are installed already"
} else {
    Say "installing the worker's packages (about 250 MB), each file checked against the lock's hashes"
    $PipCache = Join-Path $DataDir 'pip-cache'
    # The same arguments as workersetup\packages.py pip_args
    & $VenvPython -I -u -m pip install --isolated --require-hashes --only-binary ':all:' --no-input `
        --disable-pip-version-check --progress-bar off --cache-dir $PipCache `
        --index-url 'https://pypi.org/simple' --extra-index-url 'https://download.pytorch.org/whl/cpu' -r $Lock
    if ($LASTEXITCODE -ne 0) { Stop-Setup "the worker's packages didn't install (pip says why above)" }
    $count = @(Select-String -LiteralPath $Lock -Pattern '^[A-Za-z0-9][A-Za-z0-9._-]*==').Count
    Set-Content -LiteralPath $Mark -Value (@{ lock_sha256 = $LockSha; packages = $count } | ConvertTo-Json) -Encoding ASCII
    if (Test-Path -LiteralPath $PipCache) { Remove-Item -LiteralPath $PipCache -Recurse -Force }
}

# ---- 2. the models ------------------------------------------------------------------------------------------------
Say "checking the models in $Models (about 700 MB the first time)"
& $Python -I $FetchModels $Models $ModelsPy
if ($LASTEXITCODE -ne 0) { Stop-Setup "the models aren't all there (fetch_models says why above); run this again to carry on" }

# ---- 3. the service folder and its config -------------------------------------------------------------------------
New-Item -ItemType Directory -Force -Path $ServiceDir | Out-Null
Copy-Item -LiteralPath $WorkerScript -Destination (Join-Path $ServiceDir 'explicit_worker.py') -Force
Copy-Item -LiteralPath $ServiceScript -Destination (Join-Path $ServiceDir 'scan_service.py') -Force
Say "copied explicit_worker.py and scan_service.py to $ServiceDir"

# ffmpeg.exe and ffprobe.exe, in the folder named or its bin folder
$FfmpegDir = ''
foreach ($d in @($Ffmpeg, (Join-Path $Ffmpeg 'bin'))) {
    if ((Test-Path -LiteralPath (Join-Path $d 'ffmpeg.exe')) -and (Test-Path -LiteralPath (Join-Path $d 'ffprobe.exe'))) { $FfmpegDir = $d; break }
}
if (-not $FfmpegDir) { Say "no ffmpeg.exe and ffprobe.exe in ${Ffmpeg}: the worker will look on PATH" }

$TokenFile = Join-Path $DataDir 'token.txt'
$Config = Join-Path $ServiceDir 'config.json'
if ((Test-Path -LiteralPath $Config) -and -not $RewriteConfig) {
    Say "the config is there already: $Config (left as it is; -RewriteConfig writes it again)"
} else {
    $cfg = [ordered]@{
        bind = $Bind
        port = $Port
        token_file = $TokenFile
        work_dir = (Join-Path $DataDir 'work')
        python = $VenvPython
        script = (Join-Path $ServiceDir 'explicit_worker.py')
        models = $Models
        ffmpeg = $FfmpegDir
        roots = @()
        path_map = [ordered]@{}
        max_upload_mb = 200
        max_request_kb = 1024
        keep_minutes = 120
        max_job_minutes = 120
        threads = 0
    }
    if ($SharedRoot) {
        $cfg.roots = @($SharedRoot)
        $cfg.path_map[$LaptopPrefix] = $SharedRoot
    }
    [IO.File]::WriteAllText($Config, ($cfg | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false))
    Say "wrote the config: $Config"
}

# ---- 4. the token, readable by the service's account and administrators only -------------------------------------
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
if ($NewToken -or -not (Test-Path -LiteralPath $TokenFile)) {
    $bytes = New-Object byte[] 48
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $token = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    [IO.File]::WriteAllText($TokenFile, $token, [Text.Encoding]::ASCII)
    Say "made a new token in $TokenFile"
} else {
    Say "the token is there already: $TokenFile (-NewToken makes another)"
}
# The data folder (its work folder and the token): inheritance off, administrators in full, the service's account
# may change files there; the token file itself is read only for that account.
& icacls.exe $DataDir /inheritance:r /grant:r '*S-1-5-32-544:(OI)(CI)F' "${ServiceUser}:(OI)(CI)M" | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-Setup "the data folder's permissions couldn't be set for $ServiceUser" }
& icacls.exe $TokenFile /inheritance:r /grant:r '*S-1-5-32-544:F' "${ServiceUser}:R" | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-Setup "the token file's permissions couldn't be set for $ServiceUser" }

& $VenvPython -I (Join-Path $ServiceDir 'scan_service.py') --config $Config --check
if ($LASTEXITCODE -ne 0) { Stop-Setup "the service can't use its config (it says why above)" }

# ---- 5. the task that starts it at boot ---------------------------------------------------------------------------
$cred = Get-Credential -UserName $ServiceUser -Message "The password of $ServiceUser, which the scan service runs as (it must be able to read the music share). Task Scheduler keeps it."
if (-not $cred) { Stop-Setup 'no password given: the task was not made' }
$err = Grant-BatchLogon $ServiceUser
if ($err -ne 0) { Stop-Setup "Windows didn't let $ServiceUser log on as a batch job (Windows error $err)" }
Say "$ServiceUser may log on as a batch job, which its task needs"
$action = New-ScheduledTaskAction -Execute $VenvPython -WorkingDirectory $ServiceDir `
    -Argument ('-I "{0}" --config "{1}"' -f (Join-Path $ServiceDir 'scan_service.py'), $Config)
$trigger = New-ScheduledTaskTrigger -AtStartup
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $TaskName
    # The venv's python.exe is a launcher that runs the real interpreter as its child, and stopping the task ends only
    # the launcher: end the service's own processes too (its interpreter and any scan step it was running), or the new
    # one finds its port taken.
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf($ServiceDir, [StringComparison]::OrdinalIgnoreCase) -ge 0 } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -RunLevel Limited `
    -User $cred.UserName -Password $cred.GetNetworkCredential().Password -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName
Say "the task '$TaskName' starts the service at boot; it is started now"

# Is it there? (on this computer, with the token)
$here = $Bind
if ($Bind -eq '0.0.0.0' -or $Bind -eq '::') { $here = '127.0.0.1' }
$health = $null
foreach ($i in 1..15) {
    Start-Sleep -Seconds 2
    try {
        $tok = (Get-Content -LiteralPath $TokenFile -Raw).Trim()
        $health = Invoke-RestMethod -Uri "http://${here}:$Port/v1/health" -Headers @{ Authorization = "Bearer $tok" } -TimeoutSec 5 -UseBasicParsing
        break
    } catch { $health = $null }
}
if ($health) {
    Say "the service answers: version $($health.service), worker script $($health.worker)"
} else {
    $info = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
    $result = ''
    if ($info) { $result = '{0:X8}' -f $info.LastTaskResult }
    Say "the service didn't answer yet (the task's last result: 0x$result): tools\server\scan_service_status.ps1 says why"
}

# ---- what is left for the owner -----------------------------------------------------------------------------------
$names = @($env:COMPUTERNAME) + @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } | ForEach-Object { $_.IPAddress })
Write-Host ''
Write-Host 'Left to do:'
Write-Host ''
$rules = @(Get-NetFirewallRule -DisplayName $TaskName -ErrorAction SilentlyContinue)
if ($rules.Count -eq 1) {
    Write-Host ("1. The firewall rule '{0}' is there already: nothing to add." -f $TaskName)
} elseif ($rules.Count -gt 1) {
    Write-Host ("1. The firewall rule '{0}' is there {1} times; one is enough, and this removes the others:" -f $TaskName, $rules.Count)
    Write-Host ''
    Write-Host ("   Get-NetFirewallRule -DisplayName '{0}' | Select-Object -Skip 1 | Remove-NetFirewallRule" -f $TaskName)
} else {
    Write-Host '1. Let Pomona connect: in a PowerShell started as administrator, add this firewall rule (the home network and'
    Write-Host '   NordVPN Meshnet only):'
    Write-Host ''
    Write-Host ("   New-NetFirewallRule -DisplayName '{0}' -Direction Inbound -Action Allow -Protocol TCP -LocalPort {1} -RemoteAddress {2},{3} -Profile Any" -f $TaskName, $Port, $Lan, $Meshnet)
}
Write-Host ''
Write-Host '2. In Pomona on your PC: Settings, Explicit content:'
Write-Host '     Where scans run: The home server'
$suffix = ''
if ($Port -ne 47811) { $suffix = ":$Port" }
Write-Host ("     Server's address: this computer's name or address{0} (one of: {1})" -f $suffix, ($names -join ', '))
Write-Host ("     Server's token: the one line in {0}. As administrator, this puts it on the clipboard:" -f $TokenFile)
Write-Host ("       Get-Content -LiteralPath '{0}' | Set-Clipboard" -f $TokenFile)
if ($SharedRoot) {
    Write-Host ("     Folder the server reads itself: {0}" -f $LaptopPrefix)
} else {
    Write-Host '     Folder the server reads itself: empty (this server reads no folder, so every song is uploaded)'
}
Write-Host '   then press Test worker.'
