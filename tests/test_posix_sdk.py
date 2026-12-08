import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts" / "build_posix_sdk.sh"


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
            (sdk / "include/openssl/configuration.h").write_text(
                "# define OPENSSL_THREADS\n", encoding="utf-8"
            )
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

            stray = sdk / "lib/libzstd.so.1"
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
            stray_dylib = sdk / "lib/libLLVM.dylib"
            stray_dylib.write_bytes(b"shared")
            bad_dylib = self.run_build(
                "--target", "macos-arm64", "--sdk-dir", str(sdk), "--verify-only"
            )
            self.assertNotEqual(bad_dylib.returncode, 0)
            self.assertIn("forbidden shared library", bad_dylib.stderr)

    def test_openssl_configure_separates_static_link_flags_and_checks_threads(self):
        script = BUILD.read_text(encoding="utf-8")
        common = re.search(r'^[ \t]*DEP_COMMON_LINK_FLAGS="([^"]*)"$', script, re.MULTILINE)
        self.assertIsNotNone(common)
        self.assertIn("-fuse-ld=lld", common.group(1))
        self.assertIn("--rtlib=compiler-rt", common.group(1))
        self.assertIn("--unwindlib=none", common.group(1))
        self.assertNotIn("-static", common.group(1))

        link = re.search(r'^[ \t]*DEP_LINK_FLAGS="([^"]*)"$', script, re.MULTILINE)
        self.assertIsNotNone(link)
        self.assertIn("${DEP_COMMON_LINK_FLAGS}", link.group(1))
        self.assertIn("-static", link.group(1))

        configure = re.search(
            r'CFLAGS="\$DEP_CFLAGS" LDFLAGS="\$DEP_COMMON_LINK_FLAGS" \\\n'
            r'\s*perl \./Configure "\$openssl_target".*?no-apps',
            script,
            re.DOTALL,
        )
        self.assertIsNotNone(configure)
        self.assertNotIn("-static", configure.group(0))
        for arg in ("threads", "no-shared", "no-module", "no-dso", "no-tests", "no-apps"):
            self.assertIn(arg, configure.group(0))
        self.assertIn("OPENSSL_THREADS", script)
        self.assertIn("without thread support", script)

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
