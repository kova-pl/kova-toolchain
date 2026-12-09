import json
import os
import shutil
import subprocess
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

    def write_aws_lc_header(self, sdk: Path, version: str):
        (sdk / "include/openssl/base.h").write_text(
            f'#define OPENSSL_IS_AWSLC\n#define AWSLC_VERSION_NUMBER_STRING "{version}"\n',
            encoding="utf-8",
        )

    def test_verify_only_accepts_nested_static_layout_and_rejects_shared_libs(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk with spaces"
            plan = json.loads(self.run_build("--target", "linux-x86_64", "--print-plan").stdout)
            for relative in plan["required_artifacts"]:
                path = sdk / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"!<arch>\n")
            (sdk / "include/zlib.h").write_text("#define ZLIB_VERSION \"1.3.1\"\n", encoding="utf-8")
            (sdk / "include/zconf.h").write_text("#define ZCONF_H\n", encoding="utf-8")
            self.write_aws_lc_header(sdk, VERSIONS["aws_lc_version"])
            for relative in (
                "sysroot/lib/crt1.o", "sysroot/lib/crti.o", "sysroot/lib/crtn.o",
                "sysroot/lib/libc.a", "sysroot/lib/libcompiler_rt.a", "sysroot/lib/libz.a",
            ):
                path = sdk / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"!<arch>\n")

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

            macos_plan = json.loads(self.run_build("--target", "macos-arm64", "--print-plan").stdout)
            for relative in macos_plan["required_artifacts"]:
                path = sdk / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"!<arch>\n")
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

    def test_cache_rebuilds_when_aws_lc_source_digest_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk with spaces"
            scripts = root / "scripts"
            scripts.mkdir()
            build = scripts / BUILD.name
            shutil.copyfile(BUILD, build)
            shutil.copyfile(BUILD.with_name("relocate_and_pack.py"), scripts / "relocate_and_pack.py")
            versions_file = root / "toolchain.versions.json"
            versions_file.write_text(json.dumps(VERSIONS), encoding="utf-8")

            # Stop at the first macOS build step if the cached SDK is rejected.
            bin_dir = root / "bin"
            bin_dir.mkdir()
            for name, body in (("uname", "echo Darwin"), ("xcrun", "echo 'rebuild started' >&2\nexit 23")):
                command = bin_dir / name
                command.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
                command.chmod(0o755)
            env = os.environ | {
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "RUNNER_TEMP": tmp,
                "CC": "bash", "CXX": "bash", "GITHUB_ENV": "", "GITHUB_PATH": "",
            }
            plan = json.loads(self.run_build("--target", "macos-arm64", "--print-plan").stdout)
            for relative in plan["required_artifacts"]:
                path = sdk / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"!<arch>\n")
            self.write_aws_lc_header(sdk, VERSIONS["aws_lc_version"])
            (sdk / ".aws-lc-source.json").write_text(
                json.dumps({key: VERSIONS[key] for key in ("aws_lc_version", "aws_lc_url", "aws_lc_sha256")}),
                encoding="utf-8",
            )
            command = ["bash", str(build), "--target", "macos-arm64", "--sdk-dir", str(sdk)]
            cached = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
            self.assertEqual(cached.returncode, 0, cached.stderr)
            self.assertIn("Restored verified static SDK", cached.stdout)

            versions_file.write_text(json.dumps(VERSIONS | {"aws_lc_sha256": "0" * 64}), encoding="utf-8")
            stale = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
            self.assertEqual(stale.returncode, 23, stale.stderr)
            self.assertIn("rebuild started", stale.stderr)
            self.assertFalse((sdk / ".aws-lc-source.json").exists())

    def test_aws_lc_cmake_uses_static_archives_and_target_assembly(self):
        script = BUILD.read_text(encoding="utf-8")
        aws_lc = script[script.index('fetch_tarball "$AWS_LC_URL"'):script.index('cmake --install "$WORK/aws-lc-build"')]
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


if __name__ == "__main__":
    unittest.main()
