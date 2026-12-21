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
$SdkDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($SdkDir)
$target = 'windows-x86_64'
$version = [string]$contract.llvm_version
$sha256 = [string]$contract.llvm_windows_sha256
$asset = [string]$contract.llvm_windows_asset
$awsLcVersion = [string]$contract.aws_lc_version
$awsLcStamp = Join-Path $SdkDir '.aws-lc-source.json'
$zlibVersion = [string]$contract.zlib_version
$zstdVersion = [string]$contract.zstd_version
$vcpkgInstalled = Join-Path $SdkDir 'vcpkg-installed'
$vcpkgRoot = $null
$vcpkgToolchain = $null
if ($env:VCPKG_INSTALLATION_ROOT) {
    $vcpkgRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($env:VCPKG_INSTALLATION_ROOT)
    $vcpkgToolchain = Join-Path $vcpkgRoot 'scripts/buildsystems/vcpkg.cmake'
}

$requiredArtifacts = @(
    'lib/cmake/llvm/LLVMConfig.cmake',
    'lib/cmake/lld/LLDConfig.cmake',
    'lib/LLVMCore.lib',
    'lib/LLVMSupport.lib',
    'lib/lldCommon.lib',
    'lib/lldCOFF.lib',
    'lib/lldWasm.lib',
    'lib/crypto.lib',
    'lib/ssl.lib',
    'include/openssl/base.h',
    'include/openssl/service_indicator.h',
    'include/openssl/sha.h',
    'include/openssl/ssl.h',
    'share/licenses/AWS-LC.txt'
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
    },
    [ordered]@{
        name = 'openssl-crypto'
        directory = 'vcpkg-installed/x64-windows-static/lib'
        accepted = @('libcrypto.lib')
    },
    [ordered]@{
        name = 'openssl-ssl'
        directory = 'vcpkg-installed/x64-windows-static/lib'
        accepted = @('libssl.lib')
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
        aws_lc_version = $awsLcVersion
        zlib_version = $zlibVersion
        zstd_version = $zstdVersion
        sdk_dir = $SdkDir
        vcpkg_installed = $vcpkgInstalled
        vcpkg_trim = 'x64-windows-static'
        vcpkg_packages = @(
            "zlib:x64-windows-static",
            "zstd:x64-windows-static",
            "libxml2:x64-windows-static",
            "openssl:x64-windows-static"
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
        $cryptoHeader = Get-Content -LiteralPath (Join-Path $Root 'include/openssl/base.h')
        if ($cryptoHeader -cnotcontains '#define OPENSSL_IS_AWSLC' -or
            $cryptoHeader -cnotcontains ('#define AWSLC_VERSION_NUMBER_STRING "' + $awsLcVersion + '"')) {
            throw "SDK headers are missing pinned AWS-LC $awsLcVersion."
        }
        $cryptoDll = Get-ChildItem -LiteralPath $Root -Recurse -File -Filter '*.dll' |
            Where-Object { $_.Name -match '^(lib)?(crypto|ssl).*\.dll$' } | Select-Object -First 1
        if ($cryptoDll) {
            throw "Static Windows SDK contains forbidden crypto DLL: $($cryptoDll.FullName)"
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
        $opensslHeader = Join-Path $Root 'vcpkg-installed/x64-windows-static/include/openssl/ssl.h'
        if (-not (Test-Path -LiteralPath $opensslHeader -PathType Leaf)) {
            throw 'Static Windows SDK is missing vcpkg OpenSSL header: vcpkg-installed/x64-windows-static/include/openssl/ssl.h.'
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
    Write-Host "[1/5] Downloading LLVM $version Windows SDK"
    curl.exe --fail --silent --show-error --location --retry 3 --connect-timeout 30 --max-time 900 --output $archive $url
    $actual = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $sha256) {
        throw "LLVM archive SHA-256 mismatch: expected $sha256, got $actual"
    }
    Write-Host "[2/5] Extracting verified LLVM SDK"
    zstd --long=30 -dc $archive | tar.exe -xf - -C $SdkDir --strip-components 1
    Remove-Item -LiteralPath $archive -Force
} else {
    Write-Host "Using existing LLVM SDK files at $SdkDir"
}

Write-Host "[3/5] Installing static vcpkg dependencies"
if (-not $vcpkgRoot) {
    throw 'VCPKG_INSTALLATION_ROOT is required to build the Windows SDK.'
}
$vcpkg = Join-Path $vcpkgRoot 'vcpkg.exe'
& $vcpkg install --classic zlib:x64-windows-static zstd:x64-windows-static libxml2:x64-windows-static openssl:x64-windows-static "--x-install-root=$vcpkgInstalled"

Write-Host "[4/5] Building static AWS-LC $awsLcVersion"
if (Test-Path -LiteralPath $awsLcStamp) {
    Remove-Item -LiteralPath $awsLcStamp -Force
}
$nasm = Get-Command nasm -CommandType Application -ErrorAction Stop | Select-Object -First 1
$work = (New-TemporaryFile).FullName
Remove-Item -LiteralPath $work -Force
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $awsLcArchive = Join-Path $work 'aws-lc.tar.gz'
    $awsLcSource = Join-Path $work 'source'
    $awsLcBuild = Join-Path $work 'build'
    curl.exe --fail --silent --show-error --location --retry 3 --connect-timeout 30 --max-time 900 --output $awsLcArchive $contract.aws_lc_url
    $actual = (Get-FileHash -LiteralPath $awsLcArchive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $contract.aws_lc_sha256) {
        throw "AWS-LC archive SHA-256 mismatch: expected $($contract.aws_lc_sha256), got $actual"
    }
    New-Item -ItemType Directory -Path $awsLcSource | Out-Null
    tar.exe -xzf $awsLcArchive -C $awsLcSource --strip-components 1
    cmake -S $awsLcSource -B $awsLcBuild -G Ninja `
        -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=cl -DCMAKE_CXX_COMPILER=cl `
        -DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded "-DNASM_EXECUTABLE=$($nasm.Source)" `
        "-DCMAKE_C_FLAGS=/pathmap=`"$work`"=." "-DCMAKE_CXX_FLAGS=/pathmap=`"$work`"=." `
        "-DCMAKE_INSTALL_PREFIX=$SdkDir" -DCMAKE_INSTALL_LIBDIR=lib `
        -DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF -DBUILD_TOOL=OFF `
        -DDISABLE_GO=ON -DDISABLE_PERL=ON -DOPENSSL_NO_ASM=OFF
    cmake --build $awsLcBuild
    cmake --install $awsLcBuild
    $licenses = Join-Path $SdkDir 'share/licenses'
    New-Item -ItemType Directory -Path $licenses -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $awsLcSource 'LICENSE') -Destination (Join-Path $licenses 'AWS-LC.txt')
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force
}

Write-Host "[5/5] Verifying static SDK contract"
Test-Sdk -Root $SdkDir
$stampTemp = "$awsLcStamp.tmp"
[ordered]@{
    aws_lc_version = $awsLcVersion
    aws_lc_url = $contract.aws_lc_url
    aws_lc_sha256 = $contract.aws_lc_sha256
} | ConvertTo-Json | Set-Content -LiteralPath $stampTemp -Encoding utf8
[System.IO.File]::Move($stampTemp, $awsLcStamp)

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
