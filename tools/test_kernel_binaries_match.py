#!/usr/bin/env python3
"""Tests for .github/scripts/kernel_binaries_match.sh and the kernel binaries check workflow that runs it.

Run directly with `python3 tools/test_kernel_binaries_match.py`; nothing here touches GitHub or needs zig. Each
test builds a throwaway git repository holding a PR commit, and puts a fake zig on PATH that writes a
deterministic "binary" from the target and the source it is given, so a rebuild can be compared byte for byte.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / ".github" / "scripts" / "kernel_binaries_match.sh"
BUILD_SCRIPT = REPO / "apps" / "predbat" / "build_kernel_cross.sh"
WORKFLOW_PATH = REPO / ".github" / "workflows" / "kernel-binaries-check.yml"
ARCHES = ["x86_64", "aarch64", "armv7l", "i686", "darwin_arm64", "darwin_x86_64"]
BINARIES = ["apps/predbat/prediction_kernel_lib_{}.so".format(arch) for arch in ARCHES]

# Stands in for zig: "version" prints one, "c++ ... -target T -o OUT SRC" writes T and SRC's text to OUT and logs the call
FAKE_ZIG = """#!/bin/bash
if [ "$1" = "version" ]; then echo 0.16.0; exit 0; fi
target=""; out=""; src=""
while [ $# -gt 0 ]; do
    case "$1" in
        -target) target="$2"; shift 2 ;;
        -o) out="$2"; shift 2 ;;
        *.cpp) src="$1"; shift ;;
        *) shift ;;
    esac
done
echo "$target" >> "$FAKE_ZIG_LOG"
{ echo "built for $target from:"; cat "$src"; } > "$out"
"""


def git(cwd, *args):
    """Run git in cwd and return its stdout."""
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class KernelBinariesMatchTests(unittest.TestCase):
    """The rebuild-and-compare script, run against a temporary PR commit."""

    def setUp(self):
        """Make a git repository, a fake zig on PATH and a log of the builds it is asked for."""
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = self.tmp / "repo"
        (self.repo / "apps" / "predbat").mkdir(parents=True)
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "test")
        git(self.repo, "config", "user.email", "test@example.invalid")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        zig = bin_dir / "zig"
        zig.write_text(FAKE_ZIG)
        zig.chmod(0o755)
        self.zig_log = self.tmp / "zig.log"
        self.env = dict(os.environ, PATH="{}:{}".format(bin_dir, os.environ["PATH"]), FAKE_ZIG_LOG=str(self.zig_log))
        self.env.pop("ZIG", None)

    def build_with_fake_zig(self):
        """Build all six binaries from the repository's .cpp with the real build script and the fake zig."""
        shutil.copy(BUILD_SCRIPT, self.repo / "apps" / "predbat" / "build_kernel_cross.sh")
        subprocess.run(["bash", "apps/predbat/build_kernel_cross.sh"], cwd=self.repo, env=self.env, check=True, capture_output=True)
        os.remove(self.repo / "apps" / "predbat" / "build_kernel_cross.sh")
        self.zig_log.unlink(missing_ok=True)

    def commit(self, source="int kernel() { return 1; }\n", binaries=True, tamper=None, drop=None):
        """Commit a .cpp and (by default) the binaries built from it; tamper flips a byte in one, drop leaves one out."""
        (self.repo / "apps" / "predbat" / "prediction_kernel.cpp").write_text(source)
        if binaries:
            self.build_with_fake_zig()
            if tamper:
                path = self.repo / tamper
                data = bytearray(path.read_bytes())
                data[5] ^= 0x01
                path.write_bytes(bytes(data))
            if drop:
                os.remove(self.repo / drop)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "pr")
        return git(self.repo, "rev-parse", "HEAD")

    def run_check(self, commit, changed):
        """Run the script on commit with the given changed-file list, building with the real build script."""
        changed_file = self.tmp / "changed.txt"
        changed_file.write_text("".join(path + "\n" for path in changed))
        return subprocess.run(["bash", str(SCRIPT), commit, str(changed_file), str(BUILD_SCRIPT)], cwd=self.repo, env=self.env, capture_output=True, text=True)

    def builds_run(self):
        """The targets the fake zig was asked to build."""
        return self.zig_log.read_text().split() if self.zig_log.exists() else []

    def test_no_kernel_files_changed_passes_without_building(self):
        """A PR that touches no kernel source, build script or binary passes at once and builds nothing."""
        commit = self.commit()
        result = self.run_check(commit, ["docs/index.md", "apps/predbat/predbat.py", "apps/predbat/prediction_kernel.py"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing to check", result.stdout)
        self.assertEqual(self.builds_run(), [])

    def test_binaries_built_from_the_source_pass(self):
        """Binaries that are exactly what the PR's source builds to pass, all six compared."""
        commit = self.commit()
        result = self.run_check(commit, ["apps/predbat/prediction_kernel.cpp"] + BINARIES)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.builds_run()), 6)
        for name in BINARIES:
            self.assertIn("{} matches a rebuild from source".format(Path(name).name), result.stdout)

    def test_one_changed_byte_fails(self):
        """A single flipped byte in one binary fails the check and names that binary."""
        commit = self.commit(tamper="apps/predbat/prediction_kernel_lib_aarch64.so")
        result = self.run_check(commit, BINARIES)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error file=apps/predbat/prediction_kernel_lib_aarch64.so::", result.stdout)
        self.assertNotIn("::error file=apps/predbat/prediction_kernel_lib_x86_64.so::", result.stdout)

    def test_binaries_from_other_source_fail(self):
        """Binaries built from different source than the PR commits fail, every one of them."""
        self.commit()
        commit = self.commit(source="int kernel() { return 2; }\n", binaries=False)
        result = self.run_check(commit, ["apps/predbat/prediction_kernel.cpp"])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("::error file="), 6)

    def test_missing_binary_fails(self):
        """A binary absent from the PR commit fails the check and is named as missing."""
        commit = self.commit(drop="apps/predbat/prediction_kernel_lib_i686.so")
        result = self.run_check(commit, ["apps/predbat/prediction_kernel.cpp"])
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("prediction_kernel_lib_i686.so is missing from the PR", result.stdout)

    def test_each_kernel_file_alone_triggers_the_rebuild(self):
        """Changing any one kernel input or output - the source, the build script or any of the six binaries - rebuilds."""
        commit = self.commit()
        for path in ["apps/predbat/prediction_kernel.cpp", "apps/predbat/build_kernel_cross.sh"] + BINARIES:
            with self.subTest(path=path):
                self.zig_log.unlink(missing_ok=True)
                result = self.run_check(commit, [path])
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(self.builds_run()), 6, "changing {} alone did not rebuild".format(path))

    def test_failure_message_points_at_mains_build_script(self):
        """The failure message tells a contributor to build with main's copy of the script, and when to ask a maintainer."""
        commit = self.commit(tamper="apps/predbat/prediction_kernel_lib_x86_64.so")
        result = self.run_check(commit, BINARIES)
        self.assertIn("origin/main", result.stdout)
        self.assertIn("maintainer", result.stdout)


class WorkflowTests(unittest.TestCase):
    """The workflow file: what it runs, with what rights, and that it agrees with the script."""

    @classmethod
    def setUpClass(cls):
        """Load the workflow and the script once."""
        cls.text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.script = SCRIPT.read_text(encoding="utf-8")

    def triggers(self):
        """The workflow's on: block (PyYAML reads the bare key on as True)."""
        return self.workflow.get("on", self.workflow.get(True))

    def test_runs_mains_copy_on_pull_request_target_only(self):
        """Only pull_request_target, so the workflow and script that run are main's, never the PR's."""
        self.assertEqual(list(self.triggers()), ["pull_request_target"])

    def test_token_is_read_only(self):
        """The token can read and nothing more, and checkout keeps no credentials."""
        self.assertEqual(self.workflow["permissions"], {"contents": "read", "pull-requests": "read"})
        steps = self.workflow["jobs"]["kernel-binaries-match"]["steps"]
        checkouts = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout")]
        self.assertTrue(checkouts)
        for step in checkouts:
            self.assertIs(step["with"]["persist-credentials"], False)
            self.assertNotIn("ref", step["with"], "checkout must stay on main, not the PR's head")

    def test_builds_with_mains_script(self):
        """The rebuild uses the checked-out (main's) build script, not one read from the PR."""
        steps = self.workflow["jobs"]["kernel-binaries-match"]["steps"]
        run = [step["run"] for step in steps if "kernel_binaries_match.sh" in step.get("run", "")]
        self.assertEqual(len(run), 1)
        self.assertIn("apps/predbat/build_kernel_cross.sh", run[0])
        self.assertNotIn("git show", run[0])

    def test_check_name_matches_the_review_rule(self):
        """The check run name is the one the PR review looks for."""
        self.assertEqual(self.workflow["jobs"]["kernel-binaries-match"]["name"], "kernel binaries match")
        skill = (REPO / ".claude" / "skills" / "pr-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("`kernel binaries match`", skill)

    def test_workflow_and_script_select_the_same_files(self):
        """The workflow's early exit and the script use the same pattern, so neither skips a file the other checks."""
        pattern = re.compile(r"'(\^apps/predbat/\(prediction_kernel[^']*)'")
        self.assertEqual(pattern.findall(self.text), pattern.findall(self.script))
        self.assertEqual(len(pattern.findall(self.text)), 1)

    def test_zig_version_matches_kernel_binaries(self):
        """The rebuild uses the same zig as the kernel-binaries job that builds main's binaries."""
        version = re.compile(r"setup-zig@v2\s+(?:if:[^\n]*\s+)?with:\s+version:\s*(\S+)")
        code_quality = (REPO / ".github" / "workflows" / "code-quality.yml").read_text(encoding="utf-8")
        self.assertEqual(version.findall(self.text), version.findall(code_quality)[:1])

    def test_header_names_the_actions_policy(self):
        """The header says the workflow must be on the pull_request_target policy's include list, or it never runs."""
        self.assertIn("Allow pull_request_target for the label-only bot workflows", self.text)
        self.assertIn("startup_failure", self.text)


if __name__ == "__main__":
    unittest.main()
