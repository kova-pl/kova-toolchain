import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts" / "build_posix_sdk.sh"
VERSIONS = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))


class PosixSdkContractTests(unittest.TestCase):
    def run_build(self, *args):
        return subprocess.run(
            ["bash", str(BUILD), *args],
            capture_output=True, text=True, check=False, cwd=ROOT,
        )

    def test_print_plan_for_all_posix_targets(self):
        expected = {
            "linux-x86_64": ("linux", "x86_64", "X86;WebAssembly", "x86_64-unknown-linux-musl", None),
            "linux-aarch64": ("linux", "aarch64", "AArch64;WebAssembly", "aarch64-unknown-linux-musl", None),
            "macos-arm64": ("macos", "arm64", "AArch64;WebAssembly", None, "13.0"),
        }
        for target, (os_kind, arch, families, triple, macos_min) in expected.items():
            with self.subTest(target=target):
                result = self.run_build("--target", target, "--print-plan")
                self.assertEqual(result.returncode, 0, result.stderr)
                plan = json.loads(result.stdout)
                self.assertEqual(plan["os"], os_kind)
                self.assertEqual(plan["arch"], arch)
                self.assertEqual(plan["llvm_targets_to_build"], families)
                self.assertEqual(plan["musl_triple"], triple)
                self.assertEqual(plan["macos_deployment_target"], macos_min)
                self.assertFalse(plan["shared_libs_allowed"])
                self.assertEqual(plan["sysroot_relative_path"], "sysroot" if os_kind == "linux" else None)
                self.assertEqual(plan["aws_lc_version"], VERSIONS["aws_lc_version"])
                for path in (
                    "lib/libcrypto.a", "lib/libssl.a", "include/openssl/base.h",
                    "include/openssl/ssl.h", "share/licenses/AWS-LC.txt",
                ):
                    self.assertIn(path, plan["required_artifacts"])

    def test_rejects_missing_and_malformed_source_pins(self):
        pin_names = ("llvm_src", "musl", "aws_lc", "zlib", "zstd")
        fields = {
            **{f"{name}_url": "https:///no-host.tar.gz" for name in (*pin_names, "musl_fallback")},
            **{f"{name}_sha256": "g" * 64 for name in pin_names},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "scripts"
            scripts.mkdir()
            build = scripts / BUILD.name
            shutil.copyfile(BUILD, build)
            versions_file = root / "toolchain.versions.json"
            for field, malformed in fields.items():
                for value in (None, malformed):
                    with self.subTest(field=field, value=value):
                        versions = VERSIONS.copy()
                        if value is None:
                            del versions[field]
                        else:
                            versions[field] = value
                        versions_file.write_text(json.dumps(versions), encoding="utf-8")
                        result = subprocess.run(
                            ["bash", str(build), "--target", "macos-arm64", "--print-plan"],
                            capture_output=True, text=True, check=False, timeout=30,
                        )
                        self.assertEqual(result.returncode, 1, result.stderr)
                        self.assertIn(f"error: {field} must be", result.stderr)
                        self.assertEqual(result.stdout, "")

    def test_fetch_verified_tarball_checks_checksum_before_returning(self):
        script = BUILD.read_text(encoding="utf-8")
        helpers = script[script.index("\nverify_sha256() {"):script.index("\naws_lc_stamp() {")]
        mock_curl = """
curl() {
    while [[ "$1" != --output ]]; do shift; done
    local destination="$2" url="$4"
    printf '%s\\n' "$url" >> "$ATTEMPTS"
    test ! -e "$destination" || return 99
    case "$url" in
        */unavailable) printf 'partial download' > "$destination"; return 22 ;;
        */release) cp -- "$ARCHIVE" "$destination" ;;
        */tampered) cp -- "$ARCHIVE" "$destination"; printf 'tampered' >> "$destination" ;;
        *) return 99 ;;
    esac
}
"""
        download = (
            'set -euo pipefail\n' + helpers + mock_curl +
            '\nfetch_verified_tarball "$@"\nprintf "verified\\n"\n'
        )
        cases = (
            (("release", "tampered"), ("release",), 0, ""),
            (("tampered", "release"), ("tampered",), 1, "SHA-256 mismatch"),
            (("unavailable", "release"), ("unavailable", "release"), 0, ""),
            (("unavailable", "tampered"), ("unavailable", "tampered"), 1, "SHA-256 mismatch"),
            (("unavailable",), ("unavailable",), 1, "failed to download source archive"),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "fixture.tar.gz"
            with tarfile.open(source, "w:gz") as archive:
                archive.addfile(tarfile.TarInfo("source/README"))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            destination = root / "download with spaces.tar.gz"
            attempts = root / "attempts.txt"
            for urls, expected_attempts, status, error in cases:
                with self.subTest(urls=urls):
                    result = subprocess.run(
                        [
                            "bash", "-c", download, "test", str(destination), digest.upper(),
                            *(f"https://example.invalid/{url}" for url in urls),
                        ],
                        env=os.environ | {"ARCHIVE": str(source), "ATTEMPTS": str(attempts)},
                        capture_output=True, text=True, check=False, timeout=30,
                    )
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual(
                        attempts.read_text(encoding="utf-8").splitlines(),
                        [f"https://example.invalid/{url}" for url in expected_attempts],
                    )
                    attempts.unlink()
                    if status == 0:
                        self.assertEqual(result.stdout, "verified\n")
                        self.assertEqual(destination.read_bytes(), source.read_bytes())
                        destination.unlink()
                    else:
                        self.assertEqual(result.stdout, "")
                        self.assertIn(error, result.stderr)
                        self.assertFalse(destination.exists())

    def write_aws_lc_header(self, sdk: Path, version: str):
        (sdk / "include/openssl/base.h").write_text(
            f'#define OPENSSL_IS_AWSLC\n#define AWSLC_VERSION_NUMBER_STRING "{version}"\n',
            encoding="utf-8",
        )

    def write_sdk_layout(self, sdk: Path, target: str):
        result = self.run_build("--target", target, "--print-plan")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        artifacts = plan["required_artifacts"]
        if plan["os"] == "linux":
            artifacts += [
                "sysroot/lib/crti.o", "sysroot/lib/crtn.o", "sysroot/lib/libcompiler_rt.a",
                "sysroot/lib/libz.a", "include/zlib.h", "include/zconf.h",
            ]
        for relative in artifacts:
            path = sdk / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.write_aws_lc_header(sdk, VERSIONS["aws_lc_version"])

    def test_verify_only_accepts_nested_static_layout_and_rejects_shared_libs(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk with spaces"
            self.write_sdk_layout(sdk, "linux-x86_64")
            ok = self.run_build(
                "--target", "linux-x86_64", "--sdk-dir", str(sdk), "--verify-only"
            )
            self.assertEqual(ok.returncode, 0, ok.stderr)

            stray = sdk / "lib/libcrypto.so.1"
            stray.write_bytes(b"shared")
            bad = self.run_build(
                "--target", "linux-x86_64", "--sdk-dir", str(sdk), "--verify-only"
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("forbidden shared library", bad.stderr)
            stray.unlink()

            self.write_sdk_layout(sdk, "macos-arm64")
            self.write_aws_lc_header(sdk, "0.0.0")
            wrong_version = self.run_build(
                "--target", "macos-arm64", "--sdk-dir", str(sdk), "--verify-only"
            )
            self.assertNotEqual(wrong_version.returncode, 0)
            self.assertIn("missing pinned AWS-LC", wrong_version.stderr)
            self.write_aws_lc_header(sdk, VERSIONS["aws_lc_version"])
            stray_dylib = sdk / "lib/libssl.dylib"
            stray_dylib.write_bytes(b"shared")
            bad_dylib = self.run_build(
                "--target", "macos-arm64", "--sdk-dir", str(sdk), "--verify-only"
            )
            self.assertNotEqual(bad_dylib.returncode, 0)
            self.assertIn("forbidden shared library", bad_dylib.stderr)

    def write_source_pins_stamp(self, sdk: Path, target: str):
        os_kind = target.split("-", 1)[0]
        fields = (
            "zlib_version", "zlib_sha256", "zstd_version", "zstd_sha256", "llvm_version",
            "llvm_src_sha256", "aws_lc_version", "aws_lc_sha256",
        )
        if os_kind == "linux":
            fields += ("musl_version", "musl_sha256")
        else:
            fields += ("macos_deployment_target",)
        (sdk / ".source-pins.json").write_text(
            json.dumps({
                "stamp_version": 1,
                "sdk_schema_version": str(VERSIONS["sdk_schema_version"]),
                "os": os_kind,
                "target": target,
                **{key: VERSIONS[key] for key in fields},
            }),
            encoding="utf-8",
        )

    def write_aws_lc_stamp(self, sdk: Path, versions: dict):
        (sdk / ".aws-lc-source.json").write_text(
            json.dumps({key: versions[key] for key in ("aws_lc_version", "aws_lc_url", "aws_lc_sha256")}),
            encoding="utf-8",
        )

    def offline_cache_builder(self, root: Path, target: str):
        scripts = root / "scripts"
        scripts.mkdir()
        build = scripts / BUILD.name
        shutil.copyfile(BUILD, build)
        shutil.copyfile(BUILD.with_name("relocate_and_pack.py"), scripts / "relocate_and_pack.py")
        versions_file = root / "toolchain.versions.json"

        # Stop at the first source download on Linux or the SDK lookup on macOS.
        bin_dir = root / "bin"
        bin_dir.mkdir()
        host = "Linux" if target.startswith("linux-") else "Darwin"
        stop_rebuild = "echo 'rebuild started' >&2\nexit 23"
        for name, body in (("uname", f"echo {host}"), ("curl", stop_rebuild), ("xcrun", stop_rebuild)):
            command = bin_dir / name
            command.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            command.chmod(0o755)
        env = os.environ | {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": str(root),
            "CC": "bash", "CXX": "bash", "GITHUB_ENV": "", "GITHUB_PATH": "",
        }

        def run(sdk, versions):
            versions_file.write_text(json.dumps(versions), encoding="utf-8")
            return subprocess.run(
                ["bash", str(build), "--target", target, "--sdk-dir", str(sdk)],
                env=env, capture_output=True, text=True, check=False, timeout=30,
            )

        return run

    def test_linux_cache_requires_all_source_pins(self):
        target = "linux-x86_64"
        changes = {
            "missing stamp": {},
            "SDK schema version": {"sdk_schema_version": VERSIONS["sdk_schema_version"] + 1},
            **{f"{source}_sha256": {f"{source}_sha256": "0" * 64}
               for source in ("musl", "zlib", "zstd", "llvm_src", "aws_lc")},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = self.offline_cache_builder(root, target)
            cached_sdk = root / "cached SDK"
            self.write_sdk_layout(cached_sdk, target)
            self.write_source_pins_stamp(cached_sdk, target)
            self.write_aws_lc_stamp(cached_sdk, VERSIONS)
            cached = run(cached_sdk, VERSIONS)
            self.assertEqual(cached.returncode, 0, cached.stderr)
            self.assertIn("Restored verified static SDK", cached.stdout)

            for name, overrides in changes.items():
                with self.subTest(change=name):
                    sdk = root / name
                    shutil.copytree(cached_sdk, sdk)
                    if name == "missing stamp":
                        (sdk / ".source-pins.json").unlink()
                    versions = VERSIONS | overrides
                    # Keep the legacy check passing even when the AWS-LC digest changes.
                    self.write_aws_lc_stamp(sdk, versions)
                    stale = run(sdk, versions)
                    self.assertEqual(stale.returncode, 1, stale.stderr)
                    self.assertIn("rebuild started", stale.stderr)
                    self.assertFalse((sdk / ".source-pins.json").exists())

    def test_macos_cache_requires_deployment_target_and_aws_lc_stamp(self):
        target = "macos-arm64"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = self.offline_cache_builder(root, target)
            cached_sdk = root / "cached SDK"
            self.write_sdk_layout(cached_sdk, target)
            self.write_source_pins_stamp(cached_sdk, target)
            self.write_aws_lc_stamp(cached_sdk, VERSIONS)
            cached = run(cached_sdk, VERSIONS)
            self.assertEqual(cached.returncode, 0, cached.stderr)
            self.assertIn("Restored verified static SDK", cached.stdout)

            for field, value in (
                ("macos_deployment_target", "14.0"),
                ("aws_lc_url", "https://example.invalid/aws-lc.tar.gz"),
            ):
                with self.subTest(field=field):
                    sdk = root / field
                    shutil.copytree(cached_sdk, sdk)
                    stale = run(sdk, VERSIONS | {field: value})
                    self.assertEqual(stale.returncode, 23, stale.stderr)
                    self.assertIn("rebuild started", stale.stderr)
                    self.assertFalse((sdk / ".aws-lc-source.json").exists())

    def test_aws_lc_cmake_uses_static_archives_and_target_assembly(self):
        script = BUILD.read_text(encoding="utf-8")
        aws_lc = script[script.index('cmake -S "$WORK/aws-lc-src"'):script.index('cmake --install "$WORK/aws-lc-build"')]
        for arg in (
            "-DBUILD_SHARED_LIBS=OFF", "-DBUILD_TESTING=OFF", "-DBUILD_TOOL=OFF",
            "-DDISABLE_GO=ON", "-DDISABLE_PERL=ON", "-DOPENSSL_NO_ASM=OFF",
            "-DCMAKE_INSTALL_LIBDIR=lib", '"${AWS_LC_PLATFORM_ARGS[@]}"',
        ):
            self.assertIn(arg, aws_lc)
        self.assertIn("-DCMAKE_ASM_COMPILER_TARGET=$MUSL_TRIPLE", script)
        self.assertIn("-DCMAKE_SYSROOT=$MUSL_DIR", script)
        self.assertIn("-DCMAKE_OSX_ARCHITECTURES=arm64", script)
        build_start = script.index('echo "[5/6] Building static AWS-LC')
        self.assertLess(script.rindex('cmake --install "$WORK/cxx-build"'), build_start)
        self.assertIn(r'-nostdinc++ -isystem \"$SDK_DIR/include/c++/v1\"', script[build_start:])
        self.assertIn("${MUSL_TRIPLE:+-D_LIBCPP_HAS_MUSL_LIBC=1}", script[build_start:])

    def test_build_script_reads_contract_and_uses_nested_sysroot(self):
        script = BUILD.read_text(encoding="utf-8")
        self.assertIn('VERSIONS_FILE="${ROOT_DIR}/toolchain.versions.json"', script)
        self.assertIn('MUSL_DIR="$SDK_DIR/sysroot"', script)
        self.assertIn("relocate_and_pack.py", script)
        self.assertIn("sanitize", script)
        self.assertIn('"${LLVM_PLATFORM_ARGS[@]}"', script)
        self.assertIn("-DLLVM_ENABLE_PROJECTS=\"lld\"", script)
        self.assertIn("-DBUILD_SHARED_LIBS=OFF", script)

    def test_macos_typed_new_delete_flag_probe_and_llvm_wiring(self):
        script = BUILD.read_text(encoding="utf-8")
        probe = script[script.index('LLVM_CXX_EXTRA_FLAGS=""'):script.index("\nverify_sha256() {")]
        self.assertIn('[[ "$OS_KIND" == "macos" ]]', probe)
        self.assertIn('"$HOST_CXX" -x c++ -fno-typed-cxx-new-delete -c /dev/null -o /dev/null', probe)
        self.assertIn('LLVM_CXX_EXTRA_FLAGS="-fno-typed-cxx-new-delete"', probe)
        self.assertIn("${LLVM_CXX_EXTRA_FLAGS}", script)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiler = root / "compiler"
            compiler.write_text("#!/bin/sh\nexit \"${COMPILER_STATUS}\"\n", encoding="utf-8")
            compiler.chmod(0o755)

            def run_probe(os_kind, status):
                env = os.environ | {
                    "OS_KIND": os_kind,
                    "HOST_CXX": str(compiler),
                    "COMPILER_STATUS": str(status),
                }
                return subprocess.run(
                    ["bash", "-c", f"{probe}\nprintf '%s\\n' \"$LLVM_CXX_EXTRA_FLAGS\""],
                    capture_output=True, text=True, check=False, env=env,
                )

            supported = run_probe("macos", 0)
            self.assertEqual(supported.returncode, 0, supported.stderr)
            self.assertEqual(supported.stdout, "-fno-typed-cxx-new-delete\n")

            unsupported = run_probe("macos", 1)
            self.assertEqual(unsupported.returncode, 0, unsupported.stderr)
            self.assertEqual(unsupported.stdout, "\n")

            linux = run_probe("linux", 0)
            self.assertEqual(linux.returncode, 0, linux.stderr)
            self.assertEqual(linux.stdout, "\n")


if __name__ == "__main__":
    unittest.main()
