import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = (
    "/" + "Users/",
    "/" + "private/" + "var",
    ".".join(("192", "168", "5", "4")),
    "Cat" + "Pot",
    "".join(("ifdu", "yue")),
)
GITHUB_REPOSITORY = re.compile(r"github\.com[/:]([\w.-]+)/([\w.-]+)")
UPSTREAM_GITHUB_OWNERS = {
    "musl": set(),
    "llvm-project": {"llvm"},
    "zlib": {"madler"},
    "zstd": {"facebook", "meta"},
    "aws-lc": {"aws"},
}


class RepositoryHygieneTests(unittest.TestCase):
    def test_aws_lc_pin_names_a_tagged_release(self):
        versions = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))
        version = versions["aws_lc_version"]
        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(versions["aws_lc_url"], f"https://github.com/aws/aws-lc/archive/refs/tags/v{version}.tar.gz")

    def test_upstream_archives_have_complete_sha256_pins(self):
        versions = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))
        for archive in ("musl", "zlib", "zstd", "llvm_src", "aws_lc", "llvm_windows"):
            with self.subTest(archive=archive):
                self.assertRegex(versions[f"{archive}_sha256"], r"\A[0-9a-fA-F]{64}\Z")

    def test_no_forbidden_strings_or_personal_source_mirrors(self):
        offenders = []
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file() or ".git" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8").casefold()
            except (UnicodeDecodeError, OSError):
                continue
            for needle in FORBIDDEN:
                if needle.casefold() in text:
                    offenders.append(f"{path.relative_to(ROOT)}: {needle}")
            for owner, name in GITHUB_REPOSITORY.findall(text):
                name = name.removesuffix(".git")
                if name in UPSTREAM_GITHUB_OWNERS and owner not in UPSTREAM_GITHUB_OWNERS[name]:
                    offenders.append(f"{path.relative_to(ROOT)}: GitHub source mirror {owner}/{name}")
        self.assertFalse(offenders, "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
