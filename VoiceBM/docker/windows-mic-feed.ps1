<#
.SYNOPSIS
    Let VoiceBM listen to this Windows microphone, on demand.

.DESCRIPTION
    Run this when you want VoiceBM to listen to this microphone. Stop it
    (Ctrl+C) and VoiceBM stops hearing this room. Nothing runs continuously.

    Anyone it hears who is NOT already enrolled shows up in Home Assistant
    under "Pending Active Voices", where you can play the clip back and give
    them a name. Anyone it recognises confidently has the sample folded into
    their gallery automatically (adaptive enrollment), which is what makes
    identification steadily better with use.

    Docker Desktop runs containers in a WSL2 VM with no WASAPI or ALSA
    passthrough, so a Windows microphone cannot be handed to a container the
    way a Linux host can pass /dev/snd. ffmpeg therefore runs HERE and pushes
    raw PCM to the analyzer's listener.

    The analyzer expects exactly 16 kHz mono signed 16-bit little-endian, which is
    what the -ar/-ac/-f arguments below produce. It reads a raw stream with no
    header, so a format mismatch is not detected -- it just embeds garbage.
    Do not change those three flags.

    Reconnects automatically: if the container restarts, this waits and
    reconnects rather than dying.

.EXAMPLE
    .\windows-mic-feed.ps1 -List
    .\windows-mic-feed.ps1 -Device "Analogue 1 + 2 (Focusrite USB Audio)"
    .\windows-mic-feed.ps1 -Device "..." -Host 192.168.1.164
#>
[CmdletBinding()]
param(
    # DirectShow device name. Run with -List to see the options.
    [string]$Device,

    # Where the node-desk container is listening.
    [string]$TargetHost = "127.0.0.1",
    [int]$Port = 10400,

    # Just enumerate capture devices and exit.
    [switch]$List,

    # Seconds between reconnect attempts.
    [int]$RetrySeconds = 5
)

# NOT "Stop": ffmpeg writes progress and device listings to stderr, and Windows
# PowerShell 5.1 promotes native-command stderr to a TERMINATING error when
# ErrorActionPreference is Stop. That killed both the device listing and the
# streaming loop on the first ffmpeg warning. Failures we actually care about
# are raised explicitly with throw.
$ErrorActionPreference = "Continue"

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    throw "ffmpeg not found on PATH. Install with:  winget install Gyan.FFmpeg"
}

if ($List) {
    Write-Host "DirectShow audio capture devices:`n" -ForegroundColor Cyan
    $raw = (& ffmpeg -hide_banner -list_devices true -f dshow -i dummy 2>&1 |
            ForEach-Object { "$_" }) -join "`n"
    foreach ($line in ($raw -split "`r?`n")) {
        if ($line -match '"([^"]+)"\s*\(audio\)') {
            Write-Host "  $($matches[1])"
        }
    }
    Write-Host "`nThen:  .\windows-mic-feed.ps1 -Device `"<name>`"" -ForegroundColor Cyan
    return
}

if (-not $Device) {
    throw "-Device is required. Run with -List to see available devices."
}

Write-Host "VoiceBM microphone feed - listening while this runs" -ForegroundColor Cyan
Write-Host "  device : $Device"
Write-Host "  target : tcp://${TargetHost}:${Port}"
Write-Host "  format : 16000 Hz mono s16le"
Write-Host "  Ctrl+C to stop.`n"

while ($true) {
    $started = Get-Date
    Write-Host "[$(Get-Date -Format HH:mm:ss)] connecting..." -ForegroundColor DarkGray

    # -audio_buffer_size 50 keeps dshow latency low so speech reaches the VAD
    # promptly instead of arriving in large late bursts.
    & ffmpeg -hide_banner -loglevel error `
        -f dshow -audio_buffer_size 50 -i "audio=$Device" `
        -ac 1 -ar 16000 -f s16le "tcp://${TargetHost}:${Port}"

    $ran = [int]((Get-Date) - $started).TotalSeconds
    Write-Host "[$(Get-Date -Format HH:mm:ss)] stream ended after ${ran}s -- reconnecting in ${RetrySeconds}s" -ForegroundColor Yellow
    Start-Sleep -Seconds $RetrySeconds
}
