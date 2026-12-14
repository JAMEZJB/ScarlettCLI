# SPDX-License-Identifier: GPL-2.0-only
# One-line installer for Scarlett CLI on Windows (64-bit Intel/AMD). In PowerShell:
#
#   irm https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.ps1 | iex
#
# Downloads the latest standalone release, checks it against the release's SHA256SUMS, installs it for this
# user to %LOCALAPPDATA%\Programs\scarlettcli (the same place as the setup.exe) and adds that folder to this
# user's PATH. No administrator rights needed. To remove it again:
#
#   & ([scriptblock]::Create((irm https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.ps1))) -Uninstall
#
# $env:SCARLETTCLI_ASSETS = <folder> installs from local files instead of downloading (used to test this script).
# Everything runs inside one script block, so its settings ($ErrorActionPreference, $ProgressPreference) and
# helper functions stay out of your PowerShell session, and a download that stops part way does not parse and
# runs nothing. Only PATH changes are meant to reach your session.
& {
    param([switch]$Uninstall)

    $ErrorActionPreference = 'Stop'
    $Repo = 'JAMEZJB/ScarlettCLI'
    $Base = "https://github.com/$Repo/releases/latest/download"
    $Asset = 'scarlettcli-windows-x64.zip'
    $Dest = Join-Path $env:LOCALAPPDATA 'Programs\scarlettcli'

    # The user PATH is read and written in the registry as it is stored: %VARIABLES% unexpanded, empty entries and the
    # value's type kept. [Environment]::SetEnvironmentVariable would expand them and store plain text.
    function Get-UserPath {
        $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
        try { [string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') } finally { $key.Close() }
    }
    function Set-UserPath([string]$Value) {
        $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
        try { $key.SetValue('Path', $Value, [Microsoft.Win32.RegistryValueKind]::ExpandString) } finally { $key.Close() }
        # Tell Windows the environment changed, so terminals opened from now on see it (setting and clearing a
        # throwaway variable sends the same broadcast Windows itself does).
        [Environment]::SetEnvironmentVariable('SCARLETTCLI_PATH_CHANGED', '1', 'User')
        [Environment]::SetEnvironmentVariable('SCARLETTCLI_PATH_CHANGED', $null, 'User')
    }
    function Test-IsOurDir([string]$Entry) { [Environment]::ExpandEnvironmentVariables($Entry).TrimEnd('\') -ieq $Dest }

    if ($Uninstall) {
        if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
        $entries = (Get-UserPath) -split ';'
        $kept = @($entries | Where-Object { -not (Test-IsOurDir $_) })
        if ($kept.Count -ne $entries.Count) { Set-UserPath ($kept -join ';') }
        Write-Host 'Scarlett CLI removed. Your saved presets and backups were left where they are.'
        return
    }

    if (-not [Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -eq 'ARM64') {
        throw 'There is a download for 64-bit Intel/AMD Windows only; see the README to run it from a checkout.'
    }

    $Work = Join-Path ([IO.Path]::GetTempPath()) ('scarlettcli-' + [Guid]::NewGuid())
    New-Item -ItemType Directory -Path $Work | Out-Null
    try {
        $zip = Join-Path $Work $Asset
        $sums = Join-Path $Work 'SHA256SUMS'
        if ($env:SCARLETTCLI_ASSETS) {
            Copy-Item (Join-Path $env:SCARLETTCLI_ASSETS $Asset) $zip
            Copy-Item (Join-Path $env:SCARLETTCLI_ASSETS 'SHA256SUMS') $sums
        } else {
            Write-Host "Downloading $Asset ..."
            $ProgressPreference = 'SilentlyContinue'
            Invoke-WebRequest -UseBasicParsing -Uri "$Base/$Asset" -OutFile $zip
            Invoke-WebRequest -UseBasicParsing -Uri "$Base/SHA256SUMS" -OutFile $sums
        }

        $line = Get-Content $sums | Where-Object { ($_ -split '\s+')[1] -in @($Asset, "*$Asset") } | Select-Object -First 1
        if (-not $line) { throw "$Asset is not listed in SHA256SUMS" }
        $expected = ($line -split '\s+')[0].ToLower()
        $actual = (Get-FileHash -Algorithm SHA256 $zip).Hash.ToLower()
        if ($expected -ne $actual) { throw "Checksum mismatch for ${Asset}: the download is damaged or not the published file" }

        $unpacked = Join-Path $Work 'unpacked'
        Expand-Archive -Path $zip -DestinationPath $unpacked
        $exe = Join-Path $unpacked 'scarlettcli\scarlettcli.exe'
        if (-not (Test-Path $exe)) { throw 'The download does not contain scarlettcli\scarlettcli.exe' }

        Write-Host "Installing to $Dest ..."
        if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
        New-Item -ItemType Directory -Path (Split-Path $Dest) -Force | Out-Null
        Move-Item (Join-Path $unpacked 'scarlettcli') $Dest
    } finally {
        Remove-Item -Recurse -Force $Work -ErrorAction SilentlyContinue
    }

    $current = Get-UserPath
    if (-not (($current -split ';') | Where-Object { Test-IsOurDir $_ })) {
        if ($current -eq '' -or $current.EndsWith(';')) { Set-UserPath ($current + $Dest) } else { Set-UserPath ($current + ';' + $Dest) }
    }
    if (-not (($env:Path -split ';') | Where-Object { Test-IsOurDir $_ })) { $env:Path = "$env:Path;$Dest" }

    Write-Host ('Installed: ' + (& (Join-Path $Dest 'scarlettcli.exe') --version))
    Write-Host "Run 'scarlettcli doctor' to check it can see the Scarlett (new terminals find it on PATH)."
    Write-Host 'This tool has not yet been used with a real Scarlett on Windows: see the README, "Windows".'
    Write-Host 'Focusrite Control 2 must be closed while scarlettcli runs.'
} @args
