import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/update.yml"
MOCK_COMMAND = """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

command = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["TEST_CALLS"], "a") as calls:
    calls.write(json.dumps([command, *args]) + "\\n")
if command == "gh":
    if os.environ.get("GH_TOKEN") != "test-token":
        sys.exit("Missing authentication")
    print(os.environ["TEST_TAG"])
    sys.exit(int(os.environ.get("TEST_GH_EXIT", "0")))
if args == ["eval", "--raw", ".#darkreader.version"]:
    print("4.9.135")
    sys.exit(int(os.environ.get("TEST_EVAL_EXIT", "0")))
if args[0] == "run":
    sys.exit(int(os.environ.get("TEST_UPDATE_EXIT", "0")))
if args == ["build", ".#darkreader"]:
    sys.exit(int(os.environ.get("TEST_BUILD_EXIT", "0")))
sys.exit("Unexpected command")
"""


class UpdateWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workflow = WORKFLOW.read_text()
        cls.step = workflow.split("        id: update\n", 1)[1].split(
            "\n      - name:", 1
        )[0]
        cls.script = textwrap.dedent(cls.step.split("        run: |\n", 1)[1])

    def run_update(self, tag="v4.9.135", **overrides):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for command in ("gh", "nix"):
                executable = root / command
                executable.write_text(MOCK_COMMAND)
                executable.chmod(0o755)
            calls_file = root / "calls"
            output_file = root / "output"
            env = {
                **os.environ,
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "GH_TOKEN": "test-token",
                "GITHUB_OUTPUT": str(output_file),
                "TEST_CALLS": str(calls_file),
                "TEST_TAG": tag,
                **overrides,
            }
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail"],
                input=self.script,
                text=True,
                capture_output=True,
                env=env,
                timeout=10,
                check=False,
            )
            calls = [json.loads(line) for line in calls_file.read_text().splitlines()]
            outputs = output_file.read_text() if output_file.exists() else ""
        return result, calls, outputs

    def test_authenticated_lookup_and_strict_shell(self):
        self.assertIn("        shell: bash\n", self.step)
        self.assertIn("          GH_TOKEN: ${{ github.token }}\n", self.step)
        result, calls, outputs = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            calls,
            [
                ["nix", "eval", "--raw", ".#darkreader.version"],
                [
                    "gh", "release", "view", "--repo", "darkreader/darkreader",
                    "--json", "tagName", "--jq", ".tagName",
                ],
            ],
        )
        self.assertEqual(outputs, "changed=false\n")

    def test_new_release_updates_and_builds_before_reporting_change(self):
        for tag in ("v4.9.136", "4.9.136"):
            with self.subTest(tag=tag):
                result, calls, outputs = self.run_update(tag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    calls[2:],
                    [
                        [
                            "nix", "run", "nixpkgs#nix-update", "--", "--flake",
                            "--version", "4.9.136", "darkreader",
                        ],
                        ["nix", "build", ".#darkreader"],
                    ],
                )
                self.assertEqual(
                    outputs, "changed=true\ncurrent=4.9.135\nlatest=4.9.136\n"
                )

    def test_failed_release_lookup_never_updates(self):
        result, calls, outputs = self.run_update(TEST_GH_EXIT="22")
        self.assertEqual(result.returncode, 22)
        self.assertEqual(len(calls), 2)
        self.assertEqual(outputs, "")

    def test_invalid_release_tags_never_update(self):
        for tag in ("", "null", "v", "v4.9", "v4.9.136-rc1", "v4.9.136\nv4.9.137"):
            with self.subTest(tag=tag):
                result, calls, outputs = self.run_update(tag)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Invalid Dark Reader release tag:", result.stderr)
                self.assertEqual(len(calls), 2)
                self.assertEqual(outputs, "")

    def test_failed_package_evaluation_stops_before_lookup(self):
        result, calls, outputs = self.run_update(TEST_EVAL_EXIT="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls, [["nix", "eval", "--raw", ".#darkreader.version"]])
        self.assertEqual(outputs, "")

    def test_failed_update_never_builds_or_reports_change(self):
        result, calls, outputs = self.run_update("v4.9.136", TEST_UPDATE_EXIT="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(calls), 3)
        self.assertEqual(outputs, "")

    def test_failed_build_never_reports_change(self):
        result, calls, outputs = self.run_update("v4.9.136", TEST_BUILD_EXIT="1")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(calls[-1], ["nix", "build", ".#darkreader"])
        self.assertEqual(outputs, "")


if __name__ == "__main__":
    unittest.main()
