# Smith's Windows tasks (updated for Smith 1.1.2; Smith 1.0.0 and 1.1.x use the same switches).
#   (no switch)   the task "Smith": one look at the fleet every 2 minutes and at sign-in, also on battery.
#                 It also removes the old "Cerberus" task if one exists, because Smith replaces Cerberus.
#                 Unchanged in 1.1.2.
#   -Rooms        the task "Smith Rooms": Smith in #break_room and #meeting_room. Since 1.1.2 it runs only
#                 twice a day: Windows starts it at 9:00 AM and 9:00 PM and ends it after 35 minutes at the
#                 latest (the "Stop Key and Smith Rooms" task stops it at 9:30 and 21:30). A start missed
#                 while the PC was off or asleep is skipped, not made up later. Setting it up starts it at
#                 once only when the PC clock is inside one of the two windows right now.
#   -RemoveRooms  takes "Smith Rooms" away (and stops it).
#   -Remove       takes both away. Nothing else on the PC is touched.
#   -Mode check   changes nothing at all: prints what would be set up for both tasks and stops.
# -RoomsAt (one string, times split on commas) and -RoomsMinutes must match ["Smith Rooms"] in
# C:\AI Agent\_schedules\agent_schedule.toml (on = 09:00-09:30 and 21:00-21:30) and the
# "Stop Key and Smith Rooms" task (09:30 and 21:30). The installers pass neither, so the defaults apply.
param([string]$HomeDir, [string]$CodeDir, [switch]$Remove, [switch]$Rooms, [switch]$RemoveRooms,
      [string]$RoomsAt = "09:00,21:00", [int]$RoomsMinutes = 35, [string]$Mode = "apply")
$ErrorActionPreference = "Stop"

function Remove-SmithTask([string]$Name) {
    $task = Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
    if ($null -ne $task) {
        Stop-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $Name -Confirm:$false
        Write-Host "Scheduled task '$Name' was removed."
    } else {
        Write-Host "There was no scheduled task named '$Name'."
    }
}

function Get-RoomsTimes([string]$Text) {
    # "09:00,21:00" -> the start times of the rooms windows (today's date, the time is what counts).
    $culture = [System.Globalization.CultureInfo]::InvariantCulture
    $out = @()
    foreach ($part in ($Text -split ",")) {
        $p = $part.Trim()
        if ($p -eq "") { continue }
        $out += [datetime]::ParseExact($p, "HH:mm", $culture)
    }
    if ($out.Count -eq 0) { throw "RoomsAt names no time: '$Text'" }
    return ,$out
}

function Get-TimeWords($Times) {
    $culture = [System.Globalization.CultureInfo]::InvariantCulture
    return (($Times | ForEach-Object { $_.ToString("h:mm tt", $culture) }) -join " and ")
}

function Get-LookParts([string]$Pyw, [string]$Script, [string]$HomeDir, [string]$CodeDir) {
    # The task "Smith" (the look), exactly as before 1.1.2.
    $logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`" tick --home `"$HomeDir`"" -WorkingDirectory $CodeDir
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
    return @{ Action = $action; Trigger = $trigger; Logon = $logon; Settings = $settings; Triggers = @($trigger, $logon) }
}

function Get-RoomsParts([string]$Pyw, [string]$Script, [string]$HomeDir, [string]$CodeDir, $Times, [int]$Minutes) {
    # The task "Smith Rooms" (1.1.2): one daily start per window, no sign-in start, no repeat, no late start,
    # no restart; Windows ends it after $Minutes minutes even if the stop task did not.
    $culture = [System.Globalization.CultureInfo]::InvariantCulture
    $action = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`" rooms --home `"$HomeDir`"" -WorkingDirectory $CodeDir
    $triggers = @()
    foreach ($t in $Times) {
        $tr = New-ScheduledTaskTrigger -Daily -At $t
        # The PC's own clock time with no time zone in it, so the start stays at 9:00 when daylight saving
        # time begins or ends. (Left alone, the trigger keeps a fixed UTC offset and would start at 10:00 in summer.)
        $tr.StartBoundary = $t.ToString("yyyy-MM-dd'T'HH:mm:ss", $culture)
        $triggers += $tr
    }
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes $Minutes)
    return @{ Action = $action; Triggers = $triggers; Settings = $settings }
}

function Test-InRoomsWindow($Times, [int]$Minutes, [datetime]$Now) {
    # Inside a window = from its start until 5 minutes before Windows' limit (09:00 to 09:30 with 35 minutes).
    $open = [Math]::Max(1, $Minutes - 5)
    foreach ($t in $Times) {
        foreach ($day in @($Now.Date.AddDays(-1), $Now.Date)) {
            $start = $day.Add($t.TimeOfDay)
            if ($Now -ge $start -and $Now -lt $start.AddMinutes($open)) { return $true }
        }
    }
    return $false
}

function Show-Parts([string]$Name, $Parts) {
    Write-Host "Task '$Name' would be set up like this:"
    Write-Host "  runs: $($Parts.Action.Execute) $($Parts.Action.Arguments)"
    Write-Host "  in folder: $($Parts.Action.WorkingDirectory)"
    foreach ($tr in $Parts.Triggers) {
        $kind = $tr.CimClass.CimClassName -replace "^MSFT_Task", "" -replace "Trigger$", ""
        $start = "-"
        if ($tr.StartBoundary) { $start = $tr.StartBoundary }
        $repeat = "none"
        if ($tr.Repetition -and $tr.Repetition.Interval) { $repeat = "every $($tr.Repetition.Interval) for $($tr.Repetition.Duration)" }
        $days = ""
        if ($tr.DaysInterval) { $days = " every $($tr.DaysInterval) day" }
        Write-Host "  trigger: $kind$days, start $start, repetition: $repeat"
    }
    $s = $Parts.Settings
    Write-Host "  time limit: $($s.ExecutionTimeLimit)   StartWhenAvailable: $($s.StartWhenAvailable)   restart count: $($s.RestartCount)   MultipleInstances: $($s.MultipleInstances)"
    Write-Host "  on battery: allowed $(-not $s.DisallowStartIfOnBatteries), keeps running $(-not $s.StopIfGoingOnBatteries)"
}

$times = Get-RoomsTimes $RoomsAt
$timeWords = Get-TimeWords $times
$roomsDescription = "Smith in #break_room and #meeting_room at $timeWords, at most $RoomsMinutes minutes each (reads, guards, talks; never trades or changes another agent)"

# ---- check mode: build everything exactly as for setting it up, print it, change nothing ----------------
if ($Mode -eq "check") {
    Write-Host "CHECK MODE: nothing is changed, no task is set up, started, stopped or removed."
    if (-not $HomeDir) { $HomeDir = "C:\AI Agent\Smith"; Write-Host "(no -HomeDir given; showing $HomeDir)" }
    if (-not $CodeDir) { $CodeDir = Join-Path $HomeDir "Smith_v1.1.2"; Write-Host "(no -CodeDir given; showing $CodeDir)" }
    $pyw = Join-Path $CodeDir ".venv\Scripts\pythonw.exe"
    $script = Join-Path $CodeDir "run_smith.py"
    if (-not (Test-Path -LiteralPath $pyw)) { Write-Host "Not found (would stop a real run): $pyw" }
    if (-not (Test-Path -LiteralPath $script)) { Write-Host "Not found (would stop a real run): $script" }
    if ($Remove) { Write-Host "-Remove would remove 'Smith Rooms' and 'Smith'." }
    if ($RemoveRooms) { Write-Host "-RemoveRooms would remove 'Smith Rooms'." }
    $look = Get-LookParts $pyw $script $HomeDir $CodeDir
    Show-Parts "Smith" $look
    $room = Get-RoomsParts $pyw $script $HomeDir $CodeDir $times $RoomsMinutes
    Show-Parts "Smith Rooms" $room
    $now = Get-Date
    if (Test-InRoomsWindow $times $RoomsMinutes $now) {
        Write-Host "With -Rooms it would start 'Smith Rooms' now: $($now.ToString('HH:mm')) is inside a window."
    } else {
        Write-Host "With -Rooms it would NOT start 'Smith Rooms' now: $($now.ToString('HH:mm')) is outside the windows. Smith joins the rooms at $timeWords."
    }
    exit 0
}
if ($Mode -ne "apply") { Write-Host "Unknown -Mode '$Mode' (use apply or check)."; exit 1 }

if ($Remove) { Remove-SmithTask "Smith Rooms"; Remove-SmithTask "Smith"; exit 0 }
if ($RemoveRooms) { Remove-SmithTask "Smith Rooms"; exit 0 }
$pyw = Join-Path $CodeDir ".venv\Scripts\pythonw.exe"
$script = Join-Path $CodeDir "run_smith.py"
if (-not (Test-Path -LiteralPath $pyw)) { Write-Host "Not found: $pyw"; exit 1 }
if (-not (Test-Path -LiteralPath $script)) { Write-Host "Not found: $script"; exit 1 }
if ($Rooms) {
    # A new version runs from a new folder: stop the old rooms program first so the new one can start.
    Stop-ScheduledTask -TaskName "Smith Rooms" -ErrorAction SilentlyContinue
    $room = Get-RoomsParts $pyw $script $HomeDir $CodeDir $times $RoomsMinutes
    Register-ScheduledTask -TaskName "Smith Rooms" -Description $roomsDescription -Action $room.Action -Trigger $room.Triggers -Settings $room.Settings -Force | Out-Null
    if (Test-InRoomsWindow $times $RoomsMinutes (Get-Date)) {
        Start-ScheduledTask -TaskName "Smith Rooms"
        Write-Host "Scheduled task 'Smith Rooms' is set and started, because this is one of its windows. Smith joins the rooms at $timeWords."
    } else {
        Write-Host "Scheduled task 'Smith Rooms' is set (not started now: it is outside its windows). Smith joins the rooms at $timeWords."
    }
    exit 0
}
$old = Get-ScheduledTask -TaskName "Cerberus" -ErrorAction SilentlyContinue
if ($null -ne $old) {
    Unregister-ScheduledTask -TaskName "Cerberus" -Confirm:$false
    Write-Host "The old 'Cerberus' task was removed (Smith does its job now)."
}
$look = Get-LookParts $pyw $script $HomeDir $CodeDir
$action = $look.Action
$trigger = $look.Trigger
$logon = $look.Logon
$settings = $look.Settings
Register-ScheduledTask -TaskName "Smith" -Description "Smith: the fleet's security agent (watch-only unless you switch fixing on)" -Action $action -Trigger @($trigger, $logon) -Settings $settings -Force | Out-Null
Write-Host "Scheduled task 'Smith' is set: every 2 minutes, and at sign-in."
