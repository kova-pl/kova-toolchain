#!/usr/bin/env python3
"""Prove a packed SDK is relocatable from a deleted producer prefix."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from relocate_and_pack import prefix_variants


ROOT = Path(__file__).resolve().parents[1]
LEAK_SUFFIXES = {".cmake", ".pc", ".json", ".h", ".hpp", ".hh", ".inc", ".md", ".txt"}
SHARED_PATTERNS = ("*.so", "*.so.*", "*.dylib")


def fail(message: str) -> None:
    raise SystemExit(f"error: {message}")


def read_metadata(sdk: Path) -> dict:
    path = sdk / "sdk-metadata.json"
    if not path.exists():
        fail(f"missing sdk-metadata.json under {sdk}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"invalid sdk-metadata.json: {exc}")


def extract(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    zstd = shutil.which("zstd")
    tar = shutil.which("tar")
    if zstd and tar:
        fd, temp_name = tempfile.mkstemp(suffix=".tar")
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            with temp_path.open("wb") as output:
                result = subprocess.run(
                    [zstd, "-q", "-d", "-c", str(archive)],
                    stdout=output, stderr=subprocess.PIPE, check=False,
                )
            if result.returncode != 0:
                fail(f"zstd extraction failed: {result.stderr.decode('utf-8', 'replace')}")
            result = subprocess.run(
                [tar, "-xf", str(temp_path), "-C", str(destination)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
            if result.returncode != 0:
                fail(f"tar extraction failed: {result.stderr.decode('utf-8', 'replace')}")
        finally:
            temp_path.unlink(missing_ok=True)
        return
    try:
        with tarfile.open(archive, "r:*") as stream:
            stream.extractall(destination, filter="data")
    except (OSError, tarfile.TarError) as exc:
        fail(f"archive extraction failed: {exc}")


def find_leaks(root: Path, prefixes: list[str]) -> list[str]:
    needles = sorted(
        {
            variant
            for prefix in prefixes
            for needle in (prefix, str(Path(prefix).resolve()))
            for variant in prefix_variants(needle)
        },
        key=len,
        reverse=True,
    )
    leaks: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if path.suffix.lower() not in LEAK_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if any(needle and needle in text for needle in needles):
            leaks.append(str(path.relative_to(root)))
    return leaks


def find_shared_libs(sdk: Path) -> list[str]:
    found: list[str] = []
    for pattern in SHARED_PATTERNS:
        found.extend(str(path.relative_to(sdk)) for path in sdk.rglob(pattern))
    return sorted(found)


def assert_linux_static_layout(sdk: Path) -> None:
    required = (
        "sysroot/lib/crt1.o",
        "sysroot/lib/libc.a",
        "lib/libssl.a",
        "lib/libcrypto.a",
        "include/openssl/configuration.h",
    )
    missing = [item for item in required if not (sdk / item).is_file()]
    if missing:
        fail("Linux SDK is missing required static artifacts:\n" + "\n".join(missing))
    config = (sdk / "include/openssl/configuration.h").read_text(encoding="utf-8")
    if not re.search(r"^[ \t]*#[ \t]*define[ \t]+OPENSSL_THREADS(?:[ \t]|$)", config, re.MULTILINE):
        fail("Linux OpenSSL headers do not define OPENSSL_THREADS")


def run_checked(command: list[str], cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    result = subprocess.run(
        command,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        check=False,
    )
    if result.returncode != 0:
        fail(f"command failed ({result.returncode}): {' '.join(command)}\n{result.stdout[-8000:]}")
    return result


def _is_clang_compiler(value: str) -> bool:
    return Path(value.replace("\\", "/")).name.lower().startswith("clang")


def _resolve_linux_compiler(
    environ: dict[str, str], variable: str, candidates: tuple[str, ...]
) -> str | None:
    value = environ.get(variable)
    if value and _is_clang_compiler(value) and (shutil.which(value) or Path(value).is_file()):
        return value
    return next((shutil.which(name) for name in candidates if shutil.which(name)), None)


def cmake_compiler(
    target: str | None = None, environ: dict[str, str] | None = None
) -> tuple[str | None, str | None]:
    if sys.platform == "win32":
        return None, None
    environ = os.environ if environ is None else environ
    linux = target.startswith("linux-") if target else sys.platform.startswith("linux")
    if linux:
        cc_names = ("clang-23", "clang")
        cxx_names = ("clang++-23", "clang++")
    else:
        cc_names = ("clang",)
        cxx_names = ("clang++",)
    if linux:
        cc = _resolve_linux_compiler(environ, "CC", cc_names)
        cxx = _resolve_linux_compiler(environ, "CXX", cxx_names)
        if cc is None or cxx is None:
            fail(
                "Linux relocation verification requires clang and clang++ "
                "(e.g. clang-23 / clang++-23)"
            )
    else:
        cc = environ.get("CC")
        if not cc:
            cc = next((shutil.which(name) for name in cc_names if shutil.which(name)), None)
        cxx = environ.get("CXX")
        if not cxx:
            cxx = next((shutil.which(name) for name in cxx_names if shutil.which(name)), None)
    return cc, cxx


def build_smoke(sdk: Path, target: str, work: Path) -> Path:
    build = work / "smoke-build"
    cc, cxx = cmake_compiler(target)
    command = [
        "cmake", "-S", str(ROOT / "tests" / "relocation_smoke"), "-B", str(build),
        "-DCMAKE_BUILD_TYPE=Release", f"-DKOVA_SDK_DIR={sdk}", f"-DKOVA_TARGET={target}",
    ]
    if cc:
        command.append(f"-DCMAKE_C_COMPILER={cc}")
    if cxx:
        command.append(f"-DCMAKE_CXX_COMPILER={cxx}")
    if target.startswith("linux-"):
        triple = "x86_64-unknown-linux-musl" if target == "linux-x86_64" else "aarch64-unknown-linux-musl"
        command.extend([
            f"-DCMAKE_C_COMPILER_TARGET={triple}",
            f"-DCMAKE_CXX_COMPILER_TARGET={triple}",
            f"-DCMAKE_SYSROOT={sdk / 'sysroot'}",
            "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
            "-DCMAKE_EXE_LINKER_FLAGS=-fuse-ld=lld --rtlib=compiler-rt --unwindlib=none -static",
        ])
    elif target == "macos-arm64":
        command.append("-DCMAKE_OSX_DEPLOYMENT_TARGET=13.0")
    run_checked(command, ROOT)
    run_checked(["cmake", "--build", str(build), "--config", "Release"], ROOT)
    exe_name = "kova_relocation_smoke.exe" if target == "windows-x86_64" else "kova_relocation_smoke"
    candidates = list(build.rglob(exe_name))
    if not candidates:
        fail(f"smoke executable not produced under {build}")
    return candidates[0]


def audit_linux_binary(exe: Path, target: str) -> None:
    readelf = shutil.which("readelf") or "readelf"
    headers = run_checked([readelf, "-W", "-l", str(exe)], ROOT).stdout
    if "INTERP" in headers:
        fail("Linux smoke executable has an INTERP program header")
    dynamic = run_checked([readelf, "-W", "-d", str(exe)], ROOT).stdout
    if re.search(r"\(NEEDED\)", dynamic):
        fail("Linux smoke executable has NEEDED dynamic dependencies")
    elf = run_checked([readelf, "-W", "-h", str(exe)], ROOT).stdout
    machine_match = re.search(r"Machine:\s+(.*)", elf)
    if not machine_match:
        fail("could not read ELF machine from smoke executable")
    machine = machine_match.group(1).strip()
    expected = "Advanced Micro Devices X86-64" if target == "linux-x86_64" else "AArch64"
    if expected not in machine:
        fail(f"Linux smoke executable machine {machine!r} does not match {target!r}")


def audit_macos_binary(exe: Path) -> None:
    result = run_checked(["otool", "-L", str(exe)], ROOT).stdout
    lines = [line for line in result.splitlines()[1:] if line.strip()]
    if not lines:
        fail("otool reported no linked libraries")
    unexpected = [line for line in lines if "/usr/lib/libSystem.B.dylib" not in line]
    if unexpected:
        fail("macOS smoke executable links unexpected dynamic libraries:\n" + "\n".join(unexpected))


def audit_windows_binary(exe: Path) -> None:
    dumpbin = shutil.which("dumpbin")
    if not dumpbin:
        fail("dumpbin is required on Windows")
    output = run_checked([dumpbin, "/DEPENDENTS", str(exe)], ROOT).stdout
    if "VCRUNTIME" in output or "MSVCP" in output or "ucrtbase" in output.lower():
        fail("Windows smoke executable depends on a dynamic MSVC runtime")


def verify(args: argparse.Namespace) -> None:
    producer = Path(args.producer_prefix).resolve()
    if producer.exists():
        fail(f"producer prefix still exists; delete it before relocation proof: {producer}")
    archive = Path(args.archive).resolve()
    if not archive.is_file():
        fail(f"archive not found: {archive}")
    work_root = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="kova-relocation-"))
    owned_work = args.work_dir is None
    work = work_root / f"consumer prefix with spaces {os.getpid()}"
    try:
        if work.exists():
            shutil.rmtree(work)
        sdk = work / "sdk"
        extract(archive, sdk)
        metadata = read_metadata(sdk)
        if metadata.get("target") != args.target:
            fail(f"metadata target {metadata.get('target')!r} != {args.target!r}")
        if args.target != "windows-x86_64":
            shared = find_shared_libs(sdk)
            if shared:
                fail("POSIX SDK contains forbidden shared libraries:\n" + "\n".join(shared[:20]))
        leaks = find_leaks(sdk, [args.producer_prefix, str(producer)])
        if leaks:
            fail("producer prefix leaked into consumer SDK:\n" + "\n".join(leaks[:20]))
        if args.target.startswith("linux-"):
            assert_linux_static_layout(sdk)
        exe = build_smoke(sdk, args.target, work)
        run_checked([str(exe)], work)
        if args.target.startswith("linux-"):
            audit_linux_binary(exe, args.target)
        elif args.target == "macos-arm64":
            audit_macos_binary(exe)
        else:
            audit_windows_binary(exe)
        print(json.dumps({"verified": True, "target": args.target, "consumer": str(sdk)}, indent=2, sort_keys=True))
    finally:
        if owned_work:
            shutil.rmtree(work_root, ignore_errors=True)


def parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True)
    parser.add_argument("--target", required=True, choices=["linux-x86_64", "linux-aarch64", "macos-arm64", "windows-x86_64"])
    parser.add_argument("--producer-prefix", required=True)
    parser.add_argument("--work-dir")
    return parser


def main(argv: list[str] | None = None) -> int:
    verify(parser().parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
