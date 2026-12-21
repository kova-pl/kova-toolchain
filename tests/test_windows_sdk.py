import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts" / "build_windows_sdk.ps1"
VERSIONS = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))


class WindowsSdkContractTests(unittest.TestCase):
    def powershell(self):
        exe = shutil.which("pwsh")
        if not exe:
            self.skipTest("pwsh is not installed")
        return exe

    def create_sdk(self, root: Path, libraries: dict[str, tuple[str, ...]]) -> Path:
        sdk = root / "sdk with spaces"
        for relative in (
            "lib/cmake/llvm/LLVMConfig.cmake",
            "lib/cmake/lld/LLDConfig.cmake",
            "lib/LLVMCore.lib",
            "lib/LLVMSupport.lib",
            "lib/lldCommon.lib",
            "lib/lldCOFF.lib",
            "lib/lldWasm.lib",
            "lib/crypto.lib",
            "lib/ssl.lib",
            "include/openssl/base.h",
            "include/openssl/service_indicator.h",
            "include/openssl/sha.h",
            "include/openssl/ssl.h",
            "share/licenses/AWS-LC.txt",
        ):
            path = sdk / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            text = "set(LLVM_VERSION 23.1.6)\n" if "LLVMConfig" in relative else "LLD\n"
            path.write_text(text, encoding="utf-8")
        header = sdk / "vcpkg-installed/x64-windows-static/include/openssl/ssl.h"
        header.parent.mkdir(parents=True, exist_ok=True)
        header.write_text("/* vcpkg OpenSSL fixture */\n", encoding="utf-8")
        (sdk / "include/openssl/base.h").write_text(
            f'#define OPENSSL_IS_AWSLC\n#define AWSLC_VERSION_NUMBER_STRING "{VERSIONS["aws_lc_version"]}"\n',
            encoding="utf-8",
        )
        for names in libraries.values():
            for name in names:
                path = sdk / "vcpkg-installed/x64-windows-static/lib" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture\n", encoding="utf-8")
        for name in ("libcrypto.lib", "libssl.lib"):
            path = sdk / "vcpkg-installed/x64-windows-static/lib" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture\n", encoding="utf-8")
        return sdk

    def verify_only(self, sdk: Path):
        return subprocess.run(
            [self.powershell(), "-NoProfile", "-File", str(BUILD), "-SdkDir", str(sdk), "-VerifyOnly"],
            capture_output=True, text=True, check=False,
        )

    def test_contract_values_match_versions_file(self):
        script = BUILD.read_text(encoding="utf-8")
        self.assertEqual(VERSIONS["llvm_version"], "23.1.6")
        self.assertEqual(
            VERSIONS["llvm_windows_sha256"],
            "7623f582089983c1cb51030cf1996514b19464e5669099571b399e8543770155",
        )
        self.assertIn("llvm_windows_asset", script)
        self.assertIn("zlib:x64-windows-static", script)
        self.assertIn("zstd:x64-windows-static", script)
        self.assertIn("libxml2:x64-windows-static", script)
        self.assertIn("openssl:x64-windows-static", script)
        self.assertIn("MultiThreaded", script)
        self.assertIn("Get-FileHash", script)
        aws_lc = script[script.index('Write-Host "[4/5]'):script.index('Write-Host "[5/5]')]
        for arg in (
            "Get-Command nasm", "$contract.aws_lc_url", "$contract.aws_lc_sha256",
            "-DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded", "-DBUILD_SHARED_LIBS=OFF",
            "-DBUILD_TESTING=OFF", "-DBUILD_TOOL=OFF", "-DOPENSSL_NO_ASM=OFF",
        ):
            self.assertIn(arg, aws_lc)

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
        for item in ("zlib.lib", "libzs.lib", "zs.lib", "zlibstatic.lib", "zstd_static.lib", "libxml2s.lib", "libcrypto.lib", "libssl.lib"):
            self.assertIn(item, script)
        self.assertIn("vcpkg-installed/x64-windows-static/include/openssl/ssl.h", script)
        self.assertIn("required_static_library_groups", script)
        self.assertIn("Show-VcpkgLibraryDiagnostics", script)
        self.assertIn("Static vcpkg libraries under", script)
        self.assertIn("dynamic CRT", script)
        self.assertIn("MultiThreaded(Debug)?DLL", script)
        self.assertIn("[switch]$PrintPlan", script)
        self.assertIn("[switch]$VerifyOnly", script)
        self.assertIn("--strip-components 1", script)

    def test_print_plan_when_powershell_is_available(self):
        result = subprocess.run(
            [self.powershell(), "-NoProfile", "-File", str(BUILD), "-PrintPlan"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["target"], "windows-x86_64")
        self.assertEqual(plan["llvm_version"], "23.1.6")
        self.assertEqual(plan["static_crt"], "MultiThreaded")
        self.assertEqual(plan["aws_lc_version"], VERSIONS["aws_lc_version"])
        self.assertIn("lib/crypto.lib", plan["required_artifacts"])
        self.assertIn("lib/ssl.lib", plan["required_artifacts"])
        self.assertIn("vcpkg_packages", plan)
        self.assertIn("openssl:x64-windows-static", plan["vcpkg_packages"])
        groups = {item["name"]: item for item in plan["required_static_library_groups"]}
        self.assertEqual(groups["zlib"]["accepted"], ["zlib.lib", "libzs.lib", "zs.lib", "zlibstatic.lib"])
        self.assertEqual(groups["zstd"]["accepted"], ["zstd.lib", "zstd_static.lib"])
        self.assertEqual(groups["libxml2"]["accepted"], ["libxml2.lib", "libxml2s.lib"])
        self.assertEqual(groups["openssl-crypto"]["accepted"], ["libcrypto.lib"])
        self.assertEqual(groups["openssl-ssl"]["accepted"], ["libssl.lib"])

    def test_relative_sdk_paths_use_powershell_location(self):
        powershell = self.powershell()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            location = root / "work dir"
            location.mkdir()
            env = os.environ | {
                "KOVA_TEST_BUILD": str(BUILD), "RUNNER_TEMP": "runner temp", "VCPKG_INSTALLATION_ROOT": "",
            }
            for sdk_arg, relative in (
                ("-SdkDir 'sdk with spaces'", Path("sdk with spaces")),
                ("", Path("runner temp/kova-toolchain-sdk-windows-x86_64")),
            ):
                with self.subTest(sdk_arg=sdk_arg):
                    result = subprocess.run(
                        [
                            powershell, "-NoProfile", "-Command",
                            "Set-Location -LiteralPath 'work dir' -ErrorAction Stop\n"
                            f"& $env:KOVA_TEST_BUILD -PrintPlan {sdk_arg}",
                        ],
                        cwd=root, env=env, capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    plan = json.loads(result.stdout)
                    self.assertEqual(Path(plan["sdk_dir"]), location / relative)
                    self.assertEqual(Path(plan["vcpkg_installed"]), location / relative / "vcpkg-installed")

    def test_verify_only_rejects_missing_aws_lc_archive_and_crypto_dll(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = self.create_sdk(
                Path(tmp), {"zlib": ("libzs.lib",), "zstd": ("zstd.lib",), "libxml2": ("libxml2.lib",)},
            )
            archive = sdk / "lib/crypto.lib"
            archive.unlink()
            missing = self.verify_only(sdk)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("missing lib/crypto.lib", missing.stderr)

            archive.touch()
            (sdk / "lib/libcrypto-3-x64.dll").touch()
            shared = self.verify_only(sdk)
            self.assertNotEqual(shared.returncode, 0)
            self.assertIn("forbidden crypto DLL", shared.stderr)

    def test_verify_only_accepts_zlib_1_4_and_legacy_archive_names(self):
        for zlib_name in ("libzs.lib", "zs.lib", "zlib.lib"):
            with self.subTest(zlib_name=zlib_name), tempfile.TemporaryDirectory() as tmp:
                sdk = self.create_sdk(
                    Path(tmp),
                    {
                        "zlib": (zlib_name,),
                        "zstd": ("zstd.lib",),
                        "libxml2": ("libxml2.lib",),
                    },
                )
                result = self.verify_only(sdk)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Verified static Windows SDK", result.stdout)

    def test_verify_only_accepts_fallback_zstd_and_libxml2_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = self.create_sdk(
                Path(tmp),
                {
                    "zlib": ("zlibstatic.lib",),
                    "zstd": ("zstd_static.lib",),
                    "libxml2": ("libxml2s.lib",),
                },
            )
            result = self.verify_only(sdk)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verify_only_fails_cleanly_and_lists_libraries_without_zlib(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = self.create_sdk(
                Path(tmp),
                {
                    "zstd": ("zstd.lib",),
                    "libxml2": ("libxml2.lib",),
                },
            )
            result = self.verify_only(sdk)
            self.assertNotEqual(result.returncode, 0)
            output = result.stdout + result.stderr
            self.assertIn("missing zlib", output)
            for name in ("zlib.lib", "libzs.lib", "zs.lib", "zlibstatic.lib"):
                self.assertIn(name, output)
            self.assertIn("libxml2.lib", output)

    def test_verify_only_rejects_missing_vcpkg_openssl_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = self.create_sdk(
                Path(tmp),
                {"zlib": ("zlib.lib",), "zstd": ("zstd.lib",), "libxml2": ("libxml2.lib",),
                 "openssl": ("libcrypto.lib", "libssl.lib")},
            )
            (sdk / "vcpkg-installed/x64-windows-static/lib/libssl.lib").unlink()
            result = self.verify_only(sdk)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing openssl-ssl", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
