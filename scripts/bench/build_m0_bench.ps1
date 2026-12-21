[CmdletBinding()]
param(
    [string]$WorkspaceRoot = "",
    [string]$BuildEnvRoot = "E:\Tools\Veyra\build-environment",
    [string]$PortableAmdRoot = "E:\Tools\Veyra\2.2.6\portable\Veyra-2.2.6-AMD-win64-portable\versions\2.2.6",
    [string]$BuildDir = "",
    [ValidateRange(1, 2)][int]$Jobs = 2,
    [string[]]$Targets = @(
        "veyra_offline_bench_tests",
        "veyra_amd_offline_bench",
        "veyra_effect_availability_tests",
        "veyra_ffx_version_select_tests",
        "veyra_vfg_amd_dml_tests",
        "veyra_fsr_upscale_probe"
    ),
    [switch]$Reconfigure
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $WorkspaceRoot) {
    $WorkspaceRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
}
$WorkspaceRoot = [IO.Path]::GetFullPath($WorkspaceRoot)
if (-not $BuildDir) {
    $BuildDir = Join-Path $WorkspaceRoot "out\build\m0-rx6700xt"
} else {
    $BuildDir = [IO.Path]::GetFullPath($BuildDir)
}

$TmpDir = Join-Path $WorkspaceRoot "out\tmp\build-m0"
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
New-Item -ItemType Directory -Force -Path $TmpDir | Out-Null

[Diagnostics.Process]::GetCurrentProcess().PriorityClass = "BelowNormal"

$compilerEnv = Join-Path $BuildEnvRoot "compiler-env.cmd"
if (Test-Path -LiteralPath $compilerEnv -PathType Leaf) {
    $devLines = & cmd.exe /d /c "`"$compilerEnv`""
    if ($LASTEXITCODE -ne 0) {
        throw "compiler-env.cmd failed with exit code $LASTEXITCODE"
    }
    foreach ($line in $devLines) {
        if ($line -match '^([^=]+)=(.*)$') {
            [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
        }
    }
} else {
    $vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
    if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) {
        throw "Neither $compilerEnv nor vswhere.exe found"
    }
    $vsRoot = (& $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath) -join ""
    $vcvars = Join-Path $vsRoot "VC\Auxiliary\Build\vcvars64.bat"
    $devLines = & cmd.exe /d /c "call `"$vcvars`" >nul && set"
    if ($LASTEXITCODE -ne 0) {
        throw "vcvars64.bat failed with exit code $LASTEXITCODE"
    }
    foreach ($line in $devLines) {
        if ($line -match '^([^=]+)=(.*)$') {
            [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
        }
    }
}

$env:TEMP = $TmpDir
$env:TMP = $TmpDir
$env:CMAKE_BUILD_PARALLEL_LEVEL = [string]$Jobs
$env:VCPKG_DISABLE_METRICS = "1"

$cmakeExe = Join-Path $BuildEnvRoot "python\Scripts\cmake.exe"
if (-not (Test-Path -LiteralPath $cmakeExe -PathType Leaf)) {
    $cmakeExe = (Get-Command cmake -ErrorAction Stop).Source
}
$ninjaExe = Join-Path $BuildEnvRoot "python\Scripts\ninja.exe"
if (-not (Test-Path -LiteralPath $ninjaExe -PathType Leaf)) {
    $ninjaExe = (Get-Command ninja -ErrorAction Stop).Source
}

$env:PATH = "$BuildEnvRoot\python\Scripts;$BuildEnvRoot\Qt\6.8.3\msvc2022_64\bin;$BuildEnvRoot\installed\x64-windows-static\tools\protobuf;$BuildEnvRoot\installed\x64-windows\tools\pkgconf;$BuildEnvRoot\installed\x64-windows\bin;$env:PATH"

$cacheFile = Join-Path $BuildDir "CMakeCache.txt"
if ($Reconfigure -or -not (Test-Path -LiteralPath $cacheFile -PathType Leaf)) {
    $beSlash = $BuildEnvRoot.Replace('\', '/')
    $cfgArgs = @(
        "-S", $WorkspaceRoot,
        "-B", $BuildDir,
        "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_MAKE_PROGRAM=$ninjaExe",
        "-DCMAKE_TOOLCHAIN_FILE=$beSlash/vcpkg/scripts/buildsystems/vcpkg.cmake",
        "-DVCPKG_INSTALLED_DIR=$beSlash/installed",
        "-DVCPKG_MANIFEST_MODE=OFF",
        "-DVCPKG_TARGET_TRIPLET=x64-windows-static",
        "-DCMAKE_PREFIX_PATH=$beSlash/Qt/6.8.3/msvc2022_64;$beSlash/installed/x64-windows-static",
        "-DVEYRA_FFMPEG_ROOT=$beSlash/installed/x64-windows",
        "-DVEYRA_FIDELITYFX_ROOT=$beSlash/sdk-src/FidelityFX-SDK-1.1.4/sdk",
        "-DVEYRA_FIDELITYFX2_ROOT=$beSlash/sdk-src/FidelityFX-SDK/Kits/FidelityFX",
        "-DVEYRA_AMF_SDK_ROOT=$beSlash/sdk-src/AMF/amf/public",
        "-DVEYRA_ORT_DML_ROOT=$beSlash/sdk-src/ort-dml",
        "-DVEYRA_DLSS_SDK_ROOT=$beSlash/sdk-src/DLSS",
        "-DVEYRA_XESS_ROOT=$beSlash/sdk-src/xess",
        "-DVEYRA_NVENC_HEADERS_ROOT=$beSlash/sdk-src/nv-codec-headers",
        "-DVEYRA_ENABLE_EXPERIMENTAL_DLSSNR=ON",
        "-DVEYRA_ENABLE_D3D12_DEBUG=OFF",
        "-DVEYRA_ENABLE_DEINTERLACE=ON",
        "-DVEYRA_ENABLE_LIBDOVI=OFF",
        "-DVEYRA_ENABLE_MOONLIGHT=OFF",
        "-DVEYRA_ENABLE_REMOTEPLAY=OFF",
        "-DVEYRA_ENABLE_XBOX=OFF",
        "-DVEYRA_BUILD_QML_UI=OFF",
        "-DVEYRA_DISPLAY_VERSION=2.2.6-amd-m0-bench"
    )
    Write-Host "[m0-build] Configuring isolated build in $BuildDir (max jobs=$Jobs)"
    & $cmakeExe @cfgArgs
    if ($LASTEXITCODE -ne 0) {
        throw "CMake configure failed with exit code $LASTEXITCODE"
    }
}

$buildArgs = @("--build", $BuildDir, "--parallel", [string]$Jobs, "--target") + $Targets
Write-Host "[m0-build] Building targets: $($Targets -join ', ') (--parallel $Jobs)"
& $cmakeExe @buildArgs
if ($LASTEXITCODE -ne 0) {
    throw "CMake build failed with exit code $LASTEXITCODE"
}

# Stage read-only FFmpeg and AMD FidelityFX runtime DLLs into the isolated gitignored build dir
# by plain file copy (never hard-linking or modifying donor directories).
$ffmpegBin = Join-Path $BuildEnvRoot "installed\x64-windows\bin"
if (Test-Path -LiteralPath $ffmpegBin -PathType Container) {
    Get-ChildItem -LiteralPath $ffmpegBin -Filter "*.dll" -File | ForEach-Object {
        $dst = Join-Path $BuildDir $_.Name
        if (-not (Test-Path -LiteralPath $dst -PathType Leaf)) {
            Copy-Item -LiteralPath $_.FullName -Destination $dst -Force
        }
    }
}

$donorFfx = Join-Path $PortableAmdRoot "runtime_local\amd\fidelityfx"
if (Test-Path -LiteralPath $donorFfx -PathType Container) {
    $stageFfx = Join-Path $BuildDir "runtime_local\amd\fidelityfx"
    New-Item -ItemType Directory -Force -Path $stageFfx | Out-Null
    Get-ChildItem -LiteralPath $donorFfx -Filter "*.dll" -File | ForEach-Object {
        $dst = Join-Path $stageFfx $_.Name
        if (-not (Test-Path -LiteralPath $dst -PathType Leaf)) {
            Copy-Item -LiteralPath $_.FullName -Destination $dst -Force
        }
    }
}

Write-Host "[m0-build] Completed successfully: $BuildDir"
