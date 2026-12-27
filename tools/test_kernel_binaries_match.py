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


def isolated_env(**extra):
    """
    The environment for git here and for the script: no GIT_* variables (a pre-commit hook exports GIT_DIR and
    GIT_INDEX_FILE, which would point git at the caller's repository) and no global or system config (a developer's
    commit.gpgsign would sign or block the commits, and core.hooksPath would run their hooks on them).
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", **extra)
    return env


def git(cwd, *args):
    """Run git in cwd, isolated from the caller's git config and environment, and return its stdout."""
    command = ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args]
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, text=True, env=isolated_env()).stdout.strip()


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
        self.env = isolated_env(PATH="{}:{}".format(bin_dir, os.environ["PATH"]), FAKE_ZIG_LOG=str(self.zig_log))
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
        # Byte-identity is only established for the Linux x86-64 build CI does, so the message says where to build
        self.assertIn("on Linux x86-64", result.stdout)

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
            "apps/predbat/helper.SO",
            "apps/predbat/helper.Dylib",
            # A path made of kernel file names joined by a space must not pass as a kernel file
            "apps/predbat/prediction_kernel_lib_x86_64.so apps/predbat/prediction_kernel_lib_aarch64.so",
            "apps/predbat/prediction_kernel.cpp apps/predbat/build_kernel_cross.sh",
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
                # The path is printed with printf %q, which escapes a space as "\ "
                self.assertIn("::error::{} is a native library".format(extra.replace(" ", "\\ ")), result.stdout)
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
        self.assertIn("::error::apps/predbat/prediction_kernel_lib.so is a native library", result.stdout)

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

    def test_a_diff_that_cannot_be_read_fails(self):
        """If the PR's files cannot be listed (here, a base commit that does not exist) the check fails rather than checking nothing."""
        commit = self.commit()
        result = self.run_check(commit, base="0" * 40)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error::Could not list the files the PR changes", result.stdout)
        self.assertEqual(self.builds_run(), [])

    def add_and_check(self, name, content):
        """Commit one extra file on top of a fresh base and run the check on it."""
        self.zig_log.unlink(missing_ok=True)
        self.base = self.commit_base()
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        git(self.repo, "add", "-f", "-A")
        git(self.repo, "commit", "-q", "-m", "adds a file")
        return self.run_check(git(self.repo, "rev-parse", "HEAD"))

    def test_library_with_a_name_git_would_quote_is_caught(self):
        """A library whose name git quotes (a backslash, a quote or non-ASCII) is still seen, as paths are read NUL-separated."""
        for name in ["apps/predbat/evil\\.so", 'apps/predbat/odd"name.so', "apps/predbat/caf\u00e9.so"]:
            with self.subTest(name=name):
                result = self.add_and_check(name, b"\x7fELF not a real library")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("is a native library", result.stdout)
                self.assertEqual(self.builds_run(), [])

    def test_compiled_python_is_caught(self):
        """
        A .pyc fails the check by its name, as its header is version-specific bytecode, not a library header: a lone
        name.pyc is imported as name, and an unchecked-hash one in __pycache__ replaces a module's code.
        """
        bytecode = b"\xf3\x0d\x0d\x0a" + b"\x00" * 12 + b"compiled module"
        for name in ["apps/predbat/foo.pyc", "apps/predbat/__pycache__/utils.cpython-313.pyc", "apps/predbat/Foo.PYC"]:
            with self.subTest(name=name):
                result = self.add_and_check(name, bytecode)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("::error::{} is a native library".format(name), result.stdout)
                self.assertEqual(self.builds_run(), [])

    def test_library_with_an_innocent_name_is_caught_by_its_header(self):
        """A compiled library is caught by its first bytes whatever it is called: ELF, both Mach-O orders, fat Mach-O (32 and 64 bit, either byte order) and a Windows MZ."""
        for header in [b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf", b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca", b"MZ\x90\x00"]:
            with self.subTest(header=header):
                result = self.add_and_check("apps/predbat/data.bin", header + b"rest of the file")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("::error::apps/predbat/data.bin is a native library", result.stdout)

    def test_ordinary_files_are_not_flagged(self):
        """Text, JSON and an image are not mistaken for libraries, so the PR passes without building."""
        for name, content in [("docs/new.md", b"# Title\n"), ("apps/predbat/rates.json", b"{}\n"), ("docs/images/card.png", b"\x89PNG\r\n\x1a\n")]:
            with self.subTest(name=name):
                result = self.add_and_check(name, content)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(self.builds_run(), [])

    def test_git_is_isolated_from_the_callers_config(self):
        """Commits work under a developer's global config that signs every commit and sets a hooks path, as a pre-commit run may have."""
        home = self.tmp / "home"
        home.mkdir()
        (home / ".gitconfig").write_text("[commit]\n    gpgsign = true\n[gpg]\n    program = /bin/false\n[core]\n    hooksPath = /bin/false-hooks\n")
        saved = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            commit = self.commit()
            self.assertEqual(self.run_check(commit).returncode, 0)
        finally:
            os.environ["HOME"] = saved


class ReproducibleBuildTests(unittest.TestCase):
    """The macOS install name that keeps the build path out of the binaries, which the whole check relies on."""

    def test_build_script_gives_each_macos_library_a_fixed_install_name(self):
        """Both macOS build lines pass -install_name,@rpath/<its own file>; without it a Mach-O library records the path it was built at."""
        script = BUILD_SCRIPT.read_text(encoding="utf-8")
        for arch in ("darwin_arm64", "darwin_x86_64"):
            name = "prediction_kernel_lib_{}.so".format(arch)
            lines = [line for line in script.splitlines() if line.startswith("build ") and '"{}"'.format(name) in line]
            self.assertEqual(len(lines), 1, "expected one build line for {}".format(name))
            self.assertIn("-Wl,-install_name,@rpath/{}".format(name), lines[0])

    def test_committed_macos_binaries_carry_no_build_path(self):
        """The committed macOS binaries name themselves by @rpath and hold no absolute build path, so a build anywhere matches them."""
        for arch in ("darwin_arm64", "darwin_x86_64"):
            name = "prediction_kernel_lib_{}.so".format(arch)
            data = (REPO / "apps" / "predbat" / name).read_bytes()
            self.assertIn("@rpath/{}".format(name).encode(), data)
            for path in (b"/home/runner", b"/Users/", b"/tmp/"):
                self.assertNotIn(path, data, "{} contains the build path {}".format(name, path))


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
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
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

    def test_result_is_a_commit_status_not_the_check_run(self):
        """
        The result is a "kernel binaries match" commit status, which a fork's read-only workflows cannot post, and the
        job's own check run has a different name, so a check run a fork names "kernel binaries match" proves nothing.
        """
        job = self.workflow["jobs"]["kernel-binaries-match"]
        self.assertEqual(job["name"], "kernel binaries check")
        self.assertEqual(job["permissions"], {"contents": "read", "statuses": "write"})
        record = job["steps"][-1]
        # Only a fork PR gets a status from here: on a branch in this repository nothing was checked, so it posts nothing
        self.assertEqual(record["if"], "${{ !cancelled() && steps.files.outputs.needed == 'true' }}")
        self.assertIn("post_status || { sleep 2; post_status; }", record["run"])
        self.assertIn('statuses/$HEAD_SHA" -f state="$state" -f context="kernel binaries match"', record["run"])
        self.assertEqual(record["env"]["JOB_STATUS"], "${{ job.status }}")

    def test_review_rule_reads_the_status(self):
        """The PR review reads the commit status from github-actions[bot], and says a check run of that name is no evidence."""
        skill = (REPO / ".claude" / "skills" / "pr-review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("/statuses?per_page=100", skill)
        self.assertIn('select(.context == "kernel binaries match")', skill)
        self.assertIn("Accept it only from `github-actions[bot]`", skill)
        self.assertIn("A check run named `kernel binaries match` is not evidence", skill)
        self.assertNotIn("check_name=kernel%20binaries%20match", skill)

    def test_every_fork_pr_goes_through_the_script(self):
        """No shortcut from the API's file list, which stops at 3000 files and only gives names: only a branch in this repository skips."""
        decide = self.workflow["jobs"]["kernel-binaries-match"]["steps"][0]["run"]
        self.assertIn('[ "$HEAD_REPO" = "$REPO" ]', decide)
        self.assertIn('echo "needed=true"', decide)
        self.assertNotIn("pulls/", decide)
        self.assertNotIn("grep", decide)

    def test_kernel_binaries_owns_the_status_for_in_repo_branches(self):
        """
        kernel-binaries posts kernel binaries match after every rebuild, whether or not it pushed, on the commit it left
        at HEAD, with a retry, and only after the build and any push have succeeded.
        """
        code_quality = yaml.safe_load((REPO / ".github" / "workflows" / "code-quality.yml").read_text(encoding="utf-8"))
        job = code_quality["jobs"]["kernel-binaries"]
        self.assertEqual(job["permissions"].get("statuses"), "write")
        names = [step.get("name", step.get("uses", "")) for step in job["steps"]]
        self.assertLess(names.index("Cross-build prediction kernel binaries"), names.index("Commit updated kernel binaries"))
        run = [step for step in job["steps"] if step.get("name") == "Commit updated kernel binaries"][0]
        # Posted after the if/else, so an unchanged head gets it too, not only a pushed commit
        self.assertRegex(run["run"], r"git push\n\s*fi\n(?:\s*#[^\n]*\n)*\s*post_status\(\) \{")
        self.assertIn('statuses/$(git rev-parse HEAD)" -f state=success -f context="kernel binaries match"', run["run"])
        self.assertIn("post_status || { sleep 2; post_status; }", run["run"])
        self.assertEqual(run["env"]["GH_TOKEN"], "${{ github.token }}")

    def test_script_gets_the_merge_base_not_a_file_list(self):
        """The script is handed the head commit and its merge base, so it decides from git, not from the API's list."""
        steps = self.workflow["jobs"]["kernel-binaries-match"]["steps"]
        run = [step["run"] for step in steps if "kernel_binaries_match.sh" in step.get("run", "")][0]
        self.assertIn('"$HEAD_SHA" "$MERGE_BASE"', run)
        # gh --jq prints "null" for a missing field, so the empty-merge-base guard needs // empty to ever fire
        self.assertIn("--jq '.merge_base_commit.sha // empty'", self.text)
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
