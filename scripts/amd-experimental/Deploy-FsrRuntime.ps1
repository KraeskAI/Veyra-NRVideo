<#
.SYNOPSIS
  Deploys and verifies the pinned AMD FidelityFX FSR runtime for the AMD Experimental build only.

.DESCRIPTION
  FsrSrBackend::initialize() and the capability scan (src/ui/bridge/Hardware.cpp) both resolve
    <runtime::localDataDirectory()>\amd\fidelityfx\amd_fidelityfx_loader_dx12.dll   (and ..._upscaler_dx12.dll)
  as an explicit absolute path. localDataDirectory() is <applicationRoot()>\runtime_local and applicationRoot()
  (src/base/RuntimePaths.cpp) is the executable directory, or the first of six ancestors that already holds a
  runtime_local directory. A DLL anywhere else on PATH never satisfies that check. This script reproduces the
  resolution, so the files land where the executable actually looks, and refuses to write anywhere but the Experimental
  build directory (never Daily, Tester, Fallback or a shared ancestor).

  Mode Verify (default) is read-only. Mode Deploy copies exactly the two pinned signed binaries from the pinned SDK
  checkout (Kits\FidelityFX\signedbin) plus the SDK licence and third-party notice, after checking size, SHA-256, a valid
  AMD Authenticode signature and (when git is available) the SDK commit. A file already in place with a different hash is
  never overwritten unless -ReplaceMismatched is given. No DLL from any other location is ever used, no hash or signature
  check is relaxed, and nothing is written into the repository: the binaries stay outside source control.

  Verify proves identity and placement of the files only. It does not prove that the application loads them or that FSR
  renders; that needs a private-profile FSR start and one real graph evaluation on the GPU.

  Exit codes: 0 pass, 1 verification/deployment failure, 2 refused (parameters or safety).

.EXAMPLE
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\amd-experimental\Deploy-FsrRuntime.ps1 -Mode Verify
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\amd-experimental\Deploy-FsrRuntime.ps1 -Mode Deploy -WhatIf
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\amd-experimental\Deploy-FsrRuntime.ps1 -Mode Deploy
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [ValidateSet('Verify', 'Deploy')][string]$Mode = 'Verify',
    [string]$BuildDir = 'E:\Tools\Veyra\build-environment\amd-experimental-build',
    [string]$SdkRoot = 'E:\Tools\Veyra\build-environment\sdk-src\FidelityFX-SDK',
    [switch]$ReplaceMismatched
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Pins: AMD FidelityFX SDK 2.4.0 checkout (build-environment\sdk-manifest.json), Kits\FidelityFX\signedbin.
$SdkCommit = '7539ae8b6568ad29ed78a753404351daf3b5cca7'
$SignerFragment = 'Advanced Micro Devices'
$Binaries = @(
    @{ Name = 'amd_fidelityfx_loader_dx12.dll'; Size = 39184L; Sha256 = 'E2191D3C0828BE45EB8AFFD4E3EC0378F2293ADC345B772A7170EDCF3B021ECB'; FileVersion = '2.3.0.4555' },
    @{ Name = 'amd_fidelityfx_upscaler_dx12.dll'; Size = 57664272L; Sha256 = 'AAD4FCCCCB29084A655F9A4F9F613BD22C8C03FB4A0F8840148CC6543B4CCACE'; FileVersion = '4.1.2.4555' }
)
$Licenses = @(
    @{ Source = 'docs\license.md'; Name = 'LICENSE-AMD-FidelityFX-SDK.md'; Sha256 = '410F9C138E766E846ACF2DC93DB768198DEF0293A017D7E3296815B451688DBE' },
    @{ Source = '3rdpartynotice.md'; Name = 'THIRDPARTY-NOTICE-AMD-FidelityFX-SDK.md'; Sha256 = '3B69B1A1011622557A81B55A9A211DD797D01B8160924A5EC51B4C3432D33A4F' }
)
$ExecutableName = 'veyra_qml_ui.exe'
$ExperimentalLeaf = 'amd-experimental-build'
$ProvenanceName = 'PROVENANCE.json'

$script:Failures = New-Object System.Collections.Generic.List[string]
function Report([string]$check, [bool]$ok, [string]$detail) {
    Write-Output ("FSR_RUNTIME check={0} result={1} detail={2}" -f $check, $(if ($ok) { 'PASS' } else { 'FAIL' }), $detail)
    if (-not $ok) { $script:Failures.Add($check) }
}
function Refuse([string]$message) {
    Write-Output ("FSR_RUNTIME refused: {0}" -f $message)
    exit 2
}
function Test-Reparse([string]$path) {
    $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    return ($null -ne $item) -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)
}
function Get-Sha256([string]$path) {
    # .NET rather than Get-FileHash: the read-only checks must run unchanged under -WhatIf.
    $stream = [IO.File]::OpenRead($path)
    try {
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try { return ([BitConverter]::ToString($algorithm.ComputeHash($stream)) -replace '-', '') } finally { $algorithm.Dispose() }
    } finally { $stream.Dispose() }
}

# applicationRoot() of src/base/RuntimePaths.cpp for an ordinary (non-managed) directory layout.
function Resolve-ApplicationRoot([string]$exeDir) {
    $candidate = $exeDir
    for ($depth = 0; $depth -ne 6; ++$depth) {
        if (Test-Path -LiteralPath (Join-Path $candidate 'runtime_local')) { return $candidate }
        $parent = Split-Path -Parent $candidate
        if ([string]::IsNullOrEmpty($parent) -or $parent -ieq $candidate) { break }
        $candidate = $parent
    }
    return $exeDir
}

# --- safety: Experimental only -------------------------------------------------------------------------------------
if (-not [IO.Path]::IsPathRooted($BuildDir) -or -not [IO.Path]::IsPathRooted($SdkRoot)) { Refuse 'BuildDir and SdkRoot must be absolute paths' }
$BuildDir = [IO.Path]::GetFullPath($BuildDir).TrimEnd('\')
$SdkRoot = [IO.Path]::GetFullPath($SdkRoot).TrimEnd('\')
if ((Split-Path -Leaf $BuildDir) -ine $ExperimentalLeaf) { Refuse ("BuildDir must be the {0} directory, not {1}" -f $ExperimentalLeaf, $BuildDir) }
if (-not (Test-Path -LiteralPath (Join-Path $BuildDir $ExecutableName) -PathType Leaf)) { Refuse ("{0} is missing from {1}" -f $ExecutableName, $BuildDir) }
if (Test-Reparse $BuildDir) { Refuse 'BuildDir is a reparse point (link); the real directory must be named explicitly' }
# The portable layouts (<root>\app and <root>\versions\<version>) are managed installs, never this build directory.
if ((Split-Path -Leaf $BuildDir) -ieq 'app' -or (Split-Path -Leaf (Split-Path -Parent $BuildDir)) -ieq 'versions') { Refuse 'managed portable layouts are not supported' }

# --- resolved layout ------------------------------------------------------------------------------------------------
$localData = Join-Path $BuildDir 'runtime_local'
$resolvedRoot = Resolve-ApplicationRoot $BuildDir
$target = Join-Path $resolvedRoot 'runtime_local\amd\fidelityfx'
Write-Output ("FSR_RUNTIME buildDir={0}" -f $BuildDir)
Write-Output ("FSR_RUNTIME resolvedApplicationRoot={0}" -f $resolvedRoot)
Write-Output ("FSR_RUNTIME loaderPath={0}" -f (Join-Path $target $Binaries[0].Name))

function Test-File([string]$path, [hashtable]$pin, [bool]$signed) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return 'missing' }
    $item = Get-Item -LiteralPath $path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return 'is a link' }
    if ($item.Length -ne $pin.Size) { return ("size {0} (pinned {1})" -f $item.Length, $pin.Size) }
    $hash = Get-Sha256 $path
    if ($hash -ne $pin.Sha256) { return ("sha256 {0} (pinned {1})" -f $hash, $pin.Sha256) }
    if ($signed) {
        $signature = Get-AuthenticodeSignature -LiteralPath $path
        if ($signature.Status -ne 'Valid') { return ("signature {0}" -f $signature.Status) }
        if ($null -eq $signature.SignerCertificate -or $signature.SignerCertificate.Subject -notlike ("*{0}*" -f $SignerFragment)) { return 'signer is not AMD' }
        if ((Get-Item -LiteralPath $path).VersionInfo.FileVersion -ne $pin.FileVersion) { return ("file version {0} (pinned {1})" -f (Get-Item -LiteralPath $path).VersionInfo.FileVersion, $pin.FileVersion) }
    }
    return ''
}

function Write-Provenance([string]$directory) {
    $files = foreach ($pin in $Binaries) {
        $path = Join-Path $directory $pin.Name
        $signature = Get-AuthenticodeSignature -LiteralPath $path
        [ordered]@{
            name = $pin.Name; size = $pin.Size; sha256 = $pin.Sha256; fileVersion = $pin.FileVersion
            signatureStatus = [string]$signature.Status; signer = $signature.SignerCertificate.Subject
            source = ('Kits\FidelityFX\signedbin\' + $pin.Name)
        }
    }
    $licenses = foreach ($pin in $Licenses) { [ordered]@{ name = $pin.Name; sha256 = $pin.Sha256; source = $pin.Source } }
    $document = [ordered]@{
        schema = 'veyra-amd-experimental-fsr-runtime/1'
        sdk = 'AMD FidelityFX SDK 2.4.0'
        sdkRepository = 'GPUOpen-LibrariesAndSDKs/FidelityFX-SDK'
        sdkCommit = $SdkCommit
        redistribution = 'binary form only under the SDK licence (docs/license.md), reproduced beside the binaries; no reverse engineering'
        files = @($files)
        licenses = @($licenses)
        deployedBy = 'scripts/amd-experimental/Deploy-FsrRuntime.ps1'
        deployedUtc = [DateTime]::UtcNow.ToString('o')
    }
    $json = ($document | ConvertTo-Json -Depth 6).Replace("`r`n", "`n") + "`n"
    $temporary = Join-Path $directory ($ProvenanceName + '.' + [Guid]::NewGuid().ToString('N') + '.tmp')
    [IO.File]::WriteAllText($temporary, $json, (New-Object System.Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $temporary -Destination (Join-Path $directory $ProvenanceName) -Force
}

# --- deploy ---------------------------------------------------------------------------------------------------------
if ($Mode -eq 'Deploy') {
    $signedbin = Join-Path $SdkRoot 'Kits\FidelityFX\signedbin'
    if (-not (Test-Path -LiteralPath $signedbin -PathType Container)) { Refuse ("pinned SDK signedbin directory is missing: {0}" -f $signedbin) }
    foreach ($directory in @($SdkRoot, (Join-Path $SdkRoot 'Kits'), (Join-Path $SdkRoot 'Kits\FidelityFX'), $signedbin)) {
        if (Test-Reparse $directory) { Refuse ("SDK path contains a link: {0}" -f $directory) }
    }
    $git = Get-Command git -ErrorAction SilentlyContinue
    if ($null -ne $git) {
        $head = (& $git.Source -c ("safe.directory={0}" -f ($SdkRoot -replace '\\', '/')) -C $SdkRoot rev-parse HEAD 2>$null)
        if ($LASTEXITCODE -ne 0 -or "$head".Trim() -ne $SdkCommit) { Refuse ("SDK checkout is not the pinned commit {0} (found '{1}')" -f $SdkCommit, "$head".Trim()) }
        Write-Output ("FSR_RUNTIME sdkCommit={0}" -f $SdkCommit)
    } else {
        Write-Output 'FSR_RUNTIME sdkCommit=unverified (git not found; file hashes remain authoritative)'
    }
    foreach ($pin in $Binaries) {
        $problem = Test-File (Join-Path $signedbin $pin.Name) $pin $true
        if ($problem) { Refuse ("source {0}: {1}" -f $pin.Name, $problem) }
    }
    foreach ($pin in $Licenses) {
        $problem = Test-File (Join-Path $SdkRoot $pin.Source) @{ Size = (Get-Item -LiteralPath (Join-Path $SdkRoot $pin.Source)).Length; Sha256 = $pin.Sha256 } $false
        if ($problem) { Refuse ("source {0}: {1}" -f $pin.Source, $problem) }
    }
    # Always the Experimental build directory, whatever an ancestor's runtime_local would make the application root.
    $target = Join-Path $BuildDir 'runtime_local\amd\fidelityfx'
    if ($PSCmdlet.ShouldProcess($target, 'create the Experimental FSR runtime directory')) {
        New-Item -ItemType Directory -Force -Path $target | Out-Null
    }
    # Creating runtime_local beside the executable makes it the application root even where an ancestor has one.
    $resolvedRoot = Resolve-ApplicationRoot $BuildDir
    if ($resolvedRoot -ine $BuildDir -and -not $WhatIfPreference) { Refuse ("resolved application root is {0}, not the Experimental build directory" -f $resolvedRoot) }
    $plan = @()
    foreach ($pin in $Binaries) { $plan += @{ Source = (Join-Path $signedbin $pin.Name); Name = $pin.Name; Pin = $pin; Signed = $true } }
    foreach ($pin in $Licenses) { $plan += @{ Source = (Join-Path $SdkRoot $pin.Source); Name = $pin.Name; Pin = @{ Size = (Get-Item -LiteralPath (Join-Path $SdkRoot $pin.Source)).Length; Sha256 = $pin.Sha256 }; Signed = $false } }
    foreach ($entry in $plan) {
        $destination = Join-Path $target $entry.Name
        $existing = if (Test-Path -LiteralPath $destination) { Test-File $destination $entry.Pin $entry.Signed } else { 'missing' }
        if ($existing -eq '') { Write-Output ("FSR_RUNTIME deploy file={0} action=unchanged" -f $entry.Name); continue }
        if ($existing -ne 'missing' -and -not $ReplaceMismatched) { Write-Output ("FSR_RUNTIME refused: {0} already exists and differs ({1}); pass -ReplaceMismatched to replace it" -f $destination, $existing); exit 2 }
        if (-not $PSCmdlet.ShouldProcess($destination, ("copy {0} from the pinned SDK" -f $entry.Name))) { continue }
        $temporary = Join-Path $target ($entry.Name + '.' + [Guid]::NewGuid().ToString('N') + '.tmp')
        Copy-Item -LiteralPath $entry.Source -Destination $temporary
        $check = Test-File $temporary $entry.Pin $false
        if ($check) { Remove-Item -LiteralPath $temporary -Force; Write-Output ("FSR_RUNTIME deploy file={0} result=FAIL copy {1}" -f $entry.Name, $check); exit 1 }
        if (Test-Path -LiteralPath $destination) { [IO.File]::Replace($temporary, $destination, [NullString]::Value) } else { Move-Item -LiteralPath $temporary -Destination $destination }
        Write-Output ("FSR_RUNTIME deploy file={0} action={1}" -f $entry.Name, $(if ($existing -eq 'missing') { 'copied' } else { 'replaced' }))
    }
    if (-not $WhatIfPreference) { Write-Provenance $target }
    if ($WhatIfPreference) { Write-Output 'FSR_RUNTIME_RESULT passed=True mode=Deploy-WhatIf (nothing written)'; exit 0 }
}

# --- verify (also the tail of Deploy) -------------------------------------------------------------------------------
$resolvedRoot = Resolve-ApplicationRoot $BuildDir
$target = Join-Path $resolvedRoot 'runtime_local\amd\fidelityfx'
Report 'layout-resolves-to-experimental-build' ($resolvedRoot -ieq $BuildDir) ("resolved application root {0}" -f $resolvedRoot)
Report 'runtime_local-present' (Test-Path -LiteralPath $localData -PathType Container) $localData
Report 'target-directory' ((Test-Path -LiteralPath $target -PathType Container) -and -not (Test-Reparse $target)) $target
foreach ($pin in $Binaries) {
    $problem = Test-File (Join-Path $target $pin.Name) $pin $true
    Report ('binary:' + $pin.Name) ($problem -eq '') $(if ($problem) { $problem } else { "size={0} sha256={1} signed by AMD, file version {2}" -f $pin.Size, $pin.Sha256, $pin.FileVersion })
}
foreach ($pin in $Licenses) {
    $path = Join-Path $target $pin.Name
    $problem = if (Test-Path -LiteralPath $path -PathType Leaf) { if ((Get-Sha256 $path) -eq $pin.Sha256) { '' } else { 'sha256 mismatch' } } else { 'missing' }
    Report ('license:' + $pin.Name) ($problem -eq '') $(if ($problem) { $problem } else { 'sha256=' + $pin.Sha256 })
}
$extra = @()
if (Test-Path -LiteralPath $target -PathType Container) {
    $extra = @(Get-ChildItem -LiteralPath $target -File -Filter 'amd_fidelityfx_*.dll' | Where-Object { $Binaries.Name -notcontains $_.Name } | ForEach-Object { $_.Name })
}
Report 'no-unpinned-provider' ($extra.Count -eq 0) $(if ($extra.Count) { 'unpinned: ' + ($extra -join ', ') } else { 'only the pinned loader and upscaler' })
$provenancePath = Join-Path $target $ProvenanceName
$provenanceOk = $false
$provenanceDetail = 'missing'
if (Test-Path -LiteralPath $provenancePath -PathType Leaf) {
    try {
        $document = Get-Content -LiteralPath $provenancePath -Raw -Encoding UTF8 | ConvertFrom-Json
        $recorded = @{}
        foreach ($file in $document.files) { $recorded[[string]$file.name] = [string]$file.sha256 }
        $provenanceOk = ($document.sdkCommit -eq $SdkCommit) -and (@($Binaries | Where-Object { $recorded[$_.Name] -eq $_.Sha256 }).Count -eq $Binaries.Count)
        $provenanceDetail = if ($provenanceOk) { 'sdk commit and binary hashes recorded' } else { 'does not match the pins' }
    } catch { $provenanceDetail = 'unreadable: ' + $_.Exception.Message }
}
Report 'provenance' $provenanceOk $provenanceDetail
$passed = ($script:Failures.Count -eq 0)
Write-Output ("FSR_RUNTIME_RESULT passed={0} mode={1} failures={2}" -f $passed, $Mode, ($script:Failures -join ','))
exit $(if ($passed) { 0 } else { 1 })
