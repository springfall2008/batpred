#!/usr/bin/env python3
"""Tests for tools/contribution_terms.py and the contribution terms workflow that runs it.

Run directly with `python3 tools/test_contribution_terms.py`; nothing here touches GitHub.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
sys.path.insert(0, str(TOOLS))

import contribution_terms as terms  # noqa: E402

OWNER = "springfall2008"
TEMPLATE = (REPO / ".github" / "pull_request_template.md").read_text(encoding="utf-8")
WORKFLOW_PATH = REPO / ".github" / "workflows" / "contribution-terms.yml"
TICKED = terms.CHECKBOX_LINE.replace("- [ ]", "- [x]", 1)


def pr(body, login="contributor", user_type="User", state="open"):
    """Build a minimal pull request dict as the REST API returns it."""
    return {"body": body, "state": state, "user": {"login": login, "type": user_type}, "head": {"sha": "abc123"}}


class FindCheckboxTests(unittest.TestCase):
    """How the terms checkbox is found in a PR description."""

    def test_ticked(self):
        """A ticked box counts, whatever the case of the x and the list marker."""
        for line in (TICKED, TICKED.replace("[x]", "[X]"), TICKED.replace("- ", "* ", 1), "  " + TICKED):
            with self.subTest(line=line):
                self.assertTrue(terms.find_checkbox("Some description\n\n" + line + "\n"))

    def test_unticked(self):
        """An empty box is present but not ticked."""
        self.assertIs(terms.find_checkbox("Some description\n\n" + terms.CHECKBOX_LINE), False)

    def test_missing(self):
        """No box, an empty description or no description at all means the box is missing."""
        for body in ("Fixes the Tesla export band", "", None):
            with self.subTest(body=body):
                self.assertIsNone(terms.find_checkbox(body))

    def test_other_ticked_boxes_do_not_count(self):
        """A ticked box about something else does not accept the terms."""
        body = "- [x] I ran the tests\n" + terms.CHECKBOX_LINE
        self.assertIs(terms.find_checkbox(body), False)

    def test_ticked_note_about_clause_8_does_not_count(self):
        """A ticked item that mentions clause 8 without the consent statement does not accept the terms."""
        for note in ("- [x] I have read clause 8 of the Predbat licence", "- [x] Updated the docs for clause 8 of the Predbat licence"):
            with self.subTest(note=note):
                self.assertIs(terms.find_checkbox(note + "\n" + terms.CHECKBOX_LINE), False)
                self.assertIsNone(terms.find_checkbox(note))

    def test_spacing_and_case_do_not_matter(self):
        """A box whose line was re-spaced or re-cased still counts."""
        self.assertTrue(terms.find_checkbox(TICKED.replace(" this contribution", "  This   contribution")))

    def test_hard_wrapped_box_counts(self):
        """A box whose line was hard-wrapped onto continuation lines is still found, ticked or not."""
        for indent in ("", "  ", "      "):
            wrapped_ticked = TICKED.replace(" made under", "\n" + indent + "made under").replace(" (License.md)", "\n" + indent + "(License.md)")
            wrapped_unticked = terms.CHECKBOX_LINE.replace(" clause 8", "\n" + indent + "clause 8")
            with self.subTest(indent=len(indent)):
                self.assertTrue(terms.find_checkbox("Some description\n\n" + wrapped_ticked + "\n\nMore text"))
                self.assertIs(terms.find_checkbox(wrapped_unticked), False)
                self.assertEqual(terms.decide(pr(wrapped_ticked), OWNER)[0], "success")

    def test_wrapping_stops_at_a_blank_line_or_a_new_item(self):
        """Text after a blank line, or in the next list item, is not part of the box above it."""
        head, tail = "- [x] I agree that this contribution is made", "under clause 8 of the Predbat licence (License.md)"
        for body in (head + "\n\n" + tail, head + "\n- " + tail, head + "\n# " + tail, head + "\n> " + tail):
            with self.subTest(body=body):
                self.assertIsNone(terms.find_checkbox(body))

    def test_box_in_html_comment_does_not_count(self):
        """A ticked box hidden in an HTML comment is ignored."""
        self.assertIsNone(terms.find_checkbox("<!--\n" + TICKED + "\n-->\nSome description"))
        self.assertIs(terms.find_checkbox("<!-- " + TICKED + " -->\n" + terms.CHECKBOX_LINE), False)

    def test_terms_phrase_not_in_a_task_item(self):
        """Mentioning clause 8 in prose is not ticking the box."""
        self.assertIsNone(terms.find_checkbox("I agree to clause 8 of the Predbat licence."))

    def test_any_ticked_copy_counts(self):
        """If the box appears twice, a ticked copy counts."""
        self.assertTrue(terms.find_checkbox(terms.CHECKBOX_LINE + "\n" + TICKED))


class DecideTests(unittest.TestCase):
    """The status recorded for each kind of PR."""

    def test_owner_is_exempt(self):
        """The owner, who is the Licensor and runs the triage bot, needs no box."""
        state, description = terms.decide(pr("No box here", login=OWNER), OWNER)
        self.assertEqual(state, "success")
        self.assertIn(OWNER, description)

    def test_bots_are_exempt(self):
        """Bot accounts need no box, whether marked by type or by a [bot] login."""
        for login, user_type in (("Copilot", "Bot"), ("pre-commit-ci[bot]", "Bot"), ("dependabot[bot]", "User")):
            with self.subTest(login=login):
                state, _ = terms.decide(pr(None, login=login, user_type=user_type), OWNER)
                self.assertEqual(state, "success")

    def test_contributor_ticked(self):
        """A contributor who ticked the box passes."""
        self.assertEqual(terms.decide(pr(TICKED), OWNER)[0], "success")

    def test_contributor_unticked(self):
        """A contributor who has not ticked the box waits, and is told to tick it."""
        state, description = terms.decide(pr(terms.CHECKBOX_LINE), OWNER)
        self.assertEqual(state, "pending")
        self.assertIn("Tick", description)

    def test_contributor_without_box(self):
        """A PR opened without the template waits, and is told where to find the box."""
        state, description = terms.decide(pr("Fixes a bug"), OWNER)
        self.assertEqual(state, "pending")
        self.assertIn("docs/developing.md", description)

    def test_missing_user(self):
        """A PR with no user data is treated as a contributor, not exempt."""
        self.assertEqual(terms.decide({"body": None}, OWNER)[0], "pending")

    def test_descriptions_fit_a_commit_status(self):
        """Every description fits GitHub's 140-character limit for a status."""
        cases = [pr(TICKED), pr(terms.CHECKBOX_LINE), pr(None), pr(None, login=OWNER), pr(None, login="x" * 200 + "[bot]")]
        for case in cases:
            with self.subTest(case=case["user"]["login"][:20]):
                self.assertLessEqual(len(terms.decide(case, OWNER)[1]), terms.MAX_DESCRIPTION)


class CommentTests(unittest.TestCase):
    """The comment that asks for the box when the description does not have it."""

    def test_missing_box_asks_the_author(self):
        """A contributor's PR without the box gets a comment that names them and carries the marker."""
        comment = terms.comment_for(pr("Fixes a bug"), OWNER)
        self.assertTrue(comment.startswith(terms.COMMENT_MARKER))
        self.assertIn("@contributor", comment)

    def test_following_the_comment_passes(self):
        """The lines the comment gives to paste are found as they stand, and pass once ticked."""
        block = re.search(r"```text\n(.*?)```", terms.comment_for(pr("Fixes a bug"), OWNER), re.DOTALL).group(1)
        self.assertEqual(block.strip(), TEMPLATE.split("-->", 1)[1].strip())
        body = "Fixes a bug\n\n" + block
        self.assertIs(terms.find_checkbox(body), False)
        self.assertEqual(terms.decide(pr(body.replace("- [ ]", "- [x]")), OWNER)[0], "success")

    def test_no_comment_when_the_box_is_there(self):
        """A box that is present, ticked or not, needs no comment."""
        for body in (terms.CHECKBOX_LINE, TICKED):
            with self.subTest(body=body):
                self.assertIsNone(terms.comment_for(pr(body), OWNER))

    def test_no_comment_for_exempt_authors(self):
        """The owner and bots need no box, so are not asked for one."""
        self.assertIsNone(terms.comment_for(pr("No box", login=OWNER), OWNER))
        self.assertIsNone(terms.comment_for(pr(None, login="dependabot[bot]", user_type="Bot"), OWNER))

    def test_no_comment_on_a_closed_pr(self):
        """Editing the description of a closed or merged PR does not ask for the terms."""
        self.assertIsNone(terms.comment_for(pr("Fixes a bug", state="closed"), OWNER))

    def test_missing_user_is_not_mentioned(self):
        """A PR with no user data still gets the comment, without a broken mention."""
        comment = terms.comment_for({"body": None, "state": "open"}, OWNER)
        self.assertIn(terms.CHECKBOX_LINE, comment)
        self.assertNotIn("@", comment)


class TemplateAndDocsTests(unittest.TestCase):
    """The PR template and the contributor guide carry the box the check looks for."""

    def test_template_has_the_unticked_box(self):
        """The template's box is the documented line, unticked, so a new PR waits until it is ticked."""
        self.assertIn(terms.CHECKBOX_LINE, TEMPLATE)
        self.assertEqual(terms.decide(pr(TEMPLATE), OWNER)[0], "pending")

    def test_ticking_the_template_box_passes(self):
        """Ticking the box in the template is all a contributor has to do."""
        self.assertEqual(terms.decide(pr(TEMPLATE.replace("- [ ]", "- [x]")), OWNER)[0], "success")

    def test_docs_give_the_line_to_copy(self):
        """docs/developing.md has the line, for PRs opened without the template."""
        self.assertIn(terms.CHECKBOX_LINE, (REPO / "docs" / "developing.md").read_text(encoding="utf-8"))

    def test_template_points_at_a_real_docs_section(self):
        """Every section of docs/developing.md the template names is a heading there."""
        sections = re.findall(r'"([^"]+)" in docs/developing\.md', TEMPLATE)
        self.assertTrue(sections)
        headings = {line.lstrip("#").strip() for line in (REPO / "docs" / "developing.md").read_text(encoding="utf-8").splitlines() if line.startswith("#")}
        for section in sections:
            with self.subTest(section=section):
                self.assertIn(section, headings)


class CommandLineTests(unittest.TestCase):
    """The script as the workflow runs it."""

    def run_script(self, data):
        """Run the script on `data` saved as JSON and return its parsed output."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pr.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            out = subprocess.run([sys.executable, str(TOOLS / "contribution_terms.py"), path, OWNER], capture_output=True, text=True, check=True)
        return json.loads(out.stdout)

    def test_prints_state_and_description(self):
        """The output is JSON with the state and description the workflow posts."""
        self.assertEqual(self.run_script(pr(TICKED))["state"], "success")
        self.assertEqual(self.run_script(pr("no box"))["state"], "pending")

    def test_prints_the_comment_only_when_the_box_is_missing(self):
        """The output has the comment to post, or null when there is nothing to ask for."""
        self.assertIn(terms.CHECKBOX_LINE, self.run_script(pr("no box"))["comment"])
        self.assertIsNone(self.run_script(pr(TICKED))["comment"])

    def test_prints_the_marker(self):
        """--marker prints the marker the workflow looks for in earlier comments."""
        out = subprocess.run([sys.executable, str(TOOLS / "contribution_terms.py"), "--marker"], capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), terms.COMMENT_MARKER)

    def test_shell_characters_in_body_are_just_text(self):
        """A description full of shell syntax is read as text and changes nothing."""
        result = self.run_script(pr('$(touch /tmp/pwned) `id` "; rm -rf / #\n' + TICKED))
        self.assertEqual(result["state"], "success")

    def test_wrong_arguments(self):
        """Missing arguments fail with a usage message."""
        out = subprocess.run([sys.executable, str(TOOLS / "contribution_terms.py")], capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("usage", out.stderr)


class WorkflowTests(unittest.TestCase):
    """The workflow is wired up safely and records the status the ruleset will require."""

    @classmethod
    def setUpClass(cls):
        """Load the workflow once."""
        cls.text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        # PyYAML reads the bare key `on` as the boolean True
        cls.triggers = cls.workflow.get("on", cls.workflow.get(True))
        cls.job = cls.workflow["jobs"]["evaluate"]

    def test_triggers(self):
        """It runs on pull_request_target for new PRs, description edits, reopens and pushes."""
        self.assertEqual(set(self.triggers), {"pull_request_target"})
        self.assertEqual(set(self.triggers["pull_request_target"]["types"]), {"opened", "edited", "reopened", "synchronize"})

    def test_records_the_contribution_terms_status(self):
        """The status context is contribution-terms, and the job's own check has a different name."""
        run = self.job["steps"][-1]["run"]
        self.assertIn("context=contribution-terms", run)
        self.assertNotEqual(self.job["name"], "contribution-terms")

    def test_never_checks_out_pr_code(self):
        """Only main's copy of the script is checked out, never the PR's head."""
        checkout = self.job["steps"][0]
        self.assertTrue(checkout["uses"].startswith("actions/checkout@"))
        self.assertNotIn("ref", checkout.get("with", {}))
        self.assertEqual(checkout["with"]["sparse-checkout"], "tools/contribution_terms.py")

    def test_description_never_reaches_the_shell(self):
        """The PR description and title are never interpolated into the workflow."""
        for field in ("pull_request.body", "pull_request.title", "pull_request.head.ref"):
            self.assertNotIn(field, self.text)

    def test_runs_for_one_pr_queue(self):
        """Runs for one PR are queued, not run side by side or cancelled mid-run."""
        self.assertIn("github.event.pull_request.number", self.workflow["concurrency"]["group"])
        self.assertFalse(self.workflow["concurrency"]["cancel-in-progress"])

    def test_least_privilege(self):
        """The token can write statuses and comment on the PR, and cannot change the repository's contents."""
        self.assertEqual(self.workflow["permissions"], {"contents": "read", "pull-requests": "write", "statuses": "write"})


# Stands in for `gh api` in the workflow's script: serves the PR and its comments from $FAKE_STATE, records
# status and comment posts, and fails status posts, comment reads or comment posts when told to, standing
# in for an API error
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys

path = os.environ["FAKE_STATE"]
st = json.load(open(path))
args = sys.argv[2:]
endpoint, fields = next(a for a in args if a.startswith("repos/")), {}
for i, a in enumerate(args):
    if a in ("-f", "-F"):
        key, _, value = args[i + 1].partition("=")
        fields[key] = open(value[1:]).read() if a == "-F" and value.startswith("@") else value
st["calls"].append(endpoint)
if endpoint == "repos/" + os.environ["GH_REPO"] + "/pulls/" + os.environ["PR_NUMBER"]:
    print(json.dumps(st["pr"]))
elif endpoint.startswith("repos/" + os.environ["GH_REPO"] + "/statuses/"):
    if st["fail_status"] > 0:
        st["fail_status"] -= 1
        json.dump(st, open(path, "w"))
        sys.exit("fake gh: HTTP 502")
    if len(fields.get("description", "")) > 140:
        sys.exit("fake gh: HTTP 422 description is too long")
    st["statuses"].append(dict(fields, sha=endpoint.rsplit("/", 1)[1]))
    print("{}")
elif endpoint == "repos/" + os.environ["GH_REPO"] + "/issues/" + os.environ["PR_NUMBER"] + "/comments":
    if st["fail_comments"] == ("post" if fields else "read"):
        json.dump(st, open(path, "w"))
        sys.exit("fake gh: HTTP 502")
    if fields:
        st["comments"].append(fields["body"])
    else:
        print("\\n".join(st["comments"]))
else:
    sys.exit("fake gh: unhandled " + endpoint)
json.dump(st, open(path, "w"))
"""


class WorkflowScriptTests(unittest.TestCase):
    """Run the workflow's shell script exactly as written, under bash, against a fake gh.

    The workflow only ever runs from main, so it cannot be tried on a PR before merging; these
    tests are the pre-merge check that it reads the PR and records the status on the head commit.
    Needs bash and jq on PATH, as the GitHub runner has.
    """

    @classmethod
    def setUpClass(cls):
        """Extract the script from the workflow and write the fake gh and a no-op sleep."""
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        cls.script = workflow["jobs"]["evaluate"]["steps"][-1]["run"]
        cls.tmp = tempfile.TemporaryDirectory()
        cls.bin_dir = Path(cls.tmp.name) / "bin"
        cls.bin_dir.mkdir()
        (cls.bin_dir / "gh").write_text(FAKE_GH)
        (cls.bin_dir / "sleep").write_text("#!/bin/sh\nexit 0\n")
        for tool in ("gh", "sleep"):
            (cls.bin_dir / tool).chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        """Remove the temporary directory."""
        cls.tmp.cleanup()

    def run_workflow(self, pull, fail_status=0, comments=(), fail_comments=None):
        """Run the script once for `pull` and return the fake GitHub's state and the script's output."""
        runner_temp = Path(self.tmp.name) / "runner"
        runner_temp.mkdir(exist_ok=True)
        path = Path(self.tmp.name) / "state.json"
        path.write_text(json.dumps({"pr": pull, "statuses": [], "calls": [], "fail_status": fail_status, "comments": list(comments), "fail_comments": fail_comments}))
        env = dict(
            os.environ,
            PATH=f"{self.bin_dir}:{os.environ['PATH']}",
            FAKE_STATE=str(path),
            RUNNER_TEMP=str(runner_temp),
            GITHUB_REPOSITORY_OWNER=OWNER,
            GH_REPO=f"{OWNER}/batpred",
            PR_NUMBER="7",
            TERMS_URL="https://github.com/springfall2008/batpred/blob/main/License.md",
        )
        # The runner's default shell for a run step is bash -e, run from the checkout's root
        result = subprocess.run(["bash", "-e", "-c", self.script], cwd=REPO, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        state = json.loads(path.read_text())
        state["output"] = result.stdout
        return state

    def only_status(self, state):
        """Return the one status the run recorded, checking it is the contribution-terms status on the head commit."""
        self.assertEqual(len(state["statuses"]), 1, state)
        status = state["statuses"][0]
        self.assertEqual(status["sha"], state["pr"]["head"]["sha"])
        self.assertEqual(status["context"], "contribution-terms")
        return status

    def test_ticked_box_records_success_on_the_head_commit(self):
        """A ticked box records a success contribution-terms status on the PR's head commit."""
        state = self.run_workflow(pr(TICKED))
        self.assertIn(f"repos/{OWNER}/batpred/pulls/7", state["calls"])
        status = self.only_status(state)
        self.assertEqual(status["sha"], "abc123")
        self.assertEqual(status["context"], "contribution-terms")
        self.assertEqual(status["state"], "success")
        self.assertEqual(status["target_url"], "https://github.com/springfall2008/batpred/blob/main/License.md")

    def test_unticked_box_records_pending(self):
        """An unticked box records a pending status telling the contributor to tick it."""
        status = self.only_status(self.run_workflow(pr(terms.CHECKBOX_LINE)))
        self.assertEqual(status["state"], "pending")
        self.assertIn("Tick", status["description"])

    def test_owner_records_success(self):
        """A PR opened by the owner records success with no box."""
        self.assertEqual(self.only_status(self.run_workflow(pr("No box", login=OWNER)))["state"], "success")

    def test_failed_status_post_is_retried(self):
        """A status post that fails once is retried and recorded."""
        self.assertEqual(self.only_status(self.run_workflow(pr(TICKED), fail_status=1))["state"], "success")

    def test_status_post_failing_twice_warns_without_failing(self):
        """A status post that fails twice leaves a warning and does not fail the job."""
        state = self.run_workflow(pr(TICKED), fail_status=2)
        self.assertEqual(state["statuses"], [])
        self.assertIn("::warning::", state["output"])

    def test_missing_box_is_asked_for_once(self):
        """A PR without the box gets one comment, and a later run does not repeat it."""
        first = self.run_workflow(pr("Fixes a bug"), comments=["Nice work"])
        self.assertEqual(self.only_status(first)["state"], "pending")
        self.assertEqual(len(first["comments"]), 2, first)
        self.assertEqual(first["comments"][1].strip(), terms.comment_for(pr("Fixes a bug"), OWNER).strip())
        second = self.run_workflow(pr("Fixes a bug, edited"), comments=first["comments"])
        self.assertEqual(second["comments"], first["comments"])
        self.only_status(second)

    def test_no_comment_when_nothing_is_missing(self):
        """No comment is read or posted when the box is there, the author is exempt or the PR is closed."""
        for pull in (pr(TICKED), pr(terms.CHECKBOX_LINE), pr("No box", login=OWNER), pr("No box", state="closed")):
            with self.subTest(pull=pull):
                state = self.run_workflow(pull)
                self.assertEqual(state["comments"], [])
                self.assertFalse([call for call in state["calls"] if call.endswith("/comments")])

    def test_comment_error_warns_without_failing(self):
        """An API error over the comment leaves a warning, posts nothing and still records the status."""
        for step in ("read", "post"):
            with self.subTest(step=step):
                state = self.run_workflow(pr("Fixes a bug"), fail_comments=step)
                self.assertEqual(state["comments"], [])
                self.assertIn("::warning::", state["output"])
                self.assertEqual(self.only_status(state)["state"], "pending")

    def test_shell_syntax_in_the_description_is_not_run(self):
        """A description full of shell syntax is never executed by the workflow's shell."""
        marker = Path(self.tmp.name) / "pwned"
        body = f'$(touch {marker}) `touch {marker}` "; touch {marker} #\n' + TICKED
        status = self.only_status(self.run_workflow(pr(body)))
        self.assertEqual(status["state"], "success")
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
