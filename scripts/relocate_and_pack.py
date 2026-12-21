#!/usr/bin/env python3
"""Relocate SDK producer paths and create deterministic release artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
from pathlib import Path


TEXT_SUFFIXES = {".cmake", ".pc", ".json", ".h", ".hpp", ".hh", ".inc", ".c", ".cc", ".cpp", ".txt", ".py", ".sh", ".ps1"}
TEXT_NAMES = {"LICENSE", "NOTICE", "COPYING", "README"}
SDK_SCHEMA_VERSION = 2
AWS_LC_SOURCE_STAMP = ".aws-lc-source.json"
AWS_LC_PIN_FIELDS = ("aws_lc_version", "aws_lc_url", "aws_lc_sha256")


def fail(message: str) -> None:
    raise SystemExit(f"error: {message}")


def require_sdk_schema_version(version: object) -> None:
    if type(version) is not int or version != SDK_SCHEMA_VERSION:
        fail(f"SDK schema version must be the integer {SDK_SCHEMA_VERSION}, got {version!r}")


def require_sdk_versions(versions: object) -> dict:
    if not isinstance(versions, dict):
        fail("SDK versions must be a JSON object")
    require_sdk_schema_version(versions.get("sdk_schema_version"))
    for field in AWS_LC_PIN_FIELDS:
        value = versions.get(field)
        if not isinstance(value, str) or not value.strip():
            fail(f"SDK versions require a non-empty {field}")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", versions["aws_lc_sha256"]):
        fail("SDK versions require aws_lc_sha256 to be a 64-digit hexadecimal digest")
    return versions


def require_sdk_metadata_versions(metadata: object) -> dict:
    if not isinstance(metadata, dict):
        fail("SDK metadata must be a JSON object")
    require_sdk_schema_version(metadata.get("schema_version"))
    return require_sdk_versions(metadata.get("versions"))


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"cannot read JSON {path}: {exc}")
    if not isinstance(value, dict):
        fail(f"JSON root must be an object: {path}")
    return value


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_prefixes(root: Path, prefixes: list[str]) -> list[str]:
    resolved: list[str] = []
    for raw in prefixes:
        candidate = raw.strip()
        if not candidate:
            fail("prefix must not be empty")
        path = Path(candidate)
        if len(candidate) >= 2 and candidate[1] == ":" and candidate[0].isalpha():
            variants = [candidate, candidate.rstrip("/\\")]
        elif path.is_absolute():
            variants = [candidate, candidate.rstrip("/\\"), str(path.resolve())]
        else:
            variants = [str((root / candidate).resolve()), str(root / candidate)]
        for value in variants:
            normalized = value.replace("\\\\", "\\").replace("\\", "/")
            normalized = normalized.rstrip("/")
            if normalized and normalized not in resolved:
                resolved.append(normalized)
    return sorted(resolved, key=len, reverse=True)


def prefix_variants(prefix: str) -> list[str]:
    raw = prefix.rstrip("/\\")
    if not raw:
        return []
    raw = raw.replace("\\\\", "\\")
    forward = raw.replace("\\", "/")
    backslash = forward.replace("/", "\\")
    escaped = backslash.replace("\\", "\\\\")
    variants = [raw, forward, backslash, escaped]
    if len(forward) >= 2 and forward[1] in ":\\/" and forward[0].isalpha():
        variants.extend(value[0].upper() + value[1:] for value in variants if value[0].islower())
        variants.extend(value[0].lower() + value[1:] for value in variants if value[0].isupper())
    return sorted({value for value in variants if value}, key=len, reverse=True)


def is_text_file(path: Path) -> bool:
    if path.name in TEXT_NAMES:
        return True
    if path.suffix.lower() in TEXT_SUFFIXES:
        return True
    return path.suffix == ""


def iter_files(root: Path) -> list[Path]:
    return [path for path in sorted(root.rglob("*")) if path.is_file() and not path.is_symlink()]


def read_text(path: Path) -> str | None:
    if not is_text_file(path):
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def replacement_for(relative: Path) -> str:
    if relative.suffix == ".pc":
        depth = len(relative.parent.parts)
        return "${pcfiledir}" + ("/.." * depth)
    if relative.suffix == ".cmake":
        depth = len(relative.parent.parts)
        return "${CMAKE_CURRENT_LIST_DIR}" + ("/.." * depth)
    return "${_IMPORT_PREFIX}"


def sanitize_file(path: Path, root: Path, prefixes: list[str], rewritten: dict[str, int]) -> None:
    text = read_text(path)
    if text is None:
        return
    relative = path.relative_to(root)
    replacement_root = replacement_for(relative)
    new_text = text
    changed = False
    for prefix in prefixes:
        for variant in prefix_variants(prefix):
            if variant not in new_text:
                continue
            new_text = new_text.replace(variant, replacement_root)
            rewritten[str(relative)] = rewritten.get(str(relative), 0) + 1
            changed = True
    if changed:
        path.write_text(new_text, encoding="utf-8")


def scan_leaks(root: Path, prefixes: list[str], extra: list[str] | None = None) -> list[str]:
    needles = [variant for prefix in prefixes + (extra or []) for variant in prefix_variants(prefix)]
    leaks: list[str] = []
    for path in iter_files(root):
        if path.suffix.lower() not in TEXT_SUFFIXES and path.name not in TEXT_NAMES:
            continue
        text = read_text(path)
        if text is None:
            continue
        for needle in needles:
            if needle and needle in text:
                leaks.append(f"{path.relative_to(root)}: contains {needle}")
                break
    return leaks


def sanitize(args: argparse.Namespace) -> None:
    root = Path(args.sdk_dir).resolve()
    if not root.is_dir():
        fail(f"SDK directory does not exist: {root}")
    extra_prefixes = list(args.extra_prefix)
    if os.environ.get("RUNNER_TEMP"):
        extra_prefixes.append(os.environ["RUNNER_TEMP"])
    prefixes = resolve_prefixes(root, [args.producer_prefix, *extra_prefixes])
    rewritten: dict[str, int] = {}
    for path in iter_files(root):
        if path.suffix in {".cmake", ".pc"}:
            sanitize_file(path, root, prefixes, rewritten)
    leaks = scan_leaks(root, prefixes)
    if leaks:
        fail("producer paths remain after sanitization:\n" + "\n".join(leaks[:20]))
    print(json.dumps({"sanitized": True, "rewritten": rewritten}, indent=2, sort_keys=True))


def metadata_for(target: str, tag: str, versions: dict, sdk_dir: Path, required: list[str]) -> dict:
    if target.startswith("linux-"):
        static_flags = ["-static", "-Wl,-z,stack-size=8388608"]
    elif target == "macos-arm64":
        static_flags = [f"-mmacosx-version-min={versions['macos_deployment_target']}"]
    elif target == "windows-x86_64":
        static_flags = ["/MT", "/EHsc"]
    else:
        fail(f"unknown target metadata profile: {target}")
    sysroot = "sysroot" if target.startswith("linux-") else None
    vcpkg = "vcpkg-installed" if target == "windows-x86_64" else None
    return {
        "schema_version": versions["sdk_schema_version"],
        "target": target,
        "tag": tag,
        "versions": versions,
        "required_artifacts": required,
        "static_flags": static_flags,
        "sysroot": sysroot,
        "sysroot_relative_path": sysroot,
        "vcpkg": vcpkg,
        "vcpkg_relative_path": vcpkg,
    }


WINDOWS_VCPKG_LIBRARY_DIR = "vcpkg-installed/x64-windows-static/lib"
WINDOWS_STATIC_LIBRARY_GROUPS = {
    "zlib": ("zlib.lib", "libzs.lib", "zs.lib", "zlibstatic.lib"),
    "zstd": ("zstd.lib", "zstd_static.lib"),
    "libxml2": ("libxml2.lib", "libxml2s.lib"),
    "openssl-crypto": ("libcrypto.lib",),
    "openssl-ssl": ("libssl.lib",),
}
WINDOWS_VCPKG_REQUIRED_ARTIFACTS = (
    "vcpkg-installed/x64-windows-static/include/openssl/ssl.h",
)


def _first_artifact(root: Path, directory: str, names: tuple[str, ...]) -> str | None:
    for name in names:
        candidate = root / directory / name
        if candidate.is_file():
            return f"{directory}/{name}"
    return None


def windows_required_artifacts(root: Path, base: list[str] | None = None) -> list[str]:
    required = list(base or [
        "lib/cmake/llvm/LLVMConfig.cmake",
        "lib/cmake/lld/LLDConfig.cmake",
        "lib/LLVMCore.lib",
        "lib/LLVMSupport.lib",
        "lib/lldCommon.lib",
        "lib/lldCOFF.lib",
        "lib/lldWasm.lib",
    ])
    all_candidates = {
        f"{WINDOWS_VCPKG_LIBRARY_DIR}/{name}"
        for names in WINDOWS_STATIC_LIBRARY_GROUPS.values()
        for name in names
    }
    required = [item for item in required if item not in all_candidates]
    for group, names in WINDOWS_STATIC_LIBRARY_GROUPS.items():
        resolved = _first_artifact(root, WINDOWS_VCPKG_LIBRARY_DIR, names)
        if resolved is None:
            fail(
                f"static Windows SDK is missing {group}; expected one of: "
                + ", ".join(names)
            )
        required.append(resolved)
    require_artifacts(root, list(WINDOWS_VCPKG_REQUIRED_ARTIFACTS))
    return sorted(required)


def require_artifacts(root: Path, required: list[str]) -> None:
    missing = [item for item in required if not (root / item).is_file()]
    if missing:
        fail("SDK is missing required artifacts:\n" + "\n".join(missing))


def aws_lc_artifacts(target: str) -> list[str]:
    archives = ["lib/ssl.lib", "lib/crypto.lib"] if target == "windows-x86_64" else [
        "lib/libssl.a", "lib/libcrypto.a",
    ]
    return archives + [
        "include/openssl/base.h", "include/openssl/service_indicator.h",
        "include/openssl/sha.h", "include/openssl/ssl.h", "share/licenses/AWS-LC.txt",
    ]


def is_crypto_dll(name: str) -> bool:
    return re.fullmatch(r"(?:lib)?(?:crypto|ssl).*\.dll", name, re.IGNORECASE) is not None


def require_static_layout(root: Path, target: str) -> None:
    if target == "windows-x86_64":
        shared = sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if is_crypto_dll(path.name))
    else:
        shared = sorted(
            path.relative_to(root).as_posix()
            for pattern in ("*.so", "*.so.*", "*.dylib")
            for path in root.rglob(pattern)
        )
    if shared:
        fail("SDK contains forbidden shared libraries:\n" + "\n".join(shared[:20]))


def require_aws_lc(root: Path, target: str, versions: dict) -> None:
    artifacts = aws_lc_artifacts(target)
    require_artifacts(root, artifacts)
    version = versions["aws_lc_version"]
    definitions = (root / "include/openssl/base.h").read_text(encoding="utf-8").splitlines()
    if "#define OPENSSL_IS_AWSLC" not in definitions or (
        f'#define AWSLC_VERSION_NUMBER_STRING "{version}"' not in definitions
    ):
        fail(f"SDK headers do not match the pinned AWS-LC version {version!r}")
    for path in artifacts[:2]:
        with (root / path).open("rb") as archive:
            if archive.read(8) != b"!<arch>\n":
                fail(f"AWS-LC library is not a static archive: {path}")


def check_aws_lc_source_stamp(root: Path, versions: dict, required: bool) -> None:
    stamp = root / AWS_LC_SOURCE_STAMP
    if not stamp.exists() and not stamp.is_symlink():
        if required:
            fail(f"SDK is missing AWS-LC source stamp: {stamp.name}")
        return
    pin = load_json(stamp)
    for field in AWS_LC_PIN_FIELDS:
        if field not in pin or pin[field] != versions.get(field):
            fail(f"AWS-LC source stamp does not match the version contract: {field}")


def deterministic_tar(root: Path, archive: Path, *, preserve_modes: bool = False) -> None:
    import subprocess

    archive.parent.mkdir(parents=True, exist_ok=True)
    zstd = shutil.which("zstd")
    if not zstd:
        fail("zstd executable is required for deterministic packing")
    fd, tar_name = tempfile.mkstemp(suffix=".tar")
    os.close(fd)
    tar_path = Path(tar_name)
    try:
        with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tar:
            for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
                relative = path.relative_to(root).as_posix()
                info = tar.gettarinfo(str(path), relative)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = 0
                if not preserve_modes:
                    if path.is_symlink():
                        info.mode = 0o777
                    else:
                        info.mode = 0o755 if path.is_dir() or os.access(path, os.X_OK) else 0o644
                if info.isfile():
                    with path.open("rb") as stream:
                        tar.addfile(info, stream)
                else:
                    tar.addfile(info)
        with archive.open("wb") as output:
            result = subprocess.run(
                [zstd, "-q", "-19", "-T0", "-c", str(tar_path)],
                stdout=output, stderr=subprocess.PIPE, check=False,
            )
        if result.returncode != 0:
            archive.unlink(missing_ok=True)
            fail(f"zstd failed: {result.stderr.decode('utf-8', 'replace')}")
    finally:
        tar_path.unlink(missing_ok=True)


def pack(args: argparse.Namespace, required: list[str] | None = None) -> None:
    root = Path(args.sdk_dir).resolve()
    versions_path = Path(args.version_file)
    versions = require_sdk_versions(load_json(versions_path))
    target = args.target
    if target not in versions.get("targets", []):
        fail(f"target {target!r} is not in the version contract")
    default_required = {
        "linux-x86_64": [
            "lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake",
            "lib/libLLVMCore.a", "lib/libLLVMX86CodeGen.a", "lib/libLLVMWebAssemblyCodeGen.a",
            "lib/liblldELF.a", "lib/liblldCommon.a", "lib/liblldWasm.a",
            "lib/libc++.a", "lib/libc++abi.a", "lib/libunwind.a",
            "lib/libz.a", "lib/libzstd.a",
            "sysroot/lib/crt1.o", "sysroot/lib/libc.a",
        ],
        "linux-aarch64": [
            "lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake",
            "lib/libLLVMCore.a", "lib/libLLVMAArch64CodeGen.a", "lib/libLLVMWebAssemblyCodeGen.a",
            "lib/liblldELF.a", "lib/liblldCommon.a", "lib/liblldWasm.a",
            "lib/libc++.a", "lib/libc++abi.a", "lib/libunwind.a",
            "lib/libz.a", "lib/libzstd.a",
            "sysroot/lib/crt1.o", "sysroot/lib/libc.a",
        ],
        "macos-arm64": [
            "lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake",
            "lib/libLLVMCore.a", "lib/libLLVMAArch64CodeGen.a", "lib/libLLVMWebAssemblyCodeGen.a",
            "lib/liblldMachO.a", "lib/liblldCommon.a", "lib/liblldWasm.a",
            "lib/libc++.a", "lib/libc++abi.a", "lib/libz.a", "lib/libzstd.a",
        ],
        "windows-x86_64": [
            "lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake",
            "lib/LLVMCore.lib", "lib/LLVMSupport.lib", "lib/lldCommon.lib",
            "lib/lldCOFF.lib", "lib/lldWasm.lib",
        ],
    }
    if not required:
        required = default_required.get(target)
    if target == "windows-x86_64":
        required = windows_required_artifacts(root, required)
    if not required:
        fail(f"no required artifact contract for target {target!r}")
    output = Path(args.output_dir)
    try:
        output.resolve().relative_to(root)
    except ValueError:
        pass
    else:
        fail("output directory must not be inside the SDK directory")
    require_static_layout(root, target)
    require_artifacts(root, required)
    require_aws_lc(root, target, versions)
    check_aws_lc_source_stamp(root, versions, args.require_aws_lc_stamp)
    required = sorted(set(required + aws_lc_artifacts(target)))
    metadata = metadata_for(target, args.tag, versions, root, required)
    write_json(root / "sdk-metadata.json", metadata)
    archive = output / f"kova-toolchain-{args.tag}-{target}.tar.zst"
    deterministic_tar(root, archive)
    digest = sha256_file(archive)
    (output / f"{archive.name}.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    manifest = {
        "target": target,
        "tag": args.tag,
        "archive": archive.name,
        "sha256": digest,
        "bytes": archive.stat().st_size,
        "versions": versions,
        "metadata": metadata,
    }
    write_json(output / f"{target}.manifest.json", manifest)
    print(json.dumps(manifest, indent=2, sort_keys=True))


def merge_manifests(args: argparse.Namespace) -> None:
    source = Path(args.input_dir)
    output = Path(args.output_dir)
    manifests = []
    for path in sorted(source.glob("*.manifest.json")):
        if path.name == "manifest.json":
            continue
        data = load_json(path)
        manifests.append(data)
    expected = {"linux-x86_64", "linux-aarch64", "macos-arm64", "windows-x86_64"}
    found = {item.get("target") for item in manifests}
    missing = expected - found
    if missing:
        fail(f"missing target manifests: {', '.join(sorted(missing))}")
    if len(manifests) != len(expected):
        fail("expected exactly one manifest per SDK target")
    versions = manifests[0].get("versions")
    for item in manifests:
        metadata = item.get("metadata")
        metadata_versions = require_sdk_metadata_versions(metadata)
        manifest_versions = require_sdk_versions(item.get("versions"))
        if item.get("tag") != args.tag or metadata.get("tag") != args.tag:
            fail(f"manifest tag mismatch for {item['target']}")
        if manifest_versions != versions or metadata_versions != versions:
            fail(f"manifest version contract mismatch for {item['target']}")
    merged = {
        "schema_version": SDK_SCHEMA_VERSION,
        "tag": args.tag,
        "targets": sorted(manifests, key=lambda item: item["target"]),
    }
    write_json(output / "manifest.json", merged)
    lines = [f"{item['sha256']}  {item['archive']}" for item in merged["targets"]]
    (output / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"tag": args.tag, "targets": sorted(found)}, indent=2, sort_keys=True))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    commands = root.add_subparsers(dest="command", required=True)

    sanitize_parser = commands.add_parser("sanitize")
    sanitize_parser.add_argument("--sdk-dir", required=True)
    sanitize_parser.add_argument("--producer-prefix", required=True)
    sanitize_parser.add_argument("--extra-prefix", action="append", default=[])
    sanitize_parser.set_defaults(func=sanitize)

    pack_parser = commands.add_parser("pack")
    pack_parser.add_argument("--target", required=True)
    pack_parser.add_argument("--sdk-dir", required=True)
    pack_parser.add_argument("--version-file", required=True)
    pack_parser.add_argument("--tag", required=True)
    pack_parser.add_argument("--output-dir", required=True)
    pack_parser.add_argument("--required-artifact", action="append", default=[])
    pack_parser.add_argument("--require-aws-lc-stamp", action="store_true")
    pack_parser.set_defaults(func=lambda a: pack(a, a.required_artifact or None))

    merge_parser = commands.add_parser("merge-manifests")
    merge_parser.add_argument("--input-dir", required=True)
    merge_parser.add_argument("--tag", required=True)
    merge_parser.add_argument("--output-dir", required=True)
    merge_parser.set_defaults(func=merge_manifests)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
