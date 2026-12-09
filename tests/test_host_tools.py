import hashlib
import io
import json
import contextlib
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pack_host_tools

TAG = "llvm-23.1.6-host-tools-v1"
TARGETS = ("linux-aarch64", "linux-x86_64", "macos-arm64")
NATIVE_TARGET = {
    ("Linux", "aarch64"): "linux-aarch64",
    ("Linux", "arm64"): "linux-aarch64",
    ("Linux", "x86_64"): "linux-x86_64",
    ("Darwin", "arm64"): "macos-arm64",
}.get((platform.system(), platform.machine().lower()))
TOOLS = {
    "bin/clang", "bin/clang++", "bin/clang-23", "bin/llvm-ar", "bin/llvm-ranlib",
    "bin/llvm-objcopy", "bin/llvm-objdump", "bin/llvm-strip", "bin/llvm-nm",
    "bin/llvm-dwarfdump", "bin/llvm-as", "bin/opt", "bin/llvm-readobj",
    "bin/llvm-readelf", "bin/llvm-symbolizer",
}
RESOURCES = {
    "lib/clang", "lib/clang/23", "lib/clang/23/include", "lib/clang/23/include/fixture.h",
    "lib/clang/23/lib", "lib/clang/23/lib/builtins.a", "lib/clang/23/lib/fixture-link.h",
}
LINKS = {
    "bin/clang": "clang-23",
    "bin/clang++": "clang",
    "bin/llvm-ranlib": "llvm-ar",
    "bin/llvm-strip": "llvm-objcopy",
    "bin/llvm-readelf": "llvm-readobj",
    "lib/clang/23/lib/fixture-link.h": "../include/fixture.h",
}
EXECUTABLE = b'#!/bin/sh\nset -e\ntest "$1" = --version\nprintf "%s fixture version\\n" "${0##*/}"\n'


@unittest.skipUnless(shutil.which("tar") and shutil.which("zstd"), "requires tar and zstd")
class HostToolsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / "upstream.tar.zst"
        self.versions = self.root / "versions.json"
        self.output = self.root / "dist"
        self.work = self.root / "work"

    def fixture(self, *, links=None, missing=None, empty_resources=False, reverse=False, files=None):
        asset_root = "LLVM-23.1.6-Fixture"
        symlinks = {**LINKS, **(links or {})}
        members = TOOLS | RESOURCES | {"bin/clang-tidy", "lib/clang-other/fixture.h", "lib/libLLVM.so"}
        if missing:
            members.remove(missing)
        if empty_resources:
            members = members - RESOURCES | {"lib/clang"}
        raw = self.root / "upstream.tar"
        with tarfile.open(raw, "w") as tar:
            for name in sorted(members, reverse=reverse):
                info = tarfile.TarInfo(f"{asset_root}/{name}")
                info.mtime, info.uid, info.gid = (31, 10, 20) if reverse else (600, 99, 100)
                if name in symlinks:
                    info.type = tarfile.SYMTYPE
                    info.linkname = symlinks[name]
                    tar.addfile(info)
                elif name in {"lib/clang", "lib/clang/23", "lib/clang/23/include", "lib/clang/23/lib"}:
                    info.type = tarfile.DIRTYPE
                    info.mode = 0o750
                    tar.addfile(info)
                else:
                    mode, data = (0o751, EXECUTABLE) if name in TOOLS else (0o640, b"fixture\n")
                    info.mode, data = (files or {}).get(name, (mode, data))
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        subprocess.run(["zstd", "-qf", str(raw), "-o", str(self.archive)], check=True)
        asset = f"{asset_root}.tar.zst"
        digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        pins = {
            target: {
                "llvm_version": "23.1.6",
                "upstream_tag": "llvmorg-23.1.6",
                "upstream_asset": asset,
                "upstream_url": self.archive.as_uri(),
                "upstream_sha256": digest,
            }
            for target in TARGETS
        }
        versions = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))
        versions["host_tools"] = pins
        self.versions.write_text(json.dumps(versions), encoding="utf-8")
        return asset, digest

    def run_tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", str(ROOT / "scripts/pack_host_tools.py"), *map(str, args)],
            capture_output=True, text=True,
        )

    def pack(self, target="linux-x86_64", *, output=None, download=False):
        source = () if download else ("--archive-path", self.archive)
        return self.run_tool(
            "pack", "--target", target, "--version-file", self.versions, "--tag", TAG,
            "--output-dir", output or self.output, "--work-dir", self.work, *source,
        )

    def archive_for(self, target, output=None):
        return (output or self.output) / f"kova-host-tools-{TAG}-{target}.tar.zst"

    def test_pack_extracts_only_required_members_and_preserves_modes_and_links(self):
        asset, upstream_digest = self.fixture()
        target = NATIVE_TARGET or "linux-x86_64"
        result = self.pack(target)
        self.assertEqual(result.returncode, 0, result.stderr)
        if NATIVE_TARGET:
            self.assertIn("clang fixture version", result.stdout)
            self.assertIn("llvm-as fixture version", result.stdout)
        self.assertEqual(list(self.work.iterdir()), [])
        archive = self.archive_for(target)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        checksum = archive.with_name(f"{archive.name}.sha256")
        self.assertEqual(checksum.read_text(encoding="utf-8"), f"{digest}  {archive.name}\n")
        manifest = json.loads((self.output / f"{target}.manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest, {
            "schema_version": 1, "tag": TAG, "target": target, "llvm_version": "23.1.6",
            "upstream_asset": asset, "upstream_sha256": upstream_digest, "archive": archive.name,
            "sha256": digest, "bytes": archive.stat().st_size,
            "required_artifacts": manifest["required_artifacts"],
        })
        self.assertCountEqual(manifest["required_artifacts"], TOOLS | {"lib/clang"})

        raw = subprocess.check_output(["zstd", "-dc", str(archive)])
        with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
            self.assertEqual(tar.getnames(), sorted(TOOLS | RESOURCES | {"bin", "lib"}))
            for member in tar:
                self.assertEqual((member.mtime, member.uid, member.gid), (0, 0, 0))
            for name, destination in LINKS.items():
                self.assertTrue(tar.getmember(name).issym(), name)
                self.assertEqual(tar.getmember(name).linkname, destination)
            self.assertEqual(tar.getmember("bin/clang-23").mode, 0o751)
            self.assertEqual(tar.getmember("lib/clang/23/include").mode, 0o750)
            self.assertEqual(tar.getmember("lib/clang/23/include/fixture.h").mode, 0o640)

    def test_pack_rejects_incorrect_upstream_sha256_before_extraction(self):
        self.fixture()
        self.archive.write_bytes(b"wrong download")
        result = self.pack()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("upstream SHA-256 mismatch", result.stderr)
        self.assertFalse(self.output.exists())

    def test_pack_hashes_and_extracts_a_private_copy_of_the_archive(self):
        self.fixture()
        original = self.root / "external" / "upstream.tar.zst"
        original.parent.mkdir()
        shutil.copyfile(self.archive, original)
        self.archive.unlink()
        observed = []
        real_sha256_file = pack_host_tools.sha256_file
        real_extract = pack_host_tools.extract

        def intercept_hash(path):
            observed.append(path)
            digest = real_sha256_file(path)
            original.write_bytes(b"changed after staging")
            return digest

        def intercept_extract(path, *args, **kwargs):
            observed.append(path)
            self.assertNotEqual(path.resolve(), original.resolve())
            self.assertEqual(path.resolve(), observed[0].resolve())
            return real_extract(path, *args, **kwargs)

        args = SimpleNamespace(
            target="linux-x86_64",
            version_file=self.versions,
            archive_path=original,
            work_dir=self.work,
            output_dir=self.output,
            tag=TAG,
        )
        with contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(pack_host_tools, "sha256_file", intercept_hash), \
                mock.patch.object(pack_host_tools, "extract", intercept_extract):
            pack_host_tools.pack(args)
        self.assertEqual(original.read_bytes(), b"changed after staging")
        self.assertEqual(observed[0].parent, observed[1].parent)
        self.assertTrue(observed[0].resolve().is_relative_to(self.work.resolve()))
        self.assertTrue(observed[1].resolve().is_relative_to(self.work.resolve()))

    def test_pack_rejects_missing_or_nonexecutable_tools_and_empty_resources(self):
        cases = (
            ({"missing": "bin/llvm-nm"}, "bin/llvm-nm"),
            ({"files": {"bin/opt": (0o644, EXECUTABLE)}}, "non-executable required tool: bin/opt"),
            ({"empty_resources": True}, "empty resource directory: lib/clang"),
        )
        for options, error in cases:
            with self.subTest(options=options):
                self.fixture(**options)
                result = self.pack()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertFalse(self.output.exists())

    def test_pack_rejects_dangling_and_external_links(self):
        cases = (
            ("bin/clang", "clang-tidy", "dangling or invalid symlink bin/clang"),
            ("lib/clang/23/lib/fixture-link.h", "missing.h", "dangling or invalid symlink lib/clang/"),
            ("bin/clang", str(self.root), "symlink escapes the package: bin/clang"),
        )
        for path, destination, error in cases:
            with self.subTest(path=path, destination=destination):
                self.fixture(links={path: destination})
                result = self.pack()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertFalse(self.output.exists())

    @unittest.skipUnless(NATIVE_TARGET, "requires a supported native host")
    def test_pack_rejects_a_failed_native_smoke_check(self):
        self.fixture(files={"bin/llvm-as": (0o755, b"#!/bin/sh\nexit 17\n")})
        result = self.pack(NATIVE_TARGET)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("clang fixture version", result.stdout)
        self.assertIn("llvm-as", result.stderr)
        self.assertIn("exit status 17", result.stderr)
        self.assertFalse(self.output.exists())

    @unittest.skipUnless(shutil.which("curl"), "requires curl")
    def test_pack_is_reproducible_with_local_archive_and_download(self):
        _, first_digest = self.fixture()
        result = self.pack()
        self.assertEqual(result.returncode, 0, result.stderr)
        _, second_digest = self.fixture(reverse=True)
        self.assertNotEqual(first_digest, second_digest)
        second_dir = self.root / "repeated"
        result = self.pack(output=second_dir, download=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.archive_for("linux-x86_64").read_bytes(),
                         self.archive_for("linux-x86_64", second_dir).read_bytes())

    def test_merge_manifests_requires_all_targets_and_matching_tags(self):
        self.fixture()
        release = self.root / "release"

        def merge(tag):
            return self.run_tool("merge-manifests", "--input-dir", self.output, "--tag", tag,
                                 "--output-dir", release)

        result = merge(TAG)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing target manifests", result.stderr)
        self.assertFalse(release.exists())

        for target in reversed(TARGETS):
            result = self.pack(target)
            self.assertEqual(result.returncode, 0, result.stderr)
        result = merge("llvm-23.1.6-host-tools-v2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tag mismatch", result.stderr)
        self.assertFalse(release.exists())
        result = merge(TAG)
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = [json.loads((self.output / f"{target}.manifest.json").read_text(encoding="utf-8"))
                    for target in TARGETS]
        merged = json.loads((release / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(merged, {"schema_version": 1, "tag": TAG, "targets": expected})
        sums = "".join(f"{entry['sha256']}  {entry['archive']}\n" for entry in expected)
        self.assertEqual((release / "SHA256SUMS").read_text(encoding="utf-8"), sums)


if __name__ == "__main__":
    unittest.main()
