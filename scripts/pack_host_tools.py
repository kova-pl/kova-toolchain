#!/usr/bin/env python3
"""Package the pinned Clang host tools and resource directory for release."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from relocate_and_pack import deterministic_tar, fail, load_json, sha256_file, write_json


TARGETS = {
    "linux-x86_64": ("Linux", "x86_64"),
    "linux-aarch64": ("Linux", "aarch64"),
    "macos-arm64": ("Darwin", "aarch64"),
}
TOOLS = (
    "clang", "clang++", "clang-23", "llvm-ar", "llvm-ranlib", "llvm-objcopy",
    "llvm-objdump", "llvm-strip", "llvm-nm", "llvm-dwarfdump", "llvm-as", "opt",
    "llvm-readobj", "llvm-readelf", "llvm-symbolizer",
)
RESOURCE_DIR = "lib/clang"
REQUIRED = [*(f"bin/{tool}" for tool in TOOLS), RESOURCE_DIR]
SCHEMA_VERSION = 1


def archive_name(tag: str, target: str) -> str:
    return f"kova-host-tools-{tag}-{target}.tar.zst"


def download(url: str, destination: Path) -> None:
    command = [
        "curl", "--fail", "--silent", "--show-error", "--location", "--retry", "3",
        "--retry-connrefused", "--connect-timeout", "30", "--output", str(destination),
    ]
    token = os.environ.get("GH_TOKEN")
    headers = None
    if token and urlsplit(url).hostname == "github.com":
        command.extend(["--header", "@-"])
        headers = f"Authorization: Bearer {token}\n"
    subprocess.run([*command, "--", url], input=headers, text=True, check=True)


def extract(archive: Path, asset_root: str, stage: Path) -> None:
    command = [
        "tar", "-xpf", "-", "-C", str(stage), "--strip-components=1", "--no-same-owner",
        *(f"{asset_root}/{path}" for path in REQUIRED),
    ]
    with subprocess.Popen(["zstd", "--long=30", "-dc", str(archive)], stdout=subprocess.PIPE) as zstd:
        with zstd.stdout as stream:
            subprocess.run(command, stdin=stream, check=True)
            # Tar can stop at its end marker before zstd finishes validating its frame.
            while stream.read(1024 * 1024):
                pass
        if zstd.wait():
            fail(f"zstd failed to decompress {archive.name}")


def verify_tree(stage: Path) -> None:
    for path in stage.rglob("*"):
        if path.is_symlink():
            try:
                destination = path.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                fail(f"dangling or invalid symlink {path.relative_to(stage)}: {exc}")
            if path.readlink().is_absolute() or not destination.is_relative_to(stage):
                fail(f"symlink escapes the package: {path.relative_to(stage)} -> {path.readlink()}")
        elif not (path.is_file() or path.is_dir()):
            fail(f"unsupported file type: {path.relative_to(stage)}")

    for tool in TOOLS:
        path = stage / "bin" / tool
        if not path.is_file() or not os.access(path, os.X_OK):
            fail(f"missing or non-executable required tool: bin/{tool}")

    resources = stage / RESOURCE_DIR
    if resources.is_symlink() or not resources.is_dir() or not any(
        path.is_file() for path in resources.rglob("*")
    ):
        fail(f"missing or empty resource directory: {RESOURCE_DIR}")


def smoke_test(stage: Path, target: str) -> None:
    machine = platform.machine().lower()
    machine = {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)
    if (platform.system(), machine) == TARGETS[target]:
        for tool in ("clang", "llvm-as"):
            subprocess.run([str(stage / "bin" / tool), "--version"], cwd=stage, check=True)


def pack(args: argparse.Namespace) -> None:
    target = args.target
    versions = load_json(args.version_file).get("host_tools", {}).get(target, {})
    asset = versions.get("upstream_asset", "")
    expected = versions.get("upstream_sha256", "")
    if not re.fullmatch(r"[A-Za-z0-9_.+-]+\.tar\.zst", asset) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        fail(f"invalid upstream asset or SHA-256 for {target} in {args.version_file}")
    if args.work_dir:
        args.work_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="kova-host-tools-", dir=args.work_dir) as work:
        work = Path(work).resolve()
        if args.archive_path is None:
            upstream = work / asset
            download(versions["upstream_url"], upstream)
        else:
            upstream = work / "upstream.tar.zst"
            shutil.copyfile(args.archive_path, upstream)
        digest = sha256_file(upstream)
        if digest != expected:
            fail(f"upstream SHA-256 mismatch for {asset}: expected {expected}, got {digest}")

        stage = work / "stage"
        # These two parent directories are implicit in the selective extraction.
        stage.mkdir()
        for directory in (stage / "bin", stage / "lib"):
            directory.mkdir()
            directory.chmod(0o755)
        extract(upstream, asset.removesuffix(".tar.zst"), stage)
        verify_tree(stage)
        smoke_test(stage, target)

        output = args.output_dir
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output) as pending:
            archive = Path(pending) / archive_name(args.tag, target)
            # The shared tar writer sorts paths, resets mtime and uses numeric root ownership.
            deterministic_tar(stage, archive, preserve_modes=True)
            digest = sha256_file(archive)
            checksum = archive.with_name(f"{archive.name}.sha256")
            checksum.write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
            manifest = {
                "schema_version": SCHEMA_VERSION,
                "tag": args.tag,
                "target": target,
                "llvm_version": versions["llvm_version"],
                "upstream_asset": asset,
                "upstream_sha256": expected,
                "archive": archive.name,
                "sha256": digest,
                "bytes": archive.stat().st_size,
                "required_artifacts": REQUIRED,
            }
            manifest_path = archive.with_name(f"{target}.manifest.json")
            write_json(manifest_path, manifest)
            for path in (archive, checksum, manifest_path):
                path.replace(output / path.name)
    print(json.dumps(manifest, indent=2, sort_keys=True))


def merge_manifests(args: argparse.Namespace) -> None:
    manifests = {}
    for path in sorted(args.input_dir.glob("*.manifest.json")):
        data = load_json(path)
        target = data.get("target")
        if target not in TARGETS or target in manifests or path.name != f"{target}.manifest.json":
            fail(f"unexpected target manifest: {path}")
        if data.get("schema_version") != SCHEMA_VERSION or data.get("tag") != args.tag:
            fail(f"schema version or tag mismatch in {path}")
        if data.get("archive") != archive_name(args.tag, target) or not re.fullmatch(r"[a-f0-9]{64}", data.get("sha256", "")):
            fail(f"invalid archive name or SHA-256 in {path}")
        manifests[target] = data

    missing = TARGETS.keys() - manifests.keys()
    if missing:
        fail(f"missing target manifests: {', '.join(sorted(missing))}")
    targets = [manifests[target] for target in sorted(manifests)]
    write_json(args.output_dir / "manifest.json", {
        "schema_version": SCHEMA_VERSION, "tag": args.tag, "targets": targets,
    })
    sums = "".join(f"{item['sha256']}  {item['archive']}\n" for item in targets)
    (args.output_dir / "SHA256SUMS").write_text(sums, encoding="utf-8")
    print(json.dumps({"tag": args.tag, "targets": sorted(manifests)}, indent=2, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    pack_parser = commands.add_parser("pack")
    pack_parser.add_argument("--target", choices=TARGETS, required=True)
    pack_parser.add_argument("--version-file", type=Path, required=True)
    pack_parser.add_argument("--archive-path", type=Path)
    pack_parser.add_argument("--work-dir", type=Path)
    pack_parser.set_defaults(func=pack)

    merge_parser = commands.add_parser("merge-manifests")
    merge_parser.add_argument("--input-dir", type=Path, required=True)
    merge_parser.set_defaults(func=merge_manifests)
    for command in (pack_parser, merge_parser):
        command.add_argument("--tag", required=True)
        command.add_argument("--output-dir", type=Path, required=True)

    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", args.tag):
        parser.error("--tag must be a single release tag suitable for an archive filename")
    try:
        args.func(args)
    except (OSError, subprocess.CalledProcessError, KeyError) as exc:
        fail(str(exc))


if __name__ == "__main__":
    main()
