[CmdletBinding()]
param(
    [string]$WorkspaceRoot = "",
    [string]$BuildDir = "",
    [string]$PackageDir = "",
    [string]$Label = "amd-research-m6",
    [string[]]$Executables = @(
        "veyra_amd_offline_bench.exe",
        "veyra_effect_chain_tests.exe",
        "veyra_offline_bench_tests.exe"
    )
)

# Assembles an isolated, headless experimental package from an isolated build directory.
# It copies files only: nothing is installed, no Daily / Tester / Program Files location is read
# for writing, and the package folder must be new and live under <workspace>\out\package.
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $WorkspaceRoot) {
    $WorkspaceRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
}
$WorkspaceRoot = [IO.Path]::GetFullPath($WorkspaceRoot).TrimEnd('\')
if (-not $BuildDir) { $BuildDir = Join-Path $WorkspaceRoot "out\build\m6-rx6700xt" }
$BuildDir = [IO.Path]::GetFullPath($BuildDir).TrimEnd('\')

$packageRoot = [IO.Path]::GetFullPath((Join-Path $WorkspaceRoot "out\package")).TrimEnd('\')
if (-not $PackageDir) { $PackageDir = Join-Path $packageRoot "veyra-$Label" }
$PackageDir = [IO.Path]::GetFullPath($PackageDir).TrimEnd('\')
if (-not $PackageDir.StartsWith($packageRoot + "\", [StringComparison]::OrdinalIgnoreCase)) {
    throw "PackageDir must be inside $packageRoot"
}
if (Test-Path -LiteralPath $PackageDir) {
    throw "PackageDir already exists; refusing to overwrite: $PackageDir"
}
if (-not (Test-Path -LiteralPath $BuildDir -PathType Container)) { throw "BuildDir not found: $BuildDir" }

$git = (Get-Command git -ErrorAction Stop).Source
$commit = (& $git -C $WorkspaceRoot rev-parse HEAD).Trim()
$dirty = @(& $git -C $WorkspaceRoot status --porcelain).Count -gt 0

New-Item -ItemType Directory -Path $PackageDir | Out-Null
$copied = New-Object System.Collections.Generic.List[string]

function Copy-Staged([string]$Source, [string]$RelativeDestination) {
    $destination = Join-Path $PackageDir $RelativeDestination
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destination) | Out-Null
    Copy-Item -LiteralPath $Source -Destination $destination
    $copied.Add($RelativeDestination)
}

foreach ($name in $Executables) {
    $source = Join-Path $BuildDir $name
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing build output: $source" }
    Copy-Staged $source $name
}
foreach ($dll in Get-ChildItem -LiteralPath $BuildDir -Filter "*.dll" -File) {
    Copy-Staged $dll.FullName $dll.Name
}
$shaderDir = Join-Path $BuildDir "shaders"
if (-not (Test-Path -LiteralPath $shaderDir -PathType Container)) { throw "Missing compiled shaders: $shaderDir" }
foreach ($shader in Get-ChildItem -LiteralPath $shaderDir -Recurse -File) {
    $relative = $shader.FullName.Substring($BuildDir.Length + 1)
    Copy-Staged $shader.FullName $relative
}
$runtimeLocal = Join-Path $BuildDir "runtime_local"
if (Test-Path -LiteralPath $runtimeLocal -PathType Container) {
    foreach ($file in Get-ChildItem -LiteralPath $runtimeLocal -Recurse -File) {
        Copy-Staged $file.FullName $file.FullName.Substring($BuildDir.Length + 1)
    }
}
foreach ($required in @("shaders\CompressionRestore.dxil", "shaders\HdrDetailRestore.dxil")) {
    if (-not (Test-Path -LiteralPath (Join-Path $PackageDir $required) -PathType Leaf)) {
        throw "Package is missing required research shader: $required"
    }
}

$files = foreach ($relative in ($copied | Sort-Object)) {
    $path = Join-Path $PackageDir $relative
    [ordered]@{
        path   = $relative.Replace('\', '/')
        bytes  = (Get-Item -LiteralPath $path).Length
        sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    }
}

$readme = @"
Veyra AMD research package ($Label)

Headless, offline, isolated. Not an installer and not a replacement for Daily or Tester.
Nothing here starts a live PS5 / Remote Play session, opens a capture card or changes a driver.
Every research stage is OFF unless a command-line switch turns it on.

Contents: veyra_amd_offline_bench.exe (offline D3D12 benchmark / probe), veyra_effect_chain_tests.exe,
veyra_offline_bench_tests.exe, compiled shaders, and the runtime libraries the build staged.
MANIFEST.json lists every file with its SHA-256.

Run from this folder with a private TEMP, for example:
  veyra_effect_chain_tests.exe
  veyra_offline_bench_tests.exe
  veyra_amd_offline_bench.exe --generate-corpus <new-dir> --ffmpeg <ffmpeg.exe> --frames 12
  veyra_amd_offline_bench.exe --bench --input <clip> --sr off --hdr-detail-restore --compression-restore
  veyra_amd_offline_bench.exe --bench --input <clip> --measure-frames 1 --warmup-frames 0 --apply-settings-check ...

Research switches (all default off): --content-aware-descale, --compression-restore[-strength],
--hdr-detail-restore[-strength]. Timings are offline graph completion rates, not display scanout.
Third-party runtime libraries are for local evaluation only and are not redistributed by this package.
"@
$readme = ($readme -replace "`r`n", "`n").TrimEnd("`n") + "`n"
[IO.File]::WriteAllText((Join-Path $PackageDir "README-RESEARCH.txt"), $readme, (New-Object Text.UTF8Encoding($false)))

$manifest = [ordered]@{
    schema                  = "veyra-amd-research-package/1"
    label                   = $Label
    sourceCommit            = $commit
    sourceTreeDirty         = $dirty
    buildDir                = $BuildDir
    gpuTested               = "AMD Radeon RX 6700 XT (offline D3D12 only)"
    researchStagesDefault   = [ordered]@{ contentAwareDescale = $false; compressionRestore = $false; hdrDetailRestore = $false }
    installed               = $false
    replacesDaily           = $false
    replacesTester          = $false
    liveSessionStarted      = $false
    physicalDisplayValidated = $false
    fileCount               = @($files).Count
    files                   = @($files)
}
$json = ($manifest | ConvertTo-Json -Depth 6) -replace "`r`n", "`n"
[IO.File]::WriteAllText((Join-Path $PackageDir "MANIFEST.json"), $json.TrimEnd("`n") + "`n", (New-Object Text.UTF8Encoding($false)))

$bad = 0
foreach ($entry in $files) {
    $path = Join-Path $PackageDir ($entry.path.Replace('/', '\'))
    $actual = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $entry.sha256) { $bad++; Write-Host "[package] hash mismatch: $($entry.path)" }
}
if ($bad -ne 0) { throw "$bad file(s) failed re-hash" }
Write-Host "[package] $(@($files).Count) files, manifest verified: $PackageDir"
