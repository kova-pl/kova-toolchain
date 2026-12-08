import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "verify_relocation.py"
PACK = ROOT / "scripts" / "relocate_and_pack.py"

sys.path.insert(0, str(ROOT / "scripts"))
import verify_relocation


class VerifyRelocationGuardsTests(unittest.TestCase):
    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(TOOL), *args],
            capture_output=True, text=True, check=False,
        )

    def test_linux_compiler_selection_prefers_clang_23_then_clang(self):
        with mock.patch.object(verify_relocation.shutil, "which", side_effect=lambda name: {
            "clang-23": "/usr/bin/clang-23",
            "clang++-23": "/usr/bin/clang++-23",
            "clang": "/usr/bin/clang",
            "clang++": "/usr/bin/clang++",
            "cc": "/usr/bin/cc",
            "c++": "/usr/bin/c++",
        }.get(name)):
            self.assertEqual(
                verify_relocation.cmake_compiler("linux-x86_64", {}),
                ("/usr/bin/clang-23", "/usr/bin/clang++-23"),
            )
        with mock.patch.object(verify_relocation.shutil, "which", side_effect=lambda name: {
            "clang": "/usr/bin/clang",
            "clang++": "/usr/bin/clang++",
            "cc": "/usr/bin/cc",
            "c++": "/usr/bin/c++",
        }.get(name)):
            self.assertEqual(
                verify_relocation.cmake_compiler("linux-x86_64", {}),
                ("/usr/bin/clang", "/usr/bin/clang++"),
            )

    def test_refuses_when_producer_prefix_still_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            producer = Path(tmp) / "producer"
            producer.mkdir()
            archive = Path(tmp) / "fake.tar.zst"
            archive.write_bytes(b"not an archive")
            res = self.run_tool(
                "--archive", str(archive), "--target", "linux-x86_64",
                "--producer-prefix", str(producer),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("producer prefix still exists", res.stderr)

    def test_reports_producer_path_leak_after_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            producer = Path(tmp) / "producer-sdk"
            sdk = Path(tmp) / "sdk"
            (sdk / "lib" / "cmake" / "llvm").mkdir(parents=True)
            (sdk / "lib" / "cmake" / "llvm" / "LLVMConfig.cmake").write_text(
                f'set(LEAK "{producer}")\n', encoding="utf-8"
            )
            (sdk / "sdk-metadata.json").write_text('{"target":"linux-x86_64"}\n', encoding="utf-8")
            output = Path(tmp) / "dist"
            pack = subprocess.run(
                [
                    sys.executable, "-B", str(PACK), "pack", "--target", "linux-x86_64",
                    "--sdk-dir", str(sdk), "--version-file", str(ROOT / "toolchain.versions.json"),
                    "--tag", "test", "--output-dir", str(output),
                    "--required-artifact", "sdk-metadata.json",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(pack.returncode, 0, pack.stderr)
            archive = next(output.glob("*.tar.zst"))
            res = self.run_tool(
                "--archive", str(archive), "--target", "linux-x86_64",
                "--producer-prefix", str(producer), "--work-dir", str(Path(tmp) / "consumer"),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("producer prefix leaked", res.stderr)

    def test_reports_shared_library_before_static_layout_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            producer = Path(tmp) / "producer-sdk"
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            (sdk / "sdk-metadata.json").write_text('{"target":"linux-x86_64"}\n', encoding="utf-8")
            (sdk / "lib").mkdir()
            (sdk / "lib" / "libLLVM.so").write_bytes(b"shared")
            output = Path(tmp) / "dist"
            pack = subprocess.run(
                [
                    sys.executable, "-B", str(PACK), "pack", "--target", "linux-x86_64",
                    "--sdk-dir", str(sdk), "--version-file", str(ROOT / "toolchain.versions.json"),
                    "--tag", "test", "--output-dir", str(output),
                    "--required-artifact", "sdk-metadata.json",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(pack.returncode, 0, pack.stderr)
            archive = next(output.glob("*.tar.zst"))
            res = self.run_tool(
                "--archive", str(archive), "--target", "linux-x86_64",
                "--producer-prefix", str(producer), "--work-dir", str(Path(tmp) / "consumer"),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("forbidden shared libraries", res.stderr)

    def test_smoke_openssl_dependency_is_linux_only(self):
        main = (ROOT / "tests" / "relocation_smoke" / "main.cpp").read_text(encoding="utf-8")
        cmake = (ROOT / "tests" / "relocation_smoke" / "CMakeLists.txt").read_text(encoding="utf-8")
        include_guard = re.fullmatch(
            r'.*?#if defined\(KOVA_SMOKE_HAS_OPENSSL\)\n#include <openssl/sha\.h>\n#endif\n.*',
            main,
            re.DOTALL,
        )
        self.assertIsNotNone(include_guard)
        self.assertIn(
            "#if defined(KOVA_SMOKE_HAS_OPENSSL)\n"
            "  unsigned char digest[SHA256_DIGEST_LENGTH];\n"
            "  SHA256(",
            main,
        )
        self.assertIn('#else\n  std::puts("openssl-smoke=disabled");', main)
        self.assertNotRegex(main, r"#include <openssl/sha\.h>\n\n")
        compiler_define = re.search(
            r'if\(KOVA_TARGET STREQUAL "linux-x86_64" OR KOVA_TARGET STREQUAL "linux-aarch64"\)\n'
            r'\s+target_compile_definitions\(kova_relocation_smoke PRIVATE KOVA_SMOKE_HAS_OPENSSL=1\)',
            cmake,
        )
        self.assertIsNotNone(compiler_define)
        self.assertEqual(cmake.count("KOVA_SMOKE_HAS_OPENSSL"), 1)


if __name__ == "__main__":
    unittest.main()
