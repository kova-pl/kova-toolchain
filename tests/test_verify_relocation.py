import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
import tarfile


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "verify_relocation.py"
VERSIONS = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))
sys.path.insert(0, str(ROOT / "scripts"))
from relocate_and_pack import deterministic_tar
import verify_relocation


class VerifyRelocationGuardsTests(unittest.TestCase):
    def write_metadata(self, sdk, target, **overrides):
        metadata = {"target": target, "schema_version": VERSIONS["sdk_schema_version"], "versions": VERSIONS}
        (sdk / "sdk-metadata.json").write_text(json.dumps(metadata | overrides), encoding="utf-8")

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(TOOL), *args],
            capture_output=True, text=True, check=False,
        )

    def test_run_checked_decodes_output_as_utf8_with_replacement(self):
        completed = subprocess.CompletedProcess(["tool"], 0, stdout="ok")
        with mock.patch.object(
            verify_relocation.subprocess, "run", return_value=completed
        ) as run:
            result = verify_relocation.run_checked(["tool"], ROOT)
        self.assertIs(result, completed)
        _, kwargs = run.call_args
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["errors"], "replace")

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
        with mock.patch.object(verify_relocation.sys, "platform", "linux"), \
                mock.patch.object(verify_relocation.shutil, "which", return_value="/usr/bin/clang"):
            self.assertEqual(
                verify_relocation.cmake_compiler(environ={}),
                ("/usr/bin/clang", "/usr/bin/clang"),
            )
        with mock.patch.object(verify_relocation.shutil, "which", side_effect=lambda name: {
            "clang-23": "/usr/bin/clang-23",
            "clang++-23": "/usr/bin/clang++-23",
            "/custom/clang": "/custom/clang",
            "/custom/clang++": "/custom/clang++",
        }.get(name)):
            self.assertEqual(
                verify_relocation.cmake_compiler(
                    "linux-x86_64", {"CC": "/custom/clang", "CXX": "/custom/clang++"}
                ),
                ("/custom/clang", "/custom/clang++"),
            )

    def test_linux_rejects_non_clang_environment_compilers(self):
        compilers = {
            "clang-23": "/usr/bin/clang-23",
            "clang++-23": "/usr/bin/clang++-23",
            "clang": "/usr/bin/clang",
            "clang++": "/usr/bin/clang++",
            "gcc": "/usr/bin/gcc",
            "g++": "/usr/bin/g++",
            "cc": "/usr/bin/cc",
            "c++": "/usr/bin/c++",
            "x86_64-linux-gnu-gcc": "/usr/bin/x86_64-linux-gnu-gcc",
            "x86_64-linux-gnu-g++": "/usr/bin/x86_64-linux-gnu-g++",
        }
        with mock.patch.object(
            verify_relocation.shutil, "which", side_effect=compilers.get
        ):
            for cc, cxx in (
                ("gcc", "g++"),
                ("cc", "c++"),
                ("x86_64-linux-gnu-gcc", "x86_64-linux-gnu-g++"),
                ("/usr/bin/gcc", "/usr/bin/g++"),
            ):
                with self.subTest(cc=cc, cxx=cxx):
                    self.assertEqual(
                        verify_relocation.cmake_compiler(
                            "linux-x86_64", {"CC": cc, "CXX": cxx}
                        ),
                        ("/usr/bin/clang-23", "/usr/bin/clang++-23"),
                    )

    def test_linux_clang_environment_compilers_must_resolve(self):
        with mock.patch.object(verify_relocation.shutil, "which", return_value=None):
            with self.assertRaisesRegex(
                SystemExit,
                "Linux relocation verification requires clang and clang++",
            ):
                verify_relocation.cmake_compiler(
                    "linux-x86_64",
                    {"CC": "/missing/clang-23", "CXX": "/missing/clang++-23"},
                )

    def test_linux_missing_clang_fails_closed(self):
        with mock.patch.object(verify_relocation.shutil, "which", return_value=None):
            with self.assertRaises(SystemExit) as caught:
                verify_relocation.cmake_compiler("linux-x86_64", {})
            self.assertEqual(
                str(caught.exception),
                "error: Linux relocation verification requires clang and clang++ "
                "(e.g. clang-23 / clang++-23)",
            )
            with self.assertRaisesRegex(
                SystemExit,
                "Linux relocation verification requires clang and clang++",
            ):
                verify_relocation.cmake_compiler(
                    "linux-x86_64", {"CC": "gcc", "CXX": "g++"}
                )

    def test_is_clang_compiler_matches_basename_prefix_case_insensitively(self):
        for value in (
            "clang",
            "clang-23",
            "clang++",
            "clang++-23",
            "/opt/llvm/bin/CLANG-23",
            r"C:\LLVM\bin\Clang++.exe",
        ):
            with self.subTest(value=value):
                self.assertTrue(verify_relocation._is_clang_compiler(value))
        for value in ("gcc", "g++", "cc", "c++", "x86_64-linux-gnu-gcc", "/usr/bin/gcc"):
            with self.subTest(value=value):
                self.assertFalse(verify_relocation._is_clang_compiler(value))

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
            self.write_metadata(sdk, "linux-x86_64")
            archive = Path(tmp) / "leak.tar.zst"
            deterministic_tar(sdk, archive)
            res = self.run_tool(
                "--archive", str(archive), "--target", "linux-x86_64",
                "--producer-prefix", str(producer), "--work-dir", str(Path(tmp) / "consumer"),
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("producer prefix leaked", res.stderr)

    def test_reports_shared_library_before_static_layout_check(self):
        for target, library in (
            ("linux-x86_64", "libcrypto.so.1"),
            ("macos-arm64", "libssl.dylib"),
            ("windows-x86_64", "LIBCRYPTO-3-X64.DLL"),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sdk = root / "sdk"
                (sdk / "lib").mkdir(parents=True)
                self.write_metadata(sdk, target)
                (sdk / "lib" / library).write_bytes(b"shared")
                archive = root / "shared.tar.zst"
                deterministic_tar(sdk, archive)
                res = self.run_tool(
                    "--archive", str(archive), "--target", target,
                    "--producer-prefix", str(root / "producer"), "--work-dir", str(root / "consumer"),
                )
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("forbidden shared libraries", res.stderr)
                self.assertIn(library, res.stderr)

    def test_verifier_requires_aws_lc_on_non_linux_targets(self):
        for target, archive_name in (("macos-arm64", "libssl.a"), ("windows-x86_64", "ssl.lib")):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sdk = root / "sdk"
                sdk.mkdir()
                self.write_metadata(sdk, target)
                archive = root / "missing-crypto.tar.zst"
                deterministic_tar(sdk, archive)
                res = self.run_tool(
                    "--archive", str(archive), "--target", target, "--producer-prefix", str(root / "producer"),
                )
                self.assertNotEqual(res.returncode, 0)
                self.assertIn(f"lib/{archive_name}", res.stderr)

    def test_verifier_checks_relocated_vcpkg_openssl_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            sdk.mkdir()
            self.write_metadata(sdk, "windows-x86_64")
            for relative, contents in {
                "lib/ssl.lib": b"!<arch>\n",
                "lib/crypto.lib": b"!<arch>\n",
                "include/openssl/base.h": (
                    f'#define OPENSSL_IS_AWSLC\n#define AWSLC_VERSION_NUMBER_STRING "{VERSIONS["aws_lc_version"]}"\n'
                ).encode(),
                "include/openssl/service_indicator.h": b"",
                "include/openssl/sha.h": b"",
                "include/openssl/ssl.h": b"",
                "share/licenses/AWS-LC.txt": b"license",
                "vcpkg-installed/x64-windows-static/lib/libcrypto.lib": b"fixture",
                "vcpkg-installed/x64-windows-static/lib/libssl.lib": b"fixture",
                "vcpkg-installed/x64-windows-static/lib/zlib.lib": b"fixture",
                "vcpkg-installed/x64-windows-static/lib/zstd.lib": b"fixture",
                "vcpkg-installed/x64-windows-static/lib/libxml2.lib": b"fixture",
                "vcpkg-installed/x64-windows-static/include/openssl/ssl.h": b"fixture",
            }.items():
                path = sdk / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(contents)
            archive = root / "windows.tar.zst"
            deterministic_tar(sdk, archive)
            args = mock.Mock(
                archive=str(archive), target="windows-x86_64", producer_prefix=str(root / "producer"),
                work_dir=str(root / "work"),
            )
            exe = root / "smoke.exe"
            with mock.patch.object(verify_relocation, "build_smoke", return_value=exe), \
                    mock.patch.object(verify_relocation, "run_checked"), \
                    mock.patch.object(verify_relocation, "audit_windows_binary"):
                verify_relocation.verify(args)

            (sdk / "vcpkg-installed/x64-windows-static/lib/libcrypto.lib").unlink()
            deterministic_tar(sdk, archive)
            with self.assertRaisesRegex(SystemExit, "static Windows SDK is missing openssl-crypto"):
                verify_relocation.verify(args)

    def test_verifier_rejects_invalid_aws_lc_provenance_and_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdk = root / "sdk"
            sdk.mkdir()
            archive = root / "bad-metadata.tar.zst"
            for key, value in (
                ("aws_lc_version", None), ("aws_lc_version", ""),
                ("aws_lc_url", None), ("aws_lc_url", ""),
                ("aws_lc_sha256", None), ("aws_lc_sha256", ""), ("aws_lc_sha256", "g" * 64),
                ("sdk_schema_version", "2"), ("schema_version", 1), ("schema_version", 2.0),
            ):
                with self.subTest(key=key, value=value):
                    versions = VERSIONS.copy()
                    if key == "schema_version":
                        self.write_metadata(sdk, "macos-arm64", schema_version=value)
                    else:
                        if value is None:
                            del versions[key]
                        else:
                            versions[key] = value
                        self.write_metadata(sdk, "macos-arm64", versions=versions)
                    deterministic_tar(sdk, archive)
                    res = self.run_tool(
                        "--archive", str(archive), "--target", "macos-arm64", "--producer-prefix", str(root / "producer"),
                    )
                    self.assertNotEqual(res.returncode, 0)
                    self.assertIn("SDK schema version" if "schema_version" in key else key, res.stderr)

    def test_windows_binary_audit_rejects_crypto_dll_imports(self):
        output = "    KERNEL32.dll\n    CRYPTO.dll\n"
        with mock.patch.object(verify_relocation.shutil, "which", return_value="dumpbin"), \
                mock.patch.object(verify_relocation, "run_checked", return_value=mock.Mock(stdout=output)):
            with self.assertRaisesRegex(SystemExit, "depends on a crypto DLL"):
                verify_relocation.audit_windows_binary(Path("smoke.exe"))

    def test_extract_closes_and_removes_temporary_tar(self):
        if not (shutil.which("zstd") and shutil.which("tar")):
            self.skipTest("zstd and tar are required for the fast extraction path")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            source.mkdir()
            (source / "sdk-metadata.json").write_text(
                json.dumps({"target": "linux-x86_64"}) + "\n", encoding="utf-8"
            )
            tar_path = Path(tmp) / "payload.tar"
            with tarfile.open(tar_path, "w") as stream:
                stream.add(source / "sdk-metadata.json", arcname="sdk-metadata.json")
            archive = Path(tmp) / "payload.tar.zst"
            subprocess.run(["zstd", "-q", str(tar_path), "-o", str(archive)], check=True)
            seen = []
            output_handles = []

            def run(command, **kwargs):
                if "-d" in command:
                    output_handles.append(kwargs["stdout"])
                else:
                    path = Path(command[2])
                    seen.append(path)
                    self.assertTrue(path.exists())
                    self.assertTrue(output_handles)
                    self.assertTrue(output_handles[0].closed)
                return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

            with mock.patch.object(verify_relocation.subprocess, "run", side_effect=run), \
                    mock.patch.object(verify_relocation.shutil, "which", return_value="/usr/bin/tool"):
                verify_relocation.extract(archive, Path(tmp) / "destination")
            self.assertEqual(len(seen), 1)
            self.assertFalse(seen[0].exists())

    def test_smoke_checks_aws_lc_version_digest_and_tls_on_every_target(self):
        main = (ROOT / "tests" / "relocation_smoke" / "main.cpp").read_text(encoding="utf-8")
        cmake = (ROOT / "tests" / "relocation_smoke" / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("defined(OPENSSL_IS_AWSLC) || !defined(OPENSSL_THREADS)", main)
        self.assertIn("std::strcmp(awslc_version_string(), AWSLC_VERSION_STRING)", main)
        self.assertIn("std::memcmp(digest, expected, sizeof(expected))", main)
        self.assertIn("SSL_CTX_new(TLS_method())", main)
        for archive in ("libssl.a", "libcrypto.a", "ssl.lib", "crypto.lib"):
            self.assertIn(f'"${{KOVA_SDK_DIR}}/lib/{archive}"', cmake)

    def test_build_smoke_uses_musl_static_probe_and_link_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "consumer prefix with spaces" / "sdk"
            work = Path(tmp) / "work"
            commands = []

            def run(command, cwd=None, env=None):
                commands.append(command)
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with mock.patch.object(verify_relocation, "cmake_compiler", return_value=("clang-23", "clang++-23")), \
                    mock.patch.object(verify_relocation, "run_checked", side_effect=run):
                with self.assertRaises(SystemExit):
                    verify_relocation.build_smoke(sdk, "linux-aarch64", work)
            configure = commands[0]
            self.assertIn("-DCMAKE_C_COMPILER_TARGET=aarch64-unknown-linux-musl", configure)
            self.assertIn("-DCMAKE_CXX_COMPILER_TARGET=aarch64-unknown-linux-musl", configure)
            self.assertIn(f"-DCMAKE_SYSROOT={sdk / 'sysroot'}", configure)
            self.assertIn("-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY", configure)
            self.assertIn(
                "-DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=lld --rtlib=compiler-rt --unwindlib=none -static",
                configure,
            )

    def test_build_smoke_sets_macos_deployment_target_at_configure_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "consumer prefix with spaces" / "sdk"
            work = Path(tmp) / "work"
            commands = []

            def run(command, cwd=None, env=None):
                commands.append(command)
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with mock.patch.object(verify_relocation, "cmake_compiler", return_value=("clang", "clang++")), \
                    mock.patch.object(verify_relocation, "run_checked", side_effect=run):
                with self.assertRaises(SystemExit):
                    verify_relocation.build_smoke(sdk, "macos-arm64", work)
            configure = commands[0]
            self.assertIn("-DCMAKE_OSX_DEPLOYMENT_TARGET=13.0", configure)

    def test_windows_smoke_configures_with_relocated_vcpkg_dependencies(self):
        cases = (
            ("config", "libxml2.lib", "include/libxml2", ("iconv.lib", "charset.lib")),
            ("fallback", "libxml2s.lib", "include", ()),
        )
        for zstd_target, libxml2, xml_include, optional_libraries in cases:
            with self.subTest(zstd_target=zstd_target), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sdk = root / "relocated SDK"
                build = root / "build"
                vcpkg = sdk / "vcpkg-installed/x64-windows-static"
                library_names_file = root / "windows-library-names.cmake"
                zstd_config = (
                    "if(TARGET zstd::libzstd)\n"
                    "  return()\n"
                    "endif()\n"
                    'file(WRITE "${CMAKE_BINARY_DIR}/zstd-config-loaded.txt" "loaded\\n")\n'
                    "add_library(zstd::libzstd STATIC IMPORTED)\n"
                    f'set_target_properties(zstd::libzstd PROPERTIES IMPORTED_LOCATION "{(vcpkg / "lib/zstd.lib").as_posix()}")\n'
                )
                if zstd_target == "config":
                    zstd_config += (
                        "add_library(zstd::libzstd_static STATIC IMPORTED)\n"
                        f'set_target_properties(zstd::libzstd_static PROPERTIES IMPORTED_LOCATION "{(vcpkg / "lib/zstd.lib").as_posix()}")\n'
                    )
                files = {
                    library_names_file: (
                        'set(CMAKE_FIND_LIBRARY_PREFIXES "")\n'
                        'set(CMAKE_FIND_LIBRARY_SUFFIXES ".lib")\n'
                    ),
                    sdk / "lib/cmake/llvm/LLVMConfig.cmake": (
                        'if(NOT EXISTS "${CMAKE_BINARY_DIR}/zstd-config-loaded.txt")\n'
                        '  message(FATAL_ERROR "zstd CONFIG was not loaded before LLVMConfig")\n'
                        "endif()\n"
                        "if(NOT TARGET zstd::libzstd_static)\n"
                        '  message(FATAL_ERROR "zstd::libzstd_static was not defined before LLVMConfig")\n'
                        "endif()\n"
                        "set(ZLIB_ROOT )\n"
                        "find_package(ZLIB REQUIRED MODULE)\n"
                        'if(NOT EXISTS "${zstd_DIR}/zstdConfig.cmake")\n'
                        '  message(FATAL_ERROR "Missing relocated zstd_DIR before LLVM lookup")\n'
                        "endif()\n"
                        "find_package(zstd REQUIRED)\n"
                        "find_package(LibXml2 REQUIRED MODULE)\n"
                        "add_library(LLVMCore INTERFACE IMPORTED)\n"
                        "add_library(LLVMSupport INTERFACE IMPORTED)\n"
                        "target_link_libraries(LLVMSupport INTERFACE\n"
                        "  ZLIB::ZLIB zstd::libzstd_static LibXml2::LibXml2)\n"
                    ),
                    sdk / "lib/cmake/lld/LLDConfig.cmake": (
                        "foreach(target IN ITEMS lldCommon lldCOFF lldWasm)\n"
                        "  add_library(${target} INTERFACE IMPORTED)\n"
                        "endforeach()\n"
                        "function(record_smoke_links)\n"
                        "  get_target_property(links kova_relocation_smoke LINK_LIBRARIES)\n"
                        '  file(WRITE "${CMAKE_BINARY_DIR}/smoke-links.txt" "${links}")\n'
                        "endfunction()\n"
                        "cmake_language(DEFER CALL record_smoke_links)\n"
                    ),
                    vcpkg / "share/zstd/zstdConfig.cmake": zstd_config,
                    vcpkg / "include/zlib.h": '#define ZLIB_VERSION "1.4.0"\n',
                    vcpkg / xml_include / "libxml/xpath.h": "",
                }
                library_names = ("libzs.lib", "zstd.lib", libxml2, *optional_libraries)
                files.update({vcpkg / "lib" / name: "" for name in library_names})
                for file, contents in files.items():
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text(contents, encoding="utf-8")

                hints = {
                    "ZLIB_LIBRARY:FILEPATH": vcpkg / "lib/libzs.lib",
                    "ZLIB_INCLUDE_DIR:PATH": vcpkg / "include",
                    "zstd_DIR:PATH": vcpkg / "share/zstd",
                    "LIBXML2_LIBRARY:FILEPATH": vcpkg / "lib" / libxml2,
                    "LIBXML2_INCLUDE_DIR:PATH": vcpkg / xml_include,
                }
                configure = subprocess.run(
                    [
                        "cmake", "-S", str(ROOT / "tests/relocation_smoke"), "-B", str(build),
                        f"-DKOVA_SDK_DIR={sdk.as_posix()}", "-DKOVA_TARGET=windows-x86_64",
                        f"-DCMAKE_PROJECT_INCLUDE={library_names_file.as_posix()}",
                        *(f"-D{key}={sdk.as_posix()}/stale" for key in hints),
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(configure.returncode, 0, configure.stdout + configure.stderr)
                self.assertTrue((build / "zstd-config-loaded.txt").exists())
                cache = (build / "CMakeCache.txt").read_text(encoding="utf-8").splitlines()
                for key, path in hints.items():
                    self.assertIn(f"{key}={path.as_posix()}", cache)
                links = (build / "smoke-links.txt").read_text(encoding="utf-8").split(";")
                self.assertEqual(links, [
                    "LLVMCore", "LLVMSupport", "lldCommon", "lldCOFF", "lldWasm",
                    (vcpkg / "lib/libzs.lib").as_posix(), (vcpkg / "lib/zstd.lib").as_posix(),
                    (sdk / "lib/ssl.lib").as_posix(), (sdk / "lib/crypto.lib").as_posix(), "ws2_32",
                    *((vcpkg / "lib" / name).as_posix() for name in optional_libraries),
                ])

    def test_smoke_cmake_contains_platform_relocation_flags(self):
        cmake = (ROOT / "tests" / "relocation_smoke" / "CMakeLists.txt").read_text(encoding="utf-8")
        expected = (
            "-fuse-ld=lld",
            "--rtlib=compiler-rt",
            "--unwindlib=none",
            "-nostdinc++",
            "zs.lib",
            "zlibstatic.lib",
            "vcpkg-installed/x64-windows-static",
            "find_package(zstd CONFIG REQUIRED",
        )
        for value in expected:
            self.assertIn(value, cmake)
        self.assertIn("CMAKE_OSX_DEPLOYMENT_TARGET", cmake)
        project = cmake.index("project(kova_relocation_smoke LANGUAGES C CXX)")
        deployment = cmake.index("set(CMAKE_OSX_DEPLOYMENT_TARGET")
        self.assertLess(deployment, project)
        self.assertIn("SYSTEM BEFORE PRIVATE", cmake)

    def test_verifier_detects_windows_path_variants_without_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            (sdk / "metadata.json").write_text(
                json.dumps({"producer": r"C:\runner\producer-sdk"}) + "\n",
                encoding="utf-8",
            )
            leaks = verify_relocation.find_leaks(sdk, ["C:/runner/producer-sdk"])
            self.assertEqual(leaks, ["metadata.json"])

    def test_verifier_detects_drive_letter_case_variant(self):
        with tempfile.TemporaryDirectory() as tmp:
            sdk = Path(tmp) / "sdk"
            sdk.mkdir()
            (sdk / "header.h").write_text(
                '#define PRODUCER "c:/runner/producer-sdk"\n', encoding="utf-8"
            )
            leaks = verify_relocation.find_leaks(sdk, ["C:/runner/producer-sdk"])
            self.assertEqual(leaks, ["header.h"])


if __name__ == "__main__":
    unittest.main()
