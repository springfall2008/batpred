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
        """Build all six binaries from the repository's .cpp with main's build script and the fake zig, leaving the repository's script alone."""
        build_dir = self.tmp / "build"
        (build_dir / "apps" / "predbat").mkdir(parents=True, exist_ok=True)
        shutil.copy(self.repo / "apps" / "predbat" / "prediction_kernel.cpp", build_dir / "apps" / "predbat" / "prediction_kernel.cpp")
        shutil.copy(BUILD_SCRIPT, build_dir / "apps" / "predbat" / "build_kernel_cross.sh")
        subprocess.run(["bash", "apps/predbat/build_kernel_cross.sh"], cwd=build_dir, env=self.env, check=True, capture_output=True)
        for name in BINARIES:
            shutil.copy(build_dir / name, self.repo / name)
        self.zig_log.unlink(missing_ok=True)

    def commit_base(self):
        """Commit a main-like base: a .cpp, the build script and the binaries built from them. Returns its hash."""
        (self.repo / "apps" / "predbat" / "prediction_kernel.cpp").write_text("int kernel() { return 0; }\n")
        self.build_with_fake_zig()
        shutil.copy(BUILD_SCRIPT, self.repo / "apps" / "predbat" / "build_kernel_cross.sh")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "base")
        return git(self.repo, "rev-parse", "HEAD")

    def commit(self, source="int kernel() { return 1; }\n", binaries=True, tamper=None, drop=None, other=None, script_change=False):
        """
        Commit a PR on top of the base: a .cpp and (by default) the binaries built from it. tamper flips a byte in one
        binary, drop deletes one, other also changes a non-kernel file and script_change edits the build script.
        """
        self.base = self.commit_base() if not hasattr(self, "base") else self.base
        (self.repo / "apps" / "predbat" / "prediction_kernel.cpp").write_text(source)
        if other:
            (self.repo / other).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / other).write_text("changed\n")
        if script_change:
            with open(self.repo / "apps" / "predbat" / "build_kernel_cross.sh", "a") as handle:
                handle.write("# changed by the PR\n")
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

    def run_check(self, commit, base=None):
        """Run the script on a PR commit against its base, building with main's build script."""
        return subprocess.run(["bash", str(SCRIPT), commit, base or self.base, str(BUILD_SCRIPT)], cwd=self.repo, env=self.env, capture_output=True, text=True)

    def builds_run(self):
        """The targets the fake zig was asked to build."""
        return self.zig_log.read_text().split() if self.zig_log.exists() else []

    def test_no_kernel_files_changed_passes_without_building(self):
        """A PR that touches no kernel source, build script or binary passes at once and builds nothing."""
        self.base = self.commit_base()
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "index.md").write_text("docs\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "docs only")
        result = self.run_check(git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing to check", result.stdout)
        self.assertEqual(self.builds_run(), [])

    def test_binaries_built_from_the_source_pass(self):
        """Binaries that are exactly what the PR's source builds to pass, all six compared."""
        commit = self.commit(other="docs/index.md")
        result = self.run_check(commit)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.builds_run()), 6)
        for name in BINARIES:
            self.assertIn("{} matches a rebuild from source".format(Path(name).name), result.stdout)

    def test_one_changed_byte_fails(self):
        """A single flipped byte in one binary fails the check and names that binary."""
        commit = self.commit(tamper="apps/predbat/prediction_kernel_lib_aarch64.so")
        result = self.run_check(commit)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error file=apps/predbat/prediction_kernel_lib_aarch64.so::", result.stdout)
        self.assertNotIn("::error file=apps/predbat/prediction_kernel_lib_x86_64.so::", result.stdout)

    def test_source_changed_without_new_binaries_fails(self):
        """A PR that changes the source but keeps the old binaries fails for all six."""
        commit = self.commit(source="int kernel() { return 2; }\n", binaries=False)
        result = self.run_check(commit)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("::error file="), 6)

    def test_missing_binary_fails(self):
        """A binary deleted by the PR fails the check and is named as missing."""
        commit = self.commit(drop="apps/predbat/prediction_kernel_lib_i686.so")
        result = self.run_check(commit)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("prediction_kernel_lib_i686.so is missing from the PR", result.stdout)

    def test_each_binary_changed_alone_is_rebuilt_and_caught(self):
        """A PR that changes only one binary, with no source change, is still rebuilt and that binary fails."""
        for name in BINARIES:
            with self.subTest(binary=name):
                self.base = self.commit_base()
                path = self.repo / name
                data = bytearray(path.read_bytes())
                data[5] ^= 0x01
                path.write_bytes(bytes(data))
                git(self.repo, "add", "-A")
                git(self.repo, "commit", "-q", "-m", "binary only")
                result = self.run_check(git(self.repo, "rev-parse", "HEAD"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(len(self.builds_run()), 6, "changing {} alone did not rebuild".format(name))
                self.assertIn("::error file={}::".format(name), result.stdout)

    def test_build_script_change_fails_without_building(self):
        """A PR that changes the build script fails at once, with or without new binaries, as main's script cannot verify it."""
        for binaries in (False, True):
            with self.subTest(binaries=binaries):
                self.zig_log.unlink(missing_ok=True)
                if hasattr(self, "base"):
                    del self.base
                commit = self.commit(source="int kernel() { return 0; }\n" if not binaries else "int kernel() { return 3; }\n", binaries=binaries, script_change=True)
                result = self.run_check(commit)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("::error file=apps/predbat/build_kernel_cross.sh::", result.stdout)
                self.assertIn("maintainer", result.stdout)
                self.assertEqual(self.builds_run(), [])

    def test_failure_message_points_at_mains_build_script(self):
        """The failure message tells a contributor to merge main and build with main's copy of the script."""
        commit = self.commit(tamper="apps/predbat/prediction_kernel_lib_x86_64.so")
        result = self.run_check(commit)
        self.assertIn("main's copy", result.stdout)
        # A fork contributor's origin is their fork, so the message names upstream main
        self.assertIn("springfall2008/batpred", result.stdout)
        self.assertNotIn("origin/main", result.stdout)

    def test_other_native_library_fails_without_building(self):
        """
        Any native library other than the six fails at once: the local build Predbat loads first, a seventh
        architecture, a Python extension module that would shadow a .py, and libraries elsewhere in the tree.
        """
        for extra in [
            "apps/predbat/prediction_kernel_lib.so",
            "apps/predbat/prediction_kernel_lib_riscv64.so",
            "apps/predbat/utils.cpython-313-x86_64-linux-gnu.so",
            "apps/predbat/utils.abi3.so",
            "tools/helper.dylib",
            "apps/predbat/extra.so.1",
            "apps/predbat/component.pyd",
        ]:
            with self.subTest(extra=extra):
                self.zig_log.unlink(missing_ok=True)
                self.base = self.commit_base()
                (self.repo / extra).parent.mkdir(parents=True, exist_ok=True)
                (self.repo / extra).write_bytes(b"\x7fELF not a real library")
                git(self.repo, "add", "-f", "-A")
                git(self.repo, "commit", "-q", "-m", "adds a library")
                result = self.run_check(git(self.repo, "rev-parse", "HEAD"))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("::error file={}::".format(extra), result.stdout)
                self.assertEqual(self.builds_run(), [])

    def test_genuine_rebuild_beside_other_library_still_fails(self):
        """Genuine kernel binaries do not excuse an extra native library added beside them."""
        commit_without = self.commit()
        (self.repo / "apps" / "predbat" / "prediction_kernel_lib.so").write_bytes(b"\x7fELF not a real library")
        git(self.repo, "add", "-f", "-A")
        git(self.repo, "commit", "-q", "-m", "adds the local build too")
        self.assertEqual(self.run_check(commit_without).returncode, 0)
        result = self.run_check(git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error file=apps/predbat/prediction_kernel_lib.so::", result.stdout)

    def test_deleting_an_unrelated_library_is_not_flagged(self):
        """Removing a native library the base had is not an addition, so it alone needs no check."""
        self.base = None
        (self.repo / "apps" / "predbat" / "prediction_kernel.cpp").write_text("int kernel() { return 0; }\n")
        self.build_with_fake_zig()
        shutil.copy(BUILD_SCRIPT, self.repo / "apps" / "predbat" / "build_kernel_cross.sh")
        (self.repo / "tools").mkdir(exist_ok=True)
        (self.repo / "tools" / "old.so").write_bytes(b"old")
        git(self.repo, "add", "-f", "-A")
        git(self.repo, "commit", "-q", "-m", "base with an old library")
        self.base = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "rm", "-q", "tools/old.so")
        git(self.repo, "commit", "-q", "-m", "removes it")
        result = self.run_check(git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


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

    def test_fast_path_pattern_covers_every_kernel_file(self):
        """The workflow's quick skip matches the source, the build script and any native library, and not ordinary files."""
        pattern = re.search(r"grep -qE '([^']+)'", self.text).group(1)
        native = ["apps/predbat/prediction_kernel_lib.so", "apps/predbat/utils.cpython-313-x86_64-linux-gnu.so", "tools/helper.dylib", "x/extra.so.1", "x/component.pyd", "x/thing.dll"]
        for path in ["apps/predbat/prediction_kernel.cpp", "apps/predbat/build_kernel_cross.sh"] + BINARIES + native:
            self.assertRegex(path, pattern)
        for path in ["apps/predbat/prediction_kernel.py", "apps/predbat/prediction.py", "docs/developing.md", "apps/predbat/solar.json"]:
            self.assertNotRegex(path, pattern)

    def test_fast_path_only_trusts_a_complete_file_list(self):
        """The quick skip needs the listed files to match the PR's changed_files count and stay under the API's 3000 cap."""
        self.assertIn("github.event.pull_request.changed_files", self.text)
        self.assertIn('[ "$listed" -eq "$CHANGED_COUNT" ]', self.text)
        self.assertIn('[ "$listed" -lt 3000 ]', self.text)

    def test_script_gets_the_merge_base_not_a_file_list(self):
        """The script is handed the head commit and its merge base, so it decides from git, not from the API's list."""
        steps = self.workflow["jobs"]["kernel-binaries-match"]["steps"]
        run = [step["run"] for step in steps if "kernel_binaries_match.sh" in step.get("run", "")][0]
        self.assertIn('"$HEAD_SHA" "$MERGE_BASE"', run)
        self.assertNotIn("changed.txt", run)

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
