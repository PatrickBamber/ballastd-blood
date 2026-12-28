$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

function Show-Usage {
    [Console]::Error.WriteLine('usage: scripts/install-smoke.ps1 -Binary <path> [-UpgradeBinary <path>]')
}

$options = @{}
$index = 0
while ($index -lt $args.Count) {
    $flag = ([string]$args[$index]).TrimEnd(':')
    if (($flag -ne '-Binary' -and $flag -ne '-UpgradeBinary') -or $options.ContainsKey($flag) -or ($index + 1) -ge $args.Count) {
        Show-Usage
        exit 2
    }
    $value = [string]$args[$index + 1]
    if ($value -eq '' -or $value.StartsWith('-')) {
        Show-Usage
        exit 2
    }
    $options[$flag] = $value
    $index += 2
}
if (-not $options.ContainsKey('-Binary')) {
    Show-Usage
    exit 2
}

function Assert-That {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Get-Sha256 {
    param([string]$Path)
    (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
}

function Get-SourcePath {
    param([string]$Path, [string]$Label)
    Assert-That (Test-Path -LiteralPath $Path -PathType Leaf) "$Label not found: $Path"
    (Get-Item -LiteralPath $Path -Force).FullName
}

function Get-EntryList {
    param([string]$Path)
    (@(Get-ChildItem -LiteralPath $Path -Force | ForEach-Object { $_.Name }) | Sort-Object) -join "`n"
}

function Get-PersistedPath {
    [Environment]::GetEnvironmentVariable('Path', 'User')
    '--machine--'
    [Environment]::GetEnvironmentVariable('Path', 'Machine')
}

function Get-BinaryVersion {
    param([string]$Path, [string]$ChildHome, [string]$Step)
    $names = 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_RUNTIME_DIR'
    $saved = @{}
    foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name) }
    try {
        foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $ChildHome) }
        $ErrorActionPreference = 'Continue'
        $global:LASTEXITCODE = $null
        try {
            $output = @(& $Path --version) -join "`n"
        } catch {
            throw "${Step}: --version could not run: $($_.Exception.Message)"
        }
        $status = $global:LASTEXITCODE
    } finally {
        foreach ($name in $names) {
            if ($null -eq $saved[$name]) {
                Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
            } else {
                [Environment]::SetEnvironmentVariable($name, $saved[$name])
            }
        }
    }
    Assert-That ($status -eq 0) "${Step}: --version exited $status"
    Assert-That ($output -cmatch '^ballastd-blood [0-9]+\.[0-9]+\.[0-9]+\z') "${Step}: unexpected --version output: $output"
    $output
}

$work = $null
$code = 0
try {
    Assert-That ($env:OS -eq 'Windows_NT') 'this script is for Windows, use scripts/install-smoke.sh'
    $source = Get-SourcePath $options['-Binary'] 'binary'
    $upgrade = $null
    if ($options.ContainsKey('-UpgradeBinary')) {
        $upgrade = Get-SourcePath $options['-UpgradeBinary'] 'upgrade binary'
    }

    $tempRoot = [IO.Path]::GetTempPath()
    $candidate = Join-Path $tempRoot ('ballastd-smoke.' + [guid]::NewGuid().ToString('N'))
    Assert-That (-not (Test-Path -LiteralPath $candidate)) "temporary directory already exists: $candidate"
    $null = New-Item -ItemType Directory -Path $candidate
    $work = $candidate

    $prefix = Join-Path $work 'prefix with space'
    $bin = Join-Path $prefix 'bin'
    $outside = Join-Path $work 'outside'
    $childHome = Join-Path $work 'home'
    $target = Join-Path $bin 'ballastd-blood.exe'
    $staged = Join-Path $bin '.ballastd-blood.exe.staged'
    foreach ($directory in $bin, $outside, $childHome) { $null = New-Item -ItemType Directory -Path $directory }
    $sentinel = Join-Path $outside 'sentinel'
    [IO.File]::WriteAllText($sentinel, "sentinel`n")

    $outsideList = Get-EntryList $outside
    $outsideHash = Get-Sha256 $sentinel
    $sourceHash = Get-Sha256 $source
    $upgradeHash = $null
    if ($upgrade) { $upgradeHash = Get-Sha256 $upgrade }
    $pathBefore = @(Get-PersistedPath) -join "`n"

    Assert-That (-not (Test-Path -LiteralPath $target)) 'install: target already exists'
    Copy-Item -LiteralPath $source -Destination $staged
    [IO.File]::Move($staged, $target)
    $version = Get-BinaryVersion $target $childHome 'install'
    $installedHash = Get-Sha256 $target
    Assert-That ($installedHash -eq $sourceHash) 'install: installed hash differs from the source'
    Write-Host "PASS: install ($version)"

    $newBinary = $upgrade
    if (-not $newBinary) {
        $newBinary = Join-Path $work 'upgrade-ballastd-blood.exe'
        Copy-Item -LiteralPath $source -Destination $newBinary
        (Get-Item -LiteralPath $newBinary -Force).IsReadOnly = $false
        $stream = [IO.File]::Open($newBinary, [IO.FileMode]::Append, [IO.FileAccess]::Write)
        try {
            $overlay = [Text.Encoding]::ASCII.GetBytes('smoke-upgrade')
            $stream.Write($overlay, 0, $overlay.Length)
        } finally {
            $stream.Dispose()
        }
        $upgradeHash = Get-Sha256 $newBinary
    }
    Assert-That ($upgradeHash -ne $installedHash) 'upgrade: upgrade binary is identical to the installed one, replacement cannot be proven'
    Copy-Item -LiteralPath $newBinary -Destination $staged
    [IO.File]::Replace($staged, $target, [NullString]::Value)
    Assert-That ((Get-Sha256 $target) -eq $upgradeHash) 'upgrade: installed hash differs from the upgrade binary'
    foreach ($entry in @(Get-ChildItem -LiteralPath $prefix -Recurse -Force -File)) {
        Assert-That ((Get-Sha256 $entry.FullName) -ne $installedHash) "upgrade: the old binary is still in the prefix: $($entry.FullName)"
    }
    $version = Get-BinaryVersion $target $childHome 'upgrade'
    $count = @(Get-ChildItem -LiteralPath $bin -Force).Count
    Assert-That ($count -eq 1) "upgrade: expected exactly one file in the prefix, found $count"
    Write-Host "PASS: upgrade ($version, hash changed, one file in the prefix)"

    Remove-Item -LiteralPath $target -Force
    Assert-That (-not (Test-Path -LiteralPath $target)) 'uninstall: the binary is still there'
    Assert-That (@(Get-ChildItem -LiteralPath $bin -Force).Count -eq 0) 'uninstall: the prefix is not empty'
    [IO.Directory]::Delete($bin)
    [IO.Directory]::Delete($prefix)
    Assert-That (-not (Test-Path -LiteralPath $prefix)) 'uninstall: the prefix is still there'
    Write-Host 'PASS: uninstall'

    Assert-That ((Get-EntryList $outside) -ceq $outsideList) 'the outside directory listing changed'
    Assert-That ((Get-Sha256 $sentinel) -eq $outsideHash) 'the outside sentinel changed'
    Assert-That (@(Get-ChildItem -LiteralPath $childHome -Force).Count -eq 0) 'the binary wrote into the home directory'
    Assert-That ((Get-Sha256 $source) -eq $sourceHash) 'the source binary changed'
    if ($upgrade) { Assert-That ((Get-Sha256 $upgrade) -eq $upgradeHash) 'the upgrade binary changed' }
    Assert-That ((@(Get-PersistedPath) -join "`n") -ceq $pathBefore) 'the User or Machine PATH changed'
    Write-Host 'PASS: nothing outside touched (outside, home and source unchanged, User and Machine PATH unchanged)'
} catch {
    [Console]::Error.WriteLine("FAIL: $($_.Exception.Message)")
    $code = 1
} finally {
    if ($work -and (Split-Path -Leaf $work) -like 'ballastd-smoke.*' -and (Test-Path -LiteralPath $work)) {
        try {
            Remove-Item -LiteralPath $work -Recurse -Force
        } catch {
            [Console]::Error.WriteLine("FAIL: cannot remove the temporary directory ${work}: $($_.Exception.Message)")
            $code = 1
        }
    }
}

if ($code -eq 0) {
    Write-Host 'PASS: temporary directory removed'
    Write-Host 'install smoke passed'
}
exit $code
