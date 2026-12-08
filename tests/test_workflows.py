import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


class WorkflowContractTests(unittest.TestCase):
    def load(self, name):
        return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))

    def test_ci_is_fast_and_runs_contract_suite(self):
        data = self.load("ci.yml")
        self.assertEqual(data[True]["pull_request"], None)
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python3 -B -m unittest discover -s tests -v", text)
        self.assertIn("--print-plan", text)
        self.assertIn("bash -n scripts/build_posix_sdk.sh", text)
        self.assertIn("yaml.safe_load", text)

    def test_build_sdk_has_four_target_matrix_and_publish_gate(self):
        data = self.load("build-sdk.yml")
        jobs = data["jobs"]
        self.assertIn("workflow_dispatch", data[True])
        self.assertEqual(data[True]["push"]["tags"], ["llvm-*"])
        matrix = jobs["build-posix"]["strategy"]["matrix"]["include"]
        self.assertEqual(
            {item["target"] for item in matrix},
            {"linux-x86_64", "linux-aarch64", "macos-arm64"},
        )
        self.assertEqual(jobs["build-windows"]["runs-on"], "windows-2022")
        self.assertEqual(set(jobs["publish"]["needs"]), {"build-posix", "build-windows"})
        self.assertIn("inputs.publish", str(jobs["publish"]["if"]))

    def test_workflow_contract_text(self):
        text = (ROOT / ".github" / "workflows" / "build-sdk.yml").read_text(encoding="utf-8")
        for required in (
            "ubuntu-24.04",
            "ubuntu-24.04-arm",
            "macos-15",
            "windows-2022",
            "producer-sdk-",
            "CC=clang-23",
            "CXX=clang++-23",
            "rm -rf",
            "verify_relocation.py",
            "merge-manifests",
            "sha256sum -c SHA256SUMS",
            "gh release create",
        ):
            self.assertIn(required, text)

    def test_producer_is_deleted_before_relocation_verification(self):
        text = (ROOT / ".github" / "workflows" / "build-sdk.yml").read_text(encoding="utf-8")
        linux_delete = text.index('rm -rf "$RUNNER_TEMP/producer-sdk-${{ matrix.target }}"')
        linux_verify = text.index("python3 scripts/verify_relocation.py", linux_delete)
        self.assertLess(linux_delete, linux_verify)
        windows_delete = text.index("Remove-Item -LiteralPath $producer -Recurse -Force")
        windows_verify = text.index("python scripts/verify_relocation.py", windows_delete)
        self.assertLess(windows_delete, windows_verify)

    def test_all_workflows_are_valid_yaml(self):
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            with self.subTest(path=path.name):
                yaml.safe_load(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
