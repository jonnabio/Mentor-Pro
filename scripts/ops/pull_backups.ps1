<#
.SYNOPSIS
Pull GPG-encrypted Mentor-Pro backups over Tailscale and verify SHA-256 checksums (T076, ADR-044).

.DESCRIPTION
Downloads new `.dump.gpg`, `.dump.gpg.sha256`, and `.dump.verify` files from
macedonianserver (`/var/backups/mentor-pro-encrypted`) using key-based SSH over Tailscale
without requiring sudo on the server. Verifies every downloaded ciphertext file against its
recorded SHA-256 checksum and writes a redacted log line to `<LocalDir>\pull-backups.log`.
Optionally pings an Uptime Kuma Push Monitor (URL supplied via `-KumaPushUrl` or
`$env:MENTORPRO_PULL_KUMA_PUSH_URL`; never logged).
#>

[CmdletBinding()]
param(
    [string]$RemoteHost = "jonnabio@100.64.84.15",
    [string]$RemoteDir = "/var/backups/mentor-pro-encrypted",
    [string]$LocalDir = (Join-Path $env:USERPROFILE "Backups\Mentor-Pro"),
    [string]$KumaPushUrl = $env:MENTORPRO_PULL_KUMA_PUSH_URL
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Get-UtcStamp {
    return (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
}

function Redact-Text {
    param([string]$Text)
    if ([string]::IsNullOrEmpty($Text)) { return "" }
    $clean = [regex]::Replace($Text, "(/api/push/)[^\s?&`"']+", '$1[REDACTED]')
    $clean = [regex]::Replace($clean, "(://[^:/@\s]+):[^@\s]+@", '$1:[REDACTED]@')
    return ($clean -replace "\s+", " ").Trim()
}

function Write-Log {
    param([string]$LogPath, [string]$Message)
    $line = "$(Get-UtcStamp) $(Redact-Text $Message)"
    Add-Content -Path $LogPath -Value $line -Encoding UTF8
    Write-Output $line
}

function Send-KumaPush {
    param([string]$Url, [string]$Status, [string]$Message)
    if ([string]::IsNullOrWhiteSpace($Url)) { return }
    try {
        $sep = if ($Url -match "\?") { "&" } else { "?" }
        $encodedMsg = [System.Uri]::EscapeDataString((Redact-Text $Message))
        $target = "${Url}${sep}status=${Status}&msg=${encodedMsg}"
        Invoke-WebRequest -Uri $target -Method Get -TimeoutSec 15 -UseBasicParsing | Out-Null
    } catch {
        Write-Warning "Uptime Kuma push failed: $(Redact-Text $_.Exception.Message)"
    }
}

New-Item -ItemType Directory -Path $LocalDir -Force | Out-Null
$logPath = Join-Path $LocalDir "pull-backups.log"

try {
    $listCmd = "find '$RemoteDir' -maxdepth 1 -type f \( -name '*.dump.gpg' -o -name '*.dump.gpg.sha256' -o -name '*.dump.verify' \) -printf '%f\n' | sort"
    $remoteFilesRaw = & ssh -o BatchMode=yes -o ConnectTimeout=15 $RemoteHost $listCmd 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "SSH list failed (exit $LASTEXITCODE): $($remoteFilesRaw -join ' ')"
    }

    $remoteFiles = @($remoteFilesRaw | Where-Object { $_ -and ($_ -match '^[A-Za-z0-9._-]+\.dump\.(gpg|gpg\.sha256|verify)$') })
    if ($remoteFiles.Count -eq 0) {
        throw "No encrypted backups found in $RemoteDir on $RemoteHost"
    }

    $downloaded = 0
    foreach ($name in $remoteFiles) {
        $dest = Join-Path $LocalDir $name
        if (-not (Test-Path -LiteralPath $dest)) {
            $tmp = "$dest.tmp"
            & scp -q -p -o BatchMode=yes -o ConnectTimeout=15 "${RemoteHost}:${RemoteDir}/${name}" $tmp 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $tmp)) {
                Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
                throw "SCP failed for $name (exit $LASTEXITCODE)"
            }
            Move-Item -LiteralPath $tmp -Destination $dest -Force
            $downloaded++
        }
    }

    $gpgFiles = @(Get-ChildItem -LiteralPath $LocalDir -Filter "*.dump.gpg" -File)
    $verified = 0
    foreach ($gpgFile in $gpgFiles) {
        $shaFile = "$($gpgFile.FullName).sha256"
        if (-not (Test-Path -LiteralPath $shaFile)) {
            throw "Missing checksum file for $($gpgFile.Name)"
        }
        $expectedLine = (Get-Content -LiteralPath $shaFile -TotalCount 1 -Encoding UTF8).Trim()
        if ($expectedLine -notmatch '^([0-9a-fA-F]{64})\s+') {
            throw "Malformed checksum file: $($gpgFile.Name).sha256"
        }
        $expected = $Matches[1].ToLowerInvariant()
        $actual = (Get-FileHash -LiteralPath $gpgFile.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $expected) {
            throw "SHA-256 mismatch for $($gpgFile.Name)"
        }
        $verified++
    }

    $summary = "RESULT=OK downloaded=$downloaded verified=$verified total_remote=$($remoteFiles.Count)"
    Write-Log -LogPath $logPath -Message $summary
    Send-KumaPush -Url $KumaPushUrl -Status "up" -Message $summary
    exit 0
} catch {
    $errMsg = "RESULT=ERROR $($_.Exception.Message)"
    Write-Log -LogPath $logPath -Message $errMsg
    Send-KumaPush -Url $KumaPushUrl -Status "down" -Message $errMsg
    exit 1
}
