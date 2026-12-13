param(
    [string]$Distribution = 'Ubuntu-22.04',
    [switch]$Test
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function showWifiNotice([string]$message) {
    $icon = New-Object System.Windows.Forms.NotifyIcon
    $icon.Icon = [System.Drawing.SystemIcons]::Information
    $icon.Text = 'Raspberry Pi Wi-Fi'
    $icon.Visible = $true
    $icon.ShowBalloonTip(8000, 'Raspberry Pi Wi-Fi', $message, [System.Windows.Forms.ToolTipIcon]::Info)
    Start-Sleep -Seconds 8
    $icon.Dispose()
}

if ($Test) {
    showWifiNotice 'Test notification from the Pi Wi-Fi monitor.'
    exit
}

$checkpoint = Join-Path $PSScriptRoot 'last-notification'
$last_seen = [DateTimeOffset]::UtcNow.AddMinutes(-5).ToUnixTimeSeconds()*1000000
if (Test-Path -LiteralPath $checkpoint) {
    $last_seen = [long](Get-Content -LiteralPath $checkpoint -Raw)
}

while ($true) {
    $since = [long][Math]::Floor($last_seen/1000000)
    & wsl.exe --distribution $Distribution --exec /usr/bin/ssh -n -T -i /home/knox/.ssh/pi-wifi-band-alert -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=10 -o ServerAliveCountMax=2 rpi "$since" |
        ForEach-Object {
            $entry = ConvertFrom-Json -InputObject $_
            $timestamp = [long]$entry.__REALTIME_TIMESTAMP
            if ($timestamp -gt $last_seen) {
                showWifiNotice $entry.MESSAGE
                $last_seen = $timestamp
                Set-Content -LiteralPath $checkpoint -Value $last_seen
            }
        }
    Start-Sleep -Seconds 5
}
