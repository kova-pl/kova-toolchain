# Kova Toolchain

Immutable, relocatable static LLVM SDKs for [`kova-pl/kova`](https://github.com/kova-pl/kova).

This repository builds and verifies four target SDKs: `linux-x86_64`, `linux-aarch64`, `macos-arm64`, and `windows-x86_64`. It does not contain `native/llvm_bridge/llvm_bridge.cpp`; that remains in Kova.

Each POSIX SDK is one directory and one `.tar.zst`: the Linux musl sysroot is nested at `sysroot/`, and OpenSSL, zlib, zstd, libc++, libc++abi, compiler-rt, LLVM, and LLD are installed under the same prefix. The Windows SDK nests vcpkg static packages at `vcpkg-installed/`.

## Contract

`toolchain.versions.json` pins:

- LLVM 23.1.6 and the Windows upstream archive SHA-256
- musl 1.2.5
- threaded OpenSSL 3.5.10 with its verified SHA-256
- zlib 1.3.1 and zstd 1.5.6
- macOS deployment target 13.0
- the four supported target names

The POSIX build targets are pruned to the host family plus WebAssembly. Linux builds use the static musl sysroot at `sysroot/`; macOS uses the platform SDK and deployment target 13.0. All LLVM/LLD libraries are static, and POSIX SDKs are rejected if any `.so`, `.so.*`, or `.dylib` is present.

Linux OpenSSL is configured with `threads no-shared no-module no-dso no-tests no-apps`; the link-only `-static` flag is deliberately kept out of `LDFLAGS` during Configure so OpenSSL preserves thread support, then the SDK verifies `OPENSSL_THREADS` in `include/openssl/configuration.h`.

## Build

```bash
# POSIX
bash scripts/build_posix_sdk.sh --target linux-x86_64 \
  --sdk-dir "$RUNNER_TEMP/producer-sdk-linux-x86_64"

# Windows (PowerShell 7.4+)
./scripts/build_windows_sdk.ps1 -SdkDir "$env:RUNNER_TEMP/producer-sdk-windows-x86_64"
```

Both builders read `toolchain.versions.json` and support plan/verification-only modes:

```bash
bash scripts/build_posix_sdk.sh --target macos-arm64 --print-plan
pwsh ./scripts/build_windows_sdk.ps1 -PrintPlan
bash scripts/build_posix_sdk.sh --target linux-aarch64 --sdk-dir /path/to/sdk --verify-only
pwsh ./scripts/build_windows_sdk.ps1 -SdkDir C:\path\to\sdk -VerifyOnly
```

## Pack

Sanitize before packing. The sanitizer rewrites absolute producer prefixes in `lib/cmake/**/*.cmake` and `lib/pkgconfig/*.pc`, and fails closed if a producer path remains in text metadata.

```bash
python3 scripts/relocate_and_pack.py sanitize \
  --sdk-dir "$RUNNER_TEMP/producer-sdk-linux-x86_64" \
  --producer-prefix "$RUNNER_TEMP/producer-sdk-linux-x86_64"

python3 scripts/relocate_and_pack.py pack --target linux-x86_64 \
  --sdk-dir "$RUNNER_TEMP/producer-sdk-linux-x86_64" --version-file toolchain.versions.json \
  --tag llvm-23.1.6-sdk-v1 --output-dir dist
```

The pack command writes `sdk-metadata.json` into the SDK, creates a deterministic sorted-member `kova-toolchain-<tag>-<target>.tar.zst`, and emits `<archive>.sha256` plus `<target>.manifest.json`.

```bash
python3 scripts/relocate_and_pack.py merge-manifests \
  --input-dir dist --tag llvm-23.1.6-sdk-v1 --output-dir release
```

`merge-manifests` requires all four target manifests and writes `manifest.json` plus a sorted `SHA256SUMS` verifiable with `sha256sum -c`.

## Relocation proof

The producer prefix must be deleted before verification. The verifier extracts into a consumer path containing spaces, audits leaked producer paths and shared libraries, checks Linux sysroot/OpenSSL static artifacts, validates macOS dynamic links, and builds and runs the real CMake consumer in `tests/relocation_smoke/`.

```bash
rm -rf "$RUNNER_TEMP/producer-sdk-linux-x86_64"
python3 scripts/verify_relocation.py \
  --archive dist/kova-toolchain-llvm-23.1.6-sdk-v1-linux-x86_64.tar.zst \
  --target linux-x86_64 \
  --producer-prefix "$RUNNER_TEMP/producer-sdk-linux-x86_64" \
  --work-dir "$RUNNER_TEMP/consumer"
```

Linux consumers require no `INTERP` and no `NEEDED` entries; macOS consumers may only link `/usr/lib/libSystem.B.dylib`; Windows consumers must not depend on a dynamic MSVC runtime. The smoke consumer links `LLVMCore`, `LLVMSupport`, `lldCommon`, the target LLD driver, `lldWasm`, and static zlib/zstd.

## CI and releases

- `ci.yml` runs on pull requests and pushes to `main`: contract tests, POSIX plan validation, shell syntax, YAML lint, and relocation fixture tests.
- `build-sdk.yml` runs for manual dispatch and tags matching `llvm-*`.
- The four build targets use `ubuntu-24.04`, `ubuntu-24.04-arm`, `macos-15`, and `windows-2022`.
- Each build packs into a producer prefix, deletes it, verifies the spaced consumer copy, and uploads per-target artifacts.
- The publish job merges all four manifests, verifies `SHA256SUMS`, and creates a GitHub Release when triggered by a tag or `publish=true`.

## Repository boundary

This repository does not build `native/llvm_bridge/llvm_bridge.cpp`. It only produces immutable, relocatable static LLVM + LLD and platform dependency SDKs. That bridge and its Kova-specific link behavior remain in `kova-pl/kova`.

## Governance & Licensing

Original Kova code and documentation are available under [Apache 2.0](./LICENSE-APACHE) or [MIT](./LICENSE-MIT) at your option (`Apache-2.0 OR MIT`). See [LICENSE](./LICENSE).
See the [governance](https://github.com/kova-pl/.github/blob/main/GOVERNANCE.md), [contribution guide](https://github.com/kova-pl/.github/blob/main/CONTRIBUTING.md), [AI policy](https://github.com/kova-pl/.github/blob/main/AI_POLICY.md), and [trademark and brand artwork policy](https://github.com/kova-pl/.github/blob/main/TRADEMARK.md).

Third-party toolchains retain their upstream licenses.
