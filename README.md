# Kova Toolchain

Immutable, relocatable static LLVM SDKs for [`kova-pl/kova`](https://github.com/kova-pl/kova).

This repository builds and verifies four target SDKs: `linux-x86_64`, `linux-aarch64`, `macos-arm64`, and `windows-x86_64`. It does not contain `native/llvm_bridge/llvm_bridge.cpp`; that remains in Kova.

Each POSIX SDK is one directory and one `.tar.zst`: the Linux musl sysroot is nested at `sysroot/`, and OpenSSL, zlib, zstd, libc++, libc++abi, compiler-rt, LLVM, and LLD are installed under the same prefix. The Windows SDK nests vcpkg static packages at `vcpkg-installed/`.

## Build

```bash
python3 scripts/relocate_and_pack.py pack --target linux-x86_64 \
  --sdk-dir "$RUNNER_TEMP/producer-sdk-linux-x86_64" --version-file toolchain.versions.json \
  --tag llvm-23.1.6-sdk-v1 --output-dir dist
```

`scripts/build_posix_sdk.sh --target <target> --sdk-dir <dir>` builds a producer SDK. `scripts/build_windows_sdk.ps1 -SdkDir <dir>` builds the Windows SDK. Both support plan/verification modes.

## Relocation proof

The producer prefix must be deleted before verification. `scripts/verify_relocation.py` extracts into a consumer path containing spaces, audits leaked producer paths and shared libraries, then builds and runs a real CMake consumer from `tests/relocation_smoke/`.

```bash
python3 scripts/verify_relocation.py --archive dist/kova-toolchain-llvm-23.1.6-sdk-v1-linux-x86_64.tar.zst \
  --target linux-x86_64 --producer-prefix "$RUNNER_TEMP/producer-sdk-linux-x86_64"
```

## Versions

`toolchain.versions.json` is the single source of truth for versions and digests. SDK metadata records the target, tag, versions, artifact list, static flags, and relative sysroot/vcpkg paths.

CI runs contract tests on pull requests and publishes release assets for tags matching `llvm-*` or a manual dispatch with `publish=true`.

## License

Apache-2.0 OR MIT. Third-party toolchains retain their upstream licenses.
