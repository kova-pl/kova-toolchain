#!/usr/bin/env python3
"""Relocate SDK producer paths and create deterministic release artifacts."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path


TEXT_SUFFIXES = {".cmake", ".pc", ".json", ".h", ".hpp", ".hh", ".c", ".cc", ".cpp", ".txt", ".py", ".sh", ".ps1"}
TEXT_NAMES = {"LICENSE", "NOTICE", "COPYING", "README"}
REQUIRED_METADATA_KEYS = ("target", "tag", "versions", "required_artifacts", "static_flags", "sysroot", "vcpkg")


def fail(message: str) -> None:
    raise SystemExit(f"error: {message}")


def load_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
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
        if path.is_absolute():
            variants = [candidate, candidate.rstrip("/\\"), str(path.resolve())]
        else:
            variants = [str((root / candidate).resolve()), str(root / candidate)]
        for value in variants:
            normalized = value.replace("\\", "/")
            normalized = normalized.rstrip("/")
            if normalized and normalized not in resolved:
                resolved.append(normalized)
    return sorted(resolved, key=len, reverse=True)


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
    if relative.name.startswith("LLVMConfig"):
        return "${LLVM_INSTALL_PREFIX}"
    if relative.name.startswith("LLDConfig"):
        return "${LLD_INSTALL_PREFIX}"
    return "${_IMPORT_PREFIX}"


def sanitize_file(path: Path, root: Path, prefixes: list[str], rewritten: dict[str, int]) -> None:
    text = read_text(path)
    if text is None:
        return
    relative = path.relative_to(root)
    replacement_root = replacement_for(relative)
    new_text = text.replace("\\", "/")
    changed = False
    for prefix in prefixes:
        if prefix not in new_text:
            continue
        new_text = new_text.replace(prefix, replacement_root)
        rewritten[str(relative)] = rewritten.get(str(relative), 0) + 1
        changed = True
    if changed:
        path.write_text(new_text, encoding="utf-8")


def scan_leaks(root: Path, prefixes: list[str], extra: list[str] | None = None) -> list[str]:
    needles = prefixes + (extra or [])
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
    static_flags = {
        "linux-x86_64": ["-static", "-Wl,-z,stack-size=8388608"],
        "linux-aarch64": ["-static", "-Wl,-z,stack-size=8388608"],
        "macos-arm64": ["-mmacosx-version-min=13.0"],
        "windows-x86_64": ["/MT", "/EHsc"],
    }[target]
    sysroot = "sysroot" if target.startswith("linux-") else None
    vcpkg = "vcpkg-installed" if target == "windows-x86_64" else None
    return {
        "schema_version": 1,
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


def require_artifacts(root: Path, required: list[str]) -> None:
    missing = [item for item in required if not (root / item).exists()]
    if missing:
        fail("SDK is missing required artifacts:\n" + "\n".join(missing))


def deterministic_tar(root: Path, archive: Path) -> None:
    import subprocess

    archive.parent.mkdir(parents=True, exist_ok=True)
    zstd = shutil.which("zstd")
    if not zstd:
        fail("zstd executable is required for deterministic packing")
    fd, tar_name = tempfile.mkstemp(suffix=".tar")
    os.close(fd)
    tar_path = Path(tar_name)
    try:
        def normalize(tar: tarfile.TarFile) -> None:
            for member in tar.getmembers():
                member.uid = member.gid = 0
                member.uname = member.gname = ""
                member.mtime = 0
                if member.isdir():
                    member.mode = 0o755
                elif member.isfile():
                    member.mode = 0o755 if member.mode & 0o111 else 0o644

        with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tar:
            for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
                relative = path.relative_to(root).as_posix()
                info = tar.gettarinfo(str(path), relative)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = 0
                info.mode = 0o755 if path.is_dir() or os.access(path, os.X_OK) else 0o644
                if path.is_file():
                    with path.open("rb") as stream:
                        tar.addfile(info, stream)
                elif path.is_symlink():
                    info.type = tarfile.SYMTYPE
                    tar.addfile(info)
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
    versions = load_json(versions_path)
    target = args.target
    if target not in versions.get("targets", []):
        fail(f"target {target!r} is not in the version contract")
    required = required or ["lib/cmake/llvm/LLVMConfig.cmake", "lib/cmake/lld/LLDConfig.cmake"]
    require_artifacts(root, required)
    metadata = metadata_for(target, args.tag, versions, root, required)
    write_json(root / "sdk-metadata.json", metadata)
    output = Path(args.output_dir)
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
    merged = {
        "schema_version": 1,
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
