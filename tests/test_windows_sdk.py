import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts" / "build_windows_sdk.ps1"


class WindowsSdkContractTests(unittest.TestCase):
    def test_contract_values_match_versions_file(self):
        contract = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))
        script = BUILD.read_text(encoding="utf-8")
        self.assertEqual(contract["llvm_version"], "23.1.6")
        self.assertEqual(
            contract["llvm_windows_sha256"],
            "7623f582089983c1cb51030cf1996514b19464e5669099571b399e8543770155",
        )
        self.assertIn("llvm_windows_asset", script)
        self.assertIn("zlib:x64-windows-static", script)
        self.assertIn("zstd:x64-windows-static", script)
        self.assertIn("libxml2:x64-windows-static", script)
        self.assertIn("MultiThreaded", script)
        self.assertIn("Get-FileHash", script)

    def test_required_artifacts_and_static_crt_checks(self):
        script = BUILD.read_text(encoding="utf-8")
        for item in (
            "lib/cmake/llvm/LLVMConfig.cmake",
            "lib/cmake/lld/LLDConfig.cmake",
            "lib/LLVMCore.lib",
            "lib/lldCOFF.lib",
            "lib/lldCommon.lib",
            "lib/lldWasm.lib",
        ):
            self.assertIn(item, script)
        for item in ("zlib.lib", "zs.lib", "zlibstatic.lib", "zstd_static.lib", "libxml2s.lib"):
            self.assertIn(item, script)
        self.assertIn("required_static_library_groups", script)
        self.assertIn("Show-VcpkgLibraryDiagnostics", script)
        self.assertIn("Static vcpkg libraries under", script)
        self.assertIn("dynamic CRT", script)
        self.assertIn("MultiThreaded(Debug)?DLL", script)
        self.assertIn("[switch]$PrintPlan", script)
        self.assertIn("[switch]$VerifyOnly", script)
        self.assertIn("--strip-components 1", script)

    def test_print_plan_when_powershell_is_available(self):
        exe = "pwsh" if subprocess.run(["bash", "-lc", "command -v pwsh"], capture_output=True, text=True).returncode == 0 else None
        if not exe:
            self.skipTest("pwsh is not installed")
        result = subprocess.run(
            [exe, "-NoProfile", "-File", str(BUILD), "-PrintPlan"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["target"], "windows-x86_64")
        self.assertEqual(plan["llvm_version"], "23.1.6")
        self.assertEqual(plan["static_crt"], "MultiThreaded")
        self.assertIn("vcpkg_packages", plan)


if __name__ == "__main__":
    unittest.main()
