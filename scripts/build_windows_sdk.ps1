#Requires -Version 7.4
[CmdletBinding()]
param(
    [string]$SdkDir = '',
    [switch]$PrintPlan,
    [switch]$VerifyOnly
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$root = Split-Path -Parent $PSScriptRoot
$versionsFile = Join-Path $root 'toolchain.versions.json'
if (-not (Test-Path -LiteralPath $versionsFile -PathType Leaf)) {
    throw "Missing version contract: $versionsFile"
}

$contract = Get-Content -LiteralPath $versionsFile -Raw | ConvertFrom-Json
if (-not $SdkDir) {
    $base = [System.IO.Path]::GetTempPath()
    if ($env:RUNNER_TEMP) {
        $base = $env:RUNNER_TEMP
    }
    $SdkDir = Join-Path $base 'kova-toolchain-sdk-windows-x86_64'
}
$target = 'windows-x86_64'
$version = [string]$contract.llvm_version
$sha256 = [string]$contract.llvm_windows_sha256
$asset = [string]$contract.llvm_windows_asset
$zlibVersion = [string]$contract.zlib_version
$zstdVersion = [string]$contract.zstd_version
$vcpkgInstalled = Join-Path $SdkDir 'vcpkg-installed'
$vcpkgToolchain = $null
if ($env:VCPKG_INSTALLATION_ROOT) {
    $vcpkgToolchain = Join-Path $env:VCPKG_INSTALLATION_ROOT 'scripts/buildsystems/vcpkg.cmake'
}

$requiredArtifacts = @(
    'lib/cmake/llvm/LLVMConfig.cmake',
    'lib/cmake/lld/LLDConfig.cmake',
    'lib/LLVMCore.lib',
    'lib/LLVMSupport.lib',
    'lib/lldCommon.lib',
    'lib/lldCOFF.lib',
    'lib/lldWasm.lib'
)
$requiredStaticLibraries = @(
    [ordered]@{
        name = 'zlib'
        directory = 'vcpkg-installed/x64-windows-static/lib'
        accepted = @('zlib.lib', 'libzs.lib', 'zs.lib', 'zlibstatic.lib')
    },
    [ordered]@{
        name = 'zstd'
        directory = 'vcpkg-installed/x64-windows-static/lib'
        accepted = @('zstd.lib', 'zstd_static.lib')
    },
    [ordered]@{
        name = 'libxml2'
        directory = 'vcpkg-installed/x64-windows-static/lib'
        accepted = @('libxml2.lib', 'libxml2s.lib')
    }
)

if ($PrintPlan) {
    [ordered]@{
        target = $target
        os = 'windows'
        arch = 'x86_64'
        llvm_version = $version
        llvm_asset = $asset
        llvm_sha256 = $sha256
        zlib_version = $zlibVersion
        zstd_version = $zstdVersion
        sdk_dir = $SdkDir
        vcpkg_installed = $vcpkgInstalled
        vcpkg_trim = 'x64-windows-static'
        vcpkg_packages = @(
            "zlib:x64-windows-static",
            "zstd:x64-windows-static",
            "libxml2:x64-windows-static"
        )
        static_crt = 'MultiThreaded'
        dynamic_crt_allowed = $false
        static_flags = @('/MT', '/EHsc')
        required_artifacts = $requiredArtifacts
        required_static_library_groups = @($requiredStaticLibraries | ForEach-Object {
            [ordered]@{
                name = $_.name
                directory = $_.directory
                accepted = @($_.accepted)
                required_count = 1
            }
        })
    } | ConvertTo-Json -Depth 8
    exit 0
}

function Show-VcpkgLibraryDiagnostics {
    param([string]$Root)
    $libraryDir = Join-Path $Root 'vcpkg-installed/x64-windows-static/lib'
    Write-Host "Static vcpkg libraries under ${libraryDir}:"
    if (Test-Path -LiteralPath $libraryDir -PathType Container) {
        $files = @(Get-ChildItem -LiteralPath $libraryDir -File | Sort-Object Name)
        if ($files.Count -eq 0) {
            Write-Host '  <directory is empty>'
        } else {
            $files | ForEach-Object { Write-Host "  $($_.Name)" }
        }
    } else {
        Write-Host '  <directory is missing>'
    }
}

function Test-Sdk {
    param([string]$Root)
    try {
        foreach ($relative in $requiredArtifacts) {
            $path = Join-Path $Root $relative
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
                throw "Static Windows SDK is missing $relative."
            }
        }
        foreach ($group in $requiredStaticLibraries) {
            $directory = Join-Path $Root $group.directory
            $matched = $null
            foreach ($name in $group.accepted) {
                $candidate = Join-Path $directory $name
                if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                    $matched = "$($group.directory)/$name"
                    break
                }
            }
            if (-not $matched) {
                $accepted = $group.accepted -join ', '
                throw "Static Windows SDK is missing $($group.name); expected one of: $accepted."
            }
        }
        $forbidden = Get-ChildItem -LiteralPath (Join-Path $Root 'lib') -Recurse -File |
            Where-Object { $_.Name -match '^(msvcrt|msvcrtd|ucrtbase)\.(lib|dll)$' }
        if ($forbidden) {
            throw "Static Windows SDK contains dynamic CRT artifacts: $($forbidden[0].FullName)"
        }
        $config = Get-Content -LiteralPath (Join-Path $Root 'lib/cmake/llvm/LLVMConfig.cmake') -Raw
        if ($config -match 'CMAKE_MSVC_RUNTIME_LIBRARY\s+"MultiThreaded(Debug)?DLL') {
            throw 'LLVMConfig.cmake requests a dynamic MSVC runtime.'
        }
        $lldConfig = Get-Content -LiteralPath (Join-Path $Root 'lib/cmake/lld/LLDConfig.cmake') -Raw
        if ($lldConfig -notmatch 'LLD') {
            throw 'LLDConfig.cmake does not look like an LLD package.'
        }
    } catch {
        Show-VcpkgLibraryDiagnostics -Root $Root
        throw
    }
}

if ($VerifyOnly) {
    Test-Sdk -Root $SdkDir
    Write-Host "Verified static Windows SDK at $SdkDir"
    exit 0
}

New-Item -ItemType Directory -Path $SdkDir -Force | Out-Null
$archive = Join-Path $SdkDir $asset
$url = "https://github.com/llvm/llvm-project/releases/download/llvmorg-$version/$asset"
if (-not (Test-Path -LiteralPath (Join-Path $SdkDir 'lib/cmake/llvm/LLVMConfig.cmake'))) {
    Write-Host "[1/4] Downloading LLVM $version Windows SDK"
    curl.exe --fail --silent --show-error --location --retry 3 --connect-timeout 30 --max-time 900 --output $archive $url
    $actual = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $sha256) {
        throw "LLVM archive SHA-256 mismatch: expected $sha256, got $actual"
    }
    Write-Host "[2/4] Extracting verified LLVM SDK"
    zstd --long=30 -dc $archive | tar.exe -xf - -C $SdkDir --strip-components 1
    Remove-Item -LiteralPath $archive -Force
} else {
    Write-Host "Using existing LLVM SDK files at $SdkDir"
}

Write-Host "[3/4] Installing static vcpkg dependencies"
if (-not $env:VCPKG_INSTALLATION_ROOT) {
    throw 'VCPKG_INSTALLATION_ROOT is required to build the Windows SDK.'
}
$vcpkg = Join-Path $env:VCPKG_INSTALLATION_ROOT 'vcpkg.exe'
& $vcpkg install --classic zlib:x64-windows-static zstd:x64-windows-static libxml2:x64-windows-static "--x-install-root=$vcpkgInstalled"

Write-Host "[4/4] Verifying static SDK contract"
Test-Sdk -Root $SdkDir

$llvmRoot = $SdkDir -replace '\\', '/'
if ($env:GITHUB_ENV) {
    @(
        "LLVM_ROOT=$llvmRoot",
        "KOVA_STATIC_TOOLCHAIN=ON",
        "VCPKG_INSTALLED_DIR=$vcpkgInstalled",
        "KOVA_VCPKG_TOOLCHAIN=$vcpkgToolchain"
    ) | Add-Content -LiteralPath $env:GITHUB_ENV
}
if ($env:GITHUB_PATH) {
    "$llvmRoot/bin" | Add-Content -LiteralPath $env:GITHUB_PATH
}
Write-Host "Built and verified static LLVM $version + LLD SDK at $SdkDir"
