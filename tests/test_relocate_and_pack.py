import json
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "relocate_and_pack.py"
VERSIONS_PATH = ROOT / "toolchain.versions.json"
VERSIONS = json.loads(VERSIONS_PATH.read_text(encoding="utf-8"))
TAG = "llvm-23.1.6-sdk-v2"
INVALID_CONTRACT_FIELDS = (
    ("aws_lc_version", None), ("aws_lc_version", ""),
    ("aws_lc_url", None), ("aws_lc_url", ""),
    ("aws_lc_sha256", None), ("aws_lc_sha256", ""), ("aws_lc_sha256", "g" * 64),
    ("sdk_schema_version", None), ("sdk_schema_version", 1), ("sdk_schema_version", 2.0),
)


class RelocateAndPackTests(unittest.TestCase):
    def write_aws_lc_stamp(self, sdk):
        (sdk / ".aws-lc-source.json").write_text(
            json.dumps({key: VERSIONS[key] for key in ("aws_lc_version", "aws_lc_url", "aws_lc_sha256")}),
            encoding="utf-8",
        )

    def write_aws_lc_fixture(self, sdk, target):
        archives = ("crypto.lib", "ssl.lib") if target == "windows-x86_64" else ("libcrypto.a", "libssl.a")
        files = {f"lib/{name}": b"!<arch>\n" for name in archives}
        files.update({f"include/openssl/{header}.h": b"" for header in ("service_indicator", "sha", "ssl")})
        files["include/openssl/base.h"] = (
            f'#define OPENSSL_IS_AWSLC\n#define AWSLC_VERSION_NUMBER_STRING "{VERSIONS["aws_lc_version"]}"\n'
        ).encode()
        files["share/licenses/AWS-LC.txt"] = b"license fixture"
        for relative, contents in files.items():
            path = sdk / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        return files.keys()

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(TOOL), *args],
            capture_output=True, text=True, check=False,
        )

    def test_sanitize_rewrites_cmake_and_pc_prefixes_and_detects_leaks(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "producer"
            cmake = sdk / "lib" / "cmake" / "llvm"
            lld_cmake = sdk / "lib" / "cmake" / "lld"
            pc = sdk / "lib" / "pkgconfig"
            cmake.mkdir(parents=True)
            lld_cmake.mkdir(parents=True)
            pc.mkdir(parents=True)
            (cmake / "LLVMConfig.cmake").write_text(
                f'set(LLVM_INSTALL_PREFIX "{sdk}")\n'
                f'set(ZLIB_ROOT "{sdk}")\n'
                f'set(LLVM_CMAKE_DIR "{sdk}/lib/cmake/llvm")\n'
                f'find_package(LLVM EXACT REQUIRED CONFIG HINTS "{sdk}/lib/cmake/llvm")\n',
                encoding="utf-8",
            )
            (pc / "zlib.pc").write_text(f"prefix={sdk}\n", encoding="utf-8")
            (cmake / "LLVMExports.cmake").write_text(
                f'set(IMPORTED_LOCATION "{sdk}/lib/libLLVMCore.a")\n'
                f'set(INTERFACE_INCLUDE_DIRECTORIES "{sdk}/include")\n',
                encoding="utf-8",
            )
            (lld_cmake / "LLDConfig.cmake").write_text(
                f'set(LLD_INSTALL_PREFIX "{sdk}")\n'
                f'find_package(LLVM EXACT REQUIRED CONFIG HINTS "{sdk}/lib/cmake/llvm")\n',
                encoding="utf-8",
            )
            res = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk), "--producer-prefix", str(sdk),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            cmake_text = (cmake / "LLVMConfig.cmake").read_text(encoding="utf-8")
            pc_text = (pc / "zlib.pc").read_text(encoding="utf-8")
            self.assertIn("${CMAKE_CURRENT_LIST_DIR}/../../..", cmake_text)
            self.assertIn('set(ZLIB_ROOT "${CMAKE_CURRENT_LIST_DIR}/../../..")', cmake_text)
            self.assertIn('set(LLVM_CMAKE_DIR "${CMAKE_CURRENT_LIST_DIR}/../../..', cmake_text)
            self.assertIn('HINTS "${CMAKE_CURRENT_LIST_DIR}/../../..', cmake_text)
            self.assertIn("${pcfiledir}/../..", pc_text)
            exports = (cmake / "LLVMExports.cmake").read_text(encoding="utf-8")
            self.assertIn('"${CMAKE_CURRENT_LIST_DIR}/../../../lib/libLLVMCore.a"', exports)
            self.assertIn('"${CMAKE_CURRENT_LIST_DIR}/../../../include"', exports)

            (cmake / "leak.h").write_text(f"#define ROOT {sdk}\n", encoding="utf-8")
            leak = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk), "--producer-prefix", str(sdk),
            )
            self.assertNotEqual(leak.returncode, 0)
            self.assertIn("producer paths remain", leak.stderr)

    def test_pack_and_merge_manifests_are_deterministic_and_verifiable(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            output = Path(tmp) / "output"
            merge_output = Path(tmp) / "merged"
            for target in VERSIONS["targets"]:
                sdk = source / target
                required_by_target = {
                    "linux-x86_64": [
                        "lib/libLLVMCore.a", "lib/libLLVMX86CodeGen.a", "lib/libLLVMWebAssemblyCodeGen.a",
                        "lib/liblldELF.a", "lib/liblldCommon.a", "lib/liblldWasm.a",
                        "lib/libc++.a", "lib/libc++abi.a", "lib/libunwind.a",
                        "lib/libz.a", "lib/libzstd.a",
                        "sysroot/lib/crt1.o", "sysroot/lib/libc.a",
                    ],
                    "linux-aarch64": [
                        "lib/libLLVMCore.a", "lib/libLLVMAArch64CodeGen.a", "lib/libLLVMWebAssemblyCodeGen.a",
                        "lib/liblldELF.a", "lib/liblldCommon.a", "lib/liblldWasm.a",
                        "lib/libc++.a", "lib/libc++abi.a", "lib/libunwind.a",
                        "lib/libz.a", "lib/libzstd.a",
                        "sysroot/lib/crt1.o", "sysroot/lib/libc.a",
                    ],
                    "macos-arm64": [
                        "lib/libLLVMCore.a", "lib/libLLVMAArch64CodeGen.a", "lib/libLLVMWebAssemblyCodeGen.a",
                        "lib/liblldMachO.a", "lib/liblldCommon.a", "lib/liblldWasm.a",
                        "lib/libc++.a", "lib/libc++abi.a", "lib/libz.a", "lib/libzstd.a",
                    ],
                    "windows-x86_64": [
                        "lib/LLVMCore.lib", "lib/LLVMSupport.lib", "lib/lldCommon.lib",
                        "lib/lldCOFF.lib", "lib/lldWasm.lib",
                        "vcpkg-installed/x64-windows-static/lib/zlib.lib",
                        "vcpkg-installed/x64-windows-static/lib/zstd.lib",
                        "vcpkg-installed/x64-windows-static/lib/libxml2.lib",
                        "vcpkg-installed/x64-windows-static/lib/libcrypto.lib",
                        "vcpkg-installed/x64-windows-static/lib/libssl.lib",
                        "vcpkg-installed/x64-windows-static/include/openssl/ssl.h",
                    ],
                }
                for rel in ["lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake", *required_by_target[target]]:
                    (sdk / rel).parent.mkdir(parents=True, exist_ok=True)
                    (sdk / rel).write_text("set(LLVM_VERSION 23.1.6)\n", encoding="utf-8")
                aws_lc_files = self.write_aws_lc_fixture(sdk, target)
                self.write_aws_lc_stamp(sdk)
                (sdk / "sysroot").mkdir(exist_ok=True)
                (sdk / "vcpkg-installed").mkdir(exist_ok=True)
                res = self.run_tool(
                    "pack", "--target", target, "--sdk-dir", str(sdk),
                    "--version-file", str(VERSIONS_PATH), "--tag", TAG,
                    "--output-dir", str(output), "--require-aws-lc-stamp",
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                manifest = json.loads((output / f"{target}.manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(manifest["target"], target)
                self.assertEqual(manifest["metadata"]["tag"], TAG)
                self.assertEqual(
                    manifest["metadata"]["sysroot_relative_path"],
                    "sysroot" if target.startswith("linux-") else None,
                )
                self.assertEqual(
                    manifest["metadata"]["vcpkg_relative_path"],
                    "vcpkg-installed" if target == "windows-x86_64" else None,
                )
                self.assertEqual(manifest["metadata"]["schema_version"], 2)
                self.assertEqual(manifest["metadata"]["versions"], VERSIONS)
                self.assertLessEqual(aws_lc_files, set(manifest["metadata"]["required_artifacts"]))
                archive = output / manifest["archive"]
                self.assertTrue(archive.exists())
                self.assertEqual(manifest["bytes"], archive.stat().st_size)
                self.assertEqual(
                    hashlib.sha256(archive.read_bytes()).hexdigest(), manifest["sha256"]
                )

            repeated = Path(tmp) / "repeated"
            for target in VERSIONS["targets"]:
                sdk = source / target
                res = self.run_tool(
                    "pack", "--target", target, "--sdk-dir", str(sdk),
                    "--version-file", str(VERSIONS_PATH), "--tag", TAG,
                    "--output-dir", str(repeated),
                )
                self.assertEqual(res.returncode, 0, res.stderr)
            for target in VERSIONS["targets"]:
                first = json.loads((output / f"{target}.manifest.json").read_text(encoding="utf-8"))
                second = json.loads((repeated / f"{target}.manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(first["sha256"], second["sha256"])

            merge = self.run_tool(
                "merge-manifests", "--input-dir", str(output),
                "--tag", TAG, "--output-dir", str(merge_output),
            )
            self.assertEqual(merge.returncode, 0, merge.stderr)
            merged = json.loads((merge_output / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(merged["schema_version"], 2)
            self.assertEqual(len(merged["targets"]), 4)
            sums = (merge_output / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(sums), 4)
            for line in sums:
                digest, name = line.split("  ", 1)
                self.assertEqual(len(digest), 64)
                archive = output / name
                self.assertTrue(archive.exists())
                self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), digest)

            stale = output / "windows-x86_64.manifest.json"
            manifest = json.loads(stale.read_text(encoding="utf-8"))
            manifest["versions"]["aws_lc_version"] = "0.0.0"
            stale.write_text(json.dumps(manifest), encoding="utf-8")
            rejected = self.run_tool(
                "merge-manifests", "--input-dir", str(output),
                "--tag", TAG, "--output-dir", str(merge_output),
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("manifest version contract mismatch", rejected.stderr)

    def test_merge_rejects_missing_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "merged"
            res = self.run_tool(
                "merge-manifests", "--input-dir", tmp,
                "--tag", TAG, "--output-dir", str(output),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("missing target manifests", res.stderr)

    def test_merge_rejects_invalid_aws_lc_provenance_and_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "merged"
            for key, value in (*INVALID_CONTRACT_FIELDS, ("schema_version", "2")):
                with self.subTest(key=key, value=value):
                    versions = VERSIONS.copy()
                    if key in versions:
                        if value is None:
                            del versions[key]
                        else:
                            versions[key] = value
                    metadata_schema = value if key == "schema_version" else versions.get("sdk_schema_version")
                    for target in VERSIONS["targets"]:
                        manifest = {
                            "target": target, "tag": TAG, "versions": versions,
                            "archive": f"{target}.tar.zst", "sha256": "0" * 64,
                            "metadata": {"tag": TAG, "schema_version": metadata_schema, "versions": versions},
                        }
                        (root / f"{target}.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                    res = self.run_tool(
                        "merge-manifests", "--input-dir", str(root), "--tag", TAG, "--output-dir", str(output),
                    )
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("SDK schema version" if "schema_version" in key else key, res.stderr)
                    self.assertFalse(output.exists())

    def test_pack_rejects_invalid_aws_lc_provenance_and_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            output = root / "out"
            self.write_aws_lc_fixture(sdk, "macos-arm64")
            versions_file = root / "versions.json"
            for key, value in INVALID_CONTRACT_FIELDS:
                with self.subTest(key=key, value=value):
                    versions = VERSIONS.copy()
                    if value is None:
                        del versions[key]
                    else:
                        versions[key] = value
                    versions_file.write_text(json.dumps(versions), encoding="utf-8")
                    res = self.run_tool(
                        "pack", "--target", "macos-arm64", "--sdk-dir", str(sdk),
                        "--version-file", str(versions_file), "--tag", TAG, "--output-dir", str(output),
                        "--required-artifact", "lib/libcrypto.a",
                    )
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("SDK schema version" if key == "sdk_schema_version" else key, res.stderr)
                    self.assertFalse((sdk / "sdk-metadata.json").exists())
                    self.assertFalse(output.exists())

    def test_pack_checks_aws_lc_source_stamp_against_requested_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            self.write_aws_lc_fixture(sdk, "macos-arm64")
            versions_file = root / "versions.json"
            versions_file.write_text(json.dumps(VERSIONS | {"aws_lc_sha256": "0" * 64}), encoding="utf-8")
            command = [
                "pack", "--target", "macos-arm64", "--sdk-dir", str(sdk),
                "--version-file", str(versions_file), "--tag", TAG, "--output-dir", str(root / "out"),
                "--required-artifact", "lib/libcrypto.a",
            ]
            missing = self.run_tool(*command, "--require-aws-lc-stamp")
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("missing AWS-LC source stamp", missing.stderr)

            self.write_aws_lc_stamp(sdk)
            mismatched = self.run_tool(*command)
            self.assertNotEqual(mismatched.returncode, 0)
            self.assertIn("AWS-LC source stamp does not match the version contract: aws_lc_sha256", mismatched.stderr)
            self.assertFalse((root / "out").exists())

    def test_pack_enforces_aws_lc_even_with_custom_required_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            command = (
                "pack", "--target", "macos-arm64", "--sdk-dir", str(sdk),
                "--version-file", str(VERSIONS_PATH), "--tag", TAG,
                "--output-dir", str(root / "dist"), "--required-artifact", "lib/libssl.a",
            )
            self.write_aws_lc_fixture(sdk, "macos-arm64")
            crypto = sdk / "lib/libcrypto.a"
            crypto.unlink()
            missing = self.run_tool(*command)
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("lib/libcrypto.a", missing.stderr)

            crypto.write_bytes(b"dynamic")
            invalid = self.run_tool(*command)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("AWS-LC library is not a static archive", invalid.stderr)

            self.write_aws_lc_fixture(sdk, "macos-arm64")
            (sdk / "lib/libcrypto.dylib").write_bytes(b"shared")
            shared = self.run_tool(*command)
            self.assertNotEqual(shared.returncode, 0)
            self.assertIn("forbidden shared libraries", shared.stderr)
            self.assertFalse((root / "dist").exists())

    def test_sanitize_detects_windows_path_variants(self):
        variants = (
            r"C:\runner\producer-sdk",
            "C:/runner/producer-sdk",
            "C:\\\\runner\\\\producer-sdk",
        )
        for variant in variants:
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                sdk = Path(tmp) / "sdk"
                sdk.mkdir()
                (sdk / "config.h").write_text(
                    f'#define PRODUCER "{variant}"\n', encoding="utf-8"
                )
                res = self.run_tool(
                    "sanitize", "--sdk-dir", str(sdk),
                    "--producer-prefix", "C:/runner/producer-sdk",
                )
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("producer paths remain", res.stderr)

    def test_sanitize_detects_json_escaped_windows_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            (sdk / "metadata.json").write_text(
                json.dumps({"producer": r"C:\runner\producer-sdk"}) + "\n", encoding="utf-8"
            )
            res = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk),
                "--producer-prefix", "C:/runner/producer-sdk",
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("producer paths remain", res.stderr)

    def test_sanitize_accepts_double_backslash_producer_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            (sdk / "config.h").write_text(
                '#define PRODUCER "C:\\runner\\producer-sdk"\n', encoding="utf-8"
            )
            res = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk),
                "--producer-prefix", r"C:\\runner\\producer-sdk",
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("producer paths remain", res.stderr)

    def test_sanitize_detects_drive_letter_case_variant(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            (sdk / "config.h").write_text(
                '#define PRODUCER "c:/runner/producer-sdk"\n', encoding="utf-8"
            )
            res = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk),
                "--producer-prefix", "C:/runner/producer-sdk",
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("producer paths remain", res.stderr)

    def test_sanitize_rewrites_windows_path_variants_in_cmake(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            config = sdk / "lib" / "cmake" / "llvm" / "LLVMConfig.cmake"
            config.parent.mkdir(parents=True)
            config.write_text(
                'set(ROOT "C:\\runner\\producer-sdk")\n'
                'set(JSON_ROOT "C:\\\\runner\\\\producer-sdk")\n',
                encoding="utf-8",
            )
            res = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk),
                "--producer-prefix", "C:/runner/producer-sdk",
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            text = config.read_text(encoding="utf-8")
            self.assertEqual(text.count("${CMAKE_CURRENT_LIST_DIR}/../.."), 2)
            self.assertNotIn("runner", text)

    def test_pack_rejects_output_inside_sdk(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            res = self.run_tool(
                "pack", "--target", "macos-arm64", "--sdk-dir", str(sdk),
                "--version-file", str(ROOT / "toolchain.versions.json"),
                "--tag", "test", "--output-dir", str(sdk / "dist"),
            )
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("output directory must not be inside", res.stderr)

    def pack_windows_fixture(self, root: Path, zlib_names: tuple[str, ...], **library_names: tuple[str, ...]):
        sdk = root / "sdk"
        required = [
            "lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake",
            "lib/LLVMCore.lib", "lib/LLVMSupport.lib", "lib/lldCommon.lib",
            "lib/lldCOFF.lib", "lib/lldWasm.lib",
        ]
        for relative in required:
            path = sdk / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture\n", encoding="utf-8")
        self.write_aws_lc_fixture(sdk, "windows-x86_64")
        names = {
            "zlib": zlib_names,
            "zstd": library_names.get("zstd", ("zstd.lib",)),
            "libxml2": library_names.get("libxml2", ("libxml2.lib",)),
            "openssl": ("libcrypto.lib", "libssl.lib"),
        }
        for names_for_group in names.values():
            for name in names_for_group:
                path = sdk / "vcpkg-installed/x64-windows-static/lib" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture\n", encoding="utf-8")
        header = sdk / "vcpkg-installed/x64-windows-static/include/openssl/ssl.h"
        header.parent.mkdir(parents=True, exist_ok=True)
        header.write_text("/* fixture */\n", encoding="utf-8")
        output = root / "dist"
        result = self.run_tool(
            "pack", "--target", "windows-x86_64", "--sdk-dir", str(sdk),
            "--version-file", str(VERSIONS_PATH), "--tag", "test",
            "--output-dir", str(output),
        )
        return sdk, output, result

    def test_pack_windows_accepts_zlib_archive_variants_and_records_them(self):
        for zlib_name in ("libzs.lib", "zs.lib", "zlib.lib", "zlibstatic.lib"):
            with self.subTest(zlib_name=zlib_name), tempfile.TemporaryDirectory() as tmp:
                sdk, output, result = self.pack_windows_fixture(
                    Path(tmp), (zlib_name,),
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                metadata = json.loads((sdk / "sdk-metadata.json").read_text(encoding="utf-8"))
                artifact = f"vcpkg-installed/x64-windows-static/lib/{zlib_name}"
                self.assertIn(artifact, metadata["required_artifacts"])
                self.assertEqual(metadata["required_artifacts"], sorted(metadata["required_artifacts"]))
                manifest = json.loads(
                    (output / "windows-x86_64.manifest.json").read_text(encoding="utf-8")
                )
                self.assertEqual(
                    manifest["metadata"]["required_artifacts"],
                    metadata["required_artifacts"],
                )

    def test_pack_windows_records_matching_zstd_and_libxml2_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk, _, result = self.pack_windows_fixture(
                Path(tmp), ("zs.lib",), zstd=("zstd_static.lib",), libxml2=("libxml2s.lib",)
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            metadata = json.loads((sdk / "sdk-metadata.json").read_text(encoding="utf-8"))
            self.assertIn("vcpkg-installed/x64-windows-static/lib/zstd_static.lib", metadata["required_artifacts"])
            self.assertIn("vcpkg-installed/x64-windows-static/lib/libxml2s.lib", metadata["required_artifacts"])

    def test_pack_windows_fails_when_no_zlib_archive_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, result = self.pack_windows_fixture(Path(tmp), ())
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("static Windows SDK is missing zlib", result.stderr)
            self.assertIn("zlib.lib, libzs.lib, zs.lib, zlibstatic.lib", result.stderr)

    def test_pack_windows_fails_when_openssl_archive_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk, _, result = self.pack_windows_fixture(Path(tmp), ("zlib.lib",))
            self.assertEqual(result.returncode, 0, result.stderr)
            (sdk / "vcpkg-installed/x64-windows-static/lib/libcrypto.lib").unlink()
            result = self.run_tool(
                "pack", "--target", "windows-x86_64", "--sdk-dir", str(sdk),
                "--version-file", str(VERSIONS_PATH), "--tag", "test",
                "--output-dir", str(Path(tmp) / "second-dist"),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("static Windows SDK is missing openssl-crypto", result.stderr)

    def test_sanitized_cmake_config_resolves_in_spaced_consumer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "consumer prefix with spaces"
            sdk = root / "sdk"
            config_dir = sdk / "lib" / "cmake" / "llvm"
            config_dir.mkdir(parents=True)
            (config_dir / "LLVMConfig.cmake").write_text(
                f'set(LLVM_INSTALL_PREFIX "{sdk}")\n'
                "set(LLVM_PACKAGE_VERSION 23.1.6)\n",
                encoding="utf-8",
            )
            result = self.run_tool(
                "sanitize", "--sdk-dir", str(sdk), "--producer-prefix", str(sdk),
            )
            self.assertEqual(result.returncode, 0, result.stderr)

            project = root / "project"
            project.mkdir()
            (project / "CMakeLists.txt").write_text(
                "cmake_minimum_required(VERSION 3.20)\n"
                "project(relocation_probe NONE)\n"
                'set(CMAKE_PREFIX_PATH "${KOVA_SDK_DIR}")\n'
                "find_package(LLVM REQUIRED CONFIG)\n"
                'if(NOT LLVM_INSTALL_PREFIX MATCHES "${KOVA_SDK_DIR}")\n'
                '  message(FATAL_ERROR "unexpected prefix: ${LLVM_INSTALL_PREFIX}")\n'
                "endif()\n",
                encoding="utf-8",
            )
            configure = subprocess.run(
                [
                    "cmake", "-S", str(project), "-B", str(root / "build"),
                    f"-DKOVA_SDK_DIR={sdk}",
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(configure.returncode, 0, configure.stdout + configure.stderr)


if __name__ == "__main__":
    unittest.main()
