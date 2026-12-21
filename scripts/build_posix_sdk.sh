#!/usr/bin/env bash
# Build a self-contained static LLVM 23 + LLD SDK for Linux (musl) or macOS.
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
VERSIONS_FILE="${ROOT_DIR}/toolchain.versions.json"
TARGET=""
SDK_DIR=""
PRINT_PLAN=0
VERIFY_ONLY=0

usage() {
    printf 'usage: %s --target <linux-x86_64|linux-aarch64|macos-arm64> [--sdk-dir <dir>] [--print-plan|--verify-only]\n' "$0" >&2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --target)
            TARGET="${2:?missing value for --target}"
            shift 2
            ;;
        --sdk-dir)
            SDK_DIR="${2:?missing value for --sdk-dir}"
            shift 2
            ;;
        --print-plan)
            PRINT_PLAN=1
            shift
            ;;
        --verify-only)
            VERIFY_ONLY=1
            shift
            ;;
        *)
            usage
            echo "error: unknown argument: $1" >&2
            exit 2
            ;;
    esac
done

case "$TARGET" in
    linux-x86_64)
        OS_KIND="linux"
        ARCH="x86_64"
        LLVM_HOST_FAMILY="X86"
        MUSL_TRIPLE="x86_64-unknown-linux-musl"
        LLD_DRIVER_ARCHIVE="liblldELF.a"
        ;;
    linux-aarch64)
        OS_KIND="linux"
        ARCH="aarch64"
        LLVM_HOST_FAMILY="AArch64"
        MUSL_TRIPLE="aarch64-unknown-linux-musl"
        LLD_DRIVER_ARCHIVE="liblldELF.a"
        ;;
    macos-arm64)
        OS_KIND="macos"
        ARCH="arm64"
        LLVM_HOST_FAMILY="AArch64"
        MUSL_TRIPLE=""
        LLD_DRIVER_ARCHIVE="liblldMachO.a"
        ;;
    *)
        usage
        echo "error: unsupported POSIX target '${TARGET:-<missing>}'" >&2
        exit 2
        ;;
esac

if [[ ! -f "$VERSIONS_FILE" ]]; then
    echo "error: missing version contract: $VERSIONS_FILE" >&2
    exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
    echo "error: python3 is required to read toolchain.versions.json" >&2
    exit 1
fi

json_value() {
    python3 - "$VERSIONS_FILE" "$1" <<'PY'
import json
import re
import sys
from urllib.parse import urlsplit

filename, key = sys.argv[1:]
with open(filename, encoding="utf-8") as contract:
    value = json.load(contract).get(key)

if key.endswith("_url"):
    host_label = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
    try:
        url = urlsplit(value) if isinstance(value, str) else None
        valid_url = (
            url and url.scheme == "https" and url.path not in ("", "/")
            and re.fullmatch(rf"{host_label}(?:\.{host_label})*", url.hostname or "")
            and url.username is None and not url.netloc.endswith(":")
            and (url.port is None or url.port > 0)
            and not re.search(r"[#\\\s\x00-\x1f\x7f]|%(?![0-9a-fA-F]{2})", value)
        )
    except ValueError:
        valid_url = False
    if not valid_url:
        sys.exit(f"error: {key} must be an HTTPS archive URL in {filename}")
elif key.endswith("_sha256"):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
        sys.exit(f"error: {key} must be a 64-digit hexadecimal SHA-256 digest in {filename}")
elif value is None:
    sys.exit(f"error: missing {key} in {filename}")

if isinstance(value, bool):
    print("true" if value else "false")
elif isinstance(value, (dict, list)):
    print(json.dumps(value, separators=(",", ":")))
else:
    print(value)
PY
}

SDK_SCHEMA_VERSION="$(json_value sdk_schema_version)"
LLVM_VERSION="$(json_value llvm_version)"
LLVM_SRC_URL="$(json_value llvm_src_url)"
LLVM_SRC_SHA256="$(json_value llvm_src_sha256)"
MUSL_VERSION="$(json_value musl_version)"
MUSL_URL="$(json_value musl_url)"
MUSL_FALLBACK_URL="$(json_value musl_fallback_url)"
MUSL_SHA256="$(json_value musl_sha256)"
AWS_LC_VERSION="$(json_value aws_lc_version)"
AWS_LC_URL="$(json_value aws_lc_url)"
AWS_LC_SHA256="$(json_value aws_lc_sha256)"
ZLIB_VERSION="$(json_value zlib_version)"
ZLIB_URL="$(json_value zlib_url)"
ZLIB_SHA256="$(json_value zlib_sha256)"
ZSTD_VERSION="$(json_value zstd_version)"
ZSTD_URL="$(json_value zstd_url)"
ZSTD_SHA256="$(json_value zstd_sha256)"
MACOS_DEPLOYMENT_TARGET="$(json_value macos_deployment_target)"

if [[ -z "$SDK_DIR" ]]; then
    SDK_DIR="${RUNNER_TEMP:-/tmp}/kova-toolchain-sdk-${TARGET}"
fi
SDK_DIR="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$SDK_DIR")"
MUSL_DIR="$SDK_DIR/sysroot"
LLVM_TARGETS="${LLVM_HOST_FAMILY};WebAssembly"

REQUIRED_ARCHIVES=(
    "lib/cmake/llvm/LLVMConfig.cmake"
    "lib/cmake/lld/LLDConfig.cmake"
    "lib/libLLVMCore.a"
    "lib/libLLVM${LLVM_HOST_FAMILY}CodeGen.a"
    "lib/libLLVMWebAssemblyCodeGen.a"
    "lib/${LLD_DRIVER_ARCHIVE}"
    "lib/liblldCommon.a"
    "lib/liblldWasm.a"
    "lib/libc++.a"
    "lib/libc++abi.a"
    "lib/libz.a"
    "lib/libzstd.a"
    "lib/libssl.a"
    "lib/libcrypto.a"
    "include/openssl/base.h"
    "include/openssl/service_indicator.h"
    "include/openssl/sha.h"
    "include/openssl/ssl.h"
    "share/licenses/AWS-LC.txt"
)
if [[ "$OS_KIND" == "linux" ]]; then
    REQUIRED_ARCHIVES+=(
        "lib/libunwind.a"
        "sysroot/lib/crt1.o"
        "sysroot/lib/libc.a"
    )
fi

if [[ "$PRINT_PLAN" -eq 1 ]]; then
    python3 - "$TARGET" "$OS_KIND" "$ARCH" "$LLVM_VERSION" "$LLVM_TARGETS" \
        "$MUSL_TRIPLE" "$SDK_DIR" "$MUSL_DIR" "$MUSL_VERSION" \
        "$MACOS_DEPLOYMENT_TARGET" "$AWS_LC_VERSION" "${REQUIRED_ARCHIVES[@]}" <<'PY'
import json
import sys

(
    target, os_kind, arch, llvm_version, llvm_targets, musl_triple, sdk_dir,
    musl_dir, musl_version, macos_target, aws_lc_version, *required,
) = sys.argv[1:]
plan = {
    "target": target,
    "os": os_kind,
    "arch": arch,
    "llvm_version": llvm_version,
    "aws_lc_version": aws_lc_version,
    "llvm_targets_to_build": llvm_targets,
    "musl_version": musl_version,
    "musl_triple": musl_triple or None,
    "macos_deployment_target": macos_target if os_kind == "macos" else None,
    "sdk_dir": sdk_dir,
    "musl_sysroot": musl_dir if os_kind == "linux" else None,
    "sysroot_relative_path": "sysroot" if os_kind == "linux" else None,
    "static_flags": ["-static", "-Wl,-z,stack-size=8388608"] if os_kind == "linux" else ["-mmacosx-version-min=13.0"],
    "shared_libs_allowed": False,
    "required_artifacts": required,
    "sanitize_command": [
        "python3", "scripts/relocate_and_pack.py", "sanitize",
        "--sdk-dir", sdk_dir, "--producer-prefix", sdk_dir,
    ],
}
print(json.dumps(plan, indent=2, sort_keys=True))
PY
    exit 0
fi

verify_sdk() {
    local item
    for item in "${REQUIRED_ARCHIVES[@]}"; do
        if [[ ! -f "$SDK_DIR/$item" ]]; then
            echo "error: static SDK at $SDK_DIR is missing $item" >&2
            return 1
        fi
    done
    if ! grep -Fxq '#define OPENSSL_IS_AWSLC' "$SDK_DIR/include/openssl/base.h" ||
        ! grep -Fxq "#define AWSLC_VERSION_NUMBER_STRING \"$AWS_LC_VERSION\"" "$SDK_DIR/include/openssl/base.h"; then
        echo "error: SDK headers are missing pinned AWS-LC $AWS_LC_VERSION" >&2
        return 1
    fi
    local stray_shared
    stray_shared="$(find "$SDK_DIR" \( -name '*.so' -o -name '*.so.*' -o -name '*.dylib' \) -print -quit 2>/dev/null || true)"
    if [[ -n "$stray_shared" ]]; then
        echo "error: static SDK contains forbidden shared library: $stray_shared" >&2
        return 1
    fi
    if [[ "$OS_KIND" == "linux" ]]; then
        local artifact
        for artifact in sysroot/lib/crt1.o sysroot/lib/crti.o sysroot/lib/crtn.o \
            sysroot/lib/libc.a sysroot/lib/libcompiler_rt.a sysroot/lib/libz.a \
            include/zlib.h include/zconf.h; do
            if [[ ! -f "$SDK_DIR/$artifact" ]]; then
                echo "error: Linux SDK sysroot is missing $artifact" >&2
                return 1
            fi
        done
        local stray_musl_so
        stray_musl_so="$(find "$SDK_DIR/sysroot/lib" \( -name '*.so' -o -name '*.so.*' \) -print -quit 2>/dev/null || true)"
        if [[ -n "$stray_musl_so" ]]; then
            echo "error: musl sysroot contains forbidden shared library: $stray_musl_so" >&2
            return 1
        fi
    fi
}

export_sdk_environment() {
    if [[ -n "${GITHUB_ENV:-}" ]]; then
        {
            printf 'LLVM_ROOT=%s\n' "$SDK_DIR"
            printf 'KOVA_STATIC_TOOLCHAIN=ON\n'
            if [[ "$OS_KIND" == "linux" ]]; then
                printf 'KOVA_MUSL_SYSROOT=%s\n' "$MUSL_DIR"
            else
                printf 'MACOSX_DEPLOYMENT_TARGET=%s\n' "$MACOS_DEPLOYMENT_TARGET"
            fi
        } >> "$GITHUB_ENV"
    fi
    if [[ -n "${GITHUB_PATH:-}" && -d "$SDK_DIR/bin" ]]; then
        printf '%s/bin\n' "$SDK_DIR" >> "$GITHUB_PATH"
    fi
}

if [[ "$VERIFY_ONLY" -eq 1 ]]; then
    verify_sdk
    echo "Verified static SDK at $SDK_DIR"
    exit 0
fi

if [[ "$OS_KIND" == "linux" && "$(uname -s)" != "Linux" ]]; then
    echo "error: $TARGET must be built on Linux" >&2
    exit 1
fi
if [[ "$OS_KIND" == "macos" && "$(uname -s)" != "Darwin" ]]; then
    echo "error: $TARGET must be built on macOS" >&2
    exit 1
fi

resolve_compiler() {
    local compiler
    compiler="$(command -v "$1" || command -v "$2")" || {
        echo "error: neither $1 nor $2 was found" >&2
        return 1
    }
    printf '%s/%s\n' "$(cd -- "$(dirname -- "$compiler")" && pwd)" "$(basename -- "$compiler")"
}

HOST_CC="$(resolve_compiler "${CC:-clang-23}" clang)"
HOST_CXX="$(resolve_compiler "${CXX:-clang++-23}" clang++)"
HOST_AR="$(command -v llvm-ar-23 || command -v llvm-ar || command -v ar)"
HOST_RANLIB="$(command -v llvm-ranlib-23 || command -v llvm-ranlib || command -v ranlib)"
JOBS="$(getconf _NPROCESSORS_ONLN 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)"

LLVM_CXX_EXTRA_FLAGS=""
if [[ "$OS_KIND" == "macos" ]] &&
    "$HOST_CXX" -x c++ -fno-typed-cxx-new-delete -c /dev/null -o /dev/null >/dev/null 2>&1; then
    LLVM_CXX_EXTRA_FLAGS="-fno-typed-cxx-new-delete"
fi

verify_sha256() {
    python3 - "$1" "$2" <<'PY'
import hashlib
import sys

filename, expected = sys.argv[1:]
digest = hashlib.sha256()
with open(filename, "rb") as archive:
    for block in iter(lambda: archive.read(1024 * 1024), b""):
        digest.update(block)
actual = digest.hexdigest()
if actual != expected.lower():
    sys.exit(f"error: SHA-256 mismatch for {filename}: expected {expected}, got {actual}")
PY
}

fetch_verified_tarball() {
    local destination="$1" expected_sha256="$2" url
    shift 2
    for url in "$@"; do
        if curl --disable --fail --silent --show-error --location --retry 3 \
            --proto '=https' --proto-redir '=https' \
            --connect-timeout 30 --max-time 900 --output "$destination" -- "$url"; then
            if ! verify_sha256 "$destination" "$expected_sha256"; then
                rm -f -- "$destination"
                exit 1
            fi
            return 0
        fi
        rm -f -- "$destination"
    done
    echo "error: failed to download source archive ${destination##*/}" >&2
    exit 1
}

aws_lc_stamp() {
    python3 - "$1" "$SDK_DIR" "$AWS_LC_VERSION" "$AWS_LC_URL" "$AWS_LC_SHA256" <<'PY'
import json
import sys
from pathlib import Path

action, sdk_dir, version, url, sha256 = sys.argv[1:]
stamp = Path(sdk_dir) / ".aws-lc-source.json"
pin = {"aws_lc_version": version, "aws_lc_url": url, "aws_lc_sha256": sha256}
if action == "check":
    try:
        cached_pin = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sys.exit(1)
    sys.exit(cached_pin != pin)

temporary = stamp.with_suffix(".tmp")
temporary.write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
temporary.replace(stamp)
PY
}

source_pins_stamp() {
    local pins=(
        "sdk_schema_version=$SDK_SCHEMA_VERSION"
        "os=$OS_KIND"
        "target=$TARGET"
        "zlib_version=$ZLIB_VERSION"
        "zlib_sha256=$ZLIB_SHA256"
        "zstd_version=$ZSTD_VERSION"
        "zstd_sha256=$ZSTD_SHA256"
        "llvm_version=$LLVM_VERSION"
        "llvm_src_sha256=$LLVM_SRC_SHA256"
        "aws_lc_version=$AWS_LC_VERSION"
        "aws_lc_sha256=$AWS_LC_SHA256"
    )
    if [[ "$OS_KIND" == "linux" ]]; then
        pins+=("musl_version=$MUSL_VERSION" "musl_sha256=$MUSL_SHA256")
    else
        pins+=("macos_deployment_target=$MACOS_DEPLOYMENT_TARGET")
    fi

    python3 - "$1" "$SDK_DIR" "${pins[@]}" <<'PY'
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

action, sdk_dir, *fields = sys.argv[1:]
stamp = Path(sdk_dir) / ".source-pins.json"
pins = dict(field.split("=", 1) for field in fields)
pins["stamp_version"] = 1
if action == "check":
    try:
        cached_pins = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sys.exit(1)
    sys.exit(cached_pins != pins)

with TemporaryDirectory(dir=stamp.parent) as temp_dir:
    temporary = Path(temp_dir) / stamp.name
    temporary.write_text(json.dumps(pins, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(stamp)
PY
}

if [[ -f "$SDK_DIR/lib/cmake/llvm/LLVMConfig.cmake" ]] &&
    source_pins_stamp check && aws_lc_stamp check && verify_sdk 2>/dev/null; then
    echo "Restored verified static SDK from $SDK_DIR"
    python3 "$SCRIPT_DIR/relocate_and_pack.py" sanitize \
        --sdk-dir "$SDK_DIR" --producer-prefix "$SDK_DIR" >/dev/null
    export_sdk_environment
    exit 0
fi

rm -rf -- "$SDK_DIR"
mkdir -p "$SDK_DIR/lib" "$SDK_DIR/include" "$SDK_DIR/share/licenses"
WORK="$(mktemp -d "${RUNNER_TEMP:-/tmp}/kova-static-llvm-build.XXXXXXXX")"
trap 'rm -rf -- "$WORK"' EXIT
WORK="$(cd -- "$WORK" && pwd -P)"

if [[ "$OS_KIND" == "linux" ]]; then
    mkdir -p "$MUSL_DIR"
    echo "[1/6] Building static musl ${MUSL_VERSION} sysroot at ${MUSL_DIR}..."
    fetch_verified_tarball "$WORK/musl.tar.gz" "$MUSL_SHA256" "$MUSL_URL" "$MUSL_FALLBACK_URL"
    mkdir -p "$WORK/musl-src"
    tar -xzf "$WORK/musl.tar.gz" -C "$WORK/musl-src" --strip-components=1
    cp -f "$WORK/musl-src/COPYRIGHT" "$SDK_DIR/share/licenses/musl.txt"
    (
        cd "$WORK/musl-src"
        CC="$HOST_CC --target=${MUSL_TRIPLE}" AR="$HOST_AR" RANLIB="$HOST_RANLIB" \
            CFLAGS="-O2 -fPIC" \
            ./configure --target="${MUSL_TRIPLE}" --prefix="$MUSL_DIR" --disable-shared
        make -j"$JOBS"
        make install
    )
    for uapi in /usr/include/linux /usr/include/asm-generic; do
        [[ -d "$uapi" ]] && cp -rfL "$uapi" "$MUSL_DIR/include/"
    done
    if [[ -d "/usr/include/${ARCH}-linux-gnu/asm" ]]; then
        cp -rfL "/usr/include/${ARCH}-linux-gnu/asm" "$MUSL_DIR/include/"
    elif [[ -d "/usr/include/asm" ]]; then
        cp -rfL "/usr/include/asm" "$MUSL_DIR/include/"
    fi

    DEP_LINK_FLAGS="-fuse-ld=lld --rtlib=compiler-rt --unwindlib=none -static"
    DEP_CFLAGS="--target=${MUSL_TRIPLE} --sysroot=${MUSL_DIR} -O3 -fPIC"
    DEP_CXXFLAGS="$DEP_CFLAGS"

    AWS_LC_PLATFORM_ARGS=(
        "-DCMAKE_C_COMPILER_TARGET=$MUSL_TRIPLE"
        "-DCMAKE_CXX_COMPILER_TARGET=$MUSL_TRIPLE"
        "-DCMAKE_ASM_COMPILER_TARGET=$MUSL_TRIPLE"
        "-DCMAKE_SYSROOT=$MUSL_DIR"
        "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY"
    )
else
    export MACOSX_DEPLOYMENT_TARGET="$MACOS_DEPLOYMENT_TARGET"
    MACOS_SYSROOT="$(xcrun --show-sdk-path)"
    DEP_CFLAGS="-arch arm64 -mmacosx-version-min=${MACOS_DEPLOYMENT_TARGET} -isysroot ${MACOS_SYSROOT} -O3 -fPIC"
    DEP_LINK_FLAGS=""
    DEP_CXXFLAGS="$DEP_CFLAGS"
    AWS_LC_PLATFORM_ARGS=(
        "-DCMAKE_OSX_ARCHITECTURES=arm64"
        "-DCMAKE_OSX_DEPLOYMENT_TARGET=$MACOS_DEPLOYMENT_TARGET"
        "-DCMAKE_OSX_SYSROOT=$MACOS_SYSROOT"
    )
fi

echo "[2/6] Building static zlib ${ZLIB_VERSION} and zstd ${ZSTD_VERSION}..."
fetch_verified_tarball "$WORK/zlib.tar.gz" "$ZLIB_SHA256" "$ZLIB_URL"
mkdir -p "$WORK/zlib-src"
tar -xzf "$WORK/zlib.tar.gz" -C "$WORK/zlib-src" --strip-components=1
cp -f "$WORK/zlib-src/LICENSE" "$SDK_DIR/share/licenses/Zlib.txt"
(
    cd "$WORK/zlib-src"
    CC="$HOST_CC" AR="$HOST_AR" RANLIB="$HOST_RANLIB" CFLAGS="$DEP_CFLAGS" \
        LDFLAGS="$DEP_LINK_FLAGS" ./configure --static --prefix="$SDK_DIR"
    make -j"$JOBS" libz.a
    make install
)
if [[ "$OS_KIND" == "linux" ]]; then
    cp -f "$SDK_DIR/lib/libz.a" "$MUSL_DIR/lib/"
    cp -f "$SDK_DIR/include/zlib.h" "$SDK_DIR/include/zconf.h" "$MUSL_DIR/include/"
fi

fetch_verified_tarball "$WORK/zstd.tar.gz" "$ZSTD_SHA256" "$ZSTD_URL"
mkdir -p "$WORK/zstd-src"
tar -xzf "$WORK/zstd.tar.gz" -C "$WORK/zstd-src" --strip-components=1
cp -f "$WORK/zstd-src/LICENSE" "$SDK_DIR/share/licenses/Zstd.txt"
cmake -S "$WORK/zstd-src/build/cmake" -B "$WORK/zstd-build" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER="$HOST_CC" \
    -DCMAKE_CXX_COMPILER="$HOST_CXX" \
    -DCMAKE_C_FLAGS="$DEP_CFLAGS" \
    -DCMAKE_CXX_FLAGS="$DEP_CXXFLAGS" \
    -DCMAKE_EXE_LINKER_FLAGS="$DEP_LINK_FLAGS" \
    -DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY \
    -DCMAKE_AR="$HOST_AR" \
    -DCMAKE_RANLIB="$HOST_RANLIB" \
    -DCMAKE_INSTALL_PREFIX="$SDK_DIR" \
    -DZSTD_BUILD_STATIC=ON \
    -DZSTD_BUILD_SHARED=OFF \
    -DZSTD_BUILD_PROGRAMS=OFF \
    -DZSTD_BUILD_TESTS=OFF
cmake --build "$WORK/zstd-build" -j "$JOBS"
cmake --install "$WORK/zstd-build"

echo "[3/6] Downloading llvm-project ${LLVM_VERSION} source..."
mkdir -p "$WORK/llvm-src"
fetch_verified_tarball "$WORK/llvm.tar.xz" "$LLVM_SRC_SHA256" "$LLVM_SRC_URL"
tar -xJf "$WORK/llvm.tar.xz" -C "$WORK/llvm-src" --strip-components=1
cp -f "$WORK/llvm-src/llvm/LICENSE.TXT" "$SDK_DIR/share/licenses/LLVM.txt"

if [[ "$OS_KIND" == "linux" ]]; then
    echo "[4/6] Building static compiler-rt builtins + libunwind + libc++abi + libc++..."
    cmake -S "$WORK/llvm-src/compiler-rt/lib/builtins" -B "$WORK/builtins-build" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_SYSTEM_NAME=Linux \
        -DCMAKE_C_COMPILER="$HOST_CC" \
        -DCMAKE_ASM_COMPILER="$HOST_CC" \
        -DCMAKE_C_COMPILER_TARGET="$MUSL_TRIPLE" \
        -DCMAKE_ASM_COMPILER_TARGET="$MUSL_TRIPLE" \
        -DCMAKE_SYSROOT="$MUSL_DIR" \
        -DCMAKE_C_COMPILER_WORKS=ON \
        -DCMAKE_ASM_COMPILER_WORKS=ON \
        -DCMAKE_AR="$HOST_AR" \
        -DCMAKE_RANLIB="$HOST_RANLIB" \
        -DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON \
        -DCOMPILER_RT_BAREMETAL_BUILD=OFF \
        -DCMAKE_INSTALL_PREFIX="$MUSL_DIR"
    cmake --build "$WORK/builtins-build" -j "$JOBS"
    cmake --install "$WORK/builtins-build"
    builtins="$(find "$MUSL_DIR" -type f -name 'libclang_rt.builtins*.a' -print -quit)"
    test -n "$builtins"
    cp -f "$builtins" "$SDK_DIR/lib/"
    cp -f "$builtins" "$MUSL_DIR/lib/libcompiler_rt.a"

    RT_COMMON_FLAGS="--target=${MUSL_TRIPLE} --sysroot=${MUSL_DIR} -O2 -fPIC"
    cmake -S "$WORK/llvm-src/runtimes" -B "$WORK/cxx-build" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_SYSTEM_NAME=Linux \
        -DCMAKE_C_COMPILER="$HOST_CC" \
        -DCMAKE_CXX_COMPILER="$HOST_CXX" \
        -DCMAKE_C_COMPILER_TARGET="$MUSL_TRIPLE" \
        -DCMAKE_CXX_COMPILER_TARGET="$MUSL_TRIPLE" \
        -DCMAKE_SYSROOT="$MUSL_DIR" \
        -DCMAKE_C_COMPILER_WORKS=ON \
        -DCMAKE_CXX_COMPILER_WORKS=ON \
        -DCMAKE_C_FLAGS="$RT_COMMON_FLAGS" \
        -DCMAKE_CXX_FLAGS="$RT_COMMON_FLAGS" \
        -DCMAKE_EXE_LINKER_FLAGS="$DEP_LINK_FLAGS -nostdlib++" \
        -DCMAKE_AR="$HOST_AR" \
        -DCMAKE_RANLIB="$HOST_RANLIB" \
        -DCMAKE_INSTALL_PREFIX="$SDK_DIR" \
        -DLLVM_ENABLE_RUNTIMES="libunwind;libcxxabi;libcxx" \
        -DLLVM_INCLUDE_TESTS=OFF \
        -DLIBUNWIND_ENABLE_SHARED=OFF \
        -DLIBUNWIND_ENABLE_STATIC=ON \
        -DLIBUNWIND_USE_COMPILER_RT=ON \
        -DLIBCXXABI_ENABLE_SHARED=OFF \
        -DLIBCXXABI_ENABLE_STATIC=ON \
        -DLIBCXXABI_USE_LLVM_UNWINDER=ON \
        -DLIBCXXABI_USE_COMPILER_RT=ON \
        -DLIBCXX_ENABLE_SHARED=OFF \
        -DLIBCXX_ENABLE_STATIC=ON \
        -DLIBCXX_ENABLE_STATIC_ABI_LIBRARY=ON \
        -DLIBCXX_HAS_MUSL_LIBC=ON \
        -DLIBCXX_USE_COMPILER_RT=ON
    cmake --build "$WORK/cxx-build" -j "$JOBS"
    cmake --install "$WORK/cxx-build"
    cp -rf "$SDK_DIR/include/c++" "$MUSL_DIR/include/"
    cp -f "$SDK_DIR"/lib/libc++*.a "$SDK_DIR"/lib/libunwind.a "$MUSL_DIR/lib/"

    LLVM_PLATFORM_ARGS=(
        "-DCMAKE_SYSTEM_NAME=Linux"
        "-DCMAKE_C_COMPILER_TARGET=${MUSL_TRIPLE}"
        "-DCMAKE_CXX_COMPILER_TARGET=${MUSL_TRIPLE}"
        "-DCMAKE_SYSROOT=${MUSL_DIR}"
        "-DCMAKE_C_FLAGS=${DEP_CFLAGS}"
        "-DCMAKE_CXX_FLAGS=${DEP_CXXFLAGS} -nostdinc++ -nostdlib++ -isystem ${SDK_DIR}/include/c++/v1 -D_LIBCPP_HAS_MUSL_LIBC=1"
        "-DCMAKE_EXE_LINKER_FLAGS=${DEP_LINK_FLAGS}"
        "-DCMAKE_CXX_STANDARD_LIBRARIES=-Wl,--start-group ${SDK_DIR}/lib/libc++.a ${SDK_DIR}/lib/libc++abi.a ${SDK_DIR}/lib/libunwind.a -Wl,--end-group"
    )
else
    echo "[4/6] Building static libc++abi + libc++ for macOS ${MACOS_DEPLOYMENT_TARGET} arm64..."
    cmake -S "$WORK/llvm-src/runtimes" -B "$WORK/cxx-build" -G Ninja \
        -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_OSX_ARCHITECTURES=arm64 \
        -DCMAKE_OSX_DEPLOYMENT_TARGET="$MACOS_DEPLOYMENT_TARGET" \
        -DCMAKE_OSX_SYSROOT="$MACOS_SYSROOT" \
        -DCMAKE_C_COMPILER="$HOST_CC" \
        -DCMAKE_CXX_COMPILER="$HOST_CXX" \
        -DCMAKE_INSTALL_PREFIX="$SDK_DIR" \
        -DLLVM_ENABLE_RUNTIMES="libcxxabi;libcxx" \
        -DLLVM_INCLUDE_TESTS=OFF \
        -DLIBCXXABI_USE_LLVM_UNWINDER=OFF \
        -DLIBCXXABI_ENABLE_SHARED=OFF \
        -DLIBCXXABI_ENABLE_STATIC=ON \
        -DLIBCXX_ENABLE_SHARED=OFF \
        -DLIBCXX_ENABLE_STATIC=ON \
        -DLIBCXX_ENABLE_STATIC_ABI_LIBRARY=ON
    cmake --build "$WORK/cxx-build" -j "$JOBS"
    cmake --install "$WORK/cxx-build"

    LLVM_PLATFORM_ARGS=(
        "-DCMAKE_OSX_ARCHITECTURES=arm64"
        "-DCMAKE_OSX_DEPLOYMENT_TARGET=${MACOS_DEPLOYMENT_TARGET}"
        "-DCMAKE_OSX_SYSROOT=${MACOS_SYSROOT}"
        "-DCMAKE_C_FLAGS=${DEP_CFLAGS}"
        "-DCMAKE_CXX_FLAGS=${DEP_CXXFLAGS} -nostdinc++ -nostdlib++ -isystem ${SDK_DIR}/include/c++/v1 ${LLVM_CXX_EXTRA_FLAGS}"
        "-DCMAKE_CXX_STANDARD_LIBRARIES=${SDK_DIR}/lib/libc++.a ${SDK_DIR}/lib/libc++abi.a"
    )
fi

echo "[5/6] Building static AWS-LC ${AWS_LC_VERSION}..."
# AWS-LC builds libssl in C++. Use the SDK libc++ headers, including on musl.
AWS_LC_SOURCE_MAP="-ffile-prefix-map=\"$WORK\"=."
AWS_LC_CXX_FLAGS="$AWS_LC_SOURCE_MAP -nostdinc++ -isystem \"$SDK_DIR/include/c++/v1\""
AWS_LC_CXX_FLAGS+=" -ffile-prefix-map=\"$SDK_DIR\"=. ${MUSL_TRIPLE:+-D_LIBCPP_HAS_MUSL_LIBC=1}"
fetch_verified_tarball "$WORK/aws-lc.tar.gz" "$AWS_LC_SHA256" "$AWS_LC_URL"
mkdir -p "$WORK/aws-lc-src"
tar -xzf "$WORK/aws-lc.tar.gz" -C "$WORK/aws-lc-src" --strip-components=1
cmake -S "$WORK/aws-lc-src" -B "$WORK/aws-lc-build" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER="$HOST_CC" \
    -DCMAKE_CXX_COMPILER="$HOST_CXX" \
    -DCMAKE_ASM_COMPILER="$HOST_CC" \
    -DCMAKE_AR="$HOST_AR" \
    -DCMAKE_RANLIB="$HOST_RANLIB" \
    -DCMAKE_C_FLAGS="$AWS_LC_SOURCE_MAP" \
    -DCMAKE_CXX_FLAGS="$AWS_LC_CXX_FLAGS" \
    "${AWS_LC_PLATFORM_ARGS[@]}" \
    -DCMAKE_INSTALL_PREFIX="$SDK_DIR" \
    -DCMAKE_INSTALL_LIBDIR=lib \
    -DCMAKE_POSITION_INDEPENDENT_CODE=ON \
    -DBUILD_SHARED_LIBS=OFF \
    -DBUILD_TESTING=OFF \
    -DBUILD_TOOL=OFF \
    -DDISABLE_GO=ON \
    -DDISABLE_PERL=ON \
    -DOPENSSL_NO_ASM=OFF
cmake --build "$WORK/aws-lc-build" -j "$JOBS"
cmake --install "$WORK/aws-lc-build"
cp -f "$WORK/aws-lc-src/LICENSE" "$SDK_DIR/share/licenses/AWS-LC.txt"

echo "[6/6] Building pruned static LLVM ${LLVM_VERSION} + LLD (${LLVM_TARGETS})..."
cmake -S "$WORK/llvm-src/llvm" -B "$WORK/llvm-build" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_C_COMPILER="$HOST_CC" \
    -DCMAKE_CXX_COMPILER="$HOST_CXX" \
    -DCMAKE_AR="$HOST_AR" \
    -DCMAKE_RANLIB="$HOST_RANLIB" \
    -DCMAKE_INSTALL_PREFIX="$SDK_DIR" \
    -DCMAKE_PREFIX_PATH="$SDK_DIR" \
    -DCMAKE_SKIP_RPATH=ON \
    "${LLVM_PLATFORM_ARGS[@]}" \
    -DLLVM_ENABLE_PROJECTS="lld" \
    -DLLVM_TARGETS_TO_BUILD="$LLVM_TARGETS" \
    -DBUILD_SHARED_LIBS=OFF \
    -DLLVM_BUILD_LLVM_DYLIB=OFF \
    -DLLVM_LINK_LLVM_DYLIB=OFF \
    -DLLVM_BUILD_LLVM_C_DYLIB=OFF \
    -DLLVM_TOOL_LTO_BUILD=OFF \
    -DLLVM_TOOL_REMARKS_SHLIB_BUILD=OFF \
    -DLLVM_BUILD_TOOLS=OFF \
    -DLLVM_BUILD_UTILS=OFF \
    -DLLVM_INCLUDE_TOOLS=ON \
    -DLLVM_INCLUDE_UTILS=OFF \
    -DLLVM_INCLUDE_TESTS=OFF \
    -DLLVM_INCLUDE_BENCHMARKS=OFF \
    -DLLVM_INCLUDE_EXAMPLES=OFF \
    -DLLVM_INCLUDE_DOCS=OFF \
    -DLLVM_ENABLE_BINDINGS=OFF \
    -DLLVM_ENABLE_BACKTRACES=OFF \
    -DLLVM_ENABLE_TERMINFO=OFF \
    -DLLVM_ENABLE_LIBXML2=OFF \
    -DLLVM_ENABLE_LIBEDIT=OFF \
    -DLLVM_ENABLE_ZLIB=FORCE_ON \
    -DZLIB_ROOT="$SDK_DIR" \
    -DZLIB_USE_STATIC_LIBS=ON \
    -DZLIB_LIBRARY="$SDK_DIR/lib/libz.a" \
    -DZLIB_INCLUDE_DIR="$SDK_DIR/include" \
    -DLLVM_ENABLE_ZSTD=FORCE_ON \
    -DLLVM_USE_STATIC_ZSTD=TRUE \
    -Dzstd_LIBRARY="$SDK_DIR/lib/libzstd.a" \
    -Dzstd_INCLUDE_DIR="$SDK_DIR/include"
cmake --build "$WORK/llvm-build" -j "$JOBS" --target install

echo "Sanitizing producer paths in CMake and pkg-config metadata..."
python3 "$SCRIPT_DIR/relocate_and_pack.py" sanitize \
    --sdk-dir "$SDK_DIR" --producer-prefix "$SDK_DIR" --extra-prefix "$WORK"

verify_sdk
aws_lc_stamp write
source_pins_stamp write
export_sdk_environment
echo "Built and verified static LLVM ${LLVM_VERSION} + LLD SDK at $SDK_DIR"
