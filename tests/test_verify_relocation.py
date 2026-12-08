import json
import os
import re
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
PACK = ROOT / "scripts" / "relocate_and_pack.py"

sys.path.insert(0, str(ROOT / "scripts"))
import verify_relocation


class VerifyRelocationGuardsTests(unittest.TestCase):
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
                linked_archives = ("libzs.lib", "zstd.lib", *optional_libraries)
                self.assertEqual(links, [
                    "LLVMCore", "LLVMSupport", "lldCommon", "lldCOFF", "lldWasm",
                    *((vcpkg / "lib" / name).as_posix() for name in linked_archives),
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
