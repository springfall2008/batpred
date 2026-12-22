#!/usr/bin/env python3
"""Tests for the publish step of the frontend build workflow (.github/workflows/frontend-build.yml).

Runs the step's shell script exactly as it appears in the workflow, under bash, in a scratch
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


class PublishBundleTests(unittest.TestCase):
    """The publish step's decisions: push or not, clear the approval, open or close the PR."""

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
        steps = workflow("frontend-build.yml")["jobs"]["publish-bundle"]["steps"]
        script = next(step["run"] for step in steps if step.get("name") == "Open or update the rebuild PR")
        before = self.git("rev-parse", BRANCH, cwd=self.remote)
        result = subprocess.run(["bash", "-e", "-c", script], cwd=self.clone, env=env, capture_output=True, text=True)
        pushed = self.git("rev-parse", BRANCH, cwd=self.remote) != before
        return result.returncode, pushed, log.read_text()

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
