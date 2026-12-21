import json
import re
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def tag_selected(tag, patterns):
    included = [pattern for pattern in patterns if not pattern.startswith("!")]
    excluded = [pattern[1:] for pattern in patterns if pattern.startswith("!")]
    return any(fnmatchcase(tag, pattern) for pattern in included) and not any(
        fnmatchcase(tag, pattern) for pattern in excluded
    )


class WorkflowContractTests(unittest.TestCase):
    def load(self, name):
        return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))

    def test_ci_is_fast_and_runs_contract_suite(self):
        data = self.load("ci.yml")
        self.assertEqual(data[True]["pull_request"], None)
        text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("python3 -B -m unittest discover -s tests -v", text)
        self.assertIn("--print-plan", text)
        self.assertIn("./scripts/build_windows_sdk.ps1 -PrintPlan", text)
        self.assertIn("bash -n scripts/build_posix_sdk.sh", text)
        self.assertIn("yaml.safe_load", text)

    def test_build_sdk_has_four_target_matrix_and_publish_gate(self):
        data = self.load("build-sdk.yml")
        jobs = data["jobs"]
        self.assertIn("workflow_dispatch", data[True])
        self.assertIn("llvm-23.1.6-sdk-v2", data[True]["workflow_dispatch"]["inputs"]["tag"]["description"])
        self.assertIn("tests/relocation_smoke/**", data[True]["pull_request"]["paths"])
        self.assertIn("toolchain.versions.json", data[True]["pull_request"]["paths"])
        self.assertIn("github.event.pull_request.number", data["env"]["RELEASE_TAG"])
        self.assertIn('[[ "$GITHUB_EVENT_NAME" == pull_request ]]', jobs["validate"]["steps"][0]["run"])
        self.assertEqual(data[True]["push"]["tags"], ["llvm-*-sdk-*", "!llvm-*-host-tools-*"])
        self.assertEqual(jobs["build-posix"]["needs"], "validate")
        self.assertEqual(jobs["build-windows"]["needs"], "validate")
        matrix = jobs["build-posix"]["strategy"]["matrix"]["include"]
        self.assertEqual(
            {item["target"] for item in matrix},
            {"linux-x86_64", "linux-aarch64", "macos-arm64"},
        )
        self.assertEqual(jobs["build-windows"]["runs-on"], "windows-2022")
        self.assertEqual(set(jobs["publish"]["needs"]), {"build-posix", "build-windows"})
        self.assertEqual(
            jobs["publish"]["if"],
            "github.event_name == 'push' || (github.event_name == 'workflow_dispatch' && inputs.publish)",
        )

    def test_release_tags_route_to_the_corresponding_workflow(self):
        host = self.load("build-host-tools.yml")[True]["push"]["tags"]
        sdk = self.load("build-sdk.yml")[True]["push"]["tags"]
        self.assertEqual(host, ["llvm-*-host-tools-*", "!llvm-*-sdk-*"])
        for tag, expected in (
            ("llvm-23.1.6-host-tools-v1", {"host-tools"}),
            ("llvm-23.1.6-sdk-v2", {"sdk"}),
            ("llvm-23.1.6-host-tools-sdk-v1", set()),
            ("llvm-23.1.6-sdk-host-tools-v1", set()),
            ("llvm-23.1.6", set()),
        ):
            with self.subTest(tag=tag):
                selected = {
                    workflow
                    for workflow, patterns in (("host-tools", host), ("sdk", sdk))
                    if tag_selected(tag, patterns)
                }
                self.assertEqual(selected, expected)

    def tag_validation_pattern(self, workflow):
        data = self.load(workflow)
        for job in data["jobs"].values():
            for step in job.get("steps", []):
                if step.get("name") != "Validate release tag":
                    continue
                match = re.search(r"=~ (\S+) \]\]", step["run"])
                self.assertIsNotNone(match)
                return match.group(1)
        self.fail(f"{workflow} has no release tag validation step")

    def test_manual_release_tags_are_strictly_mutually_exclusive(self):
        sdk_pattern = self.tag_validation_pattern("build-sdk.yml")
        host_pattern = self.tag_validation_pattern("build-host-tools.yml")
        self.assertEqual(sdk_pattern, r"^llvm-[0-9]+(\.[0-9]+)*-sdk-v[0-9]+$")
        self.assertEqual(host_pattern, r"^llvm-[0-9]+(\.[0-9]+)*-host-tools-v[0-9]+$")
        self.assertEqual(self.load("build-host-tools.yml")["jobs"]["build"]["needs"], "validate")

        for tag, sdk_valid, host_valid in (
            ("llvm-23.1.6-sdk-v2", True, False),
            ("llvm-23.1.6-host-tools-v1", False, True),
            ("llvm-23.1.6-host-tools-sdk-v1", False, False),
            ("llvm-23.1.6-sdk-host-tools-v1", False, False),
            ("llvm-23.1.6", False, False),
        ):
            with self.subTest(tag=tag):
                self.assertEqual(re.fullmatch(sdk_pattern, tag) is not None, sdk_valid)
                self.assertEqual(re.fullmatch(host_pattern, tag) is not None, host_valid)
                self.assertFalse(sdk_valid and host_valid)

    def test_host_tools_builds_all_pins_on_ubuntu_and_verifies_before_publishing(self):
        data = self.load("build-host-tools.yml")
        inputs = data[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["tag"]["type"], "string")
        self.assertTrue(inputs["tag"]["required"])
        self.assertEqual(inputs["publish"]["type"], "boolean")
        self.assertIs(inputs["publish"]["default"], False)

        jobs = data["jobs"]
        self.assertEqual(data["permissions"]["contents"], "read")
        self.assertEqual(jobs["build"]["runs-on"], "ubuntu-24.04")
        targets = jobs["build"]["strategy"]["matrix"]["target"]
        self.assertCountEqual(targets, ["linux-x86_64", "linux-aarch64", "macos-arm64"])
        pins = json.loads((ROOT / "toolchain.versions.json").read_text(encoding="utf-8"))["host_tools"]
        self.assertCountEqual(targets, pins)
        build_steps = jobs["build"]["steps"]
        self.assertTrue(any("pack_host_tools.py pack" in step.get("run", "") for step in build_steps))
        upload = next(step for step in build_steps if step.get("uses", "").startswith("actions/upload-artifact@"))
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        for suffix in (".tar.zst", ".tar.zst.sha256", ".manifest.json"):
            self.assertTrue(any(path.endswith(suffix) for path in upload["with"]["path"].splitlines()))

        publish = jobs["publish"]
        self.assertEqual(publish["needs"], "build")
        self.assertEqual(publish["if"], "github.event_name == 'push' || inputs.publish")
        self.assertEqual(publish["permissions"]["contents"], "write")
        commands = "\n".join(step.get("run", "") for step in publish["steps"])
        self.assertLess(commands.index("pack_host_tools.py merge-manifests"), commands.index("sha256sum -c SHA256SUMS"))
        self.assertLess(commands.index("sha256sum -c SHA256SUMS"), commands.index('gh release create "$RELEASE_TAG"'))
        self.assertIn('gh api "$tag_ref" --jq', commands)
        self.assertLess(commands.index('gh api "$tag_ref"'), commands.index('gh release create'))
        self.assertIn('repos/$GITHUB_REPOSITORY/git/ref/tags/$RELEASE_TAG', commands)
        self.assertIn('repos/$GITHUB_REPOSITORY/git/tags/$tag_commit"', commands)
        self.assertIn(
            'if [ "$tag_commit" != "$GITHUB_SHA" ]; then',
            commands,
        )
        self.assertIn('while [ "$object_type" = tag ]; do', commands)
        self.assertIn('if [ "$object_type" != commit ]; then', commands)
        self.assertIn('--target "$GITHUB_SHA"', commands)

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
            "choco install nasm",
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

    def test_ci_image_dockerfile_has_pinned_tools_and_sdk_layout(self):
        text = (ROOT / "docker" / "ci-linux-x64" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("FROM ubuntu:24.04", text)
        for package in (
            "cmake",
            "ninja-build",
            "g++",
            "ccache",
            "zstd",
            "libsqlite3-dev",
            "python3",
            "python3-venv",
            "git",
            "curl",
            "ca-certificates",
            "pkg-config",
            "xz-utils",
        ):
            with self.subTest(package=package):
                self.assertIn(package, text)
        self.assertIn("--no-install-recommends", text)
        self.assertIn("rm -rf /var/lib/apt/lists/*", text)
        self.assertIn("SCCACHE_VERSION=\"0.16.0\"", text)
        self.assertIn("sccache-v${SCCACHE_VERSION}-x86_64-unknown-linux-musl.tar.gz", text)
        self.assertIn("ORAS_VERSION=\"1.2.2\"", text)
        self.assertIn("oras-project/oras/releases/download", text)
        self.assertIn("sha256sum -c", text)
        for variable in (
            "LLVM_HOST_TOOLS_URL",
            "LLVM_HOST_TOOLS_SHA256",
            "KOVA_SDK_VERSION",
            "KOVA_SDK_URL",
            "KOVA_SDK_SHA256",
        ):
            with self.subTest(variable=variable):
                self.assertIn(f"ARG {variable}", text)
        self.assertIn("/opt/kova-host-tools/bin/clang", text)
        self.assertIn("/opt/kova-sdk/lib/cmake/llvm/LLVMConfig.cmake", text)
        for variable, value in (
            ("KOVA_HOST_TOOLS_DIR", "/opt/kova-host-tools"),
            ("KOVA_SDK_DIR", "/opt/kova-sdk"),
            ("LLVM_ROOT", "/opt/kova-sdk"),
            ("KOVA_STATIC_TOOLCHAIN", "ON"),
        ):
            with self.subTest(variable=variable):
                self.assertIn(f"{variable}={value}", text)

    def test_ci_image_workflow_builds_verifies_and_publishes_independently(self):
        data = self.load("build-ci-image.yml")
        self.assertEqual(data[True]["pull_request"]["paths"], [
            "docker/ci-linux-x64/**",
            ".github/workflows/build-ci-image.yml",
            "toolchain.versions.json",
        ])
        self.assertEqual(data[True]["push"]["branches"], ["main"])
        self.assertEqual(data[True]["push"]["paths"], data[True]["pull_request"]["paths"])
        self.assertEqual(data[True]["workflow_dispatch"]["inputs"]["tag"]["default"], "")
        self.assertEqual(data["permissions"], {"contents": "read", "packages": "write"})

        job = data["jobs"]["build-and-verify"]
        self.assertEqual(job["runs-on"], "ubuntu-24.04")
        uses = [step.get("uses", "") for step in job["steps"]]
        self.assertIn("actions/checkout@v6", uses)
        self.assertIn("docker/setup-buildx-action@v3", uses)
        self.assertIn("docker/login-action@v3", uses)
        checkout = next(step for step in job["steps"] if step.get("uses") == "actions/checkout@v6")
        self.assertFalse(checkout["with"]["persist-credentials"])
        login = next(step for step in job["steps"] if step.get("uses") == "docker/login-action@v3")
        self.assertEqual(login["if"], "github.event_name == 'push' || github.event_name == 'workflow_dispatch'")
        build = next(step for step in job["steps"] if step.get("uses") == "docker/build-push-action@v6")
        self.assertTrue(build["with"]["load"])
        self.assertFalse(build["with"]["push"])
        self.assertIn("LLVM_HOST_TOOLS_URL", build["with"]["build-args"])
        self.assertIn("LLVM_HOST_TOOLS_SHA256", build["with"]["build-args"])
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        for required in (
            "cmake --version",
            "ninja --version",
            "clang --version",
            "ld.lld --version",
            "sccache --version",
            "ccache --version",
            "oras version",
            "python3 --version",
            "test -f /usr/include/sqlite3.h",
            "test -f /opt/kova-sdk/lib/cmake/llvm/LLVMConfig.cmake",
            "test -f /opt/kova-host-tools/bin/clang",
            "KOVA_SDK_DIR",
            "KOVA_HOST_TOOLS_DIR",
            "LLVM_ROOT",
            "docker push \"$image:latest\"",
            "docker push \"$image:$image_tag\"",
        ):
            with self.subTest(required=required):
                self.assertIn(required, commands)
        self.assertNotIn("build-sdk.yml", commands)

    def test_all_workflows_are_valid_yaml(self):
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            with self.subTest(path=path.name):
                yaml.safe_load(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
