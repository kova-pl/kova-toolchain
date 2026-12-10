# Kova Toolchain

Immutable, relocatable static LLVM SDKs for [`kova-pl/kova`](https://github.com/kova-pl/kova).

This repository builds and verifies four target SDKs: `linux-x86_64`, `linux-aarch64`, `macos-arm64`, and `windows-x86_64`. It does not contain `native/llvm_bridge/llvm_bridge.cpp`; that remains in Kova.

Each POSIX SDK is one directory and one `.tar.zst`. The Linux musl sysroot is nested at `sysroot/`. AWS-LC, zlib, zstd, libc++, libc++abi, compiler-rt, LLVM, and LLD are installed under the same prefix. The Windows SDK installs AWS-LC under its main prefix and nests vcpkg static packages at `vcpkg-installed/`.

## Contract

`toolchain.versions.json` pins:

- LLVM 23.1.6 with its source URL and SHA-256, plus the Windows upstream archive SHA-256
- musl 1.2.5
- AWS-LC 5.16.0 with its tagged source URL and verified SHA-256
- zlib 1.3.1 and zstd 1.5.6
- macOS deployment target 13.0
- the four supported target names

The POSIX source pins include the upstream URLs and SHA-256 digests for musl, zlib, zstd, LLVM, and AWS-LC. The Debian musl fallback uses the same digest as the upstream musl archive.

The `macos-arm64` host-tools pin stays at LLVM 23.1.5 because LLVM 23.1.6 and 23.1.7 have no `macOS-ARM64` release archive. [LLVM 23.1.6 assets](https://github.com/llvm/llvm-project/releases/expanded_assets/llvmorg-23.1.6) and [LLVM 23.1.7 assets](https://github.com/llvm/llvm-project/releases/expanded_assets/llvmorg-23.1.7).

The POSIX build targets are pruned to the host family plus WebAssembly. Linux builds use the static musl sysroot at `sysroot/`. macOS uses the platform SDK and deployment target 13.0. All LLVM/LLD libraries are static. The packer rejects `.so`, `.so.*`, and `.dylib` files on POSIX and crypto DLLs on Windows.

All four SDKs ship threaded AWS-LC with OpenSSL-compatible headers under `include/openssl/` and its license at `share/licenses/AWS-LC.txt`. POSIX packages provide `lib/libssl.a` and `lib/libcrypto.a`. The Windows package uses the native MSVC names `lib/ssl.lib` and `lib/crypto.lib` and builds with the static CRT (`/MT`).

The builders use AWS-LC's pre-generated assembly and runtime CPU dispatch for x86-64 AES-NI, AVX2, and SHA-NI and for ARMv8 crypto instructions. Windows requires NASM. The CMake build disables shared libraries, tests, and tools and uses the sources bundled in the release to build without Go or Perl. [AWS-LC build documentation](https://github.com/aws/aws-lc/blob/v5.16.0/BUILDING.md)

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
  --require-aws-lc-stamp --tag llvm-23.1.6-sdk-v2 --output-dir dist
```

The pack command writes `sdk-metadata.json` into the SDK, creates a deterministic sorted-member `kova-toolchain-<tag>-<target>.tar.zst`, and emits `<archive>.sha256` plus `<target>.manifest.json`. SDK schema v2 records the AWS-LC version, source URL, and SHA-256 under `versions`.
The builders record the verified source pin in `.aws-lc-source.json`. Packing checks the stamp whenever it is present, and release builds require it with `--require-aws-lc-stamp`.

```bash
python3 scripts/relocate_and_pack.py merge-manifests \
  --input-dir dist --tag llvm-23.1.6-sdk-v2 --output-dir release
```

`merge-manifests` requires all four target manifests to agree on the release tag and version contract. It writes `manifest.json` plus a sorted `SHA256SUMS` verifiable with `sha256sum -c`.

## Relocation proof

The producer prefix must be deleted before verification. The verifier extracts into a consumer path containing spaces, checks for producer path leaks and shared libraries, verifies the AWS-LC version and archives on every target, and checks the Linux sysroot. It then builds, runs, and audits the CMake consumer in `tests/relocation_smoke/`.

```bash
rm -rf "$RUNNER_TEMP/producer-sdk-linux-x86_64"
python3 scripts/verify_relocation.py \
  --archive dist/kova-toolchain-llvm-23.1.6-sdk-v2-linux-x86_64.tar.zst \
  --target linux-x86_64 \
  --producer-prefix "$RUNNER_TEMP/producer-sdk-linux-x86_64" \
  --work-dir "$RUNNER_TEMP/consumer"
```

Linux consumers require no `INTERP` or `NEEDED` entries. macOS consumers may only link `/usr/lib/libSystem.B.dylib` dynamically. Windows consumers must run without a dynamic MSVC runtime or a crypto DLL. The smoke consumer links both AWS-LC archives, checks the linked version and a known SHA-256 digest, and creates a TLS context. It also links `LLVMCore`, `LLVMSupport`, the target and Wasm LLD drivers, and static zlib/zstd.

## CI and releases

- `ci.yml` runs contract tests, builder plan checks, shell syntax checks, and YAML lint on pull requests and pushes to `main`.
- `build-sdk.yml` runs on pull requests that change the SDK build, on manual dispatch, and on `llvm-*-sdk-*` tags.
- The four build targets use `ubuntu-24.04`, `ubuntu-24.04-arm`, `macos-15`, and `windows-2022`.
- Each build packs into a producer prefix, deletes it, verifies the spaced consumer copy, and uploads per-target artifacts.
- The publish job merges all four manifests, verifies `SHA256SUMS`, and creates a GitHub Release on a release tag push or a manual run with `publish=true`.

## Repository boundary

This repository does not build `native/llvm_bridge/llvm_bridge.cpp`. It only produces immutable, relocatable static LLVM + LLD and platform dependency SDKs. That bridge and its Kova-specific link behavior remain in `kova-pl/kova`.

## Governance & Licensing

Original Kova code and documentation are available under [Apache 2.0](./LICENSE-APACHE) or [MIT](./LICENSE-MIT) at your option (`Apache-2.0 OR MIT`). See [LICENSE](./LICENSE).
See the [governance](https://github.com/kova-pl/.github/blob/main/GOVERNANCE.md), [contribution guide](https://github.com/kova-pl/.github/blob/main/CONTRIBUTING.md), [AI policy](https://github.com/kova-pl/.github/blob/main/AI_POLICY.md), and [trademark and brand artwork policy](https://github.com/kova-pl/.github/blob/main/TRADEMARK.md).

Third-party toolchains retain their upstream licenses.
