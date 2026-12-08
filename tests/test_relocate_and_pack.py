import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "relocate_and_pack.py"


class RelocateAndPackTests(unittest.TestCase):
    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(TOOL), *args],
            capture_output=True, text=True, check=False,
        )

    def test_sanitize_rewrites_cmake_and_pc_prefixes_and_detects_leaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "producer"
            cmake = sdk / "lib" / "cmake" / "llvm"
            pc = sdk / "lib" / "pkgconfig"
            cmake.mkdir(parents=True)
            pc.mkdir(parents=True)
            (cmake / "LLVMConfig.cmake").write_text(
                f'set(LLVM_INSTALL_PREFIX "{sdk}")\n', encoding="utf-8"
            )
            (pc / "zlib.pc").write_text(f"prefix={sdk}\n", encoding="utf-8")
            res = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk), "--producer-prefix", str(sdk),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            cmake_text = (cmake / "LLVMConfig.cmake").read_text(encoding="utf-8")
            pc_text = (pc / "zlib.pc").read_text(encoding="utf-8")
            self.assertIn("${LLVM_INSTALL_PREFIX}", cmake_text)
            self.assertIn("${pcfiledir}/../..", pc_text)

            (cmake / "leak.h").write_text(f"#define ROOT {sdk}\n", encoding="utf-8")
            leak = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk), "--producer-prefix", str(sdk),
            )
            self.assertNotEqual(leak.returncode, 0)
            self.assertIn("producer paths remain", leak.stderr)

    def test_pack_and_merge_manifests_are_deterministic_and_verifiable(self):
        with tempfile.TemporaryDirectory() as tmp:
            versions = ROOT / "toolchain.versions.json"
            source = Path(tmp) / "source"
            output = Path(tmp) / "output"
            merge_output = Path(tmp) / "merged"
            for target in json.loads(versions.read_text(encoding="utf-8"))["targets"]:
                sdk = source / target
                for rel in ("lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake"):
                    (sdk / rel).parent.mkdir(parents=True, exist_ok=True)
                    (sdk / rel).write_text("set(LLVM_VERSION 23.1.6)\n", encoding="utf-8")
                (sdk / "sysroot").mkdir(exist_ok=True)
                (sdk / "vcpkg-installed").mkdir(exist_ok=True)
                res = self.run_tool(
                    "pack", "--target", target, "--sdk-dir", str(sdk),
                    "--version-file", str(versions), "--tag", "llvm-23.1.6-sdk-v1",
                    "--output-dir", str(output),
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                manifest = json.loads((output / f"{target}.manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["target"], target)
                self.assertEqual(manifest["metadata"]["tag"], "llvm-23.1.6-sdk-v1")
                archive = output / manifest["archive"]
                self.assertTrue(archive.exists())
                self.assertEqual(manifest["bytes"], archive.stat().st_size)

            merge = self.run_tool(
                "merge-manifests", "--input-dir", str(output),
                "--tag", "llvm-23.1.6-sdk-v1", "--output-dir", str(merge_output),
            )
            self.assertEqual(merge.returncode, 0, merge.stderr)
            merged = json.loads((merge_output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(len(merged["targets"]), 4)
            sums = (merge_output / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(sums), 4)
            for line in sums:
                digest, name = line.split("  ", 1)
                self.assertEqual(len(digest), 64)
                self.assertTrue((output / name).exists())

    def test_merge_rejects_missing_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "merged"
            res = self.run_tool(
                "merge-manifests", "--input-dir", tmp,
                "--tag", "llvm-23.1.6-sdk-v1", "--output-dir", str(output),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("missing target manifests", res.stderr)


if __name__ == "__main__":
    unittest.main()
