import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = (
    "/" + "Users/",
    "/" + "private/" + "var",
    ".".join(("192", "168", "5", "4")),
    "Cat" + "Pot",
)


class RepositoryHygieneTests(unittest.TestCase):
    def test_aws_lc_pin_names_a_release_and_has_a_complete_sha256(self):
        versions = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))
        version = versions["aws_lc_version"]
        self.assertRegex(version, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(versions["aws_lc_url"], f"https://github.com/aws/aws-lc/archive/refs/tags/v{version}.tar.gz")
        self.assertRegex(versions["aws_lc_sha256"], r"^[0-9a-f]{64}$")

    def test_no_forbidden_strings(self):
        offenders = []
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file() or ".git" in path.parts:
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for needle in FORBIDDEN:
                if needle in text:
                    offenders.append(f"{path.relative_to(ROOT)}: {needle}")
        self.assertFalse(offenders, "\n".join(offenders))


if __name__ == "__main__":
    unittest.main()
