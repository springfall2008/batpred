#!/usr/bin/env python3
"""Tests for the publish-bundle job of the frontend build workflow (.github/workflows/frontend-build.yml).

Runs its shell steps exactly as they appear in the workflow, under bash, in a scratch
clone of a local remote and against a fake `gh`. Needs bash, git and jq on PATH, as the
GitHub runner has. Run directly with `python3 tools/test_publish_bundle.py`; nothing here
touches GitHub.
"""

import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
BRANCH = "ci/rebuild-ui-bundle"
BUNDLE = "apps/predbat/predbat_ui.js"

# Under a commit hook git exports GIT_INDEX_FILE and friends, which would point the scratch clone's
# commands at the real repository. The user's own git config (commit signing, say) stays out too
CLEAN_ENV = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")} | {"GIT_CONFIG_GLOBAL": os.devnull}

# Stands in for `gh`: logs each call and serves the PRs and their approval from $FAKE_STATE
FAKE_GH = textwrap.dedent('''\
    #!/usr/bin/env python3
    """Fake gh for the publish step tests."""
    import json, os, subprocess, sys

    args = sys.argv[1:]
    st = json.load(open(os.environ["FAKE_STATE"]))
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(" ".join(args) + "\\n")
    if args[:2] == ["pr", "list"]:
        sys.exit(subprocess.run(["jq", "-r", args[args.index("--jq") + 1]], input=json.dumps(st["prs"]), text=True).returncode)
    if args[:2] == ["pr", "view"]:
        print(json.dumps(st["view"]))
    if args[0] == "api" and st["fail_api"]:
        sys.exit("fake gh: HTTP 502")
    ''')


def workflow(name):
    """Return a parsed workflow file."""
    return yaml.safe_load((WORKFLOWS / name).read_text())


def step_script(name):
    """Return the shell script of a publish-bundle step."""
    steps = workflow("frontend-build.yml")["jobs"]["publish-bundle"]["steps"]
    return next(step["run"] for step in steps if step.get("name") == name)


class PublishBundleTests(unittest.TestCase):
    """The job's decisions: publish or not, push or not, clear the approval, open or close the PR."""

    def git(self, *args, cwd=None):
        """Run git in the scratch clone and return its output."""
        return subprocess.run(["git", *args], cwd=cwd or self.clone, env=CLEAN_ENV, check=True, capture_output=True, text=True).stdout.strip()

    def setUp(self):
        """Create a remote whose main holds bundle V0 and whose rebuild branch holds V1."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.remote = self.dir / "remote.git"
        self.clone = self.dir / "clone"
        self.git("init", "-q", "--bare", str(self.remote), cwd=self.dir)
        self.git("init", "-q", "-b", "main", str(self.clone), cwd=self.dir)
        self.git("config", "user.name", "test")
        self.git("config", "user.email", "test@example.com")
        self.git("remote", "add", "origin", str(self.remote))
        (self.clone / BUNDLE).parent.mkdir(parents=True)
        self.commit_bundle("V0")
        self.git("push", "-q", "origin", "main")
        self.git("checkout", "-q", "-b", "rebuild")
        self.commit_bundle("V1")
        self.git("push", "-q", "origin", f"rebuild:{BRANCH}")
        self.git("checkout", "-q", "main")
        gh = self.dir / "bin" / "gh"
        gh.parent.mkdir()
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)

    def commit_bundle(self, content):
        """Commit the bundle with this content on the current branch."""
        (self.clone / BUNDLE).write_text(content)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", content)

    def publish(self, bundle, prs=(), labels=(), auto_merge=None, fail_api=False):
        """Run the step on a freshly built bundle; return its exit code, whether it pushed, and its gh calls."""
        (self.clone / BUNDLE).write_text(bundle)
        state, log = self.dir / "state.json", self.dir / "log"
        log.write_text("")
        view = {"labels": [{"name": label} for label in labels], "autoMergeRequest": auto_merge}
        state.write_text(json.dumps({"prs": list(prs), "view": view, "fail_api": fail_api}))
        env = {
            **CLEAN_ENV,
            "PATH": f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_STATE": str(state),
            "FAKE_LOG": str(log),
            "GITHUB_REPOSITORY": "owner/repo",
            "BUNDLE_BRANCH": BRANCH,
        }
        script = step_script("Open or update the rebuild PR")
        before = self.git("rev-parse", BRANCH, cwd=self.remote)
        result = subprocess.run(["bash", "-e", "-c", script], cwd=self.clone, env=env, capture_output=True, text=True)
        pushed = self.git("rev-parse", BRANCH, cwd=self.remote) != before
        return result.returncode, pushed, log.read_text()

    def check_fresh(self, built_sha):
        """Run the freshness step in a shallow checkout of main, as the job has; return its exit code and output."""
        checkout, output = Path(tempfile.mkdtemp(dir=self.dir)), self.dir / "output"
        self.git("clone", "-q", "--depth=1", f"file://{self.remote}", "-b", "main", str(checkout), cwd=self.dir)
        output.write_text("")
        env = {**CLEAN_ENV, "BUILT_SHA": built_sha, "GITHUB_OUTPUT": str(output)}
        script = step_script("Check main's frontend source is the one that was built")
        result = subprocess.run(["bash", "-e", "-c", script], cwd=checkout, env=env, capture_output=True, text=True)
        return result.returncode, output.read_text()

    def move_main(self, path):
        """Push a commit to main that changes only this file; return the commit main was at before."""
        built_sha = self.git("rev-parse", "HEAD")
        (self.clone / path).parent.mkdir(parents=True, exist_ok=True)
        (self.clone / path).write_text("changed")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", path)
        self.git("push", "-q", "origin", "main")
        return built_sha

    def test_publishes_when_main_has_not_moved(self):
        """The usual case: main is still the commit that was built."""
        self.assertEqual(self.check_fresh(self.git("rev-parse", "HEAD")), (0, "publish=true\n"))

    def test_publishes_when_only_the_backend_moved(self):
        """A backend merge during the build leaves the bundle up to date."""
        self.assertEqual(self.check_fresh(self.move_main("apps/predbat/web.py")), (0, "publish=true\n"))

    def test_holds_back_when_the_frontend_moved(self):
        """A frontend merge during the build makes the artefact stale, and its own run publishes."""
        self.assertEqual(self.check_fresh(self.move_main("frontend/src/App.tsx")), (0, ""))

    def test_fails_when_the_built_commit_is_unknown(self):
        """A missing or unknown commit fails the job rather than skipping the publish quietly."""
        for built_sha in ("", "0" * 39 + "1"):
            with self.subTest(built_sha=built_sha):
                code, output = self.check_fresh(built_sha)
                self.assertNotEqual(code, 0)
                self.assertEqual(output, "")

    def test_new_bundle_clears_the_approval(self):
        """A new bundle on an approved PR removes the label and auto-merge, and keeps the PR."""
        code, pushed, calls = self.publish("V2", [{"number": 7, "isCrossRepository": False}], ["owner-approved"], {"enabledBy": {}})
        self.assertEqual((code, pushed), (0, True))
        self.assertIn("api -X DELETE repos/owner/repo/issues/7/labels/owner-approved", calls)
        self.assertIn("pr merge 7 --repo owner/repo --disable-auto", calls)
        self.assertNotIn("pr create", calls)

    def test_no_push_when_the_approval_cannot_be_cleared(self):
        """A failure to remove the label stops the step before the unseen bundle is pushed."""
        code, pushed, _ = self.publish("V2", [{"number": 7, "isCrossRepository": False}], ["owner-approved"], fail_api=True)
        self.assertNotEqual(code, 0)
        self.assertFalse(pushed)

    def test_unapproved_pr_is_only_pushed_to(self):
        """With no label and no auto-merge there is nothing to clear."""
        code, pushed, calls = self.publish("V2", [{"number": 7, "isCrossRepository": False}], ["other"])
        self.assertEqual((code, pushed), (0, True))
        self.assertNotIn("api ", calls)
        self.assertNotIn("pr merge", calls)

    def test_unchanged_bundle_keeps_the_approval(self):
        """The bundle the branch already holds is not pushed again, so the approval stands."""
        code, pushed, calls = self.publish("V1", [{"number": 7, "isCrossRepository": False}], ["owner-approved"])
        self.assertEqual((code, pushed), (0, False))
        self.assertNotIn("api ", calls)

    def test_opens_a_pr_when_only_a_fork_has_one(self):
        """A fork's PR from a branch of the same name does not count as the rebuild PR."""
        code, pushed, calls = self.publish("V2", [{"number": 9, "isCrossRepository": True}])
        self.assertEqual((code, pushed), (0, True))
        self.assertIn("pr create", calls)

    def test_closes_the_pr_when_main_already_matches(self):
        """A build equal to main's bundle closes the open PR and pushes nothing."""
        code, pushed, calls = self.publish("V0", [{"number": 7, "isCrossRepository": False}])
        self.assertEqual((code, pushed), (0, False))
        self.assertIn("pr close 7", calls)

    def test_clears_the_label_the_owner_gate_reads(self):
        """The label this step removes is the one owner-gate.yml counts as the owner's approval."""
        steps = workflow("owner-gate.yml")["jobs"]["evaluate"]["steps"]
        label = next(step["env"]["LABEL"] for step in steps if "LABEL" in step.get("env", {}))
        self.assertIn(f'/labels/{label}"', (WORKFLOWS / "frontend-build.yml").read_text())


if __name__ == "__main__":
    unittest.main()
