#!/usr/bin/env python3
"""Unit tests for tools/triage_daemon.py.

Runs standalone, not through coverage/run_all: the daemon has no dependency on
apps/predbat, so folding these into TEST_REGISTRY would be a layering violation.
Run directly with `python3 tools/test_triage_daemon.py`. Every gh/claude call is mocked, and
so is every git call but one: test_a_closing_reference_in_an_earlier_commit_is_flagged builds a
throwaway repository in the test's temporary clone directory and runs real git there, with the
caller's GIT_* variables and git config kept out. Nothing touches GitHub or a Claude Code session.
"""

import fnmatch
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import triage_daemon

# Captured before any test patches it, for the one test of the real function.
REAL_DAEMON_VERSION = triage_daemon.daemon_version


# What `gh pr list --json number` prints once the flush has opened its PR. The flush reads
# this to decide whether the queue may be consumed, so the tests need both shapes.
OPENED_PR_JSON = '[{"number": 4980}]'


def bash_rule_matches(rule, command):
    """Simulate Claude Code's Bash(...) permission-rule prefix-glob matching against a command."""
    pattern = rule.removeprefix("Bash(").removesuffix(")")
    return fnmatch.fnmatchcase(command, pattern)


class DaemonPathsTestCase(unittest.TestCase):
    """Base class that points the daemon's module-level paths at a scratch temp dir."""

    def setUp(self):
        """Create a scratch directory and patch the daemon's path constants onto it."""
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        base = Path(self.tmp_dir.name)
        self.state_file = base / "state.json"
        self.log_dir = base / "logs"
        self._patch("BASE_DIR", base)
        self._patch("STATE_FILE", self.state_file)
        self._patch("LOG_DIR", self.log_dir)
        self._patch("CLONE_DIR", base / "batpred")
        self._patch("SCRATCH_DIR", base / "scratch")
        self._patch("QUEUE_DIR", base / "journal-queue")
        # Derived at import time from a patched directory, so patching the directory alone
        # leaves these pointing at the operator's live bot directory - which is where these
        # tests were writing until JOURNAL_BODY_FILE was added here, and why a
        # missing-directory test could never fail. Any new PATH = <patched dir> / ...
        # constant needs adding here too.
        self._patch("GITNEXUS_RUNNER", base / "batpred" / ".gitnexus" / "run.cjs")
        self._patch("GITNEXUS_HEAD_FILE", base / "gitnexus-head")
        self._patch("MCP_CONFIG_FILE", base / "mcp-gitnexus.json")
        self._patch("MEMORY_ENV_FILE", base / "agent-memory.env")
        self._patch("JOURNAL_BODY_FILE", base / "scratch" / "journal-pr-body.md")

    def _patch(self, name, value):
        """Patch a module-level constant on triage_daemon for the duration of the test."""
        patcher = patch.object(triage_daemon, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)


class LoadSaveStateTests(DaemonPathsTestCase):
    """Characterisation tests for load_state()/save_state() - pre-existing, unchanged."""

    def test_save_then_load_round_trips(self):
        """A saved state dict is returned unchanged by a subsequent load."""
        triage_daemon.save_state({"last_processed": 42})
        self.assertEqual(triage_daemon.load_state(), {"last_processed": 42})

    def test_load_missing_file_returns_default(self):
        """With no state file yet, load_state() returns the zeroed default."""
        self.assertEqual(triage_daemon.load_state(), {"last_processed": 0})

    def test_load_corrupt_file_returns_default(self):
        """A truncated/corrupt state file is treated the same as a missing one."""
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text("{not valid json")
        self.assertEqual(triage_daemon.load_state(), {"last_processed": 0})


class IssueUrlTests(unittest.TestCase):
    """Tests for issue_url(), new - used to print an openable link when work starts."""

    def test_builds_the_github_issue_url(self):
        """Returns the standard GitHub issue URL for the configured repo."""
        self.assertEqual(triage_daemon.issue_url(4720), "https://github.com/springfall2008/batpred/issues/4720")


class PrUrlTests(unittest.TestCase):
    """Tests for pr_url(), new - used to print an openable link when work starts."""

    def test_builds_the_github_pr_url(self):
        """Returns the standard GitHub PR URL for the configured repo."""
        self.assertEqual(triage_daemon.pr_url(4720), "https://github.com/springfall2008/batpred/pull/4720")


class FetchNewIssuesTests(unittest.TestCase):
    """Characterisation tests for fetch_new_issues() - pre-existing, except for also
    requesting the title field (used to print an openable link when work starts)."""

    @patch("triage_daemon.subprocess.run")
    def test_filters_and_sorts_by_issue_number(self, mock_run):
        """Only issues newer than since_number are returned, sorted ascending."""
        mock_run.return_value = MagicMock(
            stdout=json.dumps(
                [
                    {"number": 10, "createdAt": "2026-01-01T00:00:00Z", "title": "Ten"},
                    {"number": 8, "createdAt": "2025-12-01T00:00:00Z", "title": "Eight"},
                    {"number": 12, "createdAt": "2026-02-01T00:00:00Z", "title": "Twelve"},
                ]
            )
        )
        result = triage_daemon.fetch_new_issues(9)
        self.assertEqual([issue["number"] for issue in result], [10, 12])

    @patch("triage_daemon.subprocess.run")
    def test_requests_the_title_field(self, mock_run):
        """Requests title alongside number/createdAt, so it's available to print without a second call."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        triage_daemon.fetch_new_issues(0)
        args = mock_run.call_args[0][0]
        json_fields = args[args.index("--json") + 1]
        self.assertIn("title", json_fields.split(","))


class FetchBotPrIssuesTests(unittest.TestCase):
    """Tests for fetch_bot_pr_issues(), new in the bot PR flow."""

    @patch("triage_daemon.subprocess.run")
    def test_queries_open_issues_labelled_bot_pr(self, mock_run):
        """Calls gh issue list scoped to the BOT_PR label and returns the parsed issues."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4720, "labels": [{"name": "BOT_PR"}, {"name": "BOT_TRIAGED"}], "title": "Solis TOU bit refused"}]))
        result = triage_daemon.fetch_bot_pr_issues()
        self.assertEqual(
            result,
            [{"number": 4720, "labels": [{"name": "BOT_PR"}, {"name": "BOT_TRIAGED"}], "title": "Solis TOU bit refused"}],
        )
        args = mock_run.call_args[0][0]
        self.assertIn("--label", args)
        self.assertEqual(args[args.index("--label") + 1], "BOT_PR")
        json_fields = args[args.index("--json") + 1]
        self.assertIn("title", json_fields.split(","))

    @patch("triage_daemon.subprocess.run")
    def test_requests_a_generous_limit(self, mock_run):
        """gh issue list defaults to 30 results; request enough that BOT_PR issues aren't silently dropped."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        triage_daemon.fetch_bot_pr_issues()
        args = mock_run.call_args[0][0]
        self.assertIn("--limit", args)


class EnsureTriagedTests(unittest.TestCase):
    """Tests for the BOT_PR precondition check, new in the bot PR flow."""

    def test_is_already_triaged_true_when_label_present(self):
        """BOT_TRIAGED anywhere in the label list is detected."""
        self.assertTrue(triage_daemon.is_already_triaged([{"name": "bug"}, {"name": "BOT_TRIAGED"}]))

    def test_is_already_triaged_false_when_label_absent(self):
        """A label list without BOT_TRIAGED is not mistaken for one."""
        self.assertFalse(triage_daemon.is_already_triaged([{"name": "bug"}]))

    @patch("triage_daemon.subprocess.run")
    def test_find_triage_comment_true_when_disclosure_present(self, mock_run):
        """A comment containing the triage disclosure line counts as already triaged."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"comments": [{"body": "This is an automated first-pass triage of..."}]}))
        self.assertTrue(triage_daemon.find_triage_comment(4720))

    @patch("triage_daemon.subprocess.run")
    def test_find_triage_comment_true_when_the_disclosure_opens_capitalised(self, mock_run):
        """The skill words its own opening line, and 46 of 62 sampled triage comments start with a
        capital A. A case-sensitive match missed them, so swapping BOT_TRIAGED for BOT_PR (#5964)
        or BOT_REVIEW (#5741) triaged the issue all over again; #5741 got a second comment."""
        for opening in ("🤖 Automated first-pass triage — a maintainer will review before any action is taken.", "**Automated first-pass triage** — a maintainer will review before any action is taken."):
            with self.subTest(opening=opening):
                mock_run.return_value = MagicMock(stdout=json.dumps({"comments": [{"body": opening + "\n\nClassification: **enhancement**"}]}))
                self.assertTrue(triage_daemon.find_triage_comment(4720))

    @patch("triage_daemon.subprocess.run")
    def test_find_triage_comment_false_when_no_match(self, mock_run):
        """Unrelated comments don't count as a triage comment."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"comments": [{"body": "thanks for the report"}]}))
        self.assertFalse(triage_daemon.find_triage_comment(4720))

    @patch("triage_daemon.subprocess.run")
    def test_find_triage_comment_scopes_to_repo(self, mock_run):
        """Always passes --repo explicitly - the daemon's cwd isn't guaranteed to be the clone."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"comments": []}))
        triage_daemon.find_triage_comment(4720)
        args = mock_run.call_args[0][0]
        self.assertIn("--repo", args)
        self.assertEqual(args[args.index("--repo") + 1], "springfall2008/batpred")

    @patch("triage_daemon.subprocess.run")
    def test_backfill_triaged_label_scopes_to_repo(self, mock_run):
        """Always passes --repo explicitly - the daemon's cwd isn't guaranteed to be the clone."""
        triage_daemon.backfill_triaged_label(4720)
        args = mock_run.call_args[0][0]
        self.assertIn("--repo", args)
        self.assertEqual(args[args.index("--repo") + 1], "springfall2008/batpred")

    @patch("triage_daemon.subprocess.run")
    def test_ensure_triaged_skips_lookup_when_label_present(self, mock_run):
        """With BOT_TRIAGED already on the issue, no gh calls are made at all."""
        result = triage_daemon.ensure_triaged(4720, [{"name": "BOT_TRIAGED"}])
        self.assertTrue(result)
        mock_run.assert_not_called()

    @patch("triage_daemon.backfill_triaged_label")
    @patch("triage_daemon.find_triage_comment", return_value=True)
    def test_ensure_triaged_backfills_when_comment_found(self, mock_find, mock_backfill):
        """An old issue with a triage comment but no label gets the label backfilled."""
        result = triage_daemon.ensure_triaged(4720, [{"name": "bug"}])
        self.assertTrue(result)
        mock_backfill.assert_called_once_with(4720)

    @patch("triage_daemon.backfill_triaged_label")
    @patch("triage_daemon.find_triage_comment", return_value=False)
    def test_ensure_triaged_false_when_neither_found(self, mock_find, mock_backfill):
        """No label and no comment means /issue-triage still needs to run."""
        result = triage_daemon.ensure_triaged(4720, [{"name": "bug"}])
        self.assertFalse(result)
        mock_backfill.assert_not_called()


class DuplicateGuardTests(unittest.TestCase):
    """Tests for the duplicate-work guard, new in the bot PR flow."""

    def test_search_query_uses_quoted_fixes_phrase(self):
        """The query searches the exact quoted phrase, not a bare issue number."""
        self.assertEqual(triage_daemon.build_duplicate_search_query(4720), '"Fixes #4720" in:body')

    @patch("triage_daemon.subprocess.run")
    def test_has_existing_pr_true_when_match_found(self, mock_run):
        """A non-empty search result means a PR already exists for this issue."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 99}]))
        self.assertTrue(triage_daemon.has_existing_pr(4720))

    @patch("triage_daemon.subprocess.run")
    def test_has_existing_pr_false_when_no_match(self, mock_run):
        """An empty search result means no PR exists yet for this issue."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        self.assertFalse(triage_daemon.has_existing_pr(4720))

    @patch("triage_daemon.subprocess.run")
    def test_has_existing_pr_scopes_to_repo(self, mock_run):
        """Always passes --repo explicitly - the daemon's cwd isn't guaranteed to be the clone."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        triage_daemon.has_existing_pr(4720)
        args = mock_run.call_args[0][0]
        self.assertIn("--repo", args)
        self.assertEqual(args[args.index("--repo") + 1], "springfall2008/batpred")

    @patch("triage_daemon.subprocess.run")
    def test_find_pr_number_for_issue_returns_the_number(self, mock_run):
        """A matching search result's PR number is returned, not just a bool."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4742}]))
        self.assertEqual(triage_daemon.find_pr_number_for_issue(4720), 4742)

    @patch("triage_daemon.subprocess.run")
    def test_find_pr_number_for_issue_returns_none_when_no_match(self, mock_run):
        """An empty search result means no PR exists yet for this issue."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        self.assertIsNone(triage_daemon.find_pr_number_for_issue(4720))


class IsActionableTests(unittest.TestCase):
    """Tests for is_actionable(), new - guards against implementing a closed,
    duplicate, question, or configuration issue after an inline /issue-triage call."""

    @patch("triage_daemon.subprocess.run")
    def test_true_when_open_and_classified_bug(self, mock_run):
        """An open issue classified bug is actionable."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"state": "OPEN", "labels": [{"name": "bug"}]}))
        self.assertTrue(triage_daemon.is_actionable(4720))

    @patch("triage_daemon.subprocess.run")
    def test_true_when_open_and_classified_enhancement(self, mock_run):
        """An open issue classified enhancement is actionable."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"state": "OPEN", "labels": [{"name": "enhancement"}]}))
        self.assertTrue(triage_daemon.is_actionable(4720))

    @patch("triage_daemon.subprocess.run")
    def test_false_when_closed(self, mock_run):
        """A closed issue (e.g. triaged as a duplicate and closed) is not actionable."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"state": "CLOSED", "labels": [{"name": "bug"}]}))
        self.assertFalse(triage_daemon.is_actionable(4720))

    @patch("triage_daemon.subprocess.run")
    def test_false_when_classified_question(self, mock_run):
        """A question isn't something to implement a PR for."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"state": "OPEN", "labels": [{"name": "question"}]}))
        self.assertFalse(triage_daemon.is_actionable(4720))

    @patch("triage_daemon.subprocess.run")
    def test_scopes_to_repo(self, mock_run):
        """Always passes --repo explicitly - the daemon's cwd isn't guaranteed to be the clone."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"state": "OPEN", "labels": []}))
        triage_daemon.is_actionable(4720)
        args = mock_run.call_args[0][0]
        self.assertIn("--repo", args)
        self.assertEqual(args[args.index("--repo") + 1], "springfall2008/batpred")


class MarkPrNotActionableTests(unittest.TestCase):
    """Tests for mark_pr_not_actionable(), new - explains why no PR was attempted."""

    @patch("triage_daemon.mark_pr_failed")
    @patch("triage_daemon.subprocess.run")
    def test_comments_then_delegates_to_mark_pr_failed(self, mock_run, mock_mark_failed):
        """Posts an explanatory comment, then reuses mark_pr_failed for the label swap."""
        triage_daemon.mark_pr_not_actionable(4720)
        comment_args = mock_run.call_args[0][0]
        self.assertEqual(comment_args[:3], ["gh", "issue", "comment"])
        mock_mark_failed.assert_called_once_with(4720)


class LabelSwapTests(unittest.TestCase):
    """Tests for mark_pr_opened/mark_pr_failed, new in the bot PR flow."""

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_swaps_labels(self, mock_run):
        """Removes BOT_PR and adds BOT_PR_OPENED, scoped to the configured repo."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4742}]))
        triage_daemon.mark_pr_opened(4720)
        first_call_args = mock_run.call_args_list[0].args[0]
        self.assertEqual(
            first_call_args,
            [
                "gh",
                "issue",
                "edit",
                "4720",
                "--repo",
                "springfall2008/batpred",
                "--remove-label",
                "BOT_PR",
                "--add-label",
                "BOT_PR_OPENED",
            ],
        )

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_flags_the_pr_for_review(self, mock_run):
        """Once the issue's label is swapped, the PR itself is found and flagged
        BOT_REVIEW - /issue-pr's own quality gate is pre-commit and a targeted test,
        not an LLM review of the diff, so this is what actually triggers one."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4742}]))
        triage_daemon.mark_pr_opened(4720)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertIn(["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--add-label", "BOT_REVIEW"], calls)

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_with_cleanup_flags_review_and_cleanup_together(self, mock_run):
        """A PR this run just opened gets BOT_REVIEW and BOT_CLEANUP in one edit, so the
        review's findings are acted on without anyone relabelling it by hand."""
        mock_run.side_effect = self._bot_pr_gh()
        triage_daemon.mark_pr_opened(4720, cleanup=True)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertIn(["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--add-label", "BOT_REVIEW", "--add-label", "BOT_CLEANUP"], calls)

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_without_cleanup_never_adds_bot_cleanup(self, mock_run):
        """The default path is also taken for a PR found already open on entry, which may be
        a person's own branch - that must never gain a label that pushes commits to it."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4742}]))
        triage_daemon.mark_pr_opened(4720)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any("BOT_CLEANUP" in call for call in calls))

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_skips_flagging_when_no_pr_found(self, mock_run):
        """Defensive path: an empty PR search (e.g. a race with the PR being closed
        between the caller's has_existing_pr() check and this call) must not crash
        trying to flag a PR number that doesn't exist."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        triage_daemon.mark_pr_opened(4720)  # must not raise
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any(call[:3] == ["gh", "pr", "edit"] for call in calls))

    @staticmethod
    def _bot_pr_gh(requester_stdout="latest-requester\n", requester_rc=0):
        """A subprocess.run stand-in: the PR search finds #4742, the events lookup prints
        requester_stdout, and every other gh call succeeds."""

        def fake_run(cmd, *args, **kwargs):
            """Answer one gh call by its leading words."""
            if cmd[:3] == ["gh", "pr", "list"]:
                return MagicMock(stdout=json.dumps([{"number": 4742}]), returncode=0)
            if cmd[:2] == ["gh", "api"]:
                return MagicMock(stdout=requester_stdout, returncode=requester_rc, stderr="")
            return MagicMock(stdout="", returncode=0, stderr="")

        return fake_run

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_by_bot_labels_and_assigns_the_requester(self, mock_run):
        """A PR the bot just opened gets BOT_PR_OPENED in the same edit as its review labels, and
        is assigned to whoever added BOT_PR, since its author is always the bot's credential."""
        mock_run.side_effect = self._bot_pr_gh()
        triage_daemon.mark_pr_opened(4720, cleanup=True, opened_by_bot=True)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertIn(["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--add-label", "BOT_REVIEW", "--add-label", "BOT_CLEANUP", "--add-label", "BOT_PR_OPENED"], calls)
        self.assertIn(["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--add-assignee", "latest-requester"], calls)

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_opened_not_by_bot_does_not_claim_the_pr(self, mock_run):
        """A PR found already open may be a person's own - it is neither labelled as the bot's
        nor reassigned."""
        mock_run.side_effect = self._bot_pr_gh()
        triage_daemon.mark_pr_opened(4720)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any(call[:3] == ["gh", "pr", "edit"] and ("BOT_PR_OPENED" in call or "--add-assignee" in call) for call in calls))
        self.assertFalse(any(call[:2] == ["gh", "api"] for call in calls))

    @patch("triage_daemon.subprocess.run")
    def test_assign_bot_pr_requester_skips_when_lookup_fails(self, mock_run):
        """A failed events lookup skips the assignee and does not raise."""
        mock_run.side_effect = self._bot_pr_gh(requester_stdout="", requester_rc=1)
        triage_daemon.assign_bot_pr_requester(4742, 4720)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any("--add-assignee" in call for call in calls))

    @patch("triage_daemon.subprocess.run")
    def test_assign_bot_pr_requester_swallows_a_hung_gh(self, mock_run):
        """The PR is already open and labelled, so a gh call that times out is logged, not raised."""
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="gh", timeout=120)
        triage_daemon.assign_bot_pr_requester(4742, 4720)  # must not raise

    @patch("triage_daemon.subprocess.run")
    def test_assign_bot_pr_requester_failed_edit_does_not_raise(self, mock_run):
        """An unassignable login makes the edit fail; that is logged and the flow carries on."""
        fake = self._bot_pr_gh()

        def failing_edit(cmd, *args, **kwargs):
            """Fail the assignee edit, answer everything else as normal."""
            if "--add-assignee" in cmd:
                return MagicMock(stdout="", returncode=1, stderr="not a collaborator")
            return fake(cmd, *args, **kwargs)

        mock_run.side_effect = failing_edit
        triage_daemon.assign_bot_pr_requester(4742, 4720)  # must not raise
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertTrue(any("--add-assignee" in call for call in calls))

    @patch("triage_daemon.subprocess.run")
    def test_find_bot_pr_requester_reports_why_a_lookup_failed(self, mock_run):
        """A lookup that errors says why, rather than reading like an issue with no requester."""
        mock_run.return_value = MagicMock(stdout="", returncode=1, stderr="HTTP 401: Bad credentials")
        with patch("builtins.print") as mock_print:
            self.assertIsNone(triage_daemon.find_bot_pr_requester(4720))
        printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("lookup failed", printed)
        self.assertIn("Bad credentials", printed)

    @patch("triage_daemon.subprocess.run")
    def test_find_bot_pr_requester_takes_the_latest_label_event(self, mock_run):
        """BOT_PR re-added after a failure has several labeled events, one line each across
        pages; the most recent one is the person who asked this time. Null actors are
        filtered in the query, so 'null' is never taken for a login."""
        mock_run.side_effect = self._bot_pr_gh(requester_stdout="earlier-requester\n\nlatest-requester\n")
        self.assertEqual(triage_daemon.find_bot_pr_requester(4720), "latest-requester")
        cmd = mock_run.call_args_list[0].args[0]
        self.assertEqual(cmd[:4], ["gh", "api", "--paginate", "repos/springfall2008/batpred/issues/4720/events"])
        self.assertIn(".actor != null", cmd[-1])

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_failed_swaps_labels(self, mock_run):
        """Removes BOT_PR and adds BOT_PR_FAILED, scoped to the configured repo."""
        triage_daemon.mark_pr_failed(4720)
        args = mock_run.call_args[0][0]
        self.assertEqual(
            args,
            [
                "gh",
                "issue",
                "edit",
                "4720",
                "--repo",
                "springfall2008/batpred",
                "--remove-label",
                "BOT_PR",
                "--add-label",
                "BOT_PR_FAILED",
            ],
        )


class FlagPrForReviewTests(unittest.TestCase):
    """Tests for flag_pr_for_review(), new - adds BOT_REVIEW to a PR directly."""

    @patch("triage_daemon.subprocess.run")
    def test_adds_bot_review_to_the_pr_scoped_to_repo(self, mock_run):
        """Adds the label to the PR (not the issue), scoped to the configured repo."""
        triage_daemon.flag_pr_for_review(4742)
        args = mock_run.call_args[0][0]
        self.assertEqual(args, ["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--add-label", "BOT_REVIEW"])

    @patch("triage_daemon.subprocess.run")
    def test_cleanup_adds_bot_cleanup_in_the_same_edit(self, mock_run):
        """Both labels land in one gh call, so no poll cycle can see BOT_CLEANUP without
        BOT_REVIEW and run the cleanup before the review it is meant to act on."""
        triage_daemon.flag_pr_for_review(4742, cleanup=True)
        mock_run.assert_called_once()
        args = mock_run.call_args[0][0]
        self.assertEqual(args, ["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--add-label", "BOT_REVIEW", "--add-label", "BOT_CLEANUP"])


class PermissionModelTests(unittest.TestCase):
    """Regression tests for the ALLOWED_TOOLS/DISALLOWED_TOOLS delta between the
    read-only triage invocation and the push/PR-create-capable /issue-pr invocation.
    This boundary should never drift silently."""

    def test_triage_allowed_tools_still_contains_the_broad_gh_grant(self):
        """Sanity check that the refactor didn't drop the base allowlist's core entry."""
        self.assertIn("Bash(gh *)", triage_daemon.ALLOWED_TOOLS.split(","))

    def test_every_investigating_flow_may_run_the_forward_replay_wrapper(self):
        """The skills tell triage, follow-up, PR, review and cleanup runs to use tools/triage_replay.py; it is
        allowed today only by the broad Bash(python3 *) rule, so narrowing that rule must not drop it silently."""
        command = "python3 tools/triage_replay.py --yaml /s/predbat_debug.yaml --log /s/predbat.log --out /s/replay"
        for name in ("ALLOWED_TOOLS", "ALLOWED_TOOLS_PR", "ALLOWED_TOOLS_REVIEW", "ALLOWED_TOOLS_CLEANUP"):
            rules = getattr(triage_daemon, name).split(",")
            self.assertTrue(any(rule.startswith("Bash(") and bash_rule_matches(rule, command) for rule in rules), name)

    def test_pr_disallowed_tools_still_blocks_dangerous_gh_subcommands(self):
        """Everything dangerous stays denied for the PR flow too."""
        still_denied = [
            "Bash(gh pr merge*)",
            "Bash(gh pr close*)",
            "Bash(gh repo*)",
            "Bash(gh release*)",
            "Bash(gh workflow*)",
            "Bash(gh auth*)",
            "Bash(gh secret*)",
            "Bash(gh api*)",
        ]
        pr_denied = triage_daemon.DISALLOWED_TOOLS_PR.split(",")
        for entry in still_denied:
            self.assertIn(entry, pr_denied)

    def test_pr_disallowed_tools_carves_out_exactly_three_entries(self):
        """Only git push, git commit and gh pr create are removed from the denial list."""
        base = set(triage_daemon.DISALLOWED_TOOLS.split(","))
        pr = set(triage_daemon.DISALLOWED_TOOLS_PR.split(","))
        self.assertEqual(base - pr, {"Bash(git push*)", "Bash(git commit*)", "Bash(gh pr create*)"})

    def test_pr_allowed_tools_is_a_superset_of_the_triage_allowlist(self):
        """The PR flow's allowlist only ever adds to the read-only allowlist, never removes."""
        base = set(triage_daemon.ALLOWED_TOOLS.split(","))
        pr = set(triage_daemon.ALLOWED_TOOLS_PR.split(","))
        self.assertTrue(base.issubset(pr))

    def test_pr_allowed_tools_adds_exactly_the_expected_entries(self):
        """The only additions are add/commit/push/pr-create/pre-commit. The push entries are
        enumerated per branch prefix rather than a bare `git push*`: an unscoped grant is what
        let a cleanup run push to upstream main on 2026-09-06."""
        base = set(triage_daemon.ALLOWED_TOOLS.split(","))
        pr = set(triage_daemon.ALLOWED_TOOLS_PR.split(","))
        self.assertEqual(
            pr - base,
            {
                "Bash(git add*)",
                "Bash(git commit*)",
                "Bash(git push)",
                "Bash(git push origin fix/*)",
                "Bash(git push -u origin fix/*)",
                "Bash(git push origin feat/*)",
                "Bash(git push -u origin feat/*)",
                "Bash(gh pr create*)",
                "Bash(./run_pre_commit*)",
                "Bash(./run_pre_commit)",
            }
            | set(triage_daemon._FRONTEND_BUILD_ALLOWED),
        )
        self.assertNotIn("Bash(git push*)", pr)

    def test_only_the_flows_that_change_code_may_build_the_frontend(self):
        """#6679: a Modern UI fix must ship its rebuilt bundle, so the PR and cleanup flows may run the
        install, test, lint and build commands frontend/README.md names, and no other npm subcommand (npm install, publish,
        exec, npx, the dev server). It narrows the subcommands only: these already run arbitrary code, as python3 does."""
        allowed = ["npm ci", "npm test", "npm run lint", "npm run build", "npm ci --no-audit", "npm test -- tests/plan.test.mjs"]
        never = ["npm install", "npm install left-pad", "npm publish", "npm exec foo", "npx foo", "npm run dev", "npm run builder", "npm cit", "npm testing"]
        for name in ("ALLOWED_TOOLS_PR", "ALLOWED_TOOLS_CLEANUP"):
            rules = [rule for rule in getattr(triage_daemon, name).split(",") if rule.startswith("Bash(")]
            for command in allowed:
                self.assertTrue(any(bash_rule_matches(rule, command) for rule in rules), f"{name}: {command}")
            for command in never:
                self.assertFalse(any(bash_rule_matches(rule, command) for rule in rules), f"{name}: {command}")
        for name in ("ALLOWED_TOOLS", "ALLOWED_TOOLS_REVIEW", "ALLOWED_TOOLS_JOURNAL"):
            rules = [rule for rule in getattr(triage_daemon, name).split(",") if rule.startswith("Bash(")]
            for command in allowed + never:
                self.assertFalse(any(bash_rule_matches(rule, command) for rule in rules), f"{name}: {command}")

    def test_pr_disallowed_tools_still_blocks_force_push_variants(self):
        """Even though the PR flow can push, force-push stays denied - defense in depth
        against a prompt-injected instruction attempting to rewrite history."""
        pr_denied = triage_daemon.DISALLOWED_TOOLS_PR.split(",")
        self.assertTrue(any("force" in entry for entry in pr_denied), pr_denied)
        self.assertTrue(any("-f" in entry for entry in pr_denied), pr_denied)

    def test_force_push_denials_do_not_false_positive_on_a_branch_name_containing_f(self):
        """Regression test for issue #4788: the force-push heuristic used to be
        "Bash(git push*-f*)", an unanchored substring match that read the "-f" inside
        an ordinary branch name as the force-push flag and denied a completely normal
        push. "fix/power-flow-car-outside-ct-clamp-4788" contains "-flow", which tripped
        it - the PR flow's own push step got silently denied and the branch never made
        it to origin from that run. Anchoring "-f" to its own token (spaces on both
        sides, or the end of the command) must not regress back to matching substrings
        like "-flow", "-fix" or "-format"."""
        ordinary_pushes = [
            "git push -u origin fix/power-flow-car-outside-ct-clamp-4788",
            "git push -u origin fix/auto-format-thing-1234",
            "git push -u origin feat/prefix-field-support-9001",
        ]
        force_push_denials = [rule for rule in triage_daemon.DISALLOWED_TOOLS_PR.split(",") if "force" in rule or "-f" in rule]
        for command in ordinary_pushes:
            matched = [rule for rule in force_push_denials if bash_rule_matches(rule, command)]
            self.assertEqual(matched, [], f"{command!r} was falsely denied by {matched}")

    def test_force_push_denials_still_catch_real_force_push_spellings(self):
        """The tightened force-push rules must still deny every spelling a maintainer
        or a prompt-injected instruction would actually use."""
        real_force_pushes = [
            "git push -f origin main",
            "git push origin main -f",
            "git push --force origin main",
            "git push --force-with-lease origin main",
        ]
        force_push_denials = [rule for rule in triage_daemon.DISALLOWED_TOOLS_PR.split(",") if "force" in rule or "-f" in rule]
        for command in real_force_pushes:
            matched = any(bash_rule_matches(rule, command) for rule in force_push_denials)
            self.assertTrue(matched, f"{command!r} should still be denied, but no rule in {force_push_denials} matched")

    def test_review_disallowed_tools_still_blocks_dangerous_gh_subcommands(self):
        """The BOT_REVIEW-on-PR flow keeps every dangerous gh subcommand denied,
        including generic gh api calls against another repo."""
        still_denied = [
            "Bash(gh pr merge*)",
            "Bash(gh pr close*)",
            "Bash(gh pr create*)",
            "Bash(gh repo*)",
            "Bash(gh release*)",
            "Bash(gh workflow*)",
            "Bash(gh auth*)",
            "Bash(gh secret*)",
        ]
        review_denied = triage_daemon.DISALLOWED_TOOLS_REVIEW.split(",")
        for entry in still_denied:
            self.assertIn(entry, review_denied)

    def test_review_disallowed_tools_carves_out_only_gh_api(self):
        """Only the blanket gh api denial is removed - everything else stays denied."""
        base = set(triage_daemon.DISALLOWED_TOOLS.split(","))
        review = set(triage_daemon.DISALLOWED_TOOLS_REVIEW.split(","))
        self.assertEqual(base - review, {"Bash(gh api*)"})

    def test_review_allowed_tools_does_not_inherit_the_broad_gh_grant(self):
        """Regression test for the actual bug: with "Bash(gh *)" present, removing the
        blanket gh api denial would un-restrict gh api entirely (any repo, any
        endpoint, including merge/close via REST) - a narrower allow gets no
        precedence over a broader one, only deny-wins-over-allow is a real rule.
        The scoped gh api grant only means something if this entry is absent."""
        review = triage_daemon.ALLOWED_TOOLS_REVIEW.split(",")
        self.assertNotIn("Bash(gh *)", review)

    def test_review_allowed_tools_does_not_grant_formal_review_actions(self):
        """No "gh pr review*": that would also allow --approve/--request-changes,
        a governance action beyond "post a comment"."""
        review = triage_daemon.ALLOWED_TOOLS_REVIEW.split(",")
        self.assertNotIn("Bash(gh pr review*)", review)

    def test_review_allowed_tools_still_covers_the_read_only_base(self):
        """Dropping the broad gh grant must not drop the non-gh read tools (git
        history, file reads, the scoped Edit rules) every other flow still has."""
        non_gh = set(triage_daemon._ALLOWED_TOOLS_NON_GH)
        review = set(triage_daemon.ALLOWED_TOOLS_REVIEW.split(","))
        self.assertTrue(non_gh.issubset(review))

    def test_review_allowed_tools_grants_exactly_the_expected_gh_entries(self):
        """The complete, curated gh surface for the review flow - specific
        subcommands plus the scoped api grants, nothing broader."""
        review = set(triage_daemon.ALLOWED_TOOLS_REVIEW.split(","))
        gh_entries = {entry for entry in review if entry.startswith("Bash(gh")}
        self.assertEqual(
            gh_entries,
            {
                "Bash(gh pr view*)",
                "Bash(gh pr diff*)",
                "Bash(gh pr list*)",
                "Bash(gh pr comment*)",
                "Bash(gh pr edit*)",
                "Bash(gh issue comment*)",
                "Bash(gh issue view*)",
                "Bash(gh issue list*)",
                "Bash(gh search*)",
            }
            | set(triage_daemon._REVIEW_EXTRA_ALLOWED),
        )

    def test_review_allowed_tools_covers_the_method_flag_first_gh_api_form(self):
        """The bug that silently dropped PR #4758's review: the agent wrote the POST as
        `gh api --method POST repos/...`, the canonical form for a POST, which the single
        endpoint-first prefix glob does not match - so every inline comment was denied while
        `claude -p` still exited 0. #4759's POST happened to be endpoint-first and went through."""
        review = triage_daemon.ALLOWED_TOOLS_REVIEW.split(",")
        for form in [
            "Bash(gh api repos/springfall2008/batpred/*)",
            "Bash(gh api --method POST repos/springfall2008/batpred/*)",
            "Bash(gh api --method PATCH repos/springfall2008/batpred/*)",
            "Bash(gh api -X POST repos/springfall2008/batpred/*)",
            "Bash(gh api -X PATCH repos/springfall2008/batpred/*)",
        ]:
            self.assertIn(form, review)

    def test_review_allowed_tools_covers_quoted_gh_api_endpoints(self):
        """The other observed denial: a quoted endpoint (`gh api "repos/..."`) also misses a
        prefix glob written for the bare form."""
        review = triage_daemon.ALLOWED_TOOLS_REVIEW.split(",")
        self.assertIn('Bash(gh api "repos/springfall2008/batpred/*)', review)
        self.assertIn("Bash(gh api 'repos/springfall2008/batpred/*)", review)

    def test_every_scoped_gh_api_grant_stays_pinned_to_this_repo(self):
        """Broadening the grant to cover more command forms must not broaden its reach:
        every variant still names this repo, and none degrades to a bare "gh api*"."""
        for flow in [triage_daemon.ALLOWED_TOOLS_REVIEW, triage_daemon.ALLOWED_TOOLS_CLEANUP]:
            api_entries = [entry for entry in flow.split(",") if entry.startswith("Bash(gh api")]
            self.assertTrue(api_entries)
            for entry in api_entries:
                self.assertIn("repos/springfall2008/batpred/", entry)
                self.assertTrue(entry.endswith("repos/springfall2008/batpred/*)"), entry)

    def test_scoped_gh_api_grants_never_allow_destructive_methods(self):
        """Only POST and PATCH are enumerated - the review flow creates and edits comments,
        it never needs DELETE or PUT, and spelling those out would hand it the REST routes to
        remove reviews or replace branch contents."""
        for flow in [triage_daemon.ALLOWED_TOOLS_REVIEW, triage_daemon.ALLOWED_TOOLS_CLEANUP]:
            for entry in flow.split(","):
                if entry.startswith("Bash(gh api"):
                    self.assertNotIn("DELETE", entry)
                    self.assertNotIn("PUT", entry)

    def test_comment_posting_flows_may_pipe_printf_into_gh_api(self):
        """PR #5250's review wrote every comment as `printf '%s' '<json>' | gh api repos/.../comments
        --input -`. Under dontAsk each command in a pipeline must match a rule, so the scoped gh api
        grant alone was not enough and every comment was denied while `claude -p` still exited 0."""
        for flow in [triage_daemon.ALLOWED_TOOLS_REVIEW, triage_daemon.ALLOWED_TOOLS_CLEANUP]:
            self.assertIn("Bash(printf *)", flow.split(","))

    def test_cleanup_disallowed_tools_still_blocks_dangerous_gh_subcommands(self):
        """The BOT_CLEANUP flow keeps every dangerous gh subcommand denied."""
        still_denied = [
            "Bash(gh pr merge*)",
            "Bash(gh pr close*)",
            "Bash(gh repo*)",
            "Bash(gh release*)",
            "Bash(gh workflow*)",
            "Bash(gh auth*)",
            "Bash(gh secret*)",
        ]
        cleanup_denied = triage_daemon.DISALLOWED_TOOLS_CLEANUP.split(",")
        for entry in still_denied:
            self.assertIn(entry, cleanup_denied)

    def test_cleanup_disallowed_tools_still_blocks_force_push_variants(self):
        """Same defense-in-depth as the PR flow: force-push stays denied even though push is allowed."""
        cleanup_denied = triage_daemon.DISALLOWED_TOOLS_CLEANUP.split(",")
        self.assertTrue(any("force" in entry for entry in cleanup_denied), cleanup_denied)
        self.assertTrue(any("-f" in entry for entry in cleanup_denied), cleanup_denied)

    def test_cleanup_allowed_tools_does_not_inherit_the_broad_gh_grant(self):
        """Same regression as the review flow: "Bash(gh *)" must be absent, or the
        scoped gh api grant would do nothing once the blanket gh api denial is lifted."""
        cleanup = triage_daemon.ALLOWED_TOOLS_CLEANUP.split(",")
        self.assertNotIn("Bash(gh *)", cleanup)

    def test_cleanup_allowed_tools_does_not_grant_pr_create(self):
        """Cleanup pushes to the existing PR's branch - it never opens a new one, so
        it must not inherit "gh pr create*" the way the BOT_PR flow does."""
        cleanup = triage_daemon.ALLOWED_TOOLS_CLEANUP.split(",")
        self.assertNotIn("Bash(gh pr create*)", cleanup)
        self.assertIn("Bash(gh pr create*)", triage_daemon.DISALLOWED_TOOLS_CLEANUP.split(","))

    def test_cleanup_allowed_tools_still_covers_the_read_only_base(self):
        """Dropping the broad gh grant must not drop the non-gh read tools (git
        history, file reads, the scoped Edit rules) every other flow still has."""
        non_gh = set(triage_daemon._ALLOWED_TOOLS_NON_GH)
        cleanup = set(triage_daemon.ALLOWED_TOOLS_CLEANUP.split(","))
        self.assertTrue(non_gh.issubset(cleanup))

    def test_cleanup_allowed_tools_grants_exactly_the_expected_gh_entries(self):
        """The complete, curated gh surface for the cleanup flow: the review flow's
        read access, plus checkout/checks/run-log access and the scoped api grant."""
        cleanup = set(triage_daemon.ALLOWED_TOOLS_CLEANUP.split(","))
        gh_entries = {entry for entry in cleanup if entry.startswith("Bash(gh")}
        self.assertEqual(
            gh_entries,
            {
                "Bash(gh pr view*)",
                "Bash(gh pr diff*)",
                "Bash(gh pr list*)",
                "Bash(gh pr comment*)",
                "Bash(gh pr edit*)",
                "Bash(gh issue comment*)",
                "Bash(gh issue view*)",
                "Bash(gh issue list*)",
                "Bash(gh search*)",
                "Bash(gh pr checkout*)",
                "Bash(gh pr checks*)",
                "Bash(gh run view*)",
                "Bash(gh run list*)",
            }
            | set(triage_daemon._REVIEW_EXTRA_ALLOWED),
        )

    def test_cleanup_allowed_tools_covers_the_method_flag_first_gh_api_form(self):
        """Cleanup shares the review flow's scoped api grant, so it inherits the same
        command-form coverage rather than only the endpoint-first spelling."""
        cleanup = triage_daemon.ALLOWED_TOOLS_CLEANUP.split(",")
        self.assertIn("Bash(gh api --method POST repos/springfall2008/batpred/*)", cleanup)
        self.assertIn("Bash(gh api repos/springfall2008/batpred/*)", cleanup)

    def test_cleanup_allowed_tools_grants_write_access(self):
        """Commit/push/pre-commit, matching the PR flow's write capability - the
        merge grant is checked separately below, since it's a set of enumerated
        spellings rather than a single entry."""
        cleanup = set(triage_daemon.ALLOWED_TOOLS_CLEANUP.split(","))
        self.assertTrue(
            {
                "Bash(git add*)",
                "Bash(git commit*)",
                "Bash(git push)",
                "Bash(./run_pre_commit*)",
                "Bash(./run_pre_commit)",
            }.issubset(cleanup)
        )
        # Only the bare form: `gh pr checkout` has already set the branch's upstream, so
        # cleanup never needs to name a remote or a ref.
        self.assertNotIn("Bash(git push*)", cleanup)

    def test_cleanup_is_the_only_flow_granted_git_merge(self):
        """git merge is only needed to sync a checked-out PR branch with main - no
        other flow checks out an existing branch that can be behind, so granting it
        more broadly would expand the permission surface with no matching use-case."""
        cleanup = triage_daemon.ALLOWED_TOOLS_CLEANUP.split(",")
        for entry in triage_daemon._CLEANUP_EXTRA_MERGE:
            self.assertIn(entry, cleanup)
        for flow in [triage_daemon.ALLOWED_TOOLS, triage_daemon.ALLOWED_TOOLS_PR, triage_daemon.ALLOWED_TOOLS_REVIEW]:
            merge_entries = [entry for entry in flow.split(",") if entry.startswith("Bash(git merge")]
            self.assertEqual(merge_entries, [])

    def test_cleanup_merge_grant_is_scoped_to_origin_main(self):
        """Regression test for the Copilot review on PR #4882: a bare "Bash(git
        merge*)" would let the agent merge any ref, contradicting pr-cleanup/SKILL.md's
        guardrail that it should only ever merge origin/main. Every enumerated entry
        must name origin/main explicitly, or be the exact --abort escape hatch."""
        for entry in triage_daemon._CLEANUP_EXTRA_MERGE:
            self.assertTrue("origin/main" in entry or entry == "Bash(git merge --abort)", entry)

    def test_cleanup_merge_grant_covers_a_flag_before_the_ref(self):
        """Regression test for the same Copilot review comment: prefix-glob matching
        is literal, so "git merge --no-edit origin/main" - the exact form SKILL.md's
        step 2 instructs, to avoid hanging on an interactive editor prompt - needs its
        own entry rather than relying on a bare "git merge origin/main*" rule to cover
        a flag that comes before the ref."""
        self.assertIn("Bash(git merge --no-edit origin/main*)", triage_daemon._CLEANUP_EXTRA_MERGE)


class GhApiFormPromptTests(unittest.TestCase):
    """Tests for GH_API_ENDPOINT_FIRST_PROMPT - the belt-and-braces half of the #4758 fix.
    The allowlist covers the command forms we thought of; this steers the agent onto the one
    form we know is covered, which matters because /code-review is a built-in skill whose
    command spellings cannot be edited in a SKILL.md we own."""

    def test_names_the_repo_and_the_endpoint_first_rule(self):
        """The prompt has to be concrete enough to copy: it names this repo and states that
        the endpoint goes immediately after `gh api`."""
        prompt = triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT
        self.assertIn("springfall2008/batpred", prompt)
        self.assertIn("gh api", prompt)

    def test_calls_out_each_form_observed_to_be_denied(self):
        """Every spelling seen denied in the #4758/#4759 transcripts is named explicitly:
        a method flag before the endpoint, and a quoted endpoint."""
        prompt = triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT
        self.assertIn("--method", prompt)
        self.assertIn("-X", prompt)
        self.assertIn("-H", prompt)

    def test_tells_the_agent_to_report_a_denial_rather_than_print_findings(self):
        """The #4758 run degraded to printing the comments it could not post, which read as a
        completed review in the log. The prompt asks for a denial to be stated plainly."""
        self.assertIn("denied", triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT)

    def test_closes_the_skills_print_instead_fallback(self):
        """/code-review --comment prefers mcp__github_inline_comment__create_inline_comment, and when
        that is missing offers "fall back to gh api ... or print the findings instead". The tool is
        never loaded here (--strict-mcp-config), so every review lands on that sentence, and PR
        #5283's run took the print branch without ever trying gh api - no denial to report, so the
        denial rule above never applied. The prompt must name the tool as absent and make gh api the
        required path, with printing allowed only once a gh api call has actually been denied."""
        prompt = triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT
        self.assertIn("mcp__github_inline_comment__create_inline_comment", prompt)
        self.assertIn("never available", prompt)
        self.assertIn("not an acceptable substitute", prompt)

    def test_steers_comment_bodies_into_a_scratch_file(self):
        """PR #5229's review had its endpoint-first POST denied because the body was an inline
        double-quoted argument holding backticks: the shell reads those as command substitution,
        so the permission check saw extra commands no rule allows. A body read from a file with
        `-F body=@<file>` never touches shell quoting, so the prompt must ask for exactly that,
        in the scratch directory the flow is allowed to write, and the worked example must use it."""
        prompt = triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT
        self.assertIn("-F body=@", prompt)
        self.assertIn(str(triage_daemon.SCRATCH_DIR), prompt)
        self.assertIn("backticks", prompt)
        self.assertNotIn("-f body=", prompt)

    def test_requires_disclosure_on_every_posted_comment_or_reply(self):
        """/code-review's own instructions live in a skill we don't own, so this appended
        prompt is the only lever available to make its inline comments disclose they're
        automated - and it doubles as a belt-and-braces backup for /pr-cleanup's replies,
        which already ask for disclosure directly in their own SKILL.md."""
        prompt = triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT
        self.assertIn("must open with", prompt)
        self.assertIn("Automated comment from the triage bot", prompt)


class PrReviewActivityCountTests(unittest.TestCase):
    """Tests for pr_review_activity_count(), new - the evidence check behind verify-then-label."""

    @patch("triage_daemon.subprocess.run")
    def test_sums_reviews_inline_comments_and_pr_comments(self, mock_run):
        """All three places a review body can land are counted, because /code-review may post
        a formal review, inline comments, or a plain PR comment depending on what it can reach."""
        mock_run.return_value = MagicMock(stdout="2\n", returncode=0)
        self.assertEqual(triage_daemon.pr_review_activity_count(4742), 6)
        endpoints = [call.args[0][2] for call in mock_run.call_args_list]
        self.assertEqual(
            endpoints,
            [
                "repos/springfall2008/batpred/pulls/4742/reviews",
                "repos/springfall2008/batpred/pulls/4742/comments",
                "repos/springfall2008/batpred/issues/4742/comments",
            ],
        )

    @patch("triage_daemon.subprocess.run")
    def test_sums_across_paginated_pages(self, mock_run):
        """--paginate emits one length per page, so the counts have to be added rather than
        the last one taken - otherwise a busy PR under-counts and reads as "posted nothing"."""
        mock_run.return_value = MagicMock(stdout="30\n30\n4\n", returncode=0)
        self.assertEqual(triage_daemon.pr_review_activity_count(4742), 192)

    @patch("triage_daemon.subprocess.run")
    def test_handles_an_empty_response(self, mock_run):
        """A PR with no reviews at all counts as zero, not a crash."""
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        self.assertEqual(triage_daemon.pr_review_activity_count(4742), 0)


class SyncRepoTests(unittest.TestCase):
    """Tests for sync_repo(), modified to always return to main first."""

    @patch("triage_daemon.subprocess.run")
    def test_checks_out_main_before_resetting(self, mock_run):
        """A previous crashed BOT_PR run can leave the clone on a fix/*|feat/* branch;
        sync_repo must switch back to main before reset --hard, or it resets the wrong
        branch and leaves the clone stuck off main."""
        triage_daemon.sync_repo()
        calls = [call.args[0] for call in mock_run.call_args_list]
        checkout_call = ["git", "-C", str(triage_daemon.CLONE_DIR), "checkout", "main"]
        reset_call = ["git", "-C", str(triage_daemon.CLONE_DIR), "reset", "--hard", "origin/main"]
        self.assertIn(checkout_call, calls)
        self.assertLess(calls.index(checkout_call), calls.index(reset_call))

    @patch("triage_daemon.subprocess.run")
    def test_stashes_leftover_changes_before_checking_out_main(self, mock_run):
        """The 2026-09-26 wedge: a PR #5216 cleanup exited 0 with its edits uncommitted, and
        `git checkout main` refused to overwrite them - so every later flow failed at the
        same step. The leftovers are stashed first, which unblocks the checkout and keeps the
        work recoverable rather than letting reset --hard destroy it."""
        triage_daemon.sync_repo()
        calls = [call.args[0] for call in mock_run.call_args_list]
        stash_calls = [c for c in calls if c[3:5] == ["stash", "push"]]
        checkout_call = ["git", "-C", str(triage_daemon.CLONE_DIR), "checkout", "main"]
        self.assertEqual(len(stash_calls), 1)
        self.assertIn("triage-daemon", stash_calls[0][stash_calls[0].index("-m") + 1])
        self.assertLess(calls.index(stash_calls[0]), calls.index(checkout_call))

    def sync_from(self, before, after):
        """Run sync_repo() with the clone's main at `before` and origin/main at `after`, and return the daemon's own lines."""
        heads = iter([before, after])

        def run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, next(heads) + "\n" if "rev-parse" in cmd else "", "")

        with (
            patch("triage_daemon.subprocess.run", side_effect=run),
            patch.object(triage_daemon, "set_aside_leftovers"),
            patch.object(triage_daemon, "install_push_guard"),
            patch.object(triage_daemon, "raise_if_daemon_changed"),
            patch.object(triage_daemon, "refresh_gitnexus_index"),
            patch("builtins.print") as mock_print,
        ):
            triage_daemon.sync_repo()
        return [call.args[0] for call in mock_print.call_args_list]

    def test_says_when_the_clone_moves_to_a_newer_main(self):
        """The log names the old and new commits, so it shows which code a flow ran on."""
        lines = self.sync_from("a" * 40, "b" * 40)
        self.assertEqual(len(lines), 1)
        self.assertIn("updated the clone to main bbbbbbbbb (was aaaaaaaaa)", lines[0])

    def test_says_nothing_when_main_has_not_moved(self):
        """A sync runs before every flow, so an unchanged main must not add a line each time."""
        self.assertEqual(self.sync_from("a" * 40, "a" * 40), [])


class SetAsideLeftoversTests(DaemonPathsTestCase):
    """set_aside_leftovers() - what sync_repo() does with a tree the previous flow left dirty."""

    @patch("builtins.print")
    @patch("triage_daemon.subprocess.run")
    def test_reports_what_it_stashed(self, mock_run, mock_print):
        """A stash that saved something is named in the daemon's own output, so the operator
        knows there is work to recover and where it went."""
        mock_run.return_value = MagicMock(returncode=0, stdout="Saved working directory and index state On fix/x: triage-daemon\n")
        triage_daemon.set_aside_leftovers()
        printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("git stash list", printed)

    @patch("builtins.print")
    @patch("triage_daemon.subprocess.run")
    def test_is_silent_on_a_clean_tree(self, mock_run, mock_print):
        """The normal case - nothing left behind - must not print a warning every flow."""
        mock_run.return_value = MagicMock(returncode=0, stdout="No local changes to save\n")
        triage_daemon.set_aside_leftovers()
        mock_print.assert_not_called()

    @patch("builtins.print")
    @patch("triage_daemon.subprocess.run")
    def test_aborts_an_unfinished_merge_first(self, mock_run, mock_print):
        """`git stash` refuses a tree with unmerged paths, and `git checkout` refuses one
        mid-merge, so a run that stopped inside a conflicted merge would wedge the clone the
        same way. The merge is aborted first; it can be redone from origin/main at any time."""
        git_dir = triage_daemon.CLONE_DIR / ".git"
        git_dir.mkdir(parents=True, exist_ok=True)
        (git_dir / "MERGE_HEAD").write_text("abc123\n")
        mock_run.return_value = MagicMock(returncode=0, stdout="No local changes to save\n")
        triage_daemon.set_aside_leftovers()
        calls = [call.args[0] for call in mock_run.call_args_list]
        abort_call = ["git", "-C", str(triage_daemon.CLONE_DIR), "merge", "--abort"]
        self.assertIn(abort_call, calls)
        self.assertLess(calls.index(abort_call), next(i for i, c in enumerate(calls) if c[3:5] == ["stash", "push"]))

    @patch("triage_daemon.subprocess.run")
    def test_no_merge_abort_without_a_merge_in_progress(self, mock_run):
        """Aborting only ever runs when there is a merge to abort."""
        mock_run.return_value = MagicMock(returncode=0, stdout="No local changes to save\n")
        triage_daemon.set_aside_leftovers()
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any(c[3:5] == ["merge", "--abort"] for c in calls))


class UnfinishedCleanupReasonTests(unittest.TestCase):
    """unfinished_cleanup_reason() - the check that a cleanup which exited 0 actually finished."""

    @staticmethod
    def _git(status="", ahead="0\n", ahead_returncode=0):
        """Fake subprocess.run answering `git status` and `git rev-list --count` as given."""

        def run(cmd, **kwargs):
            """Answer one git call."""
            if "status" in cmd:
                return MagicMock(returncode=0, stdout=status)
            return MagicMock(returncode=ahead_returncode, stdout=ahead)

        return run

    def test_a_clean_pushed_branch_is_finished(self):
        """Nothing uncommitted, nothing unpushed: the run did what it said."""
        with patch("triage_daemon.subprocess.run", side_effect=self._git()):
            self.assertEqual(triage_daemon.unfinished_cleanup_reason(), "")

    def test_uncommitted_changes_are_unfinished(self):
        """PR #5216 on 2026-09-26: the run backgrounded its quality gate, said it would push
        once it finished, and exited 0 - with two files edited and never committed."""
        with patch("triage_daemon.subprocess.run", side_effect=self._git(status=" M apps/predbat/givtcp.py\n M apps/predbat/tests/test_givtcp_component.py\n")):
            reason = triage_daemon.unfinished_cleanup_reason()
        self.assertIn("2 file(s)", reason)
        self.assertIn("uncommitted", reason)

    def test_unpushed_commits_are_unfinished(self):
        """The same run's local merge of origin/main was never pushed either."""
        with patch("triage_daemon.subprocess.run", side_effect=self._git(ahead="1\n")):
            reason = triage_daemon.unfinished_cleanup_reason()
        self.assertIn("1 local commit(s)", reason)

    def test_an_unknowable_upstream_is_unfinished(self):
        """No upstream (detached HEAD, or the PR branch was never checked out) means the
        push cannot be confirmed - which is not the same as confirming it happened."""
        with patch("triage_daemon.subprocess.run", side_effect=self._git(ahead="", ahead_returncode=128)):
            self.assertNotEqual(triage_daemon.unfinished_cleanup_reason(), "")


class OllamaContextWindowTests(unittest.TestCase):
    """Claude Code does not recognise the Ollama model names and assumes a 200k window,
    auto-compacting to fit. Each compaction costs turns, which is a plausible route to the
    "Reached max turns (150)" that failed the #4992 cleanup."""

    def setUp(self):
        """Start from no Ollama model, regardless of test order, and a clean environment."""
        for name in ("OLLAMA_MODEL", "OLLAMA_REVIEW_MODEL"):
            patcher = patch.object(triage_daemon, name, None)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.dict(triage_daemon.os.environ, {}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        triage_daemon.os.environ.pop("CLAUDE_CODE_MAX_CONTEXT_TOKENS", None)

    def test_a_known_model_gets_its_real_window(self):
        """The whole point: stop compacting a 1M-token model as though it held 200k."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            env = triage_daemon.claude_env()
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1000000")

    def test_an_unknown_model_is_left_alone(self):
        """Overstating a window is worse than understating it: too low only compacts early,
        too high lets a request run past what the model accepts and fail outright. An
        unlisted model keeps Claude Code's own assumption rather than inheriting 1M."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "some-small-model:7b"):
            env = triage_daemon.claude_env()
        self.assertNotIn("CLAUDE_CODE_MAX_CONTEXT_TOKENS", env)

    def test_an_operator_override_wins(self):
        """A value exported for a one-off run must not be silently replaced."""
        triage_daemon.os.environ["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = "250000"
        self.addCleanup(triage_daemon.os.environ.pop, "CLAUDE_CODE_MAX_CONTEXT_TOKENS", None)
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            env = triage_daemon.claude_env()
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "250000")

    def test_no_window_is_set_without_an_ollama_model(self):
        """The default Claude route inherits the daemon's environment, so no window is set on it."""
        self.assertNotIn("CLAUDE_CODE_MAX_CONTEXT_TOKENS", triage_daemon.claude_env())

    def test_the_review_only_route_gets_it_too(self):
        """--ollama_review is how the daemon is actually run, so the window has to follow that
        path as well as --ollama."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            env = triage_daemon.claude_env(review_only=True)
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1000000")

    def test_deepseek_flash_gets_its_real_window(self):
        """deepseek-v4.1-flash:cloud is a 1M-token model the daemon runs under --ollama_review;
        unlisted, Claude Code warned it did not recognise the model and assumed 200k."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "deepseek-v4.1-flash:cloud"):
            env = triage_daemon.claude_env(review_only=True)
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1000000")


class ProcessNewIssueTests(unittest.TestCase):
    """The issue-triage orchestrator. Before it existed, triage() sat bare in the main loop
    and a failure escaped the whole poll cycle - retrying the same issue forever while the
    PR, review, cleanup and journal flows behind it never ran (#5004, 2026-09-08)."""

    def setUp(self):
        """Patch every collaborator process_new_issue() calls."""
        self.patches = {}
        for name in ["sync_repo", "reset_scratch", "triage", "mark_triage_failed", "save_state"]:
            patcher = patch.object(triage_daemon, name)
            self.patches[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.issue = {"number": 5004, "title": "Ghost EV load"}

    def _fail(self):
        self.patches["triage"].side_effect = subprocess.CalledProcessError(1, ["claude"])

    def test_a_successful_triage_advances_the_watermark(self):
        """The ordinary path has to keep working."""
        state = {"last_processed": 5003}
        self.assertTrue(triage_daemon.process_new_issue(self.issue, state))
        self.assertEqual(state["last_processed"], 5004)
        self.patches["mark_triage_failed"].assert_not_called()

    def test_a_failure_does_not_escape_to_the_caller(self):
        """The regression itself: the exception used to abandon the whole poll cycle, so the
        cleanup, review and journal flows queued behind this issue never ran."""
        self._fail()
        state = {"last_processed": 5003}
        try:
            result = triage_daemon.process_new_issue(self.issue, state)
        except subprocess.CalledProcessError:
            self.fail("process_new_issue must not let a failed triage escape the poll cycle")
        self.assertFalse(result)

    def test_a_failure_below_the_limit_keeps_the_watermark_and_counts_the_attempt(self):
        """Retrying is worth doing - #4899 and #5003 both passed on their third attempt - so
        the issue stays at the head of the queue until its attempts are spent."""
        self._fail()
        state = {"last_processed": 5003}
        self.assertFalse(triage_daemon.process_new_issue(self.issue, state))
        self.assertEqual(state["last_processed"], 5003)
        self.assertEqual(state["triage_attempts"]["5004"], 1)
        self.patches["mark_triage_failed"].assert_not_called()

    def test_the_last_attempt_marks_the_issue_and_moves_past_it(self):
        """Unbounded retrying is what burned a full run every ten minutes."""
        self._fail()
        state = {"last_processed": 5003, "triage_attempts": {"5004": triage_daemon.TRIAGE_MAX_ATTEMPTS - 1}}
        self.assertTrue(triage_daemon.process_new_issue(self.issue, state))
        self.assertEqual(state["last_processed"], 5004)
        self.patches["mark_triage_failed"].assert_called_once_with(5004, triage_daemon.TRIAGE_MAX_ATTEMPTS, self.patches["triage"].side_effect)
        self.assertNotIn("5004", state["triage_attempts"])

    def test_a_failing_mark_does_not_abort_the_cycle(self):
        """mark_triage_failed() shells out to gh with check=True. If that raised here it would
        escape to the main loop and abort the rest of the poll cycle with the watermark still
        behind - reintroducing the exact bug at the one point we have decided to move on."""
        self._fail()
        self.patches["mark_triage_failed"].side_effect = subprocess.CalledProcessError(1, ["gh"])
        state = {"last_processed": 5003, "triage_attempts": {"5004": triage_daemon.TRIAGE_MAX_ATTEMPTS - 1}}
        try:
            result = triage_daemon.process_new_issue(self.issue, state)
        except subprocess.CalledProcessError:
            self.fail("a failed mark_triage_failed() must not escape process_new_issue")
        self.assertTrue(result)
        self.assertEqual(state["last_processed"], 5004, "the watermark must advance even when labelling failed")

    def test_a_success_after_earlier_failures_clears_the_counter(self):
        """Otherwise a later unrelated failure would inherit a nearly-spent budget."""
        state = {"last_processed": 5003, "triage_attempts": {"5004": 2}}
        self.assertTrue(triage_daemon.process_new_issue(self.issue, state))
        self.assertNotIn("5004", state["triage_attempts"])
        self.assertEqual(state["last_processed"], 5004)

    def test_a_pending_retry_is_persisted(self):
        """The count has to survive a daemon restart, or the limit never binds."""
        self._fail()
        state = {"last_processed": 5003}
        triage_daemon.process_new_issue(self.issue, state)
        self.patches["save_state"].assert_called_once_with(state)

    def test_state_without_the_counter_still_works(self):
        """Existing state.json files predate triage_attempts."""
        self._fail()
        state = {"last_processed": 5003}
        triage_daemon.process_new_issue(self.issue, state)
        self.assertEqual(state["triage_attempts"], {"5004": 1})


class MarkTriageFailedTests(unittest.TestCase):
    """What a maintainer sees when the bot gives up on an issue."""

    def test_comments_and_labels_the_issue(self):
        """Silently skipping would leave the issue looking untriaged with no explanation."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            triage_daemon.mark_triage_failed(5004, 3)
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertTrue(any("comment" in c for c in commands))
        label_cmd = next(c for c in commands if "edit" in c)
        self.assertIn("BOT_FAILED", label_cmd)

    def test_the_comment_says_how_to_retry(self):
        """The watermark has moved past the issue, so nothing re-triages it on its own."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            triage_daemon.mark_triage_failed(5004, 3)
            body = next(c for c in (call.args[0] for call in mock_run.call_args_list) if "comment" in c)[-1]
        self.assertIn("BOT_REVIEW", body)
        self.assertTrue(body.startswith("Automated "))

    def test_the_comment_says_to_remove_bot_failed_first(self):
        """Nothing in this file ever removes BOT_FAILED, and a successful follow-up clears only
        BOT_REVIEW - so a maintainer who adds BOT_REVIEW while BOT_FAILED is still on ends up
        with a triaged issue permanently labelled as failed. Every other marker here says to
        remove it first; this one has to as well."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            triage_daemon.mark_triage_failed(5004, 3)
            body = next(c for c in (call.args[0] for call in mock_run.call_args_list) if "comment" in c)[-1]
        self.assertIn("Remove `BOT_FAILED`", body)
        self.assertLess(body.index("BOT_FAILED"), body.index("BOT_REVIEW"), "the removal must be stated before the label to add")


class GitnexusIndexTests(DaemonPathsTestCase):
    """CLAUDE.md requires an impact() call before editing any symbol. Until the MCP denial was
    lifted no flow could make one, and runs said so - they grepped for callers instead."""

    def _install_runner(self):
        runner = triage_daemon.GITNEXUS_RUNNER
        runner.parent.mkdir(parents=True, exist_ok=True)
        runner.write_text("// stub")

    def test_nothing_runs_without_the_runner(self):
        """A clone with no .gitnexus/ must degrade quietly, not fail the flow."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            triage_daemon.refresh_gitnexus_index()
        mock_run.assert_not_called()

    def test_analyze_runs_when_head_has_moved(self):
        """The index has to describe the tree the flow is about to read."""
        self._install_runner()
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [MagicMock(returncode=0, stdout="abc1234\n"), MagicMock(returncode=0, stdout="")]
            triage_daemon.refresh_gitnexus_index()
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertIn("analyze", commands[-1])
        self.assertEqual(triage_daemon.GITNEXUS_HEAD_FILE.read_text(), "abc1234")

    def test_analyze_does_not_rewrite_tracked_files(self):
        """A plain analyze rewrites AGENTS.md, CLAUDE.md and the GitNexus skills, which left
        every flow on a dirty clone and made PR #5997's finished cleanup look unpushed."""
        self._install_runner()
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [MagicMock(returncode=0, stdout="abc1234\n"), MagicMock(returncode=0, stdout="")]
            triage_daemon.refresh_gitnexus_index()
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertIn("--index-only", commands[-1])

    def test_analyze_is_skipped_when_head_is_unchanged(self):
        """analyze takes ~37s and sync_repo() runs before every flow, so an unguarded call
        would spend minutes an hour rebuilding an index for a tree that had not moved."""
        self._install_runner()
        triage_daemon.GITNEXUS_HEAD_FILE.write_text("abc1234")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="abc1234\n")
            triage_daemon.refresh_gitnexus_index()
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any("analyze" in c for c in commands))

    def test_a_failed_analyze_does_not_stop_the_flow(self):
        """A stale index degrades an answer; a raised exception would stop the daemon."""
        self._install_runner()
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [MagicMock(returncode=0, stdout="abc1234\n"), MagicMock(returncode=1, stdout="")]
            triage_daemon.refresh_gitnexus_index()
        self.assertFalse(triage_daemon.GITNEXUS_HEAD_FILE.exists(), "a failed analyze must not record the head as indexed")

    def test_an_unreadable_head_leaves_the_index_alone(self):
        """Without a HEAD there is no way to tell whether the index is stale, and an empty
        marker would never match - re-analyzing on every sync from then on."""
        self._install_runner()
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=128, stdout="")
            triage_daemon.refresh_gitnexus_index()
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any("analyze" in c for c in commands))
        self.assertFalse(triage_daemon.GITNEXUS_HEAD_FILE.exists(), "an empty head must never be recorded")

    @patch("builtins.print")
    def test_a_missing_runner_is_reported_once_not_every_sync(self, mock_print):
        """sync_repo() runs before every flow, so an unconditional warning would print the same
        line every few minutes forever."""
        with patch.object(triage_daemon, "_GITNEXUS_RUNNER_WARNED", False):
            triage_daemon.refresh_gitnexus_index()
            triage_daemon.refresh_gitnexus_index()
            triage_daemon.refresh_gitnexus_index()
            printed = [str(call.args[0]) for call in mock_print.call_args_list if "no runner" in str(call.args[0])]
        self.assertEqual(len(printed), 1)

    def test_sync_repo_refreshes_the_index(self):
        """The point of the change: every flow starts against an index of the tree it will read."""
        with patch("triage_daemon.subprocess.run"), patch("triage_daemon.install_push_guard"), patch("triage_daemon.refresh_gitnexus_index") as mock_refresh:
            triage_daemon.sync_repo()
        mock_refresh.assert_called_once()


class McpScopeTests(DaemonPathsTestCase):
    """gitnexus, and nothing else. The operator's own configuration carries other servers and
    a bot session has no business reaching those."""

    def test_the_config_names_only_gitnexus(self):
        """--strict-mcp-config pins the subprocess to whatever is in this file."""
        with patch("triage_daemon.shutil.which", return_value="/usr/local/bin/gitnexus"):
            self.assertTrue(triage_daemon.write_mcp_config())
        config = json.loads(triage_daemon.MCP_CONFIG_FILE.read_text())
        self.assertEqual(list(config["mcpServers"]), ["gitnexus"])

    def test_a_missing_binary_degrades_rather_than_breaking(self):
        """No gitnexus on PATH means no flags and flows that run as they did before."""
        with patch("triage_daemon.shutil.which", return_value=None):
            self.assertFalse(triage_daemon.write_mcp_config())
        self.assertFalse(triage_daemon.MCP_CONFIG_FILE.exists())
        self.assertEqual(triage_daemon.claude_mcp_args(), [])

    def test_a_stale_config_is_removed_when_the_binary_goes_away(self):
        """claude_mcp_args() keys off the file existing, so a config written while gitnexus was
        installed would keep being passed with --strict-mcp-config, pointing every flow at a
        command that is gone."""
        with patch("triage_daemon.shutil.which", return_value="/usr/local/bin/gitnexus"):
            triage_daemon.write_mcp_config()
        self.assertTrue(triage_daemon.MCP_CONFIG_FILE.exists())
        with patch("triage_daemon.shutil.which", return_value=None):
            triage_daemon.write_mcp_config()
        self.assertFalse(triage_daemon.MCP_CONFIG_FILE.exists())
        self.assertEqual(triage_daemon.claude_mcp_args(), [])

    def test_the_pin_is_strict(self):
        """Without --strict-mcp-config the subprocess inherits every server the operator has."""
        triage_daemon.MCP_CONFIG_FILE.write_text("{}")
        args = triage_daemon.claude_mcp_args()
        self.assertIn("--strict-mcp-config", args)
        self.assertEqual(args[args.index("--mcp-config") + 1], str(triage_daemon.MCP_CONFIG_FILE))


class SharedMemoryConfigTests(DaemonPathsTestCase):
    """The shared-memory server joins the pinned config only from the bot's own credentials file."""

    URL = "https://example.supabase.co/functions/v1/agent-memory"
    TOKEN = "amm_" + "b" * 43

    def write_env(self, text, mode=0o600):
        triage_daemon.MEMORY_ENV_FILE.write_text(text)
        triage_daemon.MEMORY_ENV_FILE.chmod(mode)

    def write_config(self, gitnexus="/usr/local/bin/gitnexus"):
        with patch("triage_daemon.shutil.which", return_value=gitnexus):
            return triage_daemon.write_mcp_config()

    def test_credentials_add_the_server_beside_gitnexus(self):
        self.write_env(f"AGENT_MEMORY_URL={self.URL}\nAGENT_MEMORY_TOKEN={self.TOKEN}\n")
        self.assertTrue(self.write_config())
        servers = json.loads(triage_daemon.MCP_CONFIG_FILE.read_text())["mcpServers"]
        self.assertEqual(sorted(servers), ["gitnexus", "shared-memory"])
        self.assertEqual(servers["shared-memory"], {"type": "http", "url": self.URL, "headers": {"Authorization": f"Bearer {self.TOKEN}"}})

    def test_the_config_holding_the_token_is_owner_only(self):
        self.write_env(f"AGENT_MEMORY_URL={self.URL}\nAGENT_MEMORY_TOKEN={self.TOKEN}\n")
        self.write_config()
        self.assertEqual(triage_daemon.MCP_CONFIG_FILE.stat().st_mode & 0o777, 0o600)

    def test_shell_exports_are_ignored(self):
        """An operator's personal all-scopes token in the environment must never become the bot's."""
        with patch.dict(os.environ, {"AGENT_MEMORY_URL": self.URL, "AGENT_MEMORY_TOKEN": self.TOKEN}):
            self.write_config()
        servers = json.loads(triage_daemon.MCP_CONFIG_FILE.read_text())["mcpServers"]
        self.assertEqual(list(servers), ["gitnexus"])

    def test_memory_alone_still_writes_a_config(self):
        """No gitnexus binary no longer means no config when memory is configured."""
        self.write_env(f"AGENT_MEMORY_URL={self.URL}\nAGENT_MEMORY_TOKEN={self.TOKEN}\n")
        self.assertTrue(self.write_config(gitnexus=None))
        self.assertEqual(list(json.loads(triage_daemon.MCP_CONFIG_FILE.read_text())["mcpServers"]), ["shared-memory"])
        self.assertIn("--strict-mcp-config", triage_daemon.claude_mcp_args())

    def test_comments_export_and_quotes_are_tolerated(self):
        self.write_env(f"# bot credentials\nexport AGENT_MEMORY_URL='{self.URL}'\nAGENT_MEMORY_TOKEN=\"{self.TOKEN}\"\nOTHER=x\n")
        self.assertEqual(triage_daemon.read_memory_env(), {"AGENT_MEMORY_URL": self.URL, "AGENT_MEMORY_TOKEN": self.TOKEN})

    def test_an_unusable_file_is_reported_not_used(self):
        for text in (f"AGENT_MEMORY_URL={self.URL}\n", f"AGENT_MEMORY_URL=ftp://x\nAGENT_MEMORY_TOKEN={self.TOKEN}\n", f"AGENT_MEMORY_URL={self.URL}\nAGENT_MEMORY_TOKEN=sk-nope\n"):
            with self.subTest(text=text):
                self.write_env(text)
                with patch("builtins.print") as mock_print:
                    self.assertIsNone(triage_daemon.read_memory_env())
                self.assertIn("without shared memory", mock_print.call_args.args[0])

    def test_a_world_readable_file_is_warned_about(self):
        self.write_env(f"AGENT_MEMORY_URL={self.URL}\nAGENT_MEMORY_TOKEN={self.TOKEN}\n", mode=0o644)
        with patch("builtins.print") as mock_print:
            self.assertIsNotNone(triage_daemon.read_memory_env())
        self.assertIn("chmod 600", mock_print.call_args.args[0])

    def test_an_explicit_path_overrides_the_default(self):
        other = Path(self.tmp_dir.name) / "elsewhere.env"
        other.write_text(f"AGENT_MEMORY_URL={self.URL}\nAGENT_MEMORY_TOKEN={self.TOKEN}\n")
        other.chmod(0o600)
        with patch("triage_daemon.shutil.which", return_value=None):
            self.assertTrue(triage_daemon.write_mcp_config(str(other)))
        self.assertIn("shared-memory", json.loads(triage_daemon.MCP_CONFIG_FILE.read_text())["mcpServers"])

    def test_inherited_memory_variables_are_stripped_from_claude(self):
        with patch.dict(os.environ, {"AGENT_MEMORY_TOKEN": "amm_operator", "AGENT_MEMORY_URL": self.URL, "AGENT_MEMORY_DB_URL": "postgres://x"}):
            env = triage_daemon.claude_env()
        self.assertFalse([k for k in env if k.startswith("AGENT_MEMORY_")])


class McpPermissionTests(unittest.TestCase):
    """The second, independent layer: even if another server were loaded, its tools are not
    permitted. Under dontAsk anything not named in the allowlist is denied."""

    FLOWS = ("ALLOWED_TOOLS", "ALLOWED_TOOLS_PR", "ALLOWED_TOOLS_REVIEW", "ALLOWED_TOOLS_CLEANUP", "ALLOWED_TOOLS_JOURNAL")

    def test_every_flow_may_use_gitnexus(self):
        """CLAUDE.md asks for impact() before any symbol edit - every flow needs the tools."""
        for name in self.FLOWS:
            with self.subTest(flow=name):
                self.assertIn("mcp__gitnexus__*", getattr(triage_daemon, name).split(","))

    def test_every_flow_may_use_shared_memory_but_never_delete_from_it(self):
        """Recall, store, link and claim, yes; delete, prune and both kinds of unlinking are denied, and deny wins over allow."""
        for name in self.FLOWS:
            with self.subTest(flow=name):
                self.assertIn("mcp__shared-memory__*", getattr(triage_daemon, name).split(","))
                denied = getattr(triage_daemon, "DIS" + name).split(",")
                self.assertIn("mcp__shared-memory__delete", denied)
                self.assertIn("mcp__shared-memory__prune", denied)
                self.assertIn("mcp__shared-memory__unrelate_memories", denied)
                self.assertIn("mcp__shared-memory__unlink_memory", denied)
                # Claiming and releasing stay allowed: the bot claims a ticket while it works and releases it when done.
                self.assertNotIn("mcp__shared-memory__claim_memory", denied)
                self.assertNotIn("mcp__shared-memory__release_claim", denied)

    def test_no_flow_gets_a_blanket_mcp_grant(self):
        """A blanket grant would reach the operator's Slack and Drive servers."""
        for name in self.FLOWS:
            with self.subTest(flow=name):
                self.assertNotIn("mcp__*", getattr(triage_daemon, name).split(","))


class WriteGrantTests(unittest.TestCase):
    """Shell redirection (`cmd > file`) is refused with a Bash grant alone and permitted once
    Write is present - checked both ways against claude 2.1.251. That restriction is what made
    runs invent workarounds, and for most flows it was protecting nothing."""

    WRITE_FLOWS = ("ALLOWED_TOOLS", "ALLOWED_TOOLS_PR", "ALLOWED_TOOLS_REVIEW", "ALLOWED_TOOLS_CLEANUP")

    def test_the_flows_that_already_edit_the_clone_get_write(self):
        """Not new reach: each of these already holds clone-wide Edit, so Write only removes
        the need to work around a restriction that never bounded them."""
        for name in self.WRITE_FLOWS:
            with self.subTest(flow=name):
                allowed = getattr(triage_daemon, name).split(",")
                self.assertIn("Write", allowed)
                self.assertIn(f"Edit({triage_daemon.EDIT_SCOPE})", allowed, "Write is only defensible where clone-wide Edit already is")

    def test_the_journal_flush_does_not_get_write(self):
        """The one flow whose edit scope is two exact files rather than the clone, precisely
        because it is also the one that can push. Write would let it author anything in the
        clone and commit it, which is what the narrow scope exists to prevent."""
        self.assertNotIn("Write", triage_daemon.ALLOWED_TOOLS_JOURNAL.split(","))

    def test_the_journal_flush_still_has_its_narrow_edit_scope(self):
        """Guards the pairing: dropping Write is only safe while the edit scope stays narrow."""
        allowed = triage_daemon.ALLOWED_TOOLS_JOURNAL.split(",")
        self.assertNotIn(f"Edit({triage_daemon.EDIT_SCOPE})", allowed)


class CleanupModelTests(unittest.TestCase):
    """cleanup_pr edits a maintainer's branch and pushes it."""

    def test_cleanup_runs_on_claude_not_the_review_model(self):
        """The worst outputs of 2026-09 came from this flow on the review model: overriding a
        contributor's deliberate spelling on circular evidence (#4846), and improvising a push
        to main after a fork branch refused one."""
        source = Path(triage_daemon.__file__).read_text()
        start = source.index("def cleanup_pr(pr_number, force=False):")
        block = source[start : source.index("\ndef ", start + 10)]
        self.assertNotIn("review_only=True", block)

    def test_the_read_only_flows_stay_on_the_review_model(self):
        """Triage and review do not write to the repo; the cost case for Claude is weaker."""
        source = Path(triage_daemon.__file__).read_text()
        for flow in ("def triage(issue_number):", "def review_pr(pr_number"):
            with self.subTest(flow=flow):
                start = source.index(flow)
                block = source[start : source.index("\ndef ", start + 10)]
                self.assertIn("review_only=True", block)


class JournalPrBodyTests(DaemonPathsTestCase):
    """The flush writes its PR body to a file and the daemon opens the PR. A body is many
    lines of markdown, and building one inline for --body is brittle (shell quoting + permission
    matching), while --body-file needs an existing file path the flush has no grant to create.
    PR #5011 shipped a one-line body promising a per-candidate list that never arrived."""

    def test_the_placeholder_is_written_before_the_run(self):
        """Edit needs an existing file, and a Write grant is not an option here."""
        triage_daemon.prepare_journal_body()
        self.assertEqual(triage_daemon.JOURNAL_BODY_FILE.read_text(), triage_daemon.JOURNAL_BODY_PLACEHOLDER)

    def test_a_written_body_is_used(self):
        """The whole point: whatever the flush wrote becomes the PR body."""
        triage_daemon.prepare_journal_body()
        triage_daemon.JOURNAL_BODY_FILE.write_text("Automated update.\n\n- folded #1\n- dropped #2\n")
        self.assertIn("folded #1", triage_daemon.journal_pr_body())

    def test_an_untouched_placeholder_falls_back(self):
        """A flush that forgot must still produce a reviewable PR pointing at the log."""
        triage_daemon.prepare_journal_body()
        body = triage_daemon.journal_pr_body()
        self.assertNotIn("Replace this line", body)
        self.assertTrue(body.startswith("Automated "))

    def test_closing_keywords_cannot_close_anything(self):
        """#6452's body said "#6301 (fix #4756)", and merging it closed the unrelated PR #4756."""
        triage_daemon.prepare_journal_body()
        triage_daemon.JOURNAL_BODY_FILE.write_text("Automated update.\n\n- #6301 (fix #4756) is not merged\n- Fixes: #12, closed owner/repo#3, Resolves https://github.com/springfall2008/batpred/issues/9\n")
        body = triage_daemon.journal_pr_body()
        self.assertIn("(fix `#4756`)", body)
        self.assertIn("Fixes: `#12`", body)
        self.assertIn("closed `owner/repo#3`", body)
        self.assertIn("Resolves `https://github.com/springfall2008/batpred/issues/9`", body)
        self.assertIsNone(triage_daemon.CLOSING_KEYWORD_REF.search(body))

    def test_other_references_are_left_alone(self):
        """Only a reference straight after a closing keyword changes; words that merely contain one, or a
        reference already in a code span, do not."""
        text = "- folded #1, the fix in #2, prefix #3, suffix #4, fixing #5, already fix `#6`, code `fix #7`\n```\nfix #8\n```\n"
        self.assertEqual(triage_daemon.defuse_closing_keywords(text), text)

    def test_marked_up_and_tight_forms_are_defused(self):
        """Markdown emphasis round the keyword, a colon with no space, and a URL with an anchor."""
        text = "_Fixes #3_, **Closes** #4, fix:#5, fix https://github.com/a/b/issues/9#issuecomment-1 now"
        self.assertEqual(
            triage_daemon.defuse_closing_keywords(text),
            "_Fixes `#3`_, **Closes** `#4`, fix:`#5`, fix `https://github.com/a/b/issues/9#issuecomment-1` now",
        )

    def test_punctuation_after_a_url_stays_outside_the_code_span(self):
        """A sentence's full stop or an autolink's closing bracket is not part of the URL."""
        text = "Resolves https://github.com/a/b/issues/9. Also fixes <https://github.com/a/b/pull/10>; done"
        self.assertEqual(
            triage_daemon.defuse_closing_keywords(text),
            "Resolves `https://github.com/a/b/issues/9`. Also fixes <`https://github.com/a/b/pull/10`>; done",
        )

    def test_a_missing_body_file_falls_back(self):
        """The scratch directory is wiped between runs; a missing file must not crash."""
        if triage_daemon.JOURNAL_BODY_FILE.exists():
            triage_daemon.JOURNAL_BODY_FILE.unlink()
        self.assertTrue(triage_daemon.journal_pr_body().startswith("Automated "))


class OpenJournalPrTests(DaemonPathsTestCase):
    """The daemon opens the journal PR, so the flow that can push does not also need to."""

    def test_nothing_is_opened_when_no_branch_was_pushed(self):
        """Step 7 of the skill: a flush that deliberately lands nothing pushes no branch."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=2, stdout="", stderr="")
            triage_daemon.open_journal_pr("2026-09-09")
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any("pr" in c and "create" in c for c in commands))

    def test_the_pr_is_created_from_the_body_file(self):
        """--body-file rather than --body: the body is many lines and cannot go on the command line."""
        triage_daemon.prepare_journal_body()
        triage_daemon.JOURNAL_BODY_FILE.write_text("Automated update.\n\n- folded #1\n")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),  # ls-remote: branch exists
                MagicMock(returncode=0, stdout="[]", stderr=""),  # no PR yet
                MagicMock(returncode=0, stdout="docs(debug-journal): x", stderr=""),  # title
                MagicMock(returncode=0, stdout="https://example/pr/1", stderr=""),  # create
            ]
            triage_daemon.open_journal_pr("2026-09-09")
            create = mock_run.call_args_list[-1].args[0]
        self.assertIn("--body-file", create)
        self.assertNotIn("--body", [a for a in create if a == "--body"])
        self.assertIn("--draft", create)
        self.assertEqual(create[create.index("--head") + 1], "bot/debug-journal-2026-09-09")
        self.assertIn("folded #1", Path(create[create.index("--body-file") + 1]).read_text())

    def test_the_title_comes_from_the_local_branch(self):
        """Not origin/<branch>: both refs resolve after either granted push form, but the local
        one is what the flush definitely created, so this needs no assumption about what a push
        does to remote-tracking refs."""
        triage_daemon.prepare_journal_body()
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),
                MagicMock(returncode=0, stdout="[]", stderr=""),
                MagicMock(returncode=0, stdout="docs(debug-journal): x", stderr=""),
                MagicMock(returncode=0, stdout="", stderr=""),
            ]
            triage_daemon.open_journal_pr("2026-09-09")
            title_cmd = mock_run.call_args_list[2].args[0]
        self.assertIn("origin/main..bot/debug-journal-2026-09-09", title_cmd)
        self.assertFalse(any("origin/bot/debug-journal-2026-09-09" in arg for arg in title_cmd))

    def _open_with_message(self, message):
        """Open the journal PR with the flush commit carrying this message; return (title, body)."""
        triage_daemon.prepare_journal_body()
        triage_daemon.JOURNAL_BODY_FILE.write_text("Automated update.\n")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),
                MagicMock(returncode=0, stdout="[]", stderr=""),
                MagicMock(returncode=0, stdout=message, stderr=""),
                MagicMock(returncode=0, stdout="", stderr=""),
            ]
            triage_daemon.open_journal_pr("2026-09-09")
            create = mock_run.call_args_list[-1].args[0]
        return create[create.index("--title") + 1], Path(create[create.index("--body-file") + 1]).read_text()

    def test_a_closing_reference_in_the_commit_body_is_flagged(self):
        """A merge commit or rebase merge lands the commit message on main verbatim, and the daemon can't
        rewrite a pushed commit, so the PR body has to tell whoever merges to squash."""
        title, body = self._open_with_message("docs(debug-journal): fold 15 findings\n\nNotes #6301, with the fix #4756 unmerged.\n")
        self.assertEqual(title, "docs(debug-journal): fold 15 findings")
        self.assertTrue(body.startswith(triage_daemon.JOURNAL_COMMIT_CLOSING_WARNING))
        self.assertIn("Automated update.", body)

    def test_a_clean_commit_message_adds_no_warning(self):
        """References without a closing keyword, or inside code, are not a problem."""
        title, body = self._open_with_message("docs(debug-journal): fold 15 findings\n\nSee #6301 and `fix #4756`.\n")
        self.assertEqual(title, "docs(debug-journal): fold 15 findings")
        self.assertNotIn("WARNING", body)

    def test_a_closing_reference_in_an_earlier_commit_is_flagged(self):
        """A flush that commits twice: a merge commit or rebase merge lands both messages on main, so a
        closing reference in the first must be caught even though the tip's message is clean. Uses a
        real repository, because only real git shows which commits the daemon's log command reads."""
        clone = triage_daemon.CLONE_DIR
        branch = "bot/debug-journal-2026-09-09"
        real_run = subprocess.run
        # Hermetic git: none of the caller's GIT_* variables (git exports GIT_DIR and GIT_INDEX_FILE to hooks, which
        # would point -C at their repository), and no global or system config (commit.gpgsign would sign, or block)
        git_env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        git_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def git(*args):
            """Run git in the test clone with a fixed identity and no signing."""
            real_run(["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, env=git_env)

        clone.mkdir(parents=True)
        git("init", "-q", "-b", "main")
        git("commit", "-q", "--allow-empty", "-m", "on main: fixes #1 long ago")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        git("checkout", "-q", "-b", branch)
        git("commit", "-q", "--allow-empty", "-m", "docs(debug-journal): fold 15 findings\n\nNotes #6301, with the fix #4756 unmerged.")
        git("commit", "-q", "--allow-empty", "-m", "docs(debug-journal): re-sort the dictionary")

        def fake_run(cmd, *args, **kwargs):
            """Real git log; canned answers for ls-remote, the PR lookup and the create."""
            if cmd[:4] == ["git", "-C", str(clone), "log"]:
                return real_run(cmd, *args, **dict(kwargs, env=git_env))
            if "ls-remote" in cmd:
                return MagicMock(returncode=0, stdout="", stderr="")
            if "list" in cmd:
                return MagicMock(returncode=0, stdout="[]", stderr="")
            return MagicMock(returncode=0, stdout="", stderr="")

        triage_daemon.prepare_journal_body()
        triage_daemon.JOURNAL_BODY_FILE.write_text("Automated update.\n")
        with patch("triage_daemon.subprocess.run", side_effect=fake_run) as mock_run:
            triage_daemon.open_journal_pr("2026-09-09")
            create = mock_run.call_args_list[-1].args[0]
        self.assertIn("create", create)
        self.assertEqual(create[create.index("--title") + 1], "docs(debug-journal): re-sort the dictionary")
        self.assertTrue(Path(create[create.index("--body-file") + 1]).read_text().startswith(triage_daemon.JOURNAL_COMMIT_CLOSING_WARNING))

    def test_a_closing_keyword_in_the_title_is_defused(self):
        """The title is the flush commit's subject, which can carry a closing keyword too."""
        triage_daemon.prepare_journal_body()
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),
                MagicMock(returncode=0, stdout="[]", stderr=""),
                MagicMock(returncode=0, stdout="docs(debug-journal): note the fix #4756", stderr=""),
                MagicMock(returncode=0, stdout="", stderr=""),
            ]
            triage_daemon.open_journal_pr("2026-09-09")
            create = mock_run.call_args_list[-1].args[0]
        self.assertEqual(create[create.index("--title") + 1], "docs(debug-journal): note the fix `#4756`")

    def test_a_missing_scratch_directory_does_not_kill_the_daemon(self):
        """An OSError here is not a CalledProcessError, so it would escape the poll loop and take
        the whole daemon down rather than merely failing to open one PR."""
        import shutil

        triage_daemon.prepare_journal_body()
        shutil.rmtree(triage_daemon.SCRATCH_DIR)
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),
                MagicMock(returncode=0, stdout="[]", stderr=""),
                MagicMock(returncode=0, stdout="docs(debug-journal): x", stderr=""),
                MagicMock(returncode=0, stdout="", stderr=""),
            ]
            triage_daemon.open_journal_pr("2026-09-09")
            create = mock_run.call_args_list[-1].args[0]
        self.assertTrue(Path(create[create.index("--body-file") + 1]).exists())

    def test_an_existing_pr_is_not_duplicated(self):
        """flush_journal() may run again the same day after a restart."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [
                MagicMock(returncode=0, stdout="", stderr=""),  # branch exists
                MagicMock(returncode=0, stdout='[{"number": 5011}]', stderr=""),  # PR already open
            ]
            triage_daemon.open_journal_pr("2026-09-09")
            commands = [call.args[0] for call in mock_run.call_args_list]
        self.assertFalse(any("create" in c for c in commands))


def journal_pr_list(*branches, fork=()):
    """Return `gh pr list --json headRefName,isCrossRepository` output naming these head branches."""
    prs = [{"headRefName": branch, "isCrossRepository": False} for branch in branches]
    prs += [{"headRefName": branch, "isCrossRepository": True} for branch in fork]
    return json.dumps(prs)


class FakeGit:
    """A subprocess.run stand-in for the journal stacking calls, answering by command rather than order.

    `remote` is the set of branches origin has; a fetch or ls-remote of anything else fails.
    `pr_list` is what `gh pr list` prints, or None for an API failure. Every command is kept
    in `commands` so a test can assert what was checked out and what the PR was opened against.
    """

    def __init__(self, remote=(), pr_list="[]"):
        """Record which branches origin holds and what the PR listing returns."""
        self.remote = set(remote)
        self.pr_list = pr_list
        self.commands = []

    def __call__(self, cmd, *args, **kwargs):
        """Answer one command the way git or gh would."""
        self.commands.append(cmd)
        if cmd[:3] == ["gh", "pr", "list"]:
            if "--head" in cmd:  # journal_pr_opened(): no PR yet for today's branch
                return MagicMock(returncode=0, stdout="[]", stderr="")
            if self.pr_list is None:
                return MagicMock(returncode=1, stdout="", stderr="api down")
            return MagicMock(returncode=0, stdout=self.pr_list, stderr="")
        if "fetch" in cmd:
            branch = cmd[-1].split(":")[0].removeprefix("+refs/heads/")
            return MagicMock(returncode=0 if branch in self.remote else 128, stdout="", stderr="")
        if "ls-remote" in cmd:
            return MagicMock(returncode=0 if cmd[-1] in self.remote else 2, stdout="", stderr="")
        if "log" in cmd:
            return MagicMock(returncode=0, stdout="docs(debug-journal): x", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    def checkout(self):
        """Return the `git checkout -B` command that was run."""
        return next(c for c in self.commands if "checkout" in c)

    def create(self):
        """Return the `gh pr create` command that was run."""
        return next(c for c in self.commands if c[:3] == ["gh", "pr", "create"])


class JournalStackBaseTests(unittest.TestCase):
    """Each day's journal branch builds on the newest journal PR still waiting for review.

    On 2026-12-05 four daily PRs were pending, each cut from main, and once the oldest merged
    every later one conflicted with it - they rewrite the same entries. Stacking makes each a
    fast-forward of the last."""

    def _base(self, pr_list):
        with patch("triage_daemon.subprocess.run", FakeGit(pr_list=pr_list)):
            return triage_daemon.journal_stack_base("2026-12-05")

    def test_main_when_no_journal_pr_is_open(self):
        """The ordinary case: the last PR merged, so today starts from main."""
        self.assertEqual(self._base(journal_pr_list("fix/thing-1")), "main")

    def test_the_newest_pending_journal_pr(self):
        """Stacking on an older one would leave today's PR conflicting with the newer one."""
        self.assertEqual(self._base(journal_pr_list("bot/debug-journal-2026-12-01", "bot/debug-journal-2026-12-04", "bot/debug-journal-2026-12-03")), "bot/debug-journal-2026-12-04")

    def test_never_todays_own_branch(self):
        """A restart can re-run the flush on a day whose PR is already open."""
        self.assertEqual(self._base(journal_pr_list("bot/debug-journal-2026-12-05", "bot/debug-journal-2026-12-04")), "bot/debug-journal-2026-12-04")

    def test_a_fork_with_a_matching_branch_name_is_ignored(self):
        """Its branch is not on origin, and building the bot's PR on a stranger's work is never wanted."""
        self.assertEqual(self._base(journal_pr_list(fork=["bot/debug-journal-2026-12-04"])), "main")

    def test_an_api_failure_falls_back_to_main(self):
        """Main costs at worst the old conflict; a wrong base would carry the wrong commits."""
        self.assertEqual(self._base(None), "main")

    def test_unreadable_output_falls_back_to_main(self):
        """A garbled reply is no reason to stop the flush."""
        self.assertEqual(self._base("not json"), "main")


class PrepareJournalBranchTests(DaemonPathsTestCase):
    """prepare_journal_branch() checks today's branch out in the clone before the skill runs."""

    TODAY = "bot/debug-journal-2026-12-05"
    PENDING = "bot/debug-journal-2026-12-04"

    def _prepare(self, fake):
        with patch("triage_daemon.subprocess.run", fake):
            return triage_daemon.prepare_journal_branch("2026-12-05")

    def test_stacks_on_the_pending_pr(self):
        fake = FakeGit(remote={self.PENDING}, pr_list=journal_pr_list(self.PENDING))
        self.assertEqual(self._prepare(fake), self.PENDING)
        self.assertEqual(fake.checkout()[-3:], ["-B", self.TODAY, f"origin/{self.PENDING}"])

    def test_starts_from_main_when_nothing_is_pending(self):
        fake = FakeGit()
        self.assertEqual(self._prepare(fake), "main")
        self.assertEqual(fake.checkout()[-3:], ["-B", self.TODAY, "origin/main"])

    def test_a_base_that_cannot_be_fetched_falls_back_to_main(self):
        """Its PR merged moments ago and the branch was deleted - main now holds that work."""
        fake = FakeGit(remote=set(), pr_list=journal_pr_list(self.PENDING))
        self.assertEqual(self._prepare(fake), "main")
        self.assertEqual(fake.checkout()[-1], "origin/main")

    def test_a_rerun_continues_todays_pushed_branch(self):
        """Starting again from the base would make the push a non-fast-forward, and force pushes
        are denied to this flow, so the second run's work could never land."""
        fake = FakeGit(remote={self.TODAY, self.PENDING}, pr_list=journal_pr_list(self.PENDING, self.TODAY))
        self._prepare(fake)
        self.assertEqual(fake.checkout()[-1], f"origin/{self.TODAY}")

    def test_fetches_name_their_destination_ref(self):
        """origin/<branch> must exist for the checkout, however the clone's fetch mapping was configured."""
        fake = FakeGit(remote={self.PENDING}, pr_list=journal_pr_list(self.PENDING))
        self._prepare(fake)
        fetches = [c for c in fake.commands if "fetch" in c]
        self.assertIn(f"+refs/heads/{self.PENDING}:refs/remotes/origin/{self.PENDING}", [c[-1] for c in fetches])


class StackedJournalPrTests(DaemonPathsTestCase):
    """A stacked PR is opened against the PR it builds on, and says so."""

    TODAY = "bot/debug-journal-2026-12-05"
    PENDING = "bot/debug-journal-2026-12-04"

    def _open(self, fake, base):
        triage_daemon.prepare_journal_body()
        triage_daemon.JOURNAL_BODY_FILE.write_text("Automated debug-journal update.\n\n- folded #1\n")
        with patch("triage_daemon.subprocess.run", fake):
            triage_daemon.open_journal_pr("2026-12-05", base)
        create = fake.create()
        return create, Path(create[create.index("--body-file") + 1]).read_text()

    def test_opened_against_its_base_with_the_merge_order_first(self):
        """So the diff is only today's work and the reviewer knows which to merge first."""
        create, body = self._open(FakeGit(remote={self.TODAY, self.PENDING}), self.PENDING)
        self.assertEqual(create[create.index("--base") + 1], self.PENDING)
        lines = body.splitlines()
        self.assertEqual(lines[0], "Automated debug-journal update.")
        self.assertIn(f"Stacked on `{self.PENDING}`", body.split("- folded #1")[0])
        self.assertIn("- folded #1", body)

    def test_the_note_warns_the_diff_regrows_after_the_base_merges(self):
        """Journal PRs are squash-merged, so once the base merges and this PR is retargeted the base's
        edits reappear in its diff as additions. Without the warning a reviewer reads them as
        re-adding entries the base just added (PR #6534 review)."""
        note = triage_daemon.journal_stack_note(self.PENDING)
        self.assertIn("squash-merged", note)
        self.assertIn("review only the entries this PR's body lists", note)

    def test_a_base_gone_by_open_time_targets_main(self):
        """Its PR merged during the flush; `gh pr create --base` a deleted branch would fail and
        leave the findings queued for a branch nobody opens."""
        create, body = self._open(FakeGit(remote={self.TODAY}), self.PENDING)
        self.assertEqual(create[create.index("--base") + 1], "main")
        self.assertNotIn("Stacked on", body)

    def test_main_gets_no_stack_note(self):
        create, body = self._open(FakeGit(remote={self.TODAY}), "main")
        self.assertEqual(create[create.index("--base") + 1], "main")
        self.assertNotIn("Stacked on", body)

    def test_flush_passes_the_branch_and_base_on(self):
        """The skill must commit on the stacked branch, and the PR must target its base."""
        with patch("triage_daemon.subprocess.run") as mock_run, patch.object(triage_daemon, "open_journal_pr") as mock_open:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-12-05", self.PENDING)
            prompt = mock_run.call_args_list[0][0][0][2]
        self.assertIn(f"branch={self.TODAY}", prompt)
        self.assertIn(f"base={self.PENDING}", prompt)
        mock_open.assert_called_once_with("2026-12-05", self.PENDING)

    def test_closing_check_reads_only_commits_past_the_stack_base(self):
        """A stacked branch holds the pending PR's commits too; those are that PR's to report (#6460)."""
        fake = FakeGit(remote={self.TODAY, self.PENDING})
        self._open(fake, self.PENDING)
        log = next(c for c in fake.commands if "log" in c)
        self.assertEqual(log[-1], f"origin/{self.PENDING}..{self.TODAY}")

    def test_closing_check_falls_back_to_main_when_the_base_is_gone(self):
        """A base that can't be fetched (merged and deleted) widens the check to origin/main rather than hiding commits."""
        fake = FakeGit(remote={self.TODAY})
        self._open(fake, self.PENDING)
        log = next(c for c in fake.commands if "log" in c)
        self.assertEqual(log[-1], f"origin/main..{self.TODAY}")


class JournalSkillStackingTests(unittest.TestCase):
    """The skill's side: it must stay on the branch the daemon stacked, or the stack is lost."""

    SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "journal-update" / "SKILL.md"

    def test_the_skill_no_longer_creates_its_own_branch(self):
        """`git checkout -b` from main is exactly what made every daily PR conflict."""
        self.assertNotIn("git checkout -b", self.SKILL.read_text())

    def test_the_skill_verifies_against_origin_main_when_stacked(self):
        """A stacked tree's code is as old as the pending PR, so the files on disk are not main."""
        self.assertIn("git grep <symbol> origin/main", self.SKILL.read_text())


class JournalCreateGrantTests(unittest.TestCase):
    """The journal flow gave up `gh pr create` when the daemon took the job over."""

    def test_the_journal_flow_no_longer_opens_pull_requests(self):
        """It is the only flow that can push, so every grant it does not need is worth losing."""
        self.assertNotIn("Bash(gh pr create*)", triage_daemon.ALLOWED_TOOLS_JOURNAL.split(","))

    def test_the_pr_flow_keeps_it(self):
        """That flow does still open its own PRs - this must not have been taken from it."""
        self.assertIn("Bash(gh pr create*)", triage_daemon.ALLOWED_TOOLS_PR.split(","))

    def test_the_journal_flow_is_still_denied_pr_creation(self):
        """Losing the grant is not the same as being denied. The denial is what stops a future
        broad `gh` allow rule quietly handing the job back to the one flow that can push."""
        denied = triage_daemon.DISALLOWED_TOOLS_JOURNAL.split(",")
        self.assertTrue(any(bash_rule_matches(rule, "gh pr create --draft") for rule in denied if rule.startswith("Bash(")))

    def test_the_journal_flow_can_write_its_body_file(self):
        """Without this grant the flush has no way to author a multi-line body at all."""
        self.assertIn(f"Edit({triage_daemon.JOURNAL_BODY_SCOPE})", triage_daemon.ALLOWED_TOOLS_JOURNAL.split(","))


class EffectiveOllamaModelTests(unittest.TestCase):
    """Tests for effective_ollama_model(), new - the priority logic behind --ollama
    (every claude invocation) vs --ollama_review (review-only invocations)."""

    def setUp(self):
        """Every test starts from the no-flag default, regardless of test order."""
        for name in ("OLLAMA_MODEL", "OLLAMA_REVIEW_MODEL"):
            patcher = patch.object(triage_daemon, name, None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_none_by_default(self):
        """With neither flag set, every invocation uses the default Claude model."""
        self.assertIsNone(triage_daemon.effective_ollama_model())
        self.assertIsNone(triage_daemon.effective_ollama_model(review_only=True))

    def test_ollama_applies_regardless_of_review_only(self):
        """--ollama (OLLAMA_MODEL) covers every invocation, including PR creation."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.effective_ollama_model(review_only=False), "glm-5.3-flash:cloud")
            self.assertEqual(triage_daemon.effective_ollama_model(review_only=True), "glm-5.3-flash:cloud")

    def test_ollama_review_only_applies_when_review_only_is_true(self):
        """--ollama_review (OLLAMA_REVIEW_MODEL) is ignored unless the caller marks
        this invocation review_only - this is what keeps PR creation (which never
        passes review_only=True) on the default Claude model."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            self.assertIsNone(triage_daemon.effective_ollama_model(review_only=False))
            self.assertEqual(triage_daemon.effective_ollama_model(review_only=True), "glm-5.3-flash:cloud")

    def test_ollama_takes_precedence_over_ollama_review(self):
        """If both somehow end up set, the blanket --ollama model wins."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "full-model"), patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "review-model"):
            self.assertEqual(triage_daemon.effective_ollama_model(review_only=True), "full-model")


class ClaudeModelArgsTests(unittest.TestCase):
    """Tests for claude_model_args(), new - the --ollama/--ollama_review-to---model
    plumbing shared by every 'claude' invocation (triage, triage_followup, create_pr,
    review_pr, cleanup_pr)."""

    def setUp(self):
        """Every test starts from the no-flag default, regardless of test order."""
        for name in ("OLLAMA_MODEL", "OLLAMA_REVIEW_MODEL"):
            patcher = patch.object(triage_daemon, name, None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_empty_by_default(self):
        """With no --ollama, no --model flag is added to any claude invocation."""
        self.assertEqual(triage_daemon.claude_model_args(), [])

    def test_selects_the_configured_model(self):
        """--ollama's model name is passed straight through as --model, :cloud suffix included."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_model_args(), ["--model", "glm-5.3-flash:cloud"])

    def test_review_only_model_used_when_review_only_true(self):
        """claude_model_args(review_only=True) picks up --ollama_review when set -
        the call form triage()/triage_followup()/review_pr()/cleanup_pr() use."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_model_args(review_only=True), ["--model", "glm-5.3-flash:cloud"])

    def test_review_only_model_ignored_by_default(self):
        """claude_model_args() with no argument - the form create_pr() uses - ignores
        --ollama_review, so PR creation is unaffected by it."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_model_args(), [])


class ClaudeEnvTests(unittest.TestCase):
    """Tests for claude_env(), new - the Anthropic-compatible env overrides Ollama's
    Claude Code integration documents (https://docs.ollama.com/integrations/claude-code)."""

    def setUp(self):
        """Every test starts from the no-flag default, regardless of test order."""
        for name in ("OLLAMA_MODEL", "OLLAMA_REVIEW_MODEL"):
            patcher = patch.object(triage_daemon, name, None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_inherits_the_daemon_environment_by_default(self):
        """With no --ollama the subprocess gets the daemon's own environment - no ANTHROPIC_*
        overrides pointing at Ollama - plus only the background-task switch."""
        self.assertEqual(triage_daemon.claude_env(), {**os.environ, "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"})

    def test_background_tasks_are_disabled_on_every_route(self):
        """A `claude -p` run is over when its final message is written, so a command it
        backgrounded is killed with it and nothing ever reads the result. PR #5216's cleanup
        backgrounded its pre-commit run, said it would push once that finished, and exited 0
        with its fixes uncommitted. The switch removes run_in_background from the Bash tool
        (verified against Claude Code 2.1.283), on the Claude and the Ollama routes alike."""
        for model_name, review_only in ((None, False), ("OLLAMA_MODEL", False), ("OLLAMA_REVIEW_MODEL", True)):
            with self.subTest(model=model_name):
                if model_name:
                    with patch.object(triage_daemon, model_name, "glm-5.3-flash:cloud"):
                        env = triage_daemon.claude_env(review_only=review_only)
                else:
                    env = triage_daemon.claude_env()
                self.assertEqual(env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], "1")

    def test_an_operator_cannot_re_enable_background_tasks(self):
        """Unlike the context window, this is a correctness guard, not a tuning knob: a value
        exported in the daemon's shell must not switch backgrounding back on."""
        with patch.dict("os.environ", {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "0"}):
            self.assertEqual(triage_daemon.claude_env()["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], "1")

    def test_adds_the_documented_overrides_when_configured(self):
        """--ollama sets exactly the three env vars Ollama's integration guide documents."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            env = triage_daemon.claude_env()
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "ollama")
        self.assertEqual(env["ANTHROPIC_API_KEY"], "")

    def test_preserves_the_rest_of_the_process_environment(self):
        """The overrides sit on top of the daemon's own environment, not a bare dict -
        the gh/git subcommands inside the claude session still need PATH, HOME, etc."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"), patch.dict("os.environ", {"SOME_OTHER_VAR": "keep-me"}):
            env = triage_daemon.claude_env()
        self.assertEqual(env.get("SOME_OTHER_VAR"), "keep-me")

    def test_review_only_env_used_when_review_only_true(self):
        """claude_env(review_only=True) picks up --ollama_review when set."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            env = triage_daemon.claude_env(review_only=True)
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    def test_review_only_env_ignored_by_default(self):
        """claude_env() with no argument - the form create_pr() uses - ignores --ollama_review."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            env = triage_daemon.claude_env()
        self.assertNotIn("glm-5.3-flash:cloud", env.values())
        self.assertEqual(env.get("ANTHROPIC_BASE_URL"), os.environ.get("ANTHROPIC_BASE_URL"))


class ClaudeBudgetArgsTests(unittest.TestCase):
    """Tests for claude_budget_args(), new - regression tests for issue #4881: a
    triage run against an Ollama model completed its real work and then kept running
    until Claude Code's (Anthropic-priced) cost estimate crossed --max-budget-usd,
    aborting with a false failure that made the daemon retry an already-finished issue."""

    def setUp(self):
        """Every test starts from the no-flag default, regardless of test order."""
        for name in ("OLLAMA_MODEL", "OLLAMA_REVIEW_MODEL"):
            patcher = patch.object(triage_daemon, name, None)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_caps_spend_by_default(self):
        """With no --ollama flag, the budget cap applies as before."""
        self.assertEqual(triage_daemon.claude_budget_args("10.00"), ["--max-budget-usd", "10.00"])

    def test_omitted_when_ollama_is_active(self):
        """--ollama's cost estimate is meaningless for a non-Anthropic model, so the
        cap is dropped entirely rather than left in place to fire falsely."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_budget_args("10.00", review_only=True), [])

    def test_omitted_when_ollama_review_is_active_for_a_review_only_call(self):
        """Same as --ollama, for the review-only flows --ollama_review covers."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_budget_args("10.00", review_only=True), [])

    def test_still_applies_to_pr_creation_under_ollama_review(self):
        """--ollama_review never touches create_pr() (review_only=False there) - it
        still runs on the real Claude model, so its budget cap must still apply."""
        with patch.object(triage_daemon, "OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_budget_args("25.00"), ["--max-budget-usd", "25.00"])

    def test_omitted_from_pr_creation_under_the_blanket_ollama_flag(self):
        """Unlike --ollama_review, --ollama covers every invocation including
        create_pr() - its budget cap is dropped there too."""
        with patch.object(triage_daemon, "OLLAMA_MODEL", "glm-5.3-flash:cloud"):
            self.assertEqual(triage_daemon.claude_budget_args("25.00"), [])


class ParseArgsTests(unittest.TestCase):
    """Tests for parse_args(), new - the --ollama/--ollama_review CLI flags."""

    def test_defaults_to_no_ollama_model(self):
        """Without either flag, both args are None - every claude invocation uses the default model."""
        with patch("sys.argv", ["triage_daemon.py"]):
            args = triage_daemon.parse_args()
        self.assertIsNone(args.ollama)
        self.assertIsNone(args.ollama_review)

    def test_parses_the_ollama_model_flag(self):
        """--ollama <model> is captured verbatim, :cloud suffix included."""
        with patch("sys.argv", ["triage_daemon.py", "--ollama", "glm-5.3-flash:cloud"]):
            args = triage_daemon.parse_args()
        self.assertEqual(args.ollama, "glm-5.3-flash:cloud")
        self.assertIsNone(args.ollama_review)

    def test_parses_the_ollama_review_model_flag(self):
        """--ollama_review <model> is captured verbatim, separately from --ollama."""
        with patch("sys.argv", ["triage_daemon.py", "--ollama_review", "glm-5.3-flash:cloud"]):
            args = triage_daemon.parse_args()
        self.assertEqual(args.ollama_review, "glm-5.3-flash:cloud")
        self.assertIsNone(args.ollama)

    def test_ollama_and_ollama_review_are_mutually_exclusive(self):
        """Passing both is a usage error rather than a silently-resolved precedence -
        --ollama already covers every flow --ollama_review does, so combining them
        would just be ambiguous about which one the user actually meant."""
        with patch("sys.argv", ["triage_daemon.py", "--ollama", "model-a", "--ollama_review", "model-b"]):
            with self.assertRaises(SystemExit):
                triage_daemon.parse_args()


class TriageTests(DaemonPathsTestCase):
    """Tests for triage(), exercised directly here for the first time - previously
    only covered indirectly through the orchestrators, which mock it out."""

    @patch("triage_daemon.subprocess.run")
    def test_invokes_claude_with_the_triage_permission_set(self, mock_run):
        """Runs the /issue-triage skill with the read-only allow/deny lists."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("/issue-triage 4720", cmd[2])
        self.assertIn(triage_daemon.ALLOWED_TOOLS, cmd)
        self.assertIn(triage_daemon.DISALLOWED_TOOLS, cmd)

    @patch("triage_daemon.subprocess.run")
    def test_no_model_flag_or_env_override_by_default(self, mock_run):
        """Without --ollama, the invocation is unchanged: no --model flag, env=None
        so the claude subprocess talks to Anthropic's API as normal."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--model", cmd)
        self.assertEqual(mock_run.call_args.kwargs["env"].get("ANTHROPIC_BASE_URL"), os.environ.get("ANTHROPIC_BASE_URL"))

    @patch("triage_daemon.subprocess.run")
    def test_adds_the_ollama_model_flag_and_env_when_configured(self, mock_run):
        """--ollama appends --model <name> to the cmd and routes the subprocess at
        Ollama's Claude Code compatible endpoint via the env overrides."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    @patch("triage_daemon.subprocess.run")
    def test_ollama_review_model_also_applies_to_triage(self, mock_run):
        """--ollama_review covers first-pass triage too, not just the blanket --ollama."""
        self._patch("OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    @patch("triage_daemon.subprocess.run")
    def test_writes_a_log_file(self, mock_run):
        """A per-issue log file is created under LOG_DIR."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        self.assertTrue((self.log_dir / "issue-4720.log").exists())

    @patch("triage_daemon.subprocess.run")
    def test_drops_the_budget_cap_when_ollama_is_configured(self, mock_run):
        """Regression test for issue #4881: --max-budget-usd's cost estimate fired
        falsely against an Ollama model, so it must not be passed at all in that mode."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--max-budget-usd", cmd)

    @patch("triage_daemon.subprocess.run")
    def test_gets_a_turn_budget_matching_the_write_flows(self, mock_run):
        """100 turns still failed 13 of 154 triage runs between mid-October and 2026-11-05,
        and in Ollama mode --max-turns is the only cap left, so the number has to cover a hard
        investigation - the run that finally finished #5889 took 94 tool calls."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage(4720)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "150")


class CreatePrTests(DaemonPathsTestCase):
    """Tests for create_pr(), new in the bot PR flow."""

    @patch("triage_daemon.subprocess.run")
    def test_invokes_claude_with_the_pr_permission_set(self, mock_run):
        """Runs the /issue-pr skill with the PR-flow allow/deny lists and budget caps."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("/issue-pr 4720", cmd[2])
        self.assertIn(triage_daemon.ALLOWED_TOOLS_PR, cmd)
        self.assertIn(triage_daemon.DISALLOWED_TOOLS_PR, cmd)
        self.assertIn("150", cmd)
        self.assertIn("25.00", cmd)

    @patch("triage_daemon.subprocess.run")
    def test_does_not_raise_on_a_non_zero_exit(self, mock_run):
        """Unlike triage(), a non-zero exit is logged, not raised - the caller decides
        success by checking for the PR afterwards, not from this function's return."""
        mock_run.return_value = MagicMock(returncode=1)
        triage_daemon.create_pr(4720)  # must not raise

    @patch("triage_daemon.subprocess.run")
    def test_writes_a_log_file(self, mock_run):
        """A per-issue PR-flow log file is created under LOG_DIR."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        self.assertTrue((self.log_dir / "issue-4720-pr.log").exists())

    @patch("triage_daemon.subprocess.run")
    def test_adds_the_ollama_model_flag_and_env_when_configured(self, mock_run):
        """Same --ollama wiring as triage() - this flow also shells out to 'claude'."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    @patch("triage_daemon.subprocess.run")
    def test_ollama_review_model_does_not_apply_to_pr_creation(self, mock_run):
        """--ollama_review is scoped to the review-only flows - PR creation must still
        run on the default Claude model even when --ollama_review is set."""
        self._patch("OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--model", cmd)
        self.assertEqual(mock_run.call_args.kwargs["env"].get("ANTHROPIC_BASE_URL"), os.environ.get("ANTHROPIC_BASE_URL"))

    @patch("triage_daemon.subprocess.run")
    def test_budget_cap_still_applies_under_ollama_review(self, mock_run):
        """--ollama_review never touches PR creation - it still runs on the real
        Claude model, so its budget cap (a real spend control there) must stay."""
        self._patch("OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--max-budget-usd", cmd)
        self.assertEqual(cmd[cmd.index("--max-budget-usd") + 1], "25.00")

    @patch("triage_daemon.subprocess.run")
    def test_budget_cap_dropped_under_the_blanket_ollama_flag(self, mock_run):
        """Unlike --ollama_review, --ollama covers PR creation too, so its budget
        cap - meaningless against a non-Anthropic model - is dropped here as well."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--max-budget-usd", cmd)


class ProcessBotPrIssueTests(unittest.TestCase):
    """Tests for process_bot_pr_issue(), the orchestrator wiring the whole BOT_PR flow
    together - new in the bot PR flow."""

    def setUp(self):
        """Patch every collaborator process_bot_pr_issue() calls."""
        self.patches = {}
        for name in [
            "has_existing_pr",
            "sync_repo",
            "reset_scratch",
            "ensure_triaged",
            "triage",
            "is_actionable",
            "create_pr",
            "mark_pr_opened",
            "mark_pr_failed",
            "mark_pr_not_actionable",
            "read_claim_blocked",
            "mark_pr_claimed",
            "remove_force_label",
        ]:
            patcher = patch.object(triage_daemon, name)
            self.patches[name] = patcher.start()
            self.addCleanup(patcher.stop)
        # Most tests don't exercise the actionable check; default it out of the way.
        self.patches["is_actionable"].return_value = True
        # Nobody else holds the claim unless a test says so.
        self.patches["read_claim_blocked"].return_value = None

    def test_marks_opened_when_pr_already_exists_on_entry(self):
        """A pre-existing PR (e.g. from a crashed prior run that never reached the
        label swap) converges the label to BOT_PR_OPENED instead of skipping forever."""
        self.patches["has_existing_pr"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["sync_repo"].assert_not_called()
        self.patches["create_pr"].assert_not_called()
        self.patches["mark_pr_opened"].assert_called_once_with(4720)

    def test_runs_triage_first_when_not_yet_triaged(self):
        """An untriaged issue is triaged before the PR flow runs."""
        self.patches["has_existing_pr"].side_effect = [False, True]  # entry guard, then post-hoc check
        self.patches["ensure_triaged"].return_value = False
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["triage"].assert_called_once_with(4720)
        self.patches["create_pr"].assert_called_once_with(4720)

    def test_skips_triage_when_already_triaged(self):
        """An already-triaged issue goes straight to the PR flow."""
        self.patches["has_existing_pr"].side_effect = [False, True]
        self.patches["ensure_triaged"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [{"name": "BOT_TRIAGED"}], "title": "Solis TOU bit refused"})
        self.patches["triage"].assert_not_called()
        self.patches["create_pr"].assert_called_once_with(4720)

    def test_marks_opened_when_a_pr_exists_afterwards(self):
        """If a PR references the issue after create_pr() runs, swap to BOT_PR_OPENED - and
        since this run opened it, queue the cleanup that acts on its review as well, and claim
        the PR as the bot's for its requester."""
        self.patches["has_existing_pr"].side_effect = [False, True]
        self.patches["ensure_triaged"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["mark_pr_opened"].assert_called_once_with(4720, cleanup=True, opened_by_bot=True)
        self.patches["mark_pr_failed"].assert_not_called()

    def test_stops_as_claimed_when_someone_else_holds_the_issue(self):
        """The skill found another member's claim and wrote the stop file: BOT_PR_CLAIMED, not failed."""
        blocked = {"holder": "trefor", "until": "2026-11-23T10:00:00Z", "description": "fixing the parser"}
        self.patches["has_existing_pr"].side_effect = [False, False]
        self.patches["ensure_triaged"].return_value = True
        self.patches["read_claim_blocked"].return_value = blocked
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["mark_pr_claimed"].assert_called_once_with(4720, blocked)
        self.patches["mark_pr_failed"].assert_not_called()
        self.patches["mark_pr_opened"].assert_not_called()

    def test_bot_force_forces_the_claim_and_is_removed_after_the_run(self):
        """BOT_FORCE passes force to the skill once, then the label goes so a later run doesn't force again."""
        self.patches["has_existing_pr"].side_effect = [False, True]
        self.patches["ensure_triaged"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [{"name": "BOT_FORCE"}], "title": "Solis TOU bit refused"})
        self.patches["create_pr"].assert_called_once_with(4720, force=True)
        self.patches["remove_force_label"].assert_called_once_with("issue", 4720)

    def test_without_bot_force_nothing_is_forced_or_removed(self):
        self.patches["has_existing_pr"].side_effect = [False, True]
        self.patches["ensure_triaged"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["create_pr"].assert_called_once_with(4720)
        self.patches["remove_force_label"].assert_not_called()

    def test_marks_failed_when_no_pr_exists_afterwards(self):
        """If no PR exists after create_pr() runs (quality gate failed), swap to BOT_PR_FAILED."""
        self.patches["has_existing_pr"].side_effect = [False, False]
        self.patches["ensure_triaged"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["mark_pr_failed"].assert_called_once_with(4720)
        self.patches["mark_pr_opened"].assert_not_called()

    def test_not_actionable_after_triage_skips_create_pr(self):
        """If an inline /issue-triage classifies the ticket as a duplicate (and closes
        it), a question, or a configuration issue, the daemon must not implement it."""
        self.patches["has_existing_pr"].return_value = False
        self.patches["ensure_triaged"].return_value = False
        self.patches["is_actionable"].return_value = False
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        self.patches["triage"].assert_called_once_with(4720)
        self.patches["create_pr"].assert_not_called()
        self.patches["mark_pr_not_actionable"].assert_called_once_with(4720)
        self.patches["mark_pr_failed"].assert_not_called()

    @patch("builtins.print")
    def test_prints_the_title_and_link_before_doing_anything(self, mock_print):
        """Prints the issue's title and an openable GitHub link as soon as work starts."""
        self.patches["has_existing_pr"].return_value = True
        triage_daemon.process_bot_pr_issue({"number": 4720, "labels": [], "title": "Solis TOU bit refused"})
        printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("Solis TOU bit refused", printed)
        self.assertIn("https://github.com/springfall2008/batpred/issues/4720", printed)


class FetchBotReviewIssuesTests(unittest.TestCase):
    """Tests for fetch_bot_review_issues(), new in the BOT_REVIEW flow."""

    @patch("triage_daemon.subprocess.run")
    def test_queries_open_issues_labelled_bot_review(self, mock_run):
        """Calls gh issue list scoped to the BOT_REVIEW label and returns the parsed issues."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 3100, "labels": [{"name": "BOT_REVIEW"}], "title": "Old ticket needing review"}]))
        result = triage_daemon.fetch_bot_review_issues()
        self.assertEqual(result, [{"number": 3100, "labels": [{"name": "BOT_REVIEW"}], "title": "Old ticket needing review"}])
        args = mock_run.call_args[0][0]
        self.assertIn("--label", args)
        self.assertEqual(args[args.index("--label") + 1], "BOT_REVIEW")
        json_fields = args[args.index("--json") + 1]
        self.assertIn("title", json_fields.split(","))

    @patch("triage_daemon.subprocess.run")
    def test_requests_a_generous_limit(self, mock_run):
        """gh issue list defaults to 30 results; request enough that BOT_REVIEW issues aren't silently dropped."""
        mock_run.return_value = MagicMock(stdout=json.dumps([]))
        triage_daemon.fetch_bot_review_issues()
        args = mock_run.call_args[0][0]
        self.assertIn("--limit", args)


def comments_json(*comments):
    """Build `gh issue view --json comments` output from (login, body) pairs."""
    return json.dumps({"comments": [{"author": {"login": login}, "body": body} for login, body in comments]})


class FetchWaitingForUserIssuesTests(unittest.TestCase):
    """Tests for fetch_waiting_for_user_issues()."""

    @patch("triage_daemon.subprocess.run")
    def test_requires_both_waiting_for_user_and_bot_triaged(self, mock_run):
        """Two --label flags AND together, so an issue a human parked without bot triage is never picked up."""
        mock_run.return_value = MagicMock(stdout="[]")
        triage_daemon.fetch_waiting_for_user_issues()
        args = mock_run.call_args[0][0]
        labels = [args[i + 1] for i, arg in enumerate(args) if arg == "--label"]
        self.assertEqual(sorted(labels), ["BOT_TRIAGED", "waiting_for_user"])
        self.assertIn("author", args[args.index("--json") + 1].split(","))
        self.assertIn("--limit", args)


class ReporterRepliedSinceBotTests(unittest.TestCase):
    """Tests for reporter_replied_since_bot()."""

    @patch("triage_daemon.subprocess.run")
    def test_reporter_reply_after_triage_comment(self, mock_run):
        mock_run.return_value = MagicMock(stdout=comments_json(("maintainer", "This is an automated first-pass triage ..."), ("reporter", "log attached")))
        self.assertTrue(triage_daemon.reporter_replied_since_bot(5300, "reporter"))

    @patch("triage_daemon.subprocess.run")
    def test_reporter_reply_after_followup_comment(self, mock_run):
        """The most recent bot comment is the reference point, whichever flow posted it."""
        mock_run.return_value = MagicMock(
            stdout=comments_json(
                ("maintainer", "automated first-pass triage"),
                ("reporter", "here you go"),
                ("maintainer", "This is an automated follow-up triage review ..."),
                ("reporter", "and the log"),
            )
        )
        self.assertTrue(triage_daemon.reporter_replied_since_bot(5300, "reporter"))

    @patch("triage_daemon.subprocess.run")
    def test_reply_before_latest_bot_comment_does_not_count(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout=comments_json(
                ("maintainer", "automated first-pass triage"),
                ("reporter", "here you go"),
                ("maintainer", "automated follow-up triage review - still need the log"),
            )
        )
        self.assertFalse(triage_daemon.reporter_replied_since_bot(5300, "reporter"))

    @patch("triage_daemon.subprocess.run")
    def test_someone_else_replying_does_not_count(self, mock_run):
        mock_run.return_value = MagicMock(stdout=comments_json(("maintainer", "automated first-pass triage"), ("bystander", "me too")))
        self.assertFalse(triage_daemon.reporter_replied_since_bot(5300, "reporter"))

    @patch("triage_daemon.subprocess.run")
    def test_no_bot_comment_means_no_wake(self, mock_run):
        """A waiting_for_user a human applied, with no bot comment, is not the bot's to clear."""
        mock_run.return_value = MagicMock(stdout=comments_json(("maintainer", "please attach a log"), ("reporter", "attached")))
        self.assertFalse(triage_daemon.reporter_replied_since_bot(5300, "reporter"))

    @patch("triage_daemon.subprocess.run")
    def test_reporter_reply_after_a_capitalised_triage_comment(self, mock_run):
        """Most real triage comments open "Automated first-pass triage". Missing one left the issue
        looking as if the bot had never spoken, so the reporter's answer never woke it."""
        mock_run.return_value = MagicMock(stdout=comments_json(("maintainer", "🤖 Automated first-pass triage — a maintainer will review before any action is taken."), ("reporter", "log attached")))
        self.assertTrue(triage_daemon.reporter_replied_since_bot(5300, "reporter"))


class IsBotCommentTests(unittest.TestCase):
    """Tests for is_bot_comment()."""

    def test_recognises_each_disclosure_line_whatever_its_case(self):
        """The skills word their opening lines themselves, so the case of the disclosure varies."""
        for body in (
            "🤖 Automated first-pass triage — a maintainer will review before any action is taken.",
            "🤖 This is an automated follow-up triage review (a maintainer will review before any action is taken).",
            "**Automated me-too check** - this looks like a different problem.",
        ):
            with self.subTest(body=body):
                self.assertTrue(triage_daemon.is_bot_comment({"body": body}))

    def test_recognises_the_attachment_nudge(self):
        """The nudge from the issue-attachment-nudge workflow is long and mentions .log and .yaml, so it must not be taken for a me-too post."""
        import issue_attachment_nudge

        self.assertTrue(triage_daemon.is_bot_comment({"body": issue_attachment_nudge.render(issue_attachment_nudge.REASON_OFFER)}))

    def test_an_ordinary_comment_is_not_the_bots(self):
        self.assertFalse(triage_daemon.is_bot_comment({"body": "Same here, my battery stopped charging too."}))


class WakeWaitingIssueTests(unittest.TestCase):
    """Tests for wake_waiting_issue()."""

    ISSUE = {"number": 5300, "title": "Plan looks wrong", "author": {"login": "reporter"}, "labels": [{"name": "waiting_for_user"}, {"name": "BOT_TRIAGED"}]}

    @patch("triage_daemon.reporter_replied_since_bot", return_value=True)
    @patch("triage_daemon.subprocess.run")
    def test_swaps_waiting_for_user_for_bot_review(self, mock_run, mock_replied):
        self.assertTrue(triage_daemon.wake_waiting_issue(self.ISSUE))
        mock_replied.assert_called_once_with(5300, "reporter")
        args = mock_run.call_args[0][0]
        self.assertEqual(args, ["gh", "issue", "edit", "5300", "--repo", "springfall2008/batpred", "--remove-label", "waiting_for_user", "--add-label", "BOT_REVIEW"])

    @patch("triage_daemon.reporter_replied_since_bot", return_value=False)
    @patch("triage_daemon.subprocess.run")
    def test_no_reply_leaves_labels_alone(self, mock_run, _mock_replied):
        self.assertFalse(triage_daemon.wake_waiting_issue(self.ISSUE))
        mock_run.assert_not_called()

    @patch("triage_daemon.reporter_replied_since_bot", return_value=True)
    @patch("triage_daemon.subprocess.run")
    def test_skips_issues_already_queued_or_parked(self, mock_run, mock_replied):
        """BOT_REVIEW is already queued; BOT_FAILED was parked on purpose and must not be retried by a reply."""
        for label in ("BOT_REVIEW", "BOT_FAILED"):
            issue = dict(self.ISSUE, labels=self.ISSUE["labels"] + [{"name": label}])
            self.assertFalse(triage_daemon.wake_waiting_issue(issue))
        mock_run.assert_not_called()
        mock_replied.assert_not_called()


class ReporterReplyIgnoresMeTooTests(unittest.TestCase):
    """A me-too reply to a bystander must not hide a reporter reply that came before it."""

    @patch("triage_daemon.subprocess.run")
    def test_me_too_reply_is_not_the_reference_point(self, mock_run):
        mock_run.return_value = MagicMock(
            stdout=comments_json(
                ("maintainer", "automated first-pass triage"),
                ("reporter", "log attached"),
                ("maintainer", "This is an automated me-too check ..."),
            )
        )
        self.assertTrue(triage_daemon.reporter_replied_since_bot(5300, "reporter"))


class LooksLikeAReportTests(unittest.TestCase):
    """Tests for looks_like_a_report(), the cheap filter in front of a Claude run."""

    def test_plus_one_and_nudges_are_not_reports(self):
        for body in ("+1", "me too", "Any update on this?", "Same here :("):
            self.assertFalse(triage_daemon.looks_like_a_report(body), body)

    def test_attachment_makes_it_a_report(self):
        self.assertTrue(triage_daemon.looks_like_a_report("Same [predbat.log](https://github.com/user-attachments/files/1/predbat.log)"))

    def test_long_text_makes_it_a_report(self):
        self.assertTrue(triage_daemon.looks_like_a_report("I see this too. " + "My Solis exports at 4pm every day even though the plan says hold. " * 3))

    def test_quoted_lines_do_not_count_towards_length(self):
        quote = "\n".join("> " + "quoted text from the original report " * 3 for _ in range(3))
        self.assertFalse(triage_daemon.looks_like_a_report(quote + "\nme too"))


class FindMeTooCommentsTests(unittest.TestCase):
    """Tests for find_me_too_comments()."""

    LONG = "My inverter does something odd here as well, and it has done so every evening this week since I upgraded. " * 2

    @staticmethod
    def _comment(login, body, created="2026-09-27T12:00:00Z", association="NONE", url=None):
        """Build one gh comment dict."""
        return {"author": {"login": login}, "authorAssociation": association, "body": body, "createdAt": created, "url": url or f"https://github.com/x/issues/1#{login}-{created}"}

    def _find(self, mock_run, comments, checked=()):
        """Run find_me_too_comments() over the given comments."""
        mock_run.return_value = MagicMock(stdout=json.dumps({"comments": comments}))
        return triage_daemon.find_me_too_comments(5300, "reporter", "2026-09-27T00:00:00Z", list(checked))

    @patch("triage_daemon.subprocess.run")
    def test_substantial_bystander_comment_is_a_candidate(self, mock_run):
        comment = self._comment("bystander", self.LONG)
        self.assertEqual(self._find(mock_run, [comment]), [comment["url"]])

    @patch("triage_daemon.subprocess.run")
    def test_excludes_reporter_maintainers_bot_old_checked_and_short(self, mock_run):
        comments = [
            self._comment("reporter", self.LONG),
            self._comment("trefor", self.LONG, association="OWNER"),
            self._comment("helper", self.LONG, association="COLLABORATOR"),
            self._comment("bystander", "automated me-too check " + self.LONG, url="u-bot"),
            self._comment("bystander", self.LONG, created="2026-09-26T23:59:59Z", url="u-old"),
            self._comment("bystander", self.LONG, url="u-checked"),
            self._comment("bystander", "+1", url="u-short"),
        ]
        self.assertEqual(self._find(mock_run, comments, checked=["u-checked"]), [])


class FetchRecentlyUpdatedTriagedIssuesTests(unittest.TestCase):
    """Tests for fetch_recently_updated_triaged_issues()."""

    @patch("triage_daemon.subprocess.run")
    def test_filters_by_updated_at_and_scopes_to_bot_triaged(self, mock_run):
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 2, "updatedAt": "2026-09-27T10:00:00Z"}, {"number": 1, "updatedAt": "2026-09-26T10:00:00Z"}]))
        result = triage_daemon.fetch_recently_updated_triaged_issues("2026-09-27T00:00:00Z")
        self.assertEqual([issue["number"] for issue in result], [2])
        args = mock_run.call_args[0][0]
        self.assertEqual(args[args.index("--label") + 1], "BOT_TRIAGED")


class MeTooCheckTests(DaemonPathsTestCase):
    """Tests for me_too_check()."""

    @patch("triage_daemon.subprocess.run")
    def test_invokes_the_skill_read_only(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.me_too_check(5300, "https://c/1")
        cmd = mock_run.call_args[0][0]
        self.assertIn("/issue-me-too 5300 comment=https://c/1", cmd[2])
        self.assertIn(triage_daemon.ALLOWED_TOOLS, cmd)
        self.assertIn(triage_daemon.DISALLOWED_TOOLS, cmd)
        self.assertTrue((self.log_dir / "issue-5300-me-too.log").exists())

    @patch("triage_daemon.subprocess.run")
    def test_raises_on_a_non_zero_exit(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1)
        with self.assertRaises(subprocess.CalledProcessError):
            triage_daemon.me_too_check(5300, "https://c/1")


class ProcessMeTooCommentsTests(DaemonPathsTestCase):
    """Tests for process_me_too_comments()."""

    @patch("triage_daemon.fetch_recently_updated_triaged_issues")
    def test_first_run_only_sets_the_watermark(self, mock_fetch):
        """Switching the feature on must never sweep the backlog."""
        state = {"last_processed": 1}
        triage_daemon.process_me_too_comments(state)
        self.assertIn("me_too_since", state)
        self.assertEqual(state["me_too_checked"], [])
        mock_fetch.assert_not_called()

    @patch("triage_daemon.reset_scratch")
    @patch("triage_daemon.sync_repo")
    @patch("triage_daemon.me_too_check", side_effect=subprocess.CalledProcessError(1, "claude"))
    @patch("triage_daemon.find_me_too_comments", return_value=["https://c/1"])
    @patch("triage_daemon.fetch_recently_updated_triaged_issues", return_value=[{"number": 5300, "author": {"login": "reporter"}}])
    def test_records_a_comment_before_checking_so_a_failure_is_not_retried(self, _fetch, mock_find, mock_check, _sync, _reset):
        state = {"me_too_since": "2026-09-27T00:00:00Z", "me_too_checked": []}
        triage_daemon.process_me_too_comments(state)
        mock_find.assert_called_once_with(5300, "reporter", "2026-09-27T00:00:00Z", ["https://c/1"])
        mock_check.assert_called_once_with(5300, "https://c/1")
        self.assertEqual(state["me_too_checked"], ["https://c/1"])
        self.assertGreater(state["me_too_since"], "2026-09-27T00:00:00Z")
        self.assertEqual(json.loads(self.state_file.read_text())["me_too_checked"], ["https://c/1"])

    @patch("triage_daemon.reset_scratch")
    @patch("triage_daemon.sync_repo")
    @patch("triage_daemon.me_too_check")
    @patch("triage_daemon.find_me_too_comments", return_value=["https://c/new"])
    @patch("triage_daemon.fetch_recently_updated_triaged_issues", return_value=[{"number": 5300, "author": {"login": "reporter"}}])
    def test_checked_list_is_capped(self, _fetch, _find, _check, _sync, _reset):
        state = {"me_too_since": "2026-09-27T00:00:00Z", "me_too_checked": [f"u{i}" for i in range(triage_daemon.ME_TOO_CHECKED_CAP)]}
        triage_daemon.process_me_too_comments(state)
        self.assertEqual(len(state["me_too_checked"]), triage_daemon.ME_TOO_CHECKED_CAP)
        self.assertEqual(state["me_too_checked"][-1], "https://c/new")


class RemoveReviewLabelTests(unittest.TestCase):
    """Tests for remove_review_label(), new in the BOT_REVIEW flow."""

    @patch("triage_daemon.subprocess.run")
    def test_removes_bot_review_label(self, mock_run):
        """Removes BOT_REVIEW, scoped to the configured repo."""
        triage_daemon.remove_review_label(3100)
        args = mock_run.call_args[0][0]
        self.assertEqual(args, ["gh", "issue", "edit", "3100", "--repo", "springfall2008/batpred", "--remove-label", "BOT_REVIEW"])


class MarkReviewFailedTests(unittest.TestCase):
    """Tests for mark_review_failed(), new in the BOT_REVIEW flow."""

    @patch("triage_daemon.subprocess.run")
    def test_comments_then_swaps_labels(self, mock_run):
        """Posts an explanatory comment, then swaps BOT_REVIEW for BOT_FAILED, both scoped to the configured repo."""
        triage_daemon.mark_review_failed(3100)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertEqual(calls[0][:3], ["gh", "issue", "comment"])
        self.assertIn("--repo", calls[0])
        self.assertEqual(
            calls[1],
            [
                "gh",
                "issue",
                "edit",
                "3100",
                "--repo",
                "springfall2008/batpred",
                "--remove-label",
                "BOT_REVIEW",
                "--add-label",
                "BOT_FAILED",
            ],
        )


class TriageFollowupTests(DaemonPathsTestCase):
    """Tests for triage_followup(), new - the BOT_REVIEW follow-up flow for issues
    that already carry BOT_TRIAGED."""

    @patch("triage_daemon.subprocess.run")
    def test_invokes_claude_with_the_read_only_triage_permission_set(self, mock_run):
        """Runs /issue-triage-followup with the same triage allow/deny lists as
        first-pass triage (no commits, pushes, or PR creation)."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage_followup(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("/issue-triage-followup 4720", cmd[2])
        self.assertIn(triage_daemon.ALLOWED_TOOLS, cmd)
        self.assertIn(triage_daemon.DISALLOWED_TOOLS, cmd)

    @patch("triage_daemon.subprocess.run")
    def test_gets_a_turn_budget_for_rereading_the_original_triage(self, mock_run):
        """#5955 and #5556 both died on "Reached max turns (60)" in early November 2026."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage_followup(4720)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "100")

    @patch("triage_daemon.subprocess.run")
    def test_raises_on_a_non_zero_exit(self, mock_run):
        """Unlike create_pr(), a follow-up failure raises - process_bot_review_issue()
        treats this the same way as a first-pass triage failure."""
        mock_run.return_value = MagicMock(returncode=1)
        with self.assertRaises(subprocess.CalledProcessError):
            triage_daemon.triage_followup(4720)

    @patch("triage_daemon.subprocess.run")
    def test_writes_a_log_file(self, mock_run):
        """A per-issue follow-up log file is created under LOG_DIR."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage_followup(4720)
        self.assertTrue((self.log_dir / "issue-4720-followup.log").exists())

    @patch("triage_daemon.subprocess.run")
    def test_adds_the_ollama_model_flag_and_env_when_configured(self, mock_run):
        """Same --ollama wiring as triage() - this flow also shells out to 'claude'."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage_followup(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    @patch("triage_daemon.subprocess.run")
    def test_ollama_review_model_also_applies_to_followup(self, mock_run):
        """--ollama_review covers the follow-up review too."""
        self._patch("OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.triage_followup(4720)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)


class ProcessBotReviewIssueTests(unittest.TestCase):
    """Tests for process_bot_review_issue(), covering all three BOT_REVIEW paths:
    first-pass triage, follow-up review, and old pre-label-ticket backfill."""

    def setUp(self):
        """Patch every collaborator process_bot_review_issue() calls."""
        self.patches = {}
        for name in [
            "is_already_triaged",
            "find_triage_comment",
            "backfill_triaged_label",
            "sync_repo",
            "reset_scratch",
            "triage",
            "triage_followup",
            "remove_review_label",
            "mark_review_failed",
        ]:
            patcher = patch.object(triage_daemon, name)
            self.patches[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def test_already_triaged_runs_a_follow_up_review(self):
        """An issue already carrying BOT_TRIAGED gets a follow-up review, not a fresh
        first-pass triage, and not the old-ticket backfill path."""
        self.patches["is_already_triaged"].return_value = True
        triage_daemon.process_bot_review_issue({"number": 3100, "labels": [{"name": "BOT_TRIAGED"}], "title": "Old ticket needing review"})
        self.patches["find_triage_comment"].assert_not_called()
        self.patches["triage"].assert_not_called()
        self.patches["sync_repo"].assert_called_once()
        self.patches["reset_scratch"].assert_called_once()
        self.patches["triage_followup"].assert_called_once_with(3100)
        self.patches["remove_review_label"].assert_called_once_with(3100)
        self.patches["mark_review_failed"].assert_not_called()

    def test_old_pre_label_ticket_backfills_without_a_follow_up(self):
        """A pre-BOT_TRIAGED-label ticket with an existing comment is backfilled and
        left alone - catching up on backlog is not the same as new information having
        arrived, so no follow-up runs."""
        self.patches["is_already_triaged"].return_value = False
        self.patches["find_triage_comment"].return_value = True
        triage_daemon.process_bot_review_issue({"number": 3100, "labels": [], "title": "Old ticket needing review"})
        self.patches["backfill_triaged_label"].assert_called_once_with(3100)
        self.patches["triage"].assert_not_called()
        self.patches["triage_followup"].assert_not_called()
        self.patches["sync_repo"].assert_not_called()
        self.patches["reset_scratch"].assert_not_called()
        self.patches["remove_review_label"].assert_called_once_with(3100)
        self.patches["mark_review_failed"].assert_not_called()

    def test_never_triaged_runs_first_pass_triage(self):
        """An issue with neither the label nor an existing comment gets a first-pass triage."""
        self.patches["is_already_triaged"].return_value = False
        self.patches["find_triage_comment"].return_value = False
        triage_daemon.process_bot_review_issue({"number": 3100, "labels": [], "title": "Old ticket needing review"})
        self.patches["sync_repo"].assert_called_once()
        self.patches["reset_scratch"].assert_called_once()
        self.patches["triage"].assert_called_once_with(3100)
        self.patches["triage_followup"].assert_not_called()
        self.patches["remove_review_label"].assert_called_once_with(3100)
        self.patches["mark_review_failed"].assert_not_called()

    def test_failed_follow_up_marks_failed_instead_of_removing_the_label(self):
        """A triage_followup() failure swaps to BOT_FAILED rather than retrying next poll."""
        self.patches["is_already_triaged"].return_value = True
        self.patches["triage_followup"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_review_issue({"number": 3100, "labels": [{"name": "BOT_TRIAGED"}], "title": "Old ticket needing review"})
        self.patches["mark_review_failed"].assert_called_once_with(3100, exc=self.patches["triage_followup"].side_effect)
        self.patches["remove_review_label"].assert_not_called()

    def test_failed_first_pass_triage_marks_failed_instead_of_removing_the_label(self):
        """A triage() failure (first-pass path) also swaps to BOT_FAILED."""
        self.patches["is_already_triaged"].return_value = False
        self.patches["find_triage_comment"].return_value = False
        self.patches["triage"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_review_issue({"number": 3100, "labels": [], "title": "Old ticket needing review"})
        self.patches["mark_review_failed"].assert_called_once_with(3100, exc=self.patches["triage"].side_effect)
        self.patches["remove_review_label"].assert_not_called()

    @patch("builtins.print")
    def test_prints_the_title_and_link_before_doing_anything(self, mock_print):
        """Prints the issue's title and an openable GitHub link as soon as work starts."""
        self.patches["is_already_triaged"].return_value = True
        triage_daemon.process_bot_review_issue({"number": 3100, "labels": [], "title": "Old ticket needing review"})
        printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("Old ticket needing review", printed)
        self.assertIn("https://github.com/springfall2008/batpred/issues/3100", printed)


class FetchBotReviewPrsTests(unittest.TestCase):
    """Tests for fetch_bot_review_prs(), new - the BOT_REVIEW-on-PR flow."""

    @patch("triage_daemon.subprocess.run")
    def test_queries_open_prs_labelled_bot_review(self, mock_run):
        """Calls gh pr list scoped to the BOT_REVIEW label and returns the parsed PRs."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4742, "title": "Add confirmed findings"}]))
        result = triage_daemon.fetch_bot_review_prs()
        self.assertEqual(result, [{"number": 4742, "title": "Add confirmed findings"}])
        args = mock_run.call_args[0][0]
        self.assertEqual(args[:3], ["gh", "pr", "list"])
        self.assertIn("--label", args)
        self.assertEqual(args[args.index("--label") + 1], "BOT_REVIEW")
        self.assertIn("--limit", args)


class FetchBotCleanupPrsTests(unittest.TestCase):
    """Tests for fetch_bot_cleanup_prs(), new - the BOT_CLEANUP flow."""

    @patch("triage_daemon.subprocess.run")
    def test_queries_open_prs_labelled_bot_cleanup(self, mock_run):
        """Calls gh pr list scoped to the BOT_CLEANUP label and returns the parsed PRs."""
        mock_run.return_value = MagicMock(stdout=json.dumps([{"number": 4742, "title": "Add confirmed findings"}]))
        result = triage_daemon.fetch_bot_cleanup_prs()
        self.assertEqual(result, [{"number": 4742, "title": "Add confirmed findings"}])
        args = mock_run.call_args[0][0]
        self.assertEqual(args[:3], ["gh", "pr", "list"])
        self.assertIn("--label", args)
        self.assertEqual(args[args.index("--label") + 1], "BOT_CLEANUP")
        self.assertIn("--limit", args)

    @patch("triage_daemon.subprocess.run")
    def test_the_query_asks_for_labels(self, mock_run):
        """process_bot_cleanup_pr() holds a PR that still carries BOT_REVIEW, which it can
        only see if the labels are fetched."""
        mock_run.return_value = MagicMock(stdout="[]")
        triage_daemon.fetch_bot_cleanup_prs()
        cmd = mock_run.call_args[0][0]
        self.assertIn("labels", cmd[cmd.index("--json") + 1].split(","))


class RemovePrReviewLabelTests(unittest.TestCase):
    """Tests for remove_pr_review_label(), new - the BOT_REVIEW-on-PR flow."""

    @patch("triage_daemon.subprocess.run")
    def test_removes_bot_review_label_from_the_pr(self, mock_run):
        """Removes BOT_REVIEW via gh pr edit, scoped to the configured repo."""
        triage_daemon.remove_pr_review_label(4742)
        args = mock_run.call_args[0][0]
        self.assertEqual(args, ["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--remove-label", "BOT_REVIEW"])


class MarkPrReviewFailedTests(unittest.TestCase):
    """Tests for mark_pr_review_failed(), new - the BOT_REVIEW-on-PR flow."""

    @patch("triage_daemon.subprocess.run")
    def test_comments_then_swaps_labels(self, mock_run):
        """Posts an explanatory comment, then swaps BOT_REVIEW for BOT_FAILED, both on the PR."""
        triage_daemon.mark_pr_review_failed(4742)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertEqual(calls[0][:3], ["gh", "pr", "comment"])
        self.assertIn("--repo", calls[0])
        self.assertEqual(
            calls[1],
            ["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--remove-label", "BOT_REVIEW", "--add-label", "BOT_FAILED"],
        )


class ReviewPrTests(DaemonPathsTestCase):
    """Tests for review_pr(), new - runs /pr-review under the comment-only permission set."""

    @patch("triage_daemon.subprocess.run")
    def test_invokes_claude_with_the_review_permission_set(self, mock_run):
        """Runs the /pr-review skill with the scratch dir, under the review-only
        allow/deny lists - no write/push/commit access."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.review_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[2], f"/pr-review 4742 scratch={triage_daemon.SCRATCH_DIR}")
        self.assertIn(triage_daemon.ALLOWED_TOOLS_REVIEW, cmd)
        self.assertIn(triage_daemon.DISALLOWED_TOOLS_REVIEW, cmd)

    @patch("triage_daemon.subprocess.run")
    def test_does_not_let_the_forked_review_post(self, mock_run):
        """/code-review runs its review in a forked subagent, and a fork sees neither our skill
        nor the appended system prompt. Given --comment it posts on its own with whatever gh api
        spelling it picks - PR #5304's run passed `-f body="$(cat ...)"` and every call was denied.
        The daemon must invoke /pr-review, never /code-review."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.review_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("/code-review", cmd[2])
        self.assertNotIn("--comment", cmd[2])

    @patch("triage_daemon.subprocess.run")
    def test_appends_the_gh_api_form_system_prompt(self, mock_run):
        """/pr-review reviews and posts from the main session, which does see an appended system
        prompt, so the gh api command-form rules and the journal request both reach it."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.review_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--append-system-prompt", cmd)
        self.assertIn(triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT, cmd[cmd.index("--append-system-prompt") + 1])

    @patch("triage_daemon.subprocess.run")
    def test_raises_on_a_non_zero_exit(self, mock_run):
        """Matches triage()/triage_followup(): a failed invocation raises."""
        mock_run.return_value = MagicMock(returncode=1)
        with self.assertRaises(subprocess.CalledProcessError):
            triage_daemon.review_pr(4742)

    @patch("triage_daemon.subprocess.run")
    def test_writes_a_log_file(self, mock_run):
        """A per-PR review log file is created under LOG_DIR."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.review_pr(4742)
        self.assertTrue((self.log_dir / "pr-4742-review.log").exists())

    @patch("triage_daemon.subprocess.run")
    def test_adds_the_ollama_model_flag_and_env_when_configured(self, mock_run):
        """Same --ollama wiring as triage() - this flow also shells out to 'claude'."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.review_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    @patch("triage_daemon.subprocess.run")
    def test_ollama_review_model_also_applies_to_pr_review(self, mock_run):
        """--ollama_review covers PR review too - it's one of the review-only flows."""
        self._patch("OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.review_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)


class PrReviewSkillTests(unittest.TestCase):
    """Tests for .claude/skills/pr-review/SKILL.md - the skill review_pr() invokes. It does the
    whole review in the main session and posts it itself, because a forked review cannot see
    any instruction about how to post."""

    SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "pr-review" / "SKILL.md"

    def skill_commands(self):
        """Return every command line from the skill's ```bash blocks, with placeholders filled in."""
        commands, in_block = [], False
        for line in self.SKILL.read_text().splitlines():
            if line.startswith("```"):
                in_block = line == "```bash"
                continue
            if in_block and line.strip():
                commands.append(line.replace("<pr-number>", "4742").replace("<scratch>", str(triage_daemon.SCRATCH_DIR)))
        return commands

    def test_reviews_in_this_session(self):
        """The built-in /code-review reviews in a forked subagent that sees neither this skill nor
        the appended system prompt - PR #5304's and #5574's reviews both posted nothing that way.
        The skill must do the review itself: no /code-review, no subagents, no --comment."""
        text = self.SKILL.read_text()
        self.assertIn("Do not invoke `/code-review`", text)
        self.assertIn("do not start subagents", text)
        self.assertNotIn("Invoke the Skill tool", text)
        self.assertNotIn("--comment", text)

    def test_reviews_the_prs_own_code(self):
        """The clone sits on main. PR #5574's review read main for context because its fetch was
        spelled `git -C <path> fetch` and denied; the skill checks out the PR's head instead."""
        commands = self.skill_commands()
        self.assertIn("git fetch origin pull/4742/head", commands)
        self.assertIn("git checkout --detach FETCH_HEAD", commands)

    def test_every_prescribed_command_is_allowed_and_not_denied(self):
        """Every command the skill prescribes must match a rule in ALLOWED_TOOLS_REVIEW and none in
        DISALLOWED_TOOLS_REVIEW exactly as written, or every run is denied the way #5304's was."""
        allowed = triage_daemon.ALLOWED_TOOLS_REVIEW.split(",")
        denied = triage_daemon.DISALLOWED_TOOLS_REVIEW.split(",")
        commands = self.skill_commands()
        self.assertTrue(commands)
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(any(bash_rule_matches(rule, command) for rule in allowed))
                self.assertFalse(any(bash_rule_matches(rule, command) for rule in denied))

    def test_posts_one_review_with_the_body_in_a_file(self):
        """The one POST reads its body from a file - an inline body holding backticks is command
        substitution to the shell, which is how #5574's comment was denied."""
        command = next(line for line in self.skill_commands() if line.startswith("gh api ") and "/reviews" in line)
        self.assertIn("--input", command)
        self.assertNotIn("body=", command)

    def test_review_is_comment_only_and_disclosed(self):
        """A bot must never approve or request changes, and every body it posts discloses that it is automated."""
        text = self.SKILL.read_text()
        self.assertIn('"event": "COMMENT"', text)
        self.assertIn("_Automated comment from the triage bot._", text)

    def test_opens_with_a_traffic_light_verdict(self):
        """The review body leads with one of three verdicts, so a maintainer knows from the first
        line whether to approve, wait for fixes, or look closer - and the verdict never turns the
        review into an approval or a request for changes. Each verdict is spelled one way only - the
        form the template and example use, with no trailing full stop - so every review writes it
        identically (PR #6418 review)."""
        text = self.SKILL.read_text()
        for verdict in ("🟢 Green - Recommend approval", "🟡 Amber - Recommend addressing the feedback, then approval", "🔴 Red - Needs a closer look"):
            with self.subTest(verdict=verdict):
                self.assertIn(f"- **{verdict}**: ", text)
                self.assertNotIn(f"{verdict}.", text)
        self.assertIn("_Automated comment from the triage bot._\\n\\n**Verdict: <colour emoji> <colour> - <recommendation>**", text)
        self.assertIn("`**Verdict: 🟡 Amber - Recommend addressing the feedback, then approval**`", text)
        self.assertIn("stays `COMMENT` whatever the colour", text)

    def test_carries_the_maintainer_rules(self):
        """The maintainer's standing review rules: tests for every change, docs for user-facing
        changes, no unjustified getattr(), components through ComponentBase rather than self.base,
        no extra complexity, SOLID design."""
        text = self.SKILL.read_text()
        for rule in ("**Tests cover the change.**", "**User-facing changes are documented.**", "**No `getattr()` without a very good reason.**", "**Components go through `ComponentBase`.**", "**No extra complexity.**", "**SOLID design.**"):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)

    def test_runs_the_security_scan_on_every_pr(self):
        """Every review checks that the PR sends no user data off the network without consent, gives
        no third party control or a route to the data (a fake 'fallback' URL harvesting credentials),
        and opens no incoming connection without the user's say-so. Any such finding makes it Red,
        and the body always shows the scan ran."""
        text = self.SKILL.read_text()
        self.assertIn("## 3a. Security scan", text)
        self.assertIn("Do this on every PR, whoever wrote it", text)
        for rule in ("**No user data leaves their network without their consent.**", "**No third party can take control of the system or extract its data.**", "**No incoming connections without the user's permission.**"):
            with self.subTest(rule=rule):
                self.assertIn(rule, text)
        self.assertIn("do not fetch or visit the URL", text)
        # The binary rule judges origin by object and by a log that includes merges, not origin/main..HEAD
        # --no-merges, which misleads on the review's shallow clone (debug journal, "Who built a PR's kernel binaries")
        self.assertIn("git rev-parse HEAD:<path>", text)
        self.assertIn("git log -3 --format='%h|%an|%s' HEAD -- <path>", text)
        self.assertNotIn("git log --no-merges -1", text)
        self.assertIn("`kernel binaries match`", text)
        self.assertIn("is not a candidate", text)
        self.assertIn("any security finding from step 3a, confirmed or not", text)
        self.assertIn("most severe first: security findings from step 3a", text)
        self.assertIn("<security scan line>", text)

    def test_never_runs_the_prs_code(self):
        """A BOT_REVIEW label can land on a fork's PR, and this session holds a credential that can
        post to the repo, so the review must stay a reading exercise."""
        self.assertIn("Never run the PR's code", self.SKILL.read_text())


class ProcessBotReviewPrTests(unittest.TestCase):
    """Tests for process_bot_review_pr(), new - the BOT_REVIEW-on-PR orchestrator."""

    def setUp(self):
        """Patch every collaborator process_bot_review_pr() calls. The activity counter
        defaults to "one more review body afterwards than before", i.e. a review that posted."""
        self.patches = {}
        for name in ["sync_repo", "reset_scratch", "review_pr", "remove_pr_review_label", "mark_pr_review_failed", "pr_review_activity_count", "pr_head_and_labels", "label_review_verdict", "defer_pr_review", "remove_pending_review_label"]:
            patcher = patch.object(triage_daemon, name)
            self.patches[name] = patcher.start()
            self.addCleanup(patcher.stop)
        self.patches["pr_review_activity_count"].side_effect = [3, 4]
        self.patches["pr_head_and_labels"].return_value = ("abc123", {"BOT_REVIEW"})

    def test_a_posted_review_is_labelled_with_its_verdict_for_the_head_it_reviewed(self):
        """The verdict is read for the head captured before the review ran, then BOT_REVIEW goes."""
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["label_review_verdict"].assert_called_once_with(4742, "abc123", {"BOT_REVIEW"})
        self.patches["remove_pr_review_label"].assert_called_once_with(4742)

    def test_commits_pushed_during_the_review_defer_it_and_skip_the_verdict(self):
        """The review describes the old head: labelling it would pin a stale colour on new code.
        The new head waits for the pushes to settle like any other push, rather than being
        reviewed straight away or not at all."""
        self.patches["pr_head_and_labels"].side_effect = [("abc123", {"BOT_REVIEW"}), ("def456", {"BOT_REVIEW", "BOT_REVIEW_PENDING"})]
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["label_review_verdict"].assert_not_called()
        self.patches["defer_pr_review"].assert_called_once_with(4742)
        self.patches["remove_pending_review_label"].assert_not_called()
        self.patches["remove_pr_review_label"].assert_not_called()
        self.patches["mark_pr_review_failed"].assert_not_called()

    def test_a_review_of_the_current_head_clears_a_pending_review(self):
        """A push that was waiting is satisfied by this review, so it must not queue another."""
        self.patches["pr_head_and_labels"].return_value = ("abc123", {"BOT_REVIEW", "BOT_REVIEW_PENDING"})
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["remove_pending_review_label"].assert_called_once_with(4742)
        self.patches["remove_pr_review_label"].assert_called_once_with(4742)
        self.patches["defer_pr_review"].assert_not_called()

    def test_no_pending_label_means_no_extra_gh_call(self):
        """The common case touches only BOT_REVIEW."""
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["remove_pending_review_label"].assert_not_called()

    def test_an_unreadable_head_before_the_review_still_reviews_and_labels(self):
        """The head is only there to pin the verdict, so failing to read it is not a review failure."""
        self.patches["pr_head_and_labels"].side_effect = [subprocess.CalledProcessError(1, ["gh"]), ("def456", {"BOT_REVIEW"})]
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["review_pr"].assert_called_once_with(4742)
        self.patches["label_review_verdict"].assert_called_once_with(4742, None, {"BOT_REVIEW"})
        self.patches["remove_pr_review_label"].assert_called_once_with(4742)

    def test_an_unreadable_pr_after_the_review_still_removes_bot_review(self):
        """The review landed; a failed re-read only costs the verdict label, never a retry loop."""
        self.patches["pr_head_and_labels"].side_effect = [("abc123", set()), subprocess.CalledProcessError(1, ["gh"])]
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["label_review_verdict"].assert_not_called()
        self.patches["remove_pr_review_label"].assert_called_once_with(4742)
        self.patches["mark_pr_review_failed"].assert_not_called()

    def test_a_failed_review_is_not_labelled(self):
        """No review, no verdict."""
        self.patches["review_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["label_review_verdict"].assert_not_called()

    def test_reviews_then_removes_the_label(self):
        """A successful review syncs, reviews, then removes BOT_REVIEW."""
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["sync_repo"].assert_called_once()
        self.patches["reset_scratch"].assert_called_once()
        self.patches["review_pr"].assert_called_once_with(4742)
        self.patches["remove_pr_review_label"].assert_called_once_with(4742)
        self.patches["mark_pr_review_failed"].assert_not_called()

    def test_failed_review_marks_failed_instead_of_removing_the_label(self):
        """A review_pr() failure swaps to BOT_FAILED rather than retrying next poll."""
        self.patches["review_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["mark_pr_review_failed"].assert_called_once()
        self.assertEqual(self.patches["mark_pr_review_failed"].call_args.args[0], 4742)
        self.patches["remove_pr_review_label"].assert_not_called()

    def test_a_review_that_posted_nothing_marks_failed_instead_of_removing_the_label(self):
        """Regression test for PR #4758: the posting step was denied by the permission rules,
        `claude -p` still exited 0, and BOT_REVIEW was cleared - so the PR ended up with no
        review, no BOT_FAILED and nothing to retry. An unchanged activity count is the only
        evidence available that nothing landed, since the exit status cannot show it."""
        self.patches["pr_review_activity_count"].side_effect = [3, 3]
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["mark_pr_review_failed"].assert_called_once()
        self.patches["remove_pr_review_label"].assert_not_called()

    def test_the_posted_nothing_comment_says_why_rather_than_just_pointing_at_the_logs(self):
        """The generic "see the logs" wording sends the maintainer to a log that, in the #4758
        case, reads like a finished review. The comment has to name the actual failure."""
        self.patches["pr_review_activity_count"].side_effect = [3, 3]
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        reason = self.patches["mark_pr_review_failed"].call_args.args[1]
        self.assertIn("posted nothing", reason)

    def test_samples_the_activity_count_before_and_after_the_review(self):
        """The before-sample has to be taken ahead of review_pr(), or a PR that already had
        comments would always look like it gained one."""
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.assertEqual(self.patches["pr_review_activity_count"].call_count, 2)
        for call in self.patches["pr_review_activity_count"].call_args_list:
            self.assertEqual(call.args, (4742,))

    def test_a_failed_review_does_not_sample_the_count_twice(self):
        """When review_pr() raises there is nothing to compare against - the failure is
        already known, so the second gh round trip is skipped."""
        self.patches["review_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        self.assertEqual(self.patches["pr_review_activity_count"].call_count, 1)

    @patch("builtins.print")
    def test_prints_the_title_and_link_before_doing_anything(self, mock_print):
        """Prints the PR's title and an openable GitHub link as soon as work starts."""
        triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
        printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("Add confirmed findings", printed)
        self.assertIn("https://github.com/springfall2008/batpred/pull/4742", printed)


class VerdictLabelTests(unittest.TestCase):
    """Tests for the REVIEW_* verdict labels: parsing a review's verdict and tagging the PR with it."""

    BOT_BODY = "_Automated comment from the triage bot._\n\n**Verdict: {emoji} {colour} - {words}**\n\nWhy.\n"

    def body(self, colour):
        """Build a review body opening with the verdict line exactly as /pr-review writes it."""
        emoji, words = {"Green": ("🟢", "Recommend approval"), "Amber": ("🟡", "Recommend addressing the feedback, then approval"), "Red": ("🔴", "Needs a closer look")}[colour]
        return self.BOT_BODY.format(emoji=emoji, colour=colour, words=words)

    @staticmethod
    def reviews_output(*reviews):
        """What `gh api .../reviews --jq '.[] | {commit_id, body} | @json'` prints: one JSON line per review."""
        return "".join(json.dumps({"commit_id": commit, "body": body}) + "\n" for commit, body in reviews)

    def test_parses_each_colour(self):
        """All three verdicts /pr-review can write are recognised."""
        for colour in ("Green", "Amber", "Red"):
            with self.subTest(colour=colour):
                self.assertEqual(triage_daemon.parse_review_verdict(self.body(colour)), colour)

    def test_a_body_without_a_verdict_line_has_no_verdict(self):
        """A human review, or a bot review from before verdicts, mentioning a colour is not a verdict."""
        self.assertIsNone(triage_daemon.parse_review_verdict("Looks green to me, LGTM"))
        self.assertIsNone(triage_daemon.parse_review_verdict(None))

    def test_every_skill_verdict_parses(self):
        """The regex and the skill's wording must not drift apart: parse each verdict as the skill spells it."""
        text = (Path(__file__).resolve().parent.parent / ".claude" / "skills" / "pr-review" / "SKILL.md").read_text()
        for colour, label in triage_daemon.VERDICT_LABELS.items():
            with self.subTest(colour=colour):
                spelt = re.search(rf"- \*\*(\S+ {colour} - [^*]+)\*\*: ", text)
                self.assertIsNotNone(spelt, f"{colour} verdict not found in the skill")
                self.assertEqual(triage_daemon.parse_review_verdict(f"**Verdict: {spelt.group(1)}**"), colour)
                self.assertIn(label, triage_daemon.VERDICT_LABEL_STYLE)

    @patch("triage_daemon.subprocess.run")
    def test_the_newest_verdict_for_the_head_wins(self, mock_run):
        """Earlier reviews, and reviews of other commits, never decide the label."""
        mock_run.return_value = MagicMock(stdout=self.reviews_output(("abc", self.body("Red")), ("abc", "a human comment"), ("abc", self.body("Amber")), ("old", self.body("Green"))))
        self.assertEqual(triage_daemon.latest_review_verdict(4742, "abc"), "Amber")
        cmd = mock_run.call_args.args[0]
        self.assertIn("repos/springfall2008/batpred/pulls/4742/reviews", cmd)
        self.assertIn("--paginate", cmd)

    @patch("triage_daemon.subprocess.run")
    def test_without_a_head_the_newest_verdict_on_any_commit_wins(self, mock_run):
        """When the head could not be read, fall back to the newest verdict on the PR."""
        mock_run.return_value = MagicMock(stdout=self.reviews_output(("abc", self.body("Red")), ("def", self.body("Green"))))
        self.assertEqual(triage_daemon.latest_review_verdict(4742), "Green")

    @patch("triage_daemon.subprocess.run")
    def test_no_verdict_for_the_head_returns_none(self, mock_run):
        """A verdict on an older commit is not reused for new code."""
        mock_run.return_value = MagicMock(stdout=self.reviews_output(("old", self.body("Green"))))
        self.assertIsNone(triage_daemon.latest_review_verdict(4742, "abc"))

    @patch("triage_daemon.subprocess.run")
    def test_apply_adds_the_colour_and_removes_only_stale_colours_present(self, mock_run):
        """Removing a label the PR does not carry is skipped, so only the old colour is touched."""
        triage_daemon.apply_verdict_label(4742, "Green", {"REVIEW_RED", "BOT_REVIEW"})
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[:5], ["gh", "pr", "edit", "4742", "--repo"])
        self.assertEqual(cmd[cmd.index("--add-label") + 1], "REVIEW_GREEN")
        self.assertEqual([cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--remove-label"], ["REVIEW_RED"])

    @patch("triage_daemon.subprocess.run")
    def test_apply_does_nothing_when_the_label_is_already_right(self, mock_run):
        """A re-review that keeps its colour makes no gh call."""
        triage_daemon.apply_verdict_label(4742, "Amber", {"REVIEW_AMBER"})
        mock_run.assert_not_called()

    @patch.object(triage_daemon, "apply_verdict_label")
    @patch.object(triage_daemon, "latest_review_verdict", return_value="Red")
    def test_label_review_verdict_applies_the_parsed_colour(self, mock_latest, mock_apply):
        """The verdict found for the reviewed head is the one applied."""
        triage_daemon.label_review_verdict(4742, "abc", {"BOT_REVIEW"})
        mock_latest.assert_called_once_with(4742, "abc")
        mock_apply.assert_called_once_with(4742, "Red", {"BOT_REVIEW"})

    @patch.object(triage_daemon, "apply_verdict_label")
    @patch.object(triage_daemon, "latest_review_verdict", return_value=None)
    def test_label_review_verdict_leaves_labels_alone_without_a_verdict(self, mock_latest, mock_apply):
        """No verdict line means no guess at a colour."""
        triage_daemon.label_review_verdict(4742, "abc", set())
        mock_apply.assert_not_called()

    @patch.object(triage_daemon, "apply_verdict_label", side_effect=subprocess.CalledProcessError(1, ["gh"]))
    @patch.object(triage_daemon, "latest_review_verdict", return_value="Green")
    def test_label_review_verdict_never_raises(self, mock_latest, mock_apply):
        """The review has landed; a labelling failure must not turn it into BOT_FAILED."""
        triage_daemon.label_review_verdict(4742, "abc", set())

    @patch("triage_daemon.subprocess.run")
    def test_fetch_pending_review_prs_asks_for_everything_the_promotion_needs(self, mock_run):
        """Open PRs with the pending label, with head, draft flag and labels, in one call."""
        mock_run.return_value = MagicMock(stdout="[]")
        self.assertEqual(triage_daemon.fetch_pending_review_prs(), [])
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--label") + 1], "BOT_REVIEW_PENDING")
        self.assertEqual(cmd[cmd.index("--state") + 1], "open")
        for field in ("headRefOid", "isDraft", "labels"):
            self.assertIn(field, cmd[cmd.index("--json") + 1])

    @patch("triage_daemon.subprocess.run")
    def test_pr_head_and_labels_reads_the_head_and_label_names(self, mock_run):
        """One gh call answers both questions."""
        mock_run.return_value = MagicMock(stdout='{"headRefOid": "abc", "labels": [{"name": "BOT_REVIEW"}, {"name": "REVIEW_RED"}]}')
        self.assertEqual(triage_daemon.pr_head_and_labels(4742), ("abc", {"BOT_REVIEW", "REVIEW_RED"}))

    @patch("triage_daemon.subprocess.run")
    def test_ensure_review_labels_creates_all_four_with_force(self, mock_run):
        """--force updates a label that exists rather than failing on it."""
        triage_daemon.ensure_review_labels()
        created = [call.args[0][3] for call in mock_run.call_args_list]
        self.assertEqual(sorted(created), ["BOT_REVIEW_PENDING", "REVIEW_AMBER", "REVIEW_GREEN", "REVIEW_RED"])
        for call in mock_run.call_args_list:
            self.assertIn("--force", call.args[0])

    @patch("builtins.print")
    @patch("triage_daemon.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["gh"]))
    def test_ensure_review_labels_survives_a_failure(self, mock_run, mock_print):
        """A token without label rights must not stop the daemon from starting."""
        triage_daemon.ensure_review_labels()
        self.assertEqual(mock_run.call_count, 4)


class PendingReviewTests(DaemonPathsTestCase):
    """Tests for promote_quiet_pending_reviews() and the two label helpers around it: a push is
    reviewed once its PR has had no push for REVIEW_QUIET_SECONDS."""

    def setUp(self):
        """Patch the gh list and the label edit; save_state writes to the temp dir."""
        super().setUp()
        fetch = patch.object(triage_daemon, "fetch_pending_review_prs")
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)
        run = patch("triage_daemon.subprocess.run")
        self.run = run.start()
        self.addCleanup(run.stop)
        self.state = {"last_processed": 1}

    @staticmethod
    def pr(number=4742, head="abc", draft=False, labels=("BOT_REVIEW_PENDING",)):
        """One entry as `gh pr list --json number,title,headRefOid,isDraft,labels` returns it."""
        return {"number": number, "title": "A PR", "headRefOid": head, "isDraft": draft, "labels": [{"name": name} for name in labels]}

    def promoted(self):
        """The PR numbers swapped from BOT_REVIEW_PENDING to BOT_REVIEW."""
        return [call.args[0][3] for call in self.run.call_args_list if call.args[0][:3] == ["gh", "pr", "edit"]]

    def test_a_new_head_starts_the_clock_without_promoting(self):
        """First sighting records the head and the time; nothing is queued yet."""
        self.fetch.return_value = [self.pr()]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=1000)
        self.assertEqual(self.state["review_pending"], {"4742": {"head": "abc", "since": 1000}})
        self.assertEqual(self.promoted(), [])

    def test_promotes_after_an_hour_on_the_same_head(self):
        """The swap is one edit, and the PR is forgotten once queued."""
        self.fetch.return_value = [self.pr()]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=1000)
        triage_daemon.promote_quiet_pending_reviews(self.state, now=1000 + triage_daemon.REVIEW_QUIET_SECONDS - 1)
        self.assertEqual(self.promoted(), [])
        triage_daemon.promote_quiet_pending_reviews(self.state, now=1000 + triage_daemon.REVIEW_QUIET_SECONDS)
        self.assertEqual(self.promoted(), ["4742"])
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--remove-label") + 1], "BOT_REVIEW_PENDING")
        self.assertEqual(cmd[cmd.index("--add-label") + 1], "BOT_REVIEW")
        self.assertEqual(self.state["review_pending"], {})

    def test_a_push_restarts_the_clock(self):
        """Fifty minutes on one head, then a push: the hour counts from the new head."""
        self.fetch.return_value = [self.pr(head="abc")]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=0)
        self.fetch.return_value = [self.pr(head="def")]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=3000)
        triage_daemon.promote_quiet_pending_reviews(self.state, now=3700)
        self.assertEqual(self.promoted(), [])
        triage_daemon.promote_quiet_pending_reviews(self.state, now=3000 + triage_daemon.REVIEW_QUIET_SECONDS)
        self.assertEqual(self.promoted(), ["4742"])

    def test_drafts_queued_and_parked_prs_are_left_alone(self):
        """A draft is queued when marked ready; BOT_REVIEW clears the pending label itself; BOT_FAILED waits for a maintainer."""
        self.fetch.return_value = [self.pr(1, draft=True), self.pr(2, labels=("BOT_REVIEW_PENDING", "BOT_REVIEW")), self.pr(3, labels=("BOT_REVIEW_PENDING", "BOT_FAILED"))]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=0)
        triage_daemon.promote_quiet_pending_reviews(self.state, now=10 * triage_daemon.REVIEW_QUIET_SECONDS)
        self.assertEqual(self.promoted(), [])

    def test_a_pr_that_lost_the_label_is_forgotten(self):
        """Closed, merged or cleared by hand: its record is dropped so state.json does not grow."""
        self.fetch.return_value = [self.pr()]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=0)
        self.fetch.return_value = []
        triage_daemon.promote_quiet_pending_reviews(self.state, now=60)
        self.assertEqual(self.state["review_pending"], {})

    def test_the_clock_survives_a_restart(self):
        """The record is saved to state.json, so a restarted daemon does not wait another hour."""
        self.fetch.return_value = [self.pr()]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=0)
        reloaded = triage_daemon.load_state()
        triage_daemon.promote_quiet_pending_reviews(reloaded, now=triage_daemon.REVIEW_QUIET_SECONDS)
        self.assertEqual(self.promoted(), ["4742"])

    def test_defer_swaps_bot_review_for_pending(self):
        """A head pushed mid-review waits like any other push."""
        triage_daemon.defer_pr_review(4742)
        cmd = self.run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--remove-label") + 1], "BOT_REVIEW")
        self.assertEqual(cmd[cmd.index("--add-label") + 1], "BOT_REVIEW_PENDING")

    @patch("builtins.print")
    def test_a_failed_list_skips_promotion_without_raising(self, mock_print):
        """main() runs this before the review and cleanup polls; a gh or JSON failure must not cost them their cycle."""
        for error in (subprocess.CalledProcessError(1, ["gh"]), json.JSONDecodeError("bad", "", 0)):
            with self.subTest(error=type(error).__name__):
                self.fetch.side_effect = error
                triage_daemon.promote_quiet_pending_reviews(self.state, now=0)
                self.assertEqual(self.promoted(), [])

    @patch("builtins.print")
    def test_a_failed_swap_is_retried_next_poll_and_other_prs_still_promote(self, mock_print):
        """One PR's gh failure neither raises nor stops the others; its clock keeps running."""
        self.fetch.return_value = [self.pr(1), self.pr(2)]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=0)
        self.run.side_effect = [subprocess.CalledProcessError(1, ["gh"]), MagicMock()]
        triage_daemon.promote_quiet_pending_reviews(self.state, now=triage_daemon.REVIEW_QUIET_SECONDS)
        self.assertEqual(self.promoted(), ["1", "2"])
        self.assertEqual(list(self.state["review_pending"]), ["1"])
        self.run.side_effect = None
        self.fetch.return_value = [self.pr(1)]  # PR 2 lost the label when it was queued
        triage_daemon.promote_quiet_pending_reviews(self.state, now=triage_daemon.REVIEW_QUIET_SECONDS + 300)
        self.assertEqual(self.promoted(), ["1", "2", "1"])
        self.assertEqual(self.state["review_pending"], {})

    @patch("builtins.print")
    def test_the_label_helpers_never_raise(self, mock_print):
        """The review has landed by the time either runs, so a gh failure is logged, not raised."""
        self.run.side_effect = subprocess.CalledProcessError(1, ["gh"])
        triage_daemon.defer_pr_review(4742)
        triage_daemon.remove_pending_review_label(4742)
        self.assertEqual(self.run.call_count, 2)


class BotReviewLabelWorkflowTests(DaemonPathsTestCase):
    """Runs the shell step of .github/workflows/bot-review-label.yml against a fake `gh`, so the
    queue-and-clear rules are checked as they will actually execute in Actions."""

    WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "bot-review-label.yml"

    @classmethod
    def step_script(cls):
        """Extract the step's `run: |` block, with its indent removed, without needing a YAML parser."""
        lines = cls.WORKFLOW.read_text().splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip() == "run: |")
        indent = None
        body = []
        for line in lines[start + 1 :]:
            if line.strip() and indent is None:
                indent = len(line) - len(line.lstrip())
            if line.strip() and len(line) - len(line.lstrip()) < indent:
                break
            body.append(line[indent:] if line.strip() else "")
        return "\n".join(body) + "\n"

    def run_step(self, action, draft, labels, pending_label_missing=False, all_calls=False):
        """Run the step with a fake gh that reports `labels` and logs every call; return the logged
        edits, or every call with all_calls. pending_label_missing makes the first add of
        BOT_REVIEW_PENDING fail, as gh does when the repository has no such label yet."""
        bin_dir = Path(self.tmp_dir.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        log = Path(self.tmp_dir.name) / "gh.log"
        log.write_text("")
        fake_gh = bin_dir / "gh"
        fake_gh.write_text(
            "#!/bin/bash\n"
            'echo "$*" >> "$GH_LOG"\n'
            'if [ "$1 $2" = "pr view" ]; then printf "%s" "$FAKE_LABELS"; fi\n'
            'if [ -n "$MISSING_MARKER" ] && [ "$*" = "pr edit 4742 --add-label BOT_REVIEW_PENDING" ] && [ ! -e "$MISSING_MARKER" ]; then\n'
            '  touch "$MISSING_MARKER"; echo "could not add label: BOT_REVIEW_PENDING not found" >&2; exit 1\n'
            "fi\n"
        )
        fake_gh.chmod(0o755)
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "GH_LOG": str(log), "FAKE_LABELS": "".join(f"{label}\n" for label in labels), "PR_NUMBER": "4742", "ACTION": action, "DRAFT": draft}
        marker = Path(self.tmp_dir.name) / "pending-label-created"
        if marker.exists():
            marker.unlink()
        if pending_label_missing:
            env["MISSING_MARKER"] = str(marker)
        result = subprocess.run(["bash", "-c", self.step_script()], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text().splitlines()
        return calls if all_calls else [line for line in calls if line.startswith("pr edit")]

    def test_a_missing_pending_label_is_created_then_added(self):
        """Until the daemon restarts on this version nothing else creates BOT_REVIEW_PENDING, so
        the fallback must create it with valid flags and retry the add."""
        calls = self.run_step("synchronize", "false", [], pending_label_missing=True, all_calls=True)
        add = "pr edit 4742 --add-label BOT_REVIEW_PENDING"
        self.assertEqual([call for call in calls if call.startswith(("pr edit", "label"))][0], add)
        create = [call for call in calls if call.startswith("label create")]
        self.assertEqual(len(create), 1)
        self.assertTrue(create[0].startswith("label create BOT_REVIEW_PENDING --color c5def5 --force --description "), create[0])
        color, description = triage_daemon.PENDING_REVIEW_LABEL_STYLE
        self.assertIn(f"--color {color} ", create[0])
        self.assertTrue(create[0].endswith(f"--description {description}"), create[0])
        self.assertEqual(calls[-1], add)

    def test_triggers_on_open_ready_and_push(self):
        """synchronize is the new-commits event; without it a push never re-queues a review."""
        text = self.WORKFLOW.read_text()
        for action in ("opened", "ready_for_review", "synchronize"):
            self.assertIn(f"      - {action}\n", text)
        self.assertIn("pull_request_target:", text)
        self.assertNotIn("actions/checkout", text)

    def test_a_push_strips_the_verdict_at_once_and_waits_for_the_pushes_to_settle(self):
        """New commits make the verdict stale straight away, but the review waits for an hour without a push."""
        self.assertEqual(self.run_step("synchronize", "false", ["REVIEW_AMBER", "bug"]), ["pr edit 4742 --remove-label REVIEW_AMBER", "pr edit 4742 --add-label BOT_REVIEW_PENDING"])

    def test_a_push_to_a_draft_strips_the_verdict_but_does_not_queue(self):
        """A draft is reviewed once it is marked ready, not on every push."""
        self.assertEqual(self.run_step("synchronize", "true", ["REVIEW_GREEN"]), ["pr edit 4742 --remove-label REVIEW_GREEN"])

    def test_a_push_with_no_verdict_just_marks_pending(self):
        """Nothing to remove, so the only edit is the pending label."""
        self.assertEqual(self.run_step("synchronize", "false", []), ["pr edit 4742 --add-label BOT_REVIEW_PENDING"])

    def test_a_push_never_queues_bot_review_directly(self):
        """Only the daemon, after the quiet hour, turns a push into BOT_REVIEW."""
        for labels in ([], ["REVIEW_RED"], ["BOT_REVIEW_PENDING"]):
            with self.subTest(labels=labels):
                self.assertNotIn("pr edit 4742 --add-label BOT_REVIEW", self.run_step("synchronize", "false", labels))

    def test_a_second_push_while_pending_adds_nothing(self):
        """The daemon restarts its clock from the new head; the label is already there."""
        self.assertEqual(self.run_step("synchronize", "false", ["BOT_REVIEW_PENDING"]), [])

    def test_a_push_to_a_parked_pr_does_not_requeue(self):
        """BOT_FAILED means a maintainer re-queues it by hand; a push must not bypass that."""
        self.assertEqual(self.run_step("synchronize", "false", ["BOT_FAILED", "REVIEW_RED"]), ["pr edit 4742 --remove-label REVIEW_RED"])

    def test_a_push_while_queued_still_marks_pending(self):
        """If the queued review has already started, its head is the old one; the daemon then
        defers it. If it has not, the review of the new head clears the pending label."""
        self.assertEqual(self.run_step("synchronize", "false", ["BOT_REVIEW"]), ["pr edit 4742 --add-label BOT_REVIEW_PENDING"])

    def test_ready_for_review_with_a_pending_push_queues_at_once(self):
        """Marking ready is a deliberate signal, so it does not wait out the hour."""
        self.assertEqual(self.run_step("ready_for_review", "false", ["BOT_REVIEW_PENDING"]), ["pr edit 4742 --add-label BOT_REVIEW"])

    def test_ready_for_review_queues_an_unreviewed_head(self):
        """Includes a draft that was pushed to: the push stripped its verdict, so it is queued now."""
        self.assertEqual(self.run_step("ready_for_review", "false", []), ["pr edit 4742 --add-label BOT_REVIEW"])

    def test_ready_for_review_skips_a_head_that_already_has_a_verdict(self):
        """Draft and back with no new commits must not pay for a second identical review."""
        self.assertEqual(self.run_step("ready_for_review", "false", ["REVIEW_GREEN"]), [])

    def test_opened_as_draft_is_not_queued(self):
        """Drafts are never queued."""
        self.assertEqual(self.run_step("opened", "true", []), [])

    def test_opened_ready_is_queued(self):
        """A PR opened ready for review is reviewed straight away."""
        self.assertEqual(self.run_step("opened", "false", []), ["pr edit 4742 --add-label BOT_REVIEW"])


class RemovePrCleanupLabelTests(unittest.TestCase):
    """Tests for remove_pr_cleanup_label(), new - the BOT_CLEANUP flow."""

    @patch("triage_daemon.subprocess.run")
    def test_removes_bot_cleanup_label_from_the_pr(self, mock_run):
        """Removes BOT_CLEANUP via gh pr edit, scoped to the configured repo."""
        triage_daemon.remove_pr_cleanup_label(4742)
        args = mock_run.call_args[0][0]
        self.assertEqual(args, ["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--remove-label", "BOT_CLEANUP"])


class MarkPrCleanupFailedTests(unittest.TestCase):
    """Tests for mark_pr_cleanup_failed(), new - the BOT_CLEANUP flow."""

    @patch("triage_daemon.subprocess.run")
    def test_comments_then_swaps_labels(self, mock_run):
        """Posts an explanatory comment, then swaps BOT_CLEANUP for BOT_FAILED, both on the PR."""
        triage_daemon.mark_pr_cleanup_failed(4742)
        calls = [call.args[0] for call in mock_run.call_args_list]
        self.assertEqual(calls[0][:3], ["gh", "pr", "comment"])
        self.assertIn("--repo", calls[0])
        self.assertEqual(
            calls[1],
            ["gh", "pr", "edit", "4742", "--repo", "springfall2008/batpred", "--remove-label", "BOT_CLEANUP", "--add-label", "BOT_FAILED"],
        )


class MarkPrCleanupFailedReasonTests(unittest.TestCase):
    """mark_pr_cleanup_failed() with a reason - the run exited 0, so its log looks finished."""

    @patch("triage_daemon.subprocess.run")
    def test_the_reason_reaches_the_comment(self, mock_run):
        """ "See the logs" is poor advice when the log reads like a finished run."""
        triage_daemon.mark_pr_cleanup_failed(5216, "Left 2 file(s) uncommitted.")
        body = mock_run.call_args_list[0].args[0][mock_run.call_args_list[0].args[0].index("--body") + 1]
        self.assertTrue(body.startswith("Automated"))
        self.assertIn("Left 2 file(s) uncommitted.", body)


class CleanupPrTests(DaemonPathsTestCase):
    """Tests for cleanup_pr(), new - runs /pr-cleanup under the write-capable cleanup permission set."""

    @patch("triage_daemon.subprocess.run")
    def test_invokes_claude_with_the_cleanup_permission_set(self, mock_run):
        """Runs /pr-cleanup under the write-capable cleanup allow/deny lists."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.cleanup_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertIn("/pr-cleanup 4742", cmd[2])
        self.assertIn(triage_daemon.ALLOWED_TOOLS_CLEANUP, cmd)
        self.assertIn(triage_daemon.DISALLOWED_TOOLS_CLEANUP, cmd)

    @patch("triage_daemon.subprocess.run")
    def test_appends_the_gh_api_form_system_prompt(self, mock_run):
        """Cleanup holds the same scoped gh api grant as the review flow, so it gets the same
        command-form guidance - it reads and replies to review threads through the REST API too."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.cleanup_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--append-system-prompt", cmd)
        self.assertIn(triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT, cmd[cmd.index("--append-system-prompt") + 1])

    @patch("triage_daemon.subprocess.run")
    def test_raises_on_a_non_zero_exit(self, mock_run):
        """Matches triage()/triage_followup()/review_pr(): a failed invocation raises."""
        mock_run.return_value = MagicMock(returncode=1)
        with self.assertRaises(subprocess.CalledProcessError):
            triage_daemon.cleanup_pr(4742)

    @patch("triage_daemon.subprocess.run")
    def test_writes_a_log_file(self, mock_run):
        """A per-PR cleanup log file is created under LOG_DIR."""
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.cleanup_pr(4742)
        self.assertTrue((self.log_dir / "pr-4742-cleanup.log").exists())

    @patch("triage_daemon.subprocess.run")
    def test_adds_the_ollama_model_flag_and_env_when_configured(self, mock_run):
        """Same --ollama wiring as triage() - this flow also shells out to 'claude'."""
        self._patch("OLLAMA_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.cleanup_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "glm-5.3-flash:cloud")
        env = mock_run.call_args.kwargs["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], triage_daemon.OLLAMA_BASE_URL)

    @patch("triage_daemon.subprocess.run")
    def test_ollama_review_model_does_not_apply_to_cleanup(self, mock_run):
        """--ollama_review no longer covers PR cleanup. That flow edits a maintainer's branch
        and pushes it, so it runs on Claude however the review model is set."""
        self._patch("OLLAMA_REVIEW_MODEL", "glm-5.3-flash:cloud")
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.cleanup_pr(4742)
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("glm-5.3-flash:cloud", cmd)
        self.assertEqual(mock_run.call_args.kwargs["env"].get("ANTHROPIC_BASE_URL"), os.environ.get("ANTHROPIC_BASE_URL"), "cleanup must inherit the daemon environment, not the Ollama overrides")


class PushGuardHookTests(DaemonPathsTestCase):
    """The clone's pre-push hook - the only layer that sees what a ref expression resolves
    to, and therefore the only one that actually stops a push to main."""

    def _run_hook(self, remote_ref):
        """Feed the hook one ref update on stdin exactly as git does, return its exit code."""
        hook = Path(self.tmp_dir.name) / "pre-push"
        hook.write_text(triage_daemon.PUSH_GUARD_HOOK)
        hook.chmod(0o755)
        return subprocess.run(
            [str(hook)],
            input=f"refs/heads/local abc123 {remote_ref} def456\n",
            capture_output=True,
            text=True,
        )

    def test_refuses_a_push_to_main(self):
        """The 2026-09-06 incident: `git push origin HEAD:main` reaches the hook as a plain
        `refs/heads/main` remote ref, whatever it was spelled as on the command line."""
        result = self._run_hook("refs/heads/main")
        self.assertEqual(result.returncode, 1)
        self.assertIn("refusing to update main", result.stderr)

    def test_allows_a_push_to_any_other_branch(self):
        """The bot's whole job is pushing branches; only main is off limits."""
        for ref in ("refs/heads/fix/thing-4975", "refs/heads/bot/debug-journal-2026-09-07", "refs/heads/maintenance"):
            with self.subTest(ref=ref):
                self.assertEqual(self._run_hook(ref).returncode, 0)

    def test_sync_repo_installs_the_hook_before_every_flow(self):
        """`.git/hooks` is untracked, so `git clean -fd` never restores it and a hook removed
        by hand would stay removed. Rewriting it each sync is what makes it dependable."""
        (triage_daemon.CLONE_DIR / ".git" / "hooks").mkdir(parents=True, exist_ok=True)
        with patch("triage_daemon.subprocess.run"):
            triage_daemon.sync_repo()
        hook = triage_daemon.CLONE_DIR / ".git" / "hooks" / "pre-push"
        self.assertTrue(hook.exists())
        self.assertTrue(os.access(hook, os.X_OK))

    def test_install_push_guard_overwrites_a_tampered_hook(self):
        """A run that neutered the hook must not have that survive into the next flow."""
        hooks = triage_daemon.CLONE_DIR / ".git" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        (hooks / "pre-push").write_text("#!/bin/sh\nexit 0\n")
        triage_daemon.install_push_guard()
        self.assertEqual((hooks / "pre-push").read_text(), triage_daemon.PUSH_GUARD_HOOK)


class PushToMainPermissionTests(unittest.TestCase):
    """No flow that can push may push to main. Deny rules are belt and braces with the hook:
    they stop the attempt earlier and fail with a legible reason."""

    MAIN_SPELLINGS = (
        "git push origin main",
        "git push -u origin main",
        "git push origin HEAD:main",
        "git push origin HEAD:refs/heads/main",
        "git push origin refs/heads/main",
        "git push --force origin main",
    )

    def _denied(self, flow, command):
        rules = getattr(triage_daemon, f"DISALLOWED_TOOLS_{flow}").split(",")
        return any(bash_rule_matches(rule, command) for rule in rules if rule.startswith("Bash("))

    def _allowed(self, flow, command):
        rules = getattr(triage_daemon, f"ALLOWED_TOOLS_{flow}").split(",")
        return any(bash_rule_matches(rule, command) for rule in rules if rule.startswith("Bash("))

    def test_no_flow_may_push_to_main(self):
        """The regression: on 2026-09-06 a cleanup run pushed an unreviewed commit to upstream
        main because the flow held an unscoped `Bash(git push*)` grant."""
        for flow in ("PR", "CLEANUP", "JOURNAL"):
            for command in self.MAIN_SPELLINGS:
                with self.subTest(flow=flow, command=command):
                    self.assertTrue(self._denied(flow, command))

    def test_no_flow_may_skip_the_pre_push_hook(self):
        """--no-verify would turn the hook off, which would leave nothing enforcing any of this."""
        for flow in ("PR", "CLEANUP", "JOURNAL"):
            for command in ("git push --no-verify", "git push --no-verify origin HEAD:main"):
                with self.subTest(flow=flow, command=command):
                    self.assertTrue(self._denied(flow, command))

    def test_the_pr_flow_can_still_push_its_own_branches(self):
        """Scoping the grant must not cost the flow its actual job."""
        for command in ("git push", "git push -u origin fix/thing-4975", "git push -u origin feat/thing-4975", "git push origin fix/thing-4975"):
            with self.subTest(command=command):
                self.assertTrue(self._allowed("PR", command) and not self._denied("PR", command))

    def test_the_cleanup_flow_gets_only_the_bare_push_its_skill_uses(self):
        """`gh pr checkout` gives the branch an upstream, so cleanup never needs to name a
        remote or a ref - and naming one is how the push to main was spelled."""
        self.assertTrue(self._allowed("CLEANUP", "git push"))
        for command in ("git push origin fix/thing-4975", "git push -u origin some-branch"):
            with self.subTest(command=command):
                self.assertFalse(self._allowed("CLEANUP", command))

    def test_the_journal_flow_keeps_its_own_branch_grant(self):
        """The narrowest grant of the three, and unaffected by the new denials."""
        self.assertTrue(self._allowed("JOURNAL", "git push -u origin bot/debug-journal-2026-09-07"))
        self.assertFalse(self._denied("JOURNAL", "git push -u origin bot/debug-journal-2026-09-07"))


class ForkHeadCleanupTests(unittest.TestCase):
    """A fork-head PR branch is not writable with this credential. Detecting that up front is
    what stops a run discovering it mid-flight and improvising a different target."""

    def test_detects_a_fork_head(self):
        """The shape that led to the 2026-09-06 push to main."""
        self.assertTrue(triage_daemon.pr_head_is_fork({"number": 4846, "headRepositoryOwner": {"login": "gcoan"}}))

    def test_a_branch_in_this_repo_is_not_a_fork(self):
        """The ordinary case must be unaffected."""
        self.assertFalse(triage_daemon.pr_head_is_fork({"number": 4968, "headRepositoryOwner": {"login": "springfall2008"}}))

    def test_missing_owner_is_not_treated_as_a_fork(self):
        """Absent data should not silently disable the cleanup flow for every PR."""
        for pr in ({"number": 1}, {"number": 2, "headRepositoryOwner": None}):
            with self.subTest(pr=pr):
                self.assertFalse(triage_daemon.pr_head_is_fork(pr))

    def test_the_query_asks_for_the_head_owner(self):
        """pr_head_is_fork() can only work if the field is actually fetched."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="[]")
            triage_daemon.fetch_bot_cleanup_prs()
            cmd = mock_run.call_args[0][0]
        self.assertIn("headRepositoryOwner", cmd[cmd.index("--json") + 1])


class ForkHeadSkipTests(unittest.TestCase):
    """A fork-head PR is skipped with an explanation rather than attempted."""

    def setUp(self):
        """Patch every collaborator process_bot_cleanup_pr() calls."""
        self.patches = {}
        for name in [
            "sync_repo",
            "reset_scratch",
            "cleanup_pr",
            "unfinished_cleanup_reason",
            "remove_pr_cleanup_label",
            "mark_pr_cleanup_failed",
            "mark_pr_cleanup_unsupported",
            "read_claim_blocked",
            "mark_pr_cleanup_claimed",
            "remove_force_label",
            "resolve_addressed_threads",
        ]:
            patcher = patch.object(triage_daemon, name)
            self.patches[name] = patcher.start()
            self.addCleanup(patcher.stop)
        # A finished run by default - the tests that want an unfinished one say so
        self.patches["unfinished_cleanup_reason"].return_value = ""
        # Nobody else holds the claim unless a test says so.
        self.patches["read_claim_blocked"].return_value = None

    def test_a_fork_head_pr_is_never_checked_out_or_cleaned(self):
        """Nothing should run against a PR whose fixes could not be pushed back anyway."""
        triage_daemon.process_bot_cleanup_pr({"number": 4846, "title": "x", "headRepositoryOwner": {"login": "gcoan"}})
        self.patches["sync_repo"].assert_not_called()
        self.patches["cleanup_pr"].assert_not_called()
        self.patches["mark_pr_cleanup_unsupported"].assert_called_once_with(4846)

    def test_the_label_is_cleared_so_it_is_not_retried_every_poll(self):
        """Left labelled, such a PR would be picked up on every cycle forever."""
        triage_daemon.process_bot_cleanup_pr({"number": 4846, "title": "x", "headRepositoryOwner": {"login": "gcoan"}})
        self.patches["remove_pr_cleanup_label"].assert_not_called()
        self.patches["mark_pr_cleanup_unsupported"].assert_called_once()


class ProcessBotCleanupPrTests(unittest.TestCase):
    """Tests for process_bot_cleanup_pr(), new - the BOT_CLEANUP orchestrator."""

    def setUp(self):
        """Patch every collaborator process_bot_cleanup_pr() calls."""
        self.patches = {}
        for name in [
            "sync_repo",
            "reset_scratch",
            "cleanup_pr",
            "unfinished_cleanup_reason",
            "remove_pr_cleanup_label",
            "mark_pr_cleanup_failed",
            "mark_pr_cleanup_unsupported",
            "read_claim_blocked",
            "mark_pr_cleanup_claimed",
            "remove_force_label",
            "resolve_addressed_threads",
        ]:
            patcher = patch.object(triage_daemon, name)
            self.patches[name] = patcher.start()
            self.addCleanup(patcher.stop)
        # A finished run by default - the tests that want an unfinished one say so
        self.patches["unfinished_cleanup_reason"].return_value = ""
        # Nobody else holds the claim unless a test says so.
        self.patches["read_claim_blocked"].return_value = None

    def test_cleans_up_then_removes_the_label(self):
        """A successful cleanup syncs, cleans up, then removes BOT_CLEANUP."""
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["sync_repo"].assert_called_once()
        self.patches["reset_scratch"].assert_called_once()
        self.patches["cleanup_pr"].assert_called_once_with(4742)
        self.patches["remove_pr_cleanup_label"].assert_called_once_with(4742)
        self.patches["mark_pr_cleanup_failed"].assert_not_called()

    def test_resolves_the_addressed_threads_before_removing_the_label(self):
        """A PR cannot merge with an unresolved thread, so a finished cleanup resolves the threads
        it addressed - after the push is confirmed, and before BOT_CLEANUP goes."""
        order = MagicMock()
        order.attach_mock(self.patches["unfinished_cleanup_reason"], "unfinished")
        order.attach_mock(self.patches["resolve_addressed_threads"], "resolve")
        order.attach_mock(self.patches["remove_pr_cleanup_label"], "remove_label")
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.assertEqual([call[0] for call in order.mock_calls], ["unfinished", "resolve", "remove_label"])
        self.patches["resolve_addressed_threads"].assert_called_once()

    def test_only_replies_from_this_run_count_towards_resolving(self):
        """The resolver is given the run's start, taken before /pr-cleanup runs, so a reply left by
        an earlier run cannot resolve a thread a reviewer has since reopened."""
        with patch.object(triage_daemon.time, "time", return_value=1764340000.0):
            triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["resolve_addressed_threads"].assert_called_once_with(4742, 1764340000.0)

    def test_resolves_nothing_when_the_run_did_not_finish(self):
        """Unpushed work means nothing is fixed on the PR yet, so every thread stays open - as it
        does for a failed invocation or a claim held by someone else."""
        self.patches["unfinished_cleanup_reason"].return_value = "The run exited cleanly but left uncommitted changes."
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["unfinished_cleanup_reason"].return_value = ""
        self.patches["read_claim_blocked"].return_value = {"holder": "trefor", "until": None, "description": ""}
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["read_claim_blocked"].return_value = None
        self.patches["cleanup_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["resolve_addressed_threads"].assert_not_called()

    def test_stops_as_claimed_when_someone_else_holds_the_pr(self):
        """The skill found another member's claim on the PR's memory: BOT_CLEANUP_CLAIMED, label not just removed."""
        blocked = {"holder": "trefor", "until": None, "description": "reworking this myself"}
        self.patches["read_claim_blocked"].return_value = blocked
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["mark_pr_cleanup_claimed"].assert_called_once_with(4742, blocked)
        self.patches["remove_pr_cleanup_label"].assert_not_called()
        self.patches["mark_pr_cleanup_failed"].assert_not_called()

    def test_bot_force_on_the_pr_forces_the_cleanup_claim_once(self):
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings", "labels": [{"name": "BOT_FORCE"}]})
        self.patches["cleanup_pr"].assert_called_once_with(4742, force=True)
        self.patches["remove_force_label"].assert_called_once_with("pr", 4742)

    def test_bot_force_is_removed_even_when_the_cleanup_fails(self):
        self.patches["cleanup_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings", "labels": [{"name": "BOT_FORCE"}]})
        self.patches["remove_force_label"].assert_called_once_with("pr", 4742)

    def test_failed_cleanup_marks_failed_instead_of_removing_the_label(self):
        """A cleanup_pr() failure swaps to BOT_FAILED rather than retrying next poll."""
        self.patches["cleanup_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["mark_pr_cleanup_failed"].assert_called_once_with(4742, exc=self.patches["cleanup_pr"].side_effect)
        self.patches["remove_pr_cleanup_label"].assert_not_called()

    def test_a_run_that_exits_cleanly_but_leaves_work_behind_is_a_failure(self):
        """PR #5216 on 2026-09-26: the run exited 0 with its fixes uncommitted and its merge
        unpushed, and BOT_CLEANUP was removed as though it had finished - leaving the PR with no
        push, no reply and nothing marking it for a retry."""
        self.patches["unfinished_cleanup_reason"].return_value = "The run exited cleanly but left uncommitted changes."
        triage_daemon.process_bot_cleanup_pr({"number": 5216, "title": "fix(givtcp)"})
        self.patches["mark_pr_cleanup_failed"].assert_called_once_with(5216, "The run exited cleanly but left uncommitted changes.")
        self.patches["remove_pr_cleanup_label"].assert_not_called()

    def test_a_failed_invocation_is_not_checked_for_leftovers_too(self):
        """A non-zero exit is already a failure; checking the tree as well would mark it twice."""
        self.patches["cleanup_pr"].side_effect = subprocess.CalledProcessError(1, ["claude"])
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        self.patches["unfinished_cleanup_reason"].assert_not_called()

    def test_waits_while_the_pr_still_carries_bot_review(self):
        """Cleanup acts on the review's findings, so with both labels set the review goes
        first. Nothing runs and BOT_CLEANUP stays, so a later poll picks the PR up again
        once the review has cleared BOT_REVIEW."""
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings", "labels": [{"name": "BOT_CLEANUP"}, {"name": "BOT_REVIEW"}]})
        self.patches["sync_repo"].assert_not_called()
        self.patches["cleanup_pr"].assert_not_called()
        self.patches["remove_pr_cleanup_label"].assert_not_called()
        self.patches["mark_pr_cleanup_failed"].assert_not_called()

    def test_runs_once_the_review_label_has_gone(self):
        """The hold is keyed on BOT_REVIEW alone - other labels do not block a cleanup."""
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings", "labels": [{"name": "BOT_CLEANUP"}, {"name": "bug"}]})
        self.patches["cleanup_pr"].assert_called_once_with(4742)

    @patch("builtins.print")
    def test_prints_the_title_and_link_before_doing_anything(self, mock_print):
        """Prints the PR's title and an openable GitHub link as soon as work starts."""
        triage_daemon.process_bot_cleanup_pr({"number": 4742, "title": "Add confirmed findings"})
        printed = " ".join(str(call.args[0]) for call in mock_print.call_args_list)
        self.assertIn("Add confirmed findings", printed)
        self.assertIn("https://github.com/springfall2008/batpred/pull/4742", printed)


class CommentDisclosureTests(unittest.TestCase):
    """Regression tests ensuring every comment triage_daemon.py posts directly (as
    opposed to a comment an LLM invocation composes at runtime - those get their own
    disclosure instructions in the relevant SKILL.md, or in GH_API_ENDPOINT_FIRST_PROMPT
    for /code-review, which is covered by GhApiFormPromptTests instead) opens with a
    plain "Automated ..." disclosure, so a maintainer never mistakes one for a human's."""

    @staticmethod
    def _body_of_first_comment_call(mock_run):
        """Return the --body argument of the first `gh issue/pr comment` call made,
        skipping any subsequent label-edit calls the same function also makes."""
        for call in mock_run.call_args_list:
            args = call.args[0]
            if args[:2] in (["gh", "issue"], ["gh", "pr"]) and "comment" in args:
                return args[args.index("--body") + 1]
        raise AssertionError(f"no comment call found among {mock_run.call_args_list}")

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_not_actionable_discloses(self, mock_run):
        triage_daemon.mark_pr_not_actionable(4720)
        self.assertTrue(self._body_of_first_comment_call(mock_run).startswith("Automated"))

    @patch("triage_daemon.subprocess.run")
    def test_mark_review_failed_discloses(self, mock_run):
        triage_daemon.mark_review_failed(3100)
        self.assertTrue(self._body_of_first_comment_call(mock_run).startswith("Automated"))

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_review_failed_discloses(self, mock_run):
        triage_daemon.mark_pr_review_failed(4742)
        self.assertTrue(self._body_of_first_comment_call(mock_run).startswith("Automated"))

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_cleanup_failed_discloses(self, mock_run):
        triage_daemon.mark_pr_cleanup_failed(4742)
        self.assertTrue(self._body_of_first_comment_call(mock_run).startswith("Automated"))


class JournalQueueTests(DaemonPathsTestCase):
    """The queue is where a flow parks a finding for the daily journal PR to pick up."""

    def test_queue_lives_outside_the_clone(self):
        """sync_repo() runs `git reset --hard` and `git clean -fd` on the clone before every
        flow, so anything queued inside it would be destroyed before the flush ever saw it.
        That is why every earlier attempt to have the bot maintain the journal came to
        nothing, permissions aside."""
        self.assertFalse(str(triage_daemon.QUEUE_DIR).startswith(str(triage_daemon.CLONE_DIR)))

    def test_every_flow_may_write_to_the_queue(self):
        """All five flows capture findings, so the queue's Edit grant has to be in the shared
        base list rather than added per flow."""
        rule = f"Edit({triage_daemon.QUEUE_SCOPE})"
        for name in ("ALLOWED_TOOLS", "ALLOWED_TOOLS_PR", "ALLOWED_TOOLS_REVIEW", "ALLOWED_TOOLS_CLEANUP"):
            with self.subTest(allowlist=name):
                self.assertIn(rule, getattr(triage_daemon, name).split(","))

    def test_entries_are_empty_when_the_queue_has_never_been_written(self):
        """A fresh install has no queue directory at all; that is not an error."""
        self.assertEqual(triage_daemon.journal_queue_entries(), [])

    def test_entries_are_sorted_and_only_markdown(self):
        """Sorted so the flush reads them in a stable order, and filtered so a stray download
        or editor swap file in the directory cannot be mistaken for a finding."""
        triage_daemon.QUEUE_DIR.mkdir(parents=True)
        for name in ("4931-b.md", "4900-a.md", "notes.txt"):
            (triage_daemon.QUEUE_DIR / name).write_text("x")
        self.assertEqual([p.name for p in triage_daemon.journal_queue_entries()], ["4900-a.md", "4931-b.md"])


class JournalCapturePromptTests(unittest.TestCase):
    """JOURNAL_CAPTURE_PROMPT is how a flow learns to capture at all. No skill asked for this
    before, which is why journal upkeep was self-motivated and patchy - and /code-review is a
    built-in skill whose SKILL.md we do not own, so an appended system prompt is the only
    lever that reaches every flow."""

    def test_names_the_queue_directory(self):
        """Concrete enough to act on: the agent has to be told where to write."""
        self.assertIn(str(triage_daemon.QUEUE_DIR), triage_daemon.JOURNAL_CAPTURE_PROMPT)

    def test_asks_only_for_what_was_verified(self):
        """The journal's value is that its entries are checkable. A queue full of hypotheses
        would poison it faster than leaving it stale."""
        prompt = triage_daemon.JOURNAL_CAPTURE_PROMPT
        self.assertIn("verified", prompt)
        self.assertIn("how you verified", prompt)

    def test_tells_the_agent_to_skip_when_there_is_nothing_worth_saying(self):
        """Most runs learn nothing new. Without an explicit opt-out the model writes something
        anyway, and the daily PR fills with restatements of what the journal already says."""
        self.assertIn("nothing", triage_daemon.JOURNAL_CAPTURE_PROMPT.lower())

    def test_asks_for_symptoms_and_facts_not_file_paths_or_line_numbers(self):
        """The journal reached 730KB largely on per-issue detail: file:line citations that
        drifted, and long stories behind each fix. Candidates arrive in whatever shape this
        prompt asks for, so it has to ask for the symptom and the fact behind it."""
        prompt = triage_daemon.JOURNAL_CAPTURE_PROMPT.lower()
        self.assertIn("symptom", prompt)
        self.assertIn("no file paths or line numbers", prompt)


class JournalCaptureReachesEveryFlowTests(DaemonPathsTestCase):
    """Every claude-invoking flow must carry the capture instruction."""

    def _appended_system_prompt(self, mock_run):
        """Return the --append-system-prompt value from the mocked claude invocation."""
        cmd = mock_run.call_args[0][0]
        return cmd[cmd.index("--append-system-prompt") + 1]

    def _run_flow(self, flow, *args):
        """Invoke one flow with subprocess.run mocked, returning its appended system prompt."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            flow(*args)
            return self._appended_system_prompt(mock_run)

    def test_every_flow_appends_the_capture_prompt(self):
        """Triage, follow-up, PR creation, PR review and PR cleanup all capture."""
        flows = [
            (triage_daemon.triage, 4931),
            (triage_daemon.triage_followup, 4931),
            (triage_daemon.create_pr, 4931),
            (triage_daemon.review_pr, 4941),
            (triage_daemon.cleanup_pr, 4941),
        ]
        for flow, arg in flows:
            with self.subTest(flow=flow.__name__):
                self.assertIn(triage_daemon.JOURNAL_CAPTURE_PROMPT, self._run_flow(flow, arg))

    def test_review_and_cleanup_keep_the_gh_api_steer_as_well(self):
        """These two already carried GH_API_ENDPOINT_FIRST_PROMPT. Appending the capture text
        must add to it, not replace it - the #4758 fix depends on that steer surviving."""
        for flow, arg in ((triage_daemon.review_pr, 4941), (triage_daemon.cleanup_pr, 4941)):
            with self.subTest(flow=flow.__name__):
                appended = self._run_flow(flow, arg)
                self.assertIn(triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT, appended)
                self.assertIn(triage_daemon.JOURNAL_CAPTURE_PROMPT, appended)

    def test_only_one_append_system_prompt_flag_is_passed(self):
        """Two --append-system-prompt flags is not a documented way to pass two prompts, so
        the parts are joined into a single value instead."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            triage_daemon.review_pr(4941)
            self.assertEqual(mock_run.call_args[0][0].count("--append-system-prompt"), 1)


class JournalFlushGateTests(DaemonPathsTestCase):
    """The flush runs at most once a day, and only when something is waiting."""

    def _queue(self, count):
        """Put `count` candidate files in the queue directory."""
        triage_daemon.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        for i in range(count):
            (triage_daemon.QUEUE_DIR / f"{i}.md").write_text("finding")

    def test_no_flush_when_the_queue_is_empty(self):
        """A quiet day opens no PR at all, rather than an empty one."""
        self.assertFalse(triage_daemon.should_flush_journal({}, "2026-09-05"))

    def test_flush_when_something_is_queued_and_today_has_not_run(self):
        self._queue(1)
        self.assertTrue(triage_daemon.should_flush_journal({}, "2026-09-05"))

    def test_no_second_flush_on_the_same_day(self):
        """The daemon polls every 5 minutes; without the date gate a non-empty queue would
        open a PR on every poll."""
        self._queue(1)
        state = {"last_journal_flush": "2026-09-05"}
        self.assertFalse(triage_daemon.should_flush_journal(state, "2026-09-05"))

    def test_flushes_again_the_next_day(self):
        self._queue(1)
        state = {"last_journal_flush": "2026-09-04"}
        self.assertTrue(triage_daemon.should_flush_journal(state, "2026-09-05"))

    def test_a_single_finding_is_enough(self):
        """One verified finding is worth a PR - the daily gate already bounds the review
        burden, so there is no minimum batch size on top of it."""
        self._queue(1)
        self.assertTrue(triage_daemon.should_flush_journal({}, "2026-09-05"))


class JournalPermissionTests(unittest.TestCase):
    """The flush flow can push and open a PR, so its blast radius is deliberately the
    narrowest of any flow: two files, and no other repo write."""

    def _allowed(self):
        return triage_daemon.ALLOWED_TOOLS_JOURNAL.split(",")

    def test_does_not_grant_clone_wide_edit(self):
        """Every other flow may edit anywhere in the clone. This one may not - it is the only
        flow that can push, so a prompt-injected edit to apps/predbat would land on a branch."""
        self.assertNotIn(f"Edit({triage_daemon.EDIT_SCOPE})", self._allowed())

    def test_grants_exactly_the_journal_the_dictionary_and_the_pr_body(self):
        """cspell is a pre-commit hook and a journal entry naming a new vendor term fails it, so
        the dictionary has to be writable too. The third is the PR body file, which lives outside
        the clone and is the only way to author a multi-line body - nothing else is writable."""
        edits = sorted(rule for rule in self._allowed() if rule.startswith("Edit("))
        self.assertEqual(
            edits,
            sorted(
                [
                    f"Edit({triage_daemon.JOURNAL_SCOPE})",
                    f"Edit({triage_daemon.DICTIONARY_SCOPE})",
                    f"Edit({triage_daemon.JOURNAL_BODY_SCOPE})",
                ]
            ),
        )

    def test_the_journal_lives_outside_the_dot_claude_directory(self):
        """Claude Code refuses the Edit and Write tools anywhere under `.claude/`, and no
        allowlist entry overrides it - not an exact file path, not a clone-wide glob. While
        the journal lived at `.claude/skills/issue-triage/references/debug-journal.md` every
        flush verified its candidates and then found it could not write a byte, so the file
        went unmaintained from 2026-09-05 until the move. Reads were never affected, which is
        why the rest of the bot looked healthy."""
        self.assertFalse(triage_daemon.JOURNAL_RELPATH.startswith(".claude/"))
        self.assertIn(f"Edit({triage_daemon.JOURNAL_SCOPE})", self._allowed())

    def test_cannot_write_the_queue_it_reads(self):
        """The flush consumes candidates; it never needs to author one. Reading them comes
        from --add-dir, not from an Edit grant."""
        self.assertNotIn(f"Edit({triage_daemon.QUEUE_SCOPE})", self._allowed())

    def test_can_commit_and_push_its_branch(self):
        """It still lands the entries on a branch; open_journal_pr() turns that into a PR."""
        for command in ("git add -A", "git commit -m x", "git push origin bot/debug-journal-2026-09-05"):
            with self.subTest(command=command):
                self.assertTrue(any(bash_rule_matches(rule, command) for rule in self._allowed() if rule.startswith("Bash(")))

    def test_cannot_merge_its_own_pr(self):
        """A human merge is the review gate. Losing it would make the bot the only reviewer of
        its own edits to the file every other flow trusts."""
        denied = triage_daemon.DISALLOWED_TOOLS_JOURNAL.split(",")
        self.assertTrue(any(bash_rule_matches(rule, "gh pr merge 5000") for rule in denied if rule.startswith("Bash(")))

    def test_still_blocks_force_push_variants(self):
        """Same defence in depth as the PR flow: it can push, so it must not rewrite history."""
        denied = triage_daemon.DISALLOWED_TOOLS_JOURNAL.split(",")
        for command in ("git push --force origin main", "git push origin main -f", "git push --force-with-lease"):
            with self.subTest(command=command):
                self.assertTrue(any(bash_rule_matches(rule, command) for rule in denied if rule.startswith("Bash(")))

    def test_does_not_inherit_the_broad_gh_grant(self):
        """Same reasoning as the review and cleanup flows: a catch-all would silently re-widen
        every scoped carve-out below it."""
        self.assertNotIn("Bash(gh *)", self._allowed())

    def test_does_not_grant_a_direct_push_to_main(self):
        """main is protection-gated and the design is explicitly PR-and-human-merge, so the
        allowlist names the bot branch prefix rather than any ref."""
        self.assertFalse(any(bash_rule_matches(rule, "git push origin main") for rule in self._allowed() if rule.startswith("Bash(git push")))


class JournalFlushInvocationTests(DaemonPathsTestCase):
    """What the flush actually runs."""

    def test_invokes_the_journal_update_skill_under_its_own_permission_set(self):
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-07")
            cmd = mock_run.call_args_list[0][0][0]
        self.assertIn("/journal-update", cmd[cmd.index("-p") + 1])
        self.assertEqual(cmd[cmd.index("--allowedTools") + 1], triage_daemon.ALLOWED_TOOLS_JOURNAL)
        self.assertEqual(cmd[cmd.index("--disallowedTools") + 1], triage_daemon.DISALLOWED_TOOLS_JOURNAL)

    def test_the_flush_gets_a_larger_turn_budget_than_the_other_write_flows(self):
        """80 turns stopped being enough on 2026-09-13, and every run from then to 2026-09-19
        died on `Error: Reached max turns (80)`. The flush reads a journal that grew from 73KB
        to 130KB in a week and verifies every candidate against main, so it is not the cheap
        flow the old budget assumed - issue-pr and pr-cleanup have had 150 all along.

        150 then ran out in turn: by 2026-11-05 the journal was 730KB, and four of the five
        flushes from 2026-10-31 died on "Reached max turns (150)", one of them on the
        pre-commit step just before it would have committed. So the flush now gets more than the
        other write flows, not the same."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-07")
            cmd = mock_run.call_args_list[0][0][0]
        self.assertEqual(cmd[cmd.index("--max-turns") + 1], "250")

    def test_tells_the_skill_where_the_queue_is(self):
        """The queue lives outside the clone, so the path has to be passed in and added to the
        session's directory scope for Read/Grep."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-07")
            cmd = mock_run.call_args_list[0][0][0]
        self.assertIn(str(triage_daemon.QUEUE_DIR), cmd[cmd.index("-p") + 1])
        self.assertIn(str(triage_daemon.QUEUE_DIR), cmd[cmd.index("--add-dir") + 1 :])


class JournalQueueArchiveTests(DaemonPathsTestCase):
    """Consumed candidates are moved aside, not deleted."""

    def setUp(self):
        """Isolate these from open_journal_pr(), which flush_journal() also calls - these tests
        are about what happens to the queue, not about opening the pull request."""
        super().setUp()
        patcher = patch.object(triage_daemon, "open_journal_pr")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _queue(self, *names):
        triage_daemon.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        for name in names:
            (triage_daemon.QUEUE_DIR / name).write_text("finding")
        return triage_daemon.journal_queue_entries()

    def test_a_successful_flush_empties_the_queue(self):
        """Otherwise the next day folds the same findings in again."""
        self._queue("4931-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-07")
        self.assertEqual(triage_daemon.journal_queue_entries(), [])

    def test_a_failed_flush_leaves_the_queue_intact(self):
        """A finding must survive a flush that never opened a PR - the daemon has already
        stamped the date, so tomorrow's run is its next chance."""
        self._queue("4931-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1)
            triage_daemon.flush_journal("2026-09-07")
        self.assertEqual([p.name for p in triage_daemon.journal_queue_entries()], ["4931-a.md"])

    def test_consumed_findings_are_kept_not_deleted(self):
        """A candidate the flush decided to drop is still evidence of what was seen."""
        self._queue("4931-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-07")
        self.assertTrue((triage_daemon.QUEUE_DIR / "processed" / "4931-a.md").exists())

    def test_a_blocked_flush_that_exits_zero_leaves_the_queue_intact(self):
        """The regression that stalled the journal on 2026-09-07. `claude -p` denied the
        permissions it needed, explained itself and exited 0, so the old exit-code check
        archived three verified candidates having landed nothing - and the non-recursive
        queue glob meant they were never offered to a later flush."""
        self._queue("4965-a.md", "4967-b.md", "4973-c.md")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="[]")
            triage_daemon.flush_journal("2026-09-07")
        self.assertEqual([p.name for p in triage_daemon.journal_queue_entries()], ["4965-a.md", "4967-b.md", "4973-c.md"])
        self.assertFalse((triage_daemon.QUEUE_DIR / "processed").exists())

    def test_an_unreachable_github_does_not_archive(self):
        """A failed lookup must not be read as "no PR needed". Leaving the queue costs one
        re-verify tomorrow; archiving on a failed check loses the finding for good."""
        self._queue("4931-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.side_effect = [MagicMock(returncode=0), MagicMock(returncode=1, stdout="")]
            triage_daemon.flush_journal("2026-09-07")
        self.assertEqual([p.name for p in triage_daemon.journal_queue_entries()], ["4931-a.md"])

    def test_the_pr_is_looked_up_by_todays_journal_branch(self):
        """The branch name is the only link between the flush and the PR it opened."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.journal_pr_opened("2026-09-07")
            cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("--head") + 1], "bot/debug-journal-2026-09-07")
        self.assertEqual(cmd[cmd.index("--state") + 1], "all")

    def test_archived_findings_are_not_queued_again(self):
        """journal_queue_entries() must not recurse into the archive."""
        self._queue("4931-a.md")
        triage_daemon.archive_journal_queue(triage_daemon.journal_queue_entries())
        self.assertFalse(triage_daemon.should_flush_journal({}, "2026-09-06"))


class JournalPrGateTests(DaemonPathsTestCase):
    """Whether the PR gets opened turns on the branch reaching the remote, not the exit code."""

    def setUp(self):
        """Stub open_journal_pr() so these tests observe whether it was called rather than what
        it does - its own behaviour is covered by JournalPrBodyTests."""
        super().setUp()
        patcher = patch.object(triage_daemon, "open_journal_pr")
        self.open_pr = patcher.start()
        self.addCleanup(patcher.stop)

    def _queue(self, *names):
        """Put candidate files in the queue directory."""
        triage_daemon.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        for name in names:
            (triage_daemon.QUEUE_DIR / name).write_text("finding")

    def test_a_flush_that_ran_out_of_turns_still_gets_its_pr_opened(self):
        """The stall that cost six nights. On 2026-09-14 the flush folded in 14 findings, ran
        pre-commit, committed and pushed bot/debug-journal-2026-09-14 - then exhausted
        --max-turns on the way out and exited 1. The old exit-code gate skipped
        open_journal_pr(), so a finished branch sat on the remote with no pull request, and
        because archiving waits for a PR every later flush re-did the same work against a
        queue that grew from 7 entries to 62."""
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="")
            triage_daemon.flush_journal("2026-09-14")
        self.open_pr.assert_called_once_with("2026-09-14", "main")

    def test_findings_are_archived_when_the_pr_exists_despite_a_nonzero_exit(self):
        """The other half of the same run: once the PR is open the findings have landed, so
        they have to leave the queue or tomorrow folds them in a second time."""
        self._queue("5063-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run, patch.object(triage_daemon, "journal_pr_opened", return_value=True):
            mock_run.return_value = MagicMock(returncode=1, stdout="")
            triage_daemon.flush_journal("2026-09-14")
        self.assertEqual(triage_daemon.journal_queue_entries(), [])
        self.assertTrue((triage_daemon.QUEUE_DIR / "processed" / "5063-a.md").exists())

    def test_no_pr_still_means_no_archive(self):
        """The 2026-09-07 protection is unchanged by widening the PR gate: the pull request,
        never the exit code, is what says the findings reached somewhere a maintainer sees."""
        self._queue("5063-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run, patch.object(triage_daemon, "journal_pr_opened", return_value=False):
            mock_run.return_value = MagicMock(returncode=0, stdout="[]")
            triage_daemon.flush_journal("2026-09-14")
        self.assertEqual([p.name for p in triage_daemon.journal_queue_entries()], ["5063-a.md"])


class JournalCandidateCapTests(DaemonPathsTestCase):
    """One flush takes a bounded slice of the queue."""

    def setUp(self):
        """Stub open_journal_pr(): these tests are about which candidates a run consumes."""
        super().setUp()
        patcher = patch.object(triage_daemon, "open_journal_pr")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _queue(self, *names):
        """Put candidate files in the queue directory."""
        triage_daemon.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        for name in names:
            (triage_daemon.QUEUE_DIR / name).write_text("finding")

    def test_the_skill_is_told_the_cap(self):
        """The daemon archives exactly the slice it asked for, so the skill has to fold in the
        same one - the prompt is the only place that agreement is written down."""
        self._queue("5063-a.md")
        with patch("triage_daemon.subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-14")
            cmd = mock_run.call_args_list[0][0][0]
        self.assertIn(f"limit={triage_daemon.JOURNAL_MAX_CANDIDATES_PER_FLUSH}", cmd[cmd.index("-p") + 1])

    def test_a_flush_consumes_at_most_the_cap(self):
        """A backlog must not make every run harder than the one before it. The queue drains a
        slice at a time rather than growing past what one run's turn budget can carry - the
        feedback loop that turned a single 2026-09-13 failure into six."""
        self._queue("1-a.md", "2-b.md", "3-c.md")
        with patch("triage_daemon.subprocess.run") as mock_run, patch.object(triage_daemon, "JOURNAL_MAX_CANDIDATES_PER_FLUSH", 2):
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-14")
        self.assertEqual([p.name for p in triage_daemon.journal_queue_entries()], ["3-c.md"])

    def test_the_slice_is_taken_from_the_front_of_the_queue(self):
        """Filename order, the same order journal_queue_entries() returns, so a candidate that
        missed one flush is at the front of the next rather than skipped forever."""
        self._queue("1-a.md", "2-b.md", "3-c.md")
        with patch("triage_daemon.subprocess.run") as mock_run, patch.object(triage_daemon, "JOURNAL_MAX_CANDIDATES_PER_FLUSH", 2):
            mock_run.return_value = MagicMock(returncode=0, stdout=OPENED_PR_JSON)
            triage_daemon.flush_journal("2026-09-14")
        archived = sorted(path.name for path in (triage_daemon.QUEUE_DIR / "processed").glob("*.md"))
        self.assertEqual(archived, ["1-a.md", "2-b.md"])


class FailureDetailTests(DaemonPathsTestCase):
    """What a BOT_FAILED comment says about why, where and which log - and what it must not say."""

    def setUp(self):
        """Keep the daemon's git lookup out of the mocked subprocess calls the tests inspect."""
        super().setUp()
        patcher = patch.object(triage_daemon, "daemon_version", return_value="")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _flow_failure(self, text="", status=1):
        """Run triage() against a mocked claude that exits non-zero, then leave `text` in its log.

        Going through the real function means the exception carries the real traceback and log
        path, so the origin and the log name are what production would report.
        """
        with patch("triage_daemon.subprocess.run", return_value=MagicMock(returncode=status)):
            try:
                triage_daemon.triage(4960)
            except triage_daemon.FlowFailed as exc:
                # Not assertRaises: it strips the traceback from the exception it hands back,
                # and the origin is read from exactly that.
                with exc.log_path.open("a") as handle:
                    handle.write(text)
                return exc
        self.fail("triage() did not raise FlowFailed")

    def test_each_log_signature_is_named(self):
        """Every classified cause reaches the comment, so a maintainer need not open the log."""
        cases = {
            "Error: Reached max turns (100)": "ran out of turns",
            "Exceeded USD budget (10)": "spend limit",
            "Credit balance is too low": "out of credit",
            "API Error: 401 invalid": "could not authenticate",
            "API Error: 429 rate_limit_error": "rate limited",
            "overloaded_error": "overloaded",
            "Error: read ECONNRESET": "network connection",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                exc = self._flow_failure(f"working\n{line}\n")
                self.assertIn(expected, triage_daemon.failure_cause(exc))

    def test_an_unrecognised_failure_falls_back_to_the_exit_status(self):
        """A log that says nothing useful still yields an honest, specific sentence."""
        exc = self._flow_failure("something odd\n", status=7)
        self.assertEqual(triage_daemon.failure_cause(exc), "The Claude run exited with status 7 and its log shows no recognised cause")

    def test_only_the_last_attempt_in_an_appended_log_counts(self):
        """The log is appended to across retries; an earlier attempt's cause must not be blamed."""
        self._flow_failure("Error: Reached max turns (100)\n")
        exc = self._flow_failure("API Error: 429 rate_limit_error\n")
        self.assertIn("rate limited", triage_daemon.failure_cause(exc))

    def test_the_agent_quoting_a_signature_mid_run_is_not_a_cause(self):
        """An issue about max turns makes the agent write those words; only the end of the run is read."""
        exc = self._flow_failure("The reporter saw Reached max turns\n" + "ordinary output\n" * 600)
        self.assertNotIn("turns", triage_daemon.failure_cause(exc))

    def test_a_missing_log_does_not_raise(self):
        """The log may have been pruned; the comment still gets the exit status."""
        exc = triage_daemon.FlowFailed(1, ["claude"], Path("/nonexistent/issue-1.log"))
        self.assertIn("exited with status 1", triage_daemon.failure_cause(exc))

    def test_a_killed_run_names_the_signal(self):
        """A negative status is a signal, typically the OOM killer."""
        exc = triage_daemon.FlowFailed(-9, ["claude"], Path("/nonexistent/x.log"))
        self.assertIn("SIGKILL", triage_daemon.failure_cause(exc))

    def test_a_gh_failure_names_the_subcommand_but_not_the_arguments(self):
        """A comment body can be an argument of a gh call and must never be echoed back."""
        exc = subprocess.CalledProcessError(1, ["gh", "issue", "comment", "4960", "--repo", "r", "--body", "SECRET-TOKEN"])
        cause = triage_daemon.failure_cause(exc)
        self.assertEqual(cause, "`gh issue comment` exited with status 1")
        self.assertNotIn("SECRET-TOKEN", cause)

    def test_the_origin_is_the_raise_site_of_the_run(self):
        """The line in triage() that raised, not the test, subprocess or unittest frames."""
        exc = self._flow_failure()
        self.assertRegex(triage_daemon.failure_origin(exc), r"^triage_daemon\.py:\d+ in triage\(\)")

    def test_a_check_true_failure_reports_the_daemon_line_not_subprocess_py(self):
        """check=True raises inside the subprocess module; the useful frame is the call to it."""
        with patch("triage_daemon.subprocess.run", side_effect=subprocess.CalledProcessError(1, ["gh", "pr", "view"])):
            try:
                triage_daemon.pr_review_activity_count(4742)
            except subprocess.CalledProcessError as exc:
                self.assertRegex(triage_daemon.failure_origin(exc), r"^triage_daemon\.py:\d+ in pr_review_activity_count\(\)")
                return
        self.fail("pr_review_activity_count() did not raise")

    def test_the_origin_is_stamped_with_the_daemon_version_when_known(self):
        """A line number only means something against the right file."""
        exc = self._flow_failure()
        with patch.object(triage_daemon, "daemon_version", return_value="abc1234"):
            self.assertIn("(daemon abc1234)", triage_daemon.failure_origin(exc))
        with patch.object(triage_daemon, "daemon_version", return_value=""):
            self.assertNotIn("(daemon", triage_daemon.failure_origin(exc))

    def test_a_clean_exit_failure_names_the_function_that_spotted_it(self):
        """A run that exited 0 and posted nothing has no traceback, so the comment names the
        process_bot_review_pr() check that noticed instead."""
        for name in ("sync_repo", "reset_scratch", "review_pr"):
            patcher = patch.object(triage_daemon, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(triage_daemon, "pr_head_and_labels", return_value=("abc123", set()))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(triage_daemon, "pr_review_activity_count", return_value=3)
        patcher.start()
        self.addCleanup(patcher.stop)
        with patch("triage_daemon.subprocess.run") as mock_run:
            triage_daemon.process_bot_review_pr({"number": 4742, "title": "Add confirmed findings"})
            cmd = mock_run.call_args_list[0].args[0]
            body = cmd[cmd.index("--body") + 1]
        self.assertIn("**Reason:** The run exited cleanly but posted nothing", body)
        self.assertRegex(body, r"\*\*Failed at:\*\* `triage_daemon\.py:\d+ in process_bot_review_pr\(\)")

    def test_the_detail_names_the_log_file_but_never_quotes_it(self):
        """A log can hold a reporter's attachment or a token, so only its name is given."""
        exc = self._flow_failure("SECRET-TOKEN\nError: Reached max turns (100)\n")
        detail = triage_daemon.failure_detail(exc=exc)
        self.assertIn("`issue-4960.log`", detail)
        self.assertNotIn("SECRET-TOKEN", detail)
        self.assertNotIn(self.tmp_dir.name, detail)

    def test_daemon_version_is_the_short_commit_or_empty(self):
        """Outside a git checkout, or with no git binary, the version is simply left off."""
        self.addCleanup(REAL_DAEMON_VERSION.cache_clear)
        for run_result, expected in (
            (dict(return_value=MagicMock(returncode=0, stdout="abc1234\n")), "abc1234"),
            (dict(return_value=MagicMock(returncode=128, stdout="")), ""),
            (dict(side_effect=FileNotFoundError), ""),
        ):
            REAL_DAEMON_VERSION.cache_clear()
            with patch("triage_daemon.subprocess.run", **run_result):
                self.assertEqual(REAL_DAEMON_VERSION(), expected)

    def test_reason_and_cause_are_both_given(self):
        """A caller's own explanation is kept alongside what the exception shows."""
        exc = subprocess.CalledProcessError(1, ["gh", "pr", "view", "4742"])
        detail = triage_daemon.failure_detail("Unable to sample PR review activity.", exc)
        self.assertIn("Unable to sample PR review activity; `gh pr view` exited with status 1.", detail)

    def test_no_detail_when_nothing_is_known(self):
        """Nothing to say adds nothing, rather than an empty Reason."""
        with patch.object(triage_daemon, "failure_origin", return_value=""):
            self.assertEqual(triage_daemon.failure_detail(), "")

    def test_the_four_comments_carry_the_detail(self):
        """Issue triage, issue follow-up, PR review and PR cleanup comments all say why, where and which log."""
        exc = self._flow_failure("Error: Reached max turns (100)\n")
        calls = {
            "mark_triage_failed": lambda: triage_daemon.mark_triage_failed(4960, 3, exc),
            "mark_review_failed": lambda: triage_daemon.mark_review_failed(4960, exc=exc),
            "mark_pr_review_failed": lambda: triage_daemon.mark_pr_review_failed(4742, exc=exc),
            "mark_pr_cleanup_failed": lambda: triage_daemon.mark_pr_cleanup_failed(4742, exc=exc),
        }
        for name, call in calls.items():
            with self.subTest(name), patch("triage_daemon.subprocess.run") as mock_run:
                call()
                cmd = mock_run.call_args_list[0].args[0]
                body = cmd[cmd.index("--body") + 1]
                self.assertIn("ran out of turns", body)
                self.assertIn("**Failed at:** `triage_daemon.py:", body)
                self.assertIn("`issue-4960.log`", body)
                self.assertNotIn("see the triage bot's logs", body)


class FlowFailedRaisedTests(DaemonPathsTestCase):
    """The claude-run functions raise FlowFailed so the comment can classify the run's log."""

    @patch("triage_daemon.subprocess.run")
    def test_each_flow_raises_with_its_log(self, mock_run):
        """triage, follow-up, PR review and cleanup all carry the path they wrote to."""
        mock_run.return_value = MagicMock(returncode=2)
        for run, name in (
            (triage_daemon.triage, "issue-4960.log"),
            (triage_daemon.triage_followup, "issue-4960-followup.log"),
            (triage_daemon.review_pr, "pr-4960-review.log"),
            (triage_daemon.cleanup_pr, "pr-4960-cleanup.log"),
        ):
            with self.subTest(name=name), self.assertRaises(triage_daemon.FlowFailed) as raised:
                run(4960)
            self.assertEqual(raised.exception.log_path.name, name)
            self.assertEqual(raised.exception.returncode, 2)


BOT_REVIEW_COMMENT = "_Automated comment from the triage bot._\n\nOff by one."


def graphql_thread(thread_id, first_comment_id, last_body, resolved=False, count=2, created="2026-11-28T15:30:00Z", first_body=BOT_REVIEW_COMMENT, first_author_type="User"):
    """One reviewThreads node as GitHub's GraphQL API returns it for REVIEW_THREADS_QUERY.

    By default the thread holds the triage bot's own review comment plus one reply, posted after
    RUN_START. The bot posts with a user account's credential, so its author type is "User".
    """
    return {
        "id": thread_id,
        "isResolved": resolved,
        "first": {"nodes": [{"databaseId": first_comment_id, "body": first_body, "author": {"__typename": first_author_type, "login": "springfall2008"}}]},
        "last": {"totalCount": count, "nodes": [{"body": last_body, "createdAt": created}]},
    }


def graphql_threads_page(nodes, end_cursor=None):
    """A gh api graphql stdout for one page of review threads; a cursor means another page follows."""
    page = {"pageInfo": {"hasNextPage": end_cursor is not None, "endCursor": end_cursor}, "nodes": nodes}
    return json.dumps({"data": {"repository": {"pullRequest": {"reviewThreads": page}}}})


class ResolveAddressedThreadsTests(unittest.TestCase):
    """Tests for resolve_addressed_threads() - the daemon resolving the review threads /pr-cleanup
    listed as addressed, because a PR cannot merge while a thread is unresolved and the cleanup
    flow is denied the GraphQL call that resolves one."""

    BOT_REPLY = "_Automated reply from the triage bot._\n\nFixed in abc1234."
    # The cleanup run started at 15:00; graphql_thread()'s replies default to 15:30.
    RUN_START = triage_daemon.parse_github_time("2026-11-28T15:00:00Z")

    def setUp(self):
        """Point SCRATCH_DIR at a temporary directory and fake every gh call."""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(triage_daemon, "SCRATCH_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pages = []
        self.mutation_returncode = 0
        run_patcher = patch.object(triage_daemon.subprocess, "run", side_effect=self.fake_run)
        self.mock_run = run_patcher.start()
        self.addCleanup(run_patcher.stop)

    def fake_run(self, cmd, **kwargs):
        """Answer the threads query from self.pages, one page per call, and every mutation with self.mutation_returncode."""
        if any(arg.startswith("query=mutation") for arg in cmd):
            return subprocess.CompletedProcess(cmd, self.mutation_returncode, stdout="{}", stderr="forbidden")
        return subprocess.CompletedProcess(cmd, 0, stdout=self.pages.pop(0), stderr="")

    def write_list(self, content):
        """Write the skill's resolved-threads.json into the scratch directory."""
        (Path(self.tmp.name) / triage_daemon.RESOLVED_THREADS_FILENAME).write_text(content)

    def resolved_ids(self):
        """Return the thread ids every resolveReviewThread mutation was sent for, in order."""
        ids = []
        for call in self.mock_run.call_args_list:
            cmd = call.args[0]
            if any(arg.startswith("query=mutation") for arg in cmd):
                ids += [arg[len("id=") :] for arg in cmd if arg.startswith("id=")]
        return ids

    def test_no_list_resolves_nothing_and_calls_nothing(self):
        """A run that addressed no threads writes no file, and the daemon makes no GitHub call."""
        self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)
        self.mock_run.assert_not_called()

    def test_a_malformed_list_resolves_nothing(self):
        """Leaving a thread open is the safe failure, so anything unreadable resolves nothing."""
        for content in ("not json", "[1, 2]", '{"comment_ids": "12"}'):
            with self.subTest(content=content):
                self.write_list(content)
                self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)
        self.mock_run.assert_not_called()

    def test_only_integer_ids_are_taken(self):
        """A string or boolean id is dropped rather than coerced, so `true` can never match comment 1."""
        self.write_list(json.dumps({"comment_ids": [11, "12", True, 13.0]}))
        self.assertEqual(triage_daemon.read_resolved_threads(), {11})

    def test_resolves_a_listed_thread_whose_newest_comment_is_the_bot_reply(self):
        """The plain case: listed, unresolved, and the bot's reply is the thread's last word."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_a", 11, self.BOT_REPLY)])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 1)
        self.assertEqual(self.resolved_ids(), ["PRRT_a"])

    def test_leaves_unlisted_resolved_and_answered_threads_open(self):
        """Only a listed, unresolved thread whose newest comment is still the bot's reply is
        resolved. Unlisted means the bot pushed back or did not fix it; a reviewer's later reply
        means the conversation is still live."""
        self.write_list(json.dumps({"comment_ids": [11, 12, 13]}))
        self.pages = [
            graphql_threads_page(
                [
                    graphql_thread("PRRT_listed", 11, self.BOT_REPLY),
                    graphql_thread("PRRT_already", 12, self.BOT_REPLY, resolved=True),
                    graphql_thread("PRRT_answered", 13, "That still breaks the midnight case."),
                    graphql_thread("PRRT_unlisted", 14, self.BOT_REPLY),
                ]
            )
        ]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 1)
        self.assertEqual(self.resolved_ids(), ["PRRT_listed"])

    def test_a_thread_a_person_raised_stays_open_for_them(self):
        """A thread whose first comment a person wrote is theirs to resolve, even when the bot fixed it
        and its reply is the newest comment. Only the bot's own findings are closed by the bot."""
        self.write_list(json.dumps({"comment_ids": [11, 12]}))
        self.pages = [
            graphql_threads_page(
                [
                    graphql_thread("PRRT_human", 11, self.BOT_REPLY, first_body="This misses the midnight case."),
                    graphql_thread("PRRT_bot", 12, self.BOT_REPLY),
                ]
            )
        ]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 1)
        self.assertEqual(self.resolved_ids(), ["PRRT_bot"])

    def test_a_thread_another_bot_raised_is_resolved(self):
        """A review app such as Copilot has no disclosure line, but GitHub reports its author as a Bot."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_app", 11, self.BOT_REPLY, first_body="Possible off-by-one here.", first_author_type="Bot")])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 1)
        self.assertEqual(self.resolved_ids(), ["PRRT_app"])

    def test_a_thread_with_no_readable_first_comment_stays_open(self):
        """Without the first comment there is no evidence a bot raised the thread."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        node = graphql_thread("PRRT_a", 11, self.BOT_REPLY)
        node["first"]["nodes"][0]["author"] = None
        node["first"]["nodes"][0]["body"] = None
        self.pages = [graphql_threads_page([node])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)

    def test_a_reply_from_before_this_run_does_not_count(self):
        """GitHub lets a reviewer reopen a resolved thread without commenting. If an earlier run's reply
        were enough, the daemon would resolve that deliberately reopened thread again (PR #6419 review)."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_old", 11, self.BOT_REPLY, created="2026-11-28T14:59:59Z")])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)
        self.assertEqual(self.resolved_ids(), [])

    def test_a_thread_holding_only_the_bots_review_comment_is_not_a_reply(self):
        """A bot review comment opens with a disclosure line too; with no reply under it nothing was answered."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_lone", 11, "_Automated comment from the triage bot._\n\nOff by one.", count=1)])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)
        self.assertEqual(self.resolved_ids(), [])

    def test_a_reply_opening_with_the_comment_marker_is_still_the_bots(self):
        """The appended prompt has also named the comment marker for replies, so a reply that
        follows it must not silently stop every thread resolving (PR #6419 review)."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_a", 11, "_Automated comment from the triage bot._\n\nFixed in abc1234.")])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 1)
        self.assertEqual(self.resolved_ids(), ["PRRT_a"])

    def test_a_reply_with_no_readable_time_stays_open(self):
        """Without a creation time there is no evidence the reply is from this run."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_a", 11, self.BOT_REPLY, created=None)])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)

    def test_parses_github_timestamps(self):
        """GitHub's Z-suffixed ISO 8601 times become epoch seconds; anything else is None."""
        self.assertEqual(triage_daemon.parse_github_time("1970-01-01T00:01:00Z"), 60.0)
        self.assertIsNone(triage_daemon.parse_github_time(None))
        self.assertIsNone(triage_daemon.parse_github_time("yesterday"))

    def test_reads_every_page_of_threads(self):
        """A PR with more than 100 threads spans pages; the second page is asked for by cursor."""
        self.write_list(json.dumps({"comment_ids": [11, 21]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_a", 11, self.BOT_REPLY)], end_cursor="CURSOR1"), graphql_threads_page([graphql_thread("PRRT_b", 21, self.BOT_REPLY)])]
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 2)
        self.assertEqual(self.resolved_ids(), ["PRRT_a", "PRRT_b"])
        second_query = self.mock_run.call_args_list[1].args[0]
        self.assertIn("cursor=CURSOR1", second_query)
        self.assertIn("pr=4742", second_query)

    def test_a_failed_thread_listing_is_logged_not_raised(self):
        """The fixes have already been pushed, so a GitHub error must not mark the run failed."""
        self.write_list(json.dumps({"comment_ids": [11]}))
        self.mock_run.side_effect = subprocess.CalledProcessError(1, ["gh"])
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)

    def test_a_failed_mutation_is_not_counted_and_does_not_stop_the_rest(self):
        """One thread GitHub refuses to resolve does not stop the daemon trying the others."""
        self.write_list(json.dumps({"comment_ids": [11, 12]}))
        self.pages = [graphql_threads_page([graphql_thread("PRRT_a", 11, self.BOT_REPLY), graphql_thread("PRRT_b", 12, self.BOT_REPLY)])]
        self.mutation_returncode = 1
        with patch("builtins.print"):
            self.assertEqual(triage_daemon.resolve_addressed_threads(4742, self.RUN_START), 0)
        self.assertEqual(self.resolved_ids(), ["PRRT_a", "PRRT_b"])


class PrCleanupSkillTests(unittest.TestCase):
    """Tests for .claude/skills/pr-cleanup/SKILL.md's side of thread resolution."""

    SKILL = Path(__file__).resolve().parent.parent / ".claude" / "skills" / "pr-cleanup" / "SKILL.md"

    def test_lists_addressed_threads_in_the_file_the_daemon_reads(self):
        """The skill writes the file name and shape read_resolved_threads() expects."""
        text = self.SKILL.read_text()
        self.assertIn(f"<scratch>/{triage_daemon.RESOLVED_THREADS_FILENAME}", text)
        self.assertIn('{"comment_ids": [', text)

    def test_lists_only_threads_a_bot_raised(self):
        """A thread a person opened is left for them to resolve, so the skill must say so."""
        text = self.SKILL.read_text()
        self.assertIn("List a thread only if a bot raised it", text)

    def test_the_appended_prompt_names_the_reply_marker_for_replies(self):
        """cleanup_pr() appends GH_API_ENDPOINT_FIRST_PROMPT, so its disclosure example must not
        steer replies away from the marker the skill prescribes (PR #6419 review)."""
        prompt = triage_daemon.GH_API_ENDPOINT_FIRST_PROMPT
        self.assertIn(f"'{triage_daemon.BOT_REPLY_MARKER}' for a review-thread reply", prompt)
        self.assertIn(f"'{triage_daemon.BOT_COMMENT_MARKER}' for a comment", prompt)

    def test_replies_open_with_the_marker_the_daemon_checks(self):
        """resolve_addressed_threads() only resolves a thread whose newest comment opens with
        BOT_REPLY_MARKER, so the skill has to prescribe that exact line."""
        self.assertIn(f"`{triage_daemon.BOT_REPLY_MARKER}`", self.SKILL.read_text())

    def test_never_prescribes_a_graphql_call_under_the_daemon(self):
        """The cleanup permission set denies gh api graphql; a bash block running it would be
        denied on every daemon run."""
        in_block = False
        for line in self.SKILL.read_text().splitlines():
            if line.startswith("```"):
                in_block = line == "```bash"
                continue
            if in_block:
                self.assertNotIn("graphql", line)
        self.assertFalse(any(rule.startswith("Bash(gh api graphql") for rule in triage_daemon.ALLOWED_TOOLS_CLEANUP.split(",")))


class ClaimHandlingTests(unittest.TestCase):
    """The stop file a skill writes when another member holds the claim, and the comments and
    label swaps that follow it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(triage_daemon, "SCRATCH_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_stop_file_means_not_blocked(self):
        self.assertIsNone(triage_daemon.read_claim_blocked())

    def test_the_stop_file_is_read(self):
        blocked = {"holder": "trefor", "until": "2026-11-23T10:00:00Z", "description": "fixing the parser"}
        (Path(self.tmp.name) / "claim-blocked.json").write_text(json.dumps(blocked))
        self.assertEqual(triage_daemon.read_claim_blocked(), blocked)

    def test_an_unreadable_stop_file_still_means_blocked(self):
        """The skill decided to stop; a malformed file must not turn that into a PR attempt or a failure."""
        (Path(self.tmp.name) / "claim-blocked.json").write_text("not json")
        self.assertEqual(triage_daemon.read_claim_blocked(), {"holder": "another member", "until": None, "description": ""})

    def test_the_note_names_the_holder_the_end_and_how_to_take_over(self):
        note = triage_daemon.claim_blocked_note({"holder": "trefor", "until": "2026-11-23T10:00:00Z", "description": "fixing the parser"}, "BOT_PR")
        for part in ["trefor", "until 2026-11-23T10:00:00Z", "fixing the parser", "`BOT_FORCE`", "`BOT_PR`"]:
            self.assertIn(part, note)

    def test_an_indefinite_claim_reads_as_such_and_a_long_reason_is_cut(self):
        note = triage_daemon.claim_blocked_note({"holder": "trefor", "until": None, "description": "x" * 500 + "\nsecond line"}, "BOT_CLEANUP")
        self.assertIn("indefinitely", note)
        self.assertNotIn("\n", note.split("Reason:")[-1].split("To take over")[0].strip())
        self.assertLess(len(note), 700)

    def test_force_label_detection(self):
        self.assertTrue(triage_daemon.has_force_label([{"name": "BOT_PR"}, {"name": "BOT_FORCE"}]))
        self.assertFalse(triage_daemon.has_force_label([{"name": "BOT_PR"}]))
        self.assertFalse(triage_daemon.has_force_label(None))

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_claimed_comments_then_swaps_the_label(self, mock_run):
        triage_daemon.mark_pr_claimed(4720, {"holder": "trefor", "until": None, "description": "mine"})
        comment, edit = (c[0][0] for c in mock_run.call_args_list)
        self.assertEqual(comment[:4], ["gh", "issue", "comment", "4720"])
        self.assertIn("trefor", comment[comment.index("--body") + 1])
        self.assertEqual(edit[:4], ["gh", "issue", "edit", "4720"])
        self.assertEqual(edit[edit.index("--remove-label") + 1], "BOT_PR")
        self.assertEqual(edit[edit.index("--add-label") + 1], "BOT_PR_CLAIMED")

    @patch("triage_daemon.subprocess.run")
    def test_mark_pr_cleanup_claimed_comments_then_swaps_the_label(self, mock_run):
        triage_daemon.mark_pr_cleanup_claimed(4742, {"holder": "trefor", "until": None, "description": "mine"})
        comment, edit = (c[0][0] for c in mock_run.call_args_list)
        self.assertEqual(comment[:4], ["gh", "pr", "comment", "4742"])
        self.assertEqual(edit[:4], ["gh", "pr", "edit", "4742"])
        self.assertEqual(edit[edit.index("--remove-label") + 1], "BOT_CLEANUP")
        self.assertEqual(edit[edit.index("--add-label") + 1], "BOT_CLEANUP_CLAIMED")

    @patch("triage_daemon.subprocess.run")
    def test_remove_force_label_is_best_effort(self, mock_run):
        """Removing BOT_FORCE must never fail the flow that has already run."""
        triage_daemon.remove_force_label("issue", 4720)
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[:4], ["gh", "issue", "edit", "4720"])
        self.assertEqual(cmd[cmd.index("--remove-label") + 1], "BOT_FORCE")
        self.assertFalse(mock_run.call_args.kwargs.get("check", False))


class ForceArgumentTests(DaemonPathsTestCase):
    """create_pr() and cleanup_pr() pass force=true to the skill only when asked."""

    @patch("triage_daemon.subprocess.run")
    def test_create_pr_passes_force_only_when_asked(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.create_pr(4720)
        self.assertNotIn("force=true", mock_run.call_args[0][0][2])
        triage_daemon.create_pr(4720, force=True)
        self.assertIn("force=true", mock_run.call_args[0][0][2])

    @patch("triage_daemon.subprocess.run")
    def test_cleanup_pr_passes_force_only_when_asked(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0)
        triage_daemon.cleanup_pr(4742)
        self.assertNotIn("force=true", mock_run.call_args[0][0][2])
        triage_daemon.cleanup_pr(4742, force=True)
        self.assertIn("force=true", mock_run.call_args[0][0][2])


MAIN_CYCLE_FETCHES = ("fetch_new_issues", "fetch_bot_pr_issues", "fetch_waiting_for_user_issues", "fetch_bot_review_issues", "fetch_bot_review_prs", "fetch_bot_cleanup_prs")


def stub_main_cycle(case, **overrides):
    """Patch everything main() touches for one empty poll cycle; `overrides` replace any stub, and the mocks are returned.

    subprocess.run raises: a flow added to main() later and not stubbed here would otherwise
    reach the real gh and git from a unit test, as promote_quiet_pending_reviews() and
    ensure_review_labels() did while these tests were being written.
    """
    (Path(case.tmp_dir.name) / "batpred").mkdir(exist_ok=True)
    mocks = {name: MagicMock(return_value=[]) for name in MAIN_CYCLE_FETCHES}
    mocks.update(
        parse_args=MagicMock(return_value=MagicMock(ollama=None, ollama_review=None, memory_env=None)),
        write_mcp_config=MagicMock(),
        ensure_review_labels=MagicMock(),
        load_state=MagicMock(return_value={"last_processed": 3}),
        process_me_too_comments=MagicMock(),
        promote_quiet_pending_reviews=MagicMock(),
        should_flush_journal=MagicMock(return_value=False),
        check_for_update=MagicMock(),
        daemon_version=MagicMock(return_value="abc1234"),
        _WORKED_SINCE_IDLE=True,
    )
    mocks.update(overrides)
    patchers = [patch.object(triage_daemon, name, mock) for name, mock in mocks.items()]
    patchers.append(patch("triage_daemon.subprocess.run", side_effect=AssertionError("main() reached a real subprocess - stub the new flow in stub_main_cycle()")))
    patchers.append(patch.object(triage_daemon.time, "sleep", side_effect=AssertionError("slept instead of exiting")))
    for patcher in patchers:
        patcher.start()
        case.addCleanup(patcher.stop)
    return mocks


class SelfUpdateTestCase(DaemonPathsTestCase):
    """Base for the self-update tests: the running code is blob LOADED, under the supervisor, from the clone."""

    LOADED = "a" * 40
    NEWER = "b" * 40
    SUPERVISOR = "c" * 40

    def setUp(self):
        """Pin the loaded blob, the environment markers and runs_from_clone(), and clear the reminder table."""
        super().setUp()
        self._patch("LOADED_DAEMON_BLOB", self.LOADED)
        self._patch("_UPDATE_REMINDED", {})
        self._patch("_BROKEN_DAEMON_BLOBS", set())
        env = patch.dict(os.environ, {triage_daemon.SUPERVISED_ENV: "1", triage_daemon.SUPERVISOR_BLOB_ENV: self.SUPERVISOR})
        env.start()
        self.addCleanup(env.stop)
        self.from_clone = patch.object(triage_daemon, "runs_from_clone", return_value=True)
        self.from_clone.start()
        self.addCleanup(self.from_clone.stop)


class CheckForUpdateTests(SelfUpdateTestCase):
    """check_for_update(): the end-of-cycle look at main, so an idle daemon updates too."""

    def setUp(self):
        """Stub sync_repo(), which is where the restart would actually be raised."""
        super().setUp()
        sync = patch.object(triage_daemon, "sync_repo")
        self.mock_sync = sync.start()
        self.addCleanup(sync.stop)

    def git(self, daemon_blob, supervisor_blob=None, fetch_status=0):
        """Patch subprocess.run to answer the fetch and the two rev-parse calls, and return the mock."""
        supervisor_blob = self.SUPERVISOR if supervisor_blob is None else supervisor_blob

        def run(cmd, **kwargs):
            if "fetch" in cmd:
                return subprocess.CompletedProcess(cmd, fetch_status, "", "network down" if fetch_status else "")
            blob = daemon_blob if cmd[-1].endswith(triage_daemon.DAEMON_RELPATH) else supervisor_blob
            return subprocess.CompletedProcess(cmd, 0 if blob else 128, blob + "\n" if blob else "", "")

        patcher = patch("triage_daemon.subprocess.run", side_effect=run)
        mock_run = patcher.start()
        self.addCleanup(patcher.stop)
        return mock_run

    def test_same_code_on_main_does_nothing(self):
        """Main's daemon is the one running: no sync."""
        self.git(self.LOADED)
        triage_daemon.check_for_update()
        self.mock_sync.assert_not_called()

    def test_newer_code_on_main_syncs(self):
        """A different daemon on main: sync, which brings it in and raises the restart."""
        self.git(self.NEWER)
        self.mock_sync.side_effect = triage_daemon.RestartRequested(self.NEWER)
        with self.assertRaises(triage_daemon.RestartRequested):
            triage_daemon.check_for_update()
        self.mock_sync.assert_called_once_with()

    def test_unsupervised_daemon_only_reminds_once_per_change(self):
        """Run without the supervisor, exiting would just stop the bot: remind once, and leave the clone alone."""
        self.git(self.NEWER)
        with patch.dict(os.environ, {triage_daemon.SUPERVISED_ENV: ""}), patch("builtins.print") as mock_print:
            triage_daemon.check_for_update()
            triage_daemon.check_for_update()
        self.mock_sync.assert_not_called()
        reminders = [c for c in mock_print.call_args_list if "restart the daemon" in c[0][0]]
        self.assertEqual(len(reminders), 1)

    def test_daemon_outside_the_clone_never_syncs(self):
        """A restart of a copy sync_repo() never updates would find main still different, every poll."""
        self.git(self.NEWER)
        with patch.object(triage_daemon, "runs_from_clone", return_value=False), patch("builtins.print") as mock_print:
            triage_daemon.check_for_update()
        self.mock_sync.assert_not_called()
        self.assertIn("not " + str(triage_daemon.CLONE_DIR), mock_print.call_args[0][0])

    def test_failed_fetch_carries_on(self):
        """No answer from GitHub: keep running the code we have and look again next cycle."""
        mock_run = self.git(self.NEWER, fetch_status=1)
        with patch("builtins.print"):
            triage_daemon.check_for_update()
        self.assertEqual(mock_run.call_count, 1)
        self.mock_sync.assert_not_called()

    def test_unreadable_blob_on_main_carries_on(self):
        """rev-parse failing (file renamed on main, say) is no reason to restart."""
        self.git("")
        triage_daemon.check_for_update()
        self.mock_sync.assert_not_called()

    def test_failed_sync_carries_on(self):
        """If the clone cannot be reset, log it and stay up on the code we have."""
        self.git(self.NEWER)
        self.mock_sync.side_effect = subprocess.CalledProcessError(1, ["git", "reset"])
        with patch("builtins.print"):
            triage_daemon.check_for_update()

    def test_new_supervisor_on_main_is_reported_once(self):
        """The supervisor cannot refresh itself, so a change to it is announced - once."""
        self.git(self.LOADED, supervisor_blob="d" * 40)
        with patch("builtins.print") as mock_print:
            triage_daemon.check_for_update()
            triage_daemon.check_for_update()
        reminders = [c for c in mock_print.call_args_list if "restart the supervisor" in c[0][0]]
        self.assertEqual(len(reminders), 1)


class RaiseIfDaemonChangedTests(SelfUpdateTestCase):
    """raise_if_daemon_changed(): no flow runs new skills against old daemon code."""

    def write_daemon(self, data):
        """Put a triage_daemon.py with these bytes in the test clone, and return its blob id."""
        path = triage_daemon.CLONE_DIR / triage_daemon.DAEMON_RELPATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return triage_daemon.git_blob_id(data)

    def test_unchanged_file_passes(self):
        """The clone holds the code this process runs: nothing to do."""
        self._patch("LOADED_DAEMON_BLOB", self.write_daemon(b"same\n"))
        triage_daemon.raise_if_daemon_changed()

    def test_changed_file_raises_with_the_new_blob(self):
        """The sync brought in new daemon code that starts: restart before the flow runs."""
        blob = self.write_daemon(b"import sys\nsys.exit(0)\n")
        with self.assertRaises(triage_daemon.RestartRequested) as raised:
            triage_daemon.raise_if_daemon_changed()
        self.assertEqual(str(raised.exception), blob)

    def test_changed_file_unsupervised_reminds_and_carries_on(self):
        """Without the supervisor the flow goes ahead on the old daemon, with one reminder."""
        self.write_daemon(b"new\n")
        with patch.dict(os.environ, {triage_daemon.SUPERVISED_ENV: ""}), patch("builtins.print") as mock_print:
            triage_daemon.raise_if_daemon_changed()
            triage_daemon.raise_if_daemon_changed()
        self.assertEqual(mock_print.call_count, 1)

    def test_changed_file_that_does_not_start_is_skipped_once(self):
        """New code that cannot start would crash every relaunch: keep the running code, and say so once."""
        blob = self.write_daemon(b"def broken(:\n")
        with patch("builtins.print") as mock_print:
            triage_daemon.raise_if_daemon_changed()
            triage_daemon.raise_if_daemon_changed()
        self.assertIn(blob, triage_daemon._BROKEN_DAEMON_BLOBS)
        self.assertEqual(mock_print.call_count, 1)
        self.assertIn("does not start", mock_print.call_args[0][0])
        self.assertIn("SyntaxError", mock_print.call_args[0][0])

    def test_a_fixed_file_after_a_broken_one_restarts(self):
        """Once main changes again to code that starts, the restart goes ahead."""
        self.write_daemon(b"def broken(:\n")
        with patch("builtins.print"):
            triage_daemon.raise_if_daemon_changed()
        self.write_daemon(b"pass\n")
        with self.assertRaises(triage_daemon.RestartRequested):
            triage_daemon.raise_if_daemon_changed()

    def test_the_real_daemon_starts(self):
        """The check must pass for the daemon as it is, or no update would ever be applied."""
        self._patch("CLONE_DIR", Path(triage_daemon.__file__).resolve().parent.parent)
        self.assertTrue(triage_daemon.daemon_starts("real"))

    def test_missing_file_passes(self):
        """No daemon file in the clone (a broken checkout) is not a reason to restart into nothing."""
        triage_daemon.raise_if_daemon_changed()

    def test_restart_requested_is_not_an_exception(self):
        """It must pass through any `except Exception` a flow grows, the way SystemExit does."""
        self.assertFalse(issubclass(triage_daemon.RestartRequested, Exception))

    @staticmethod
    def restart_after(calls):
        """Return a stand-in for raise_if_daemon_changed() that records the call and asks for a restart."""

        def check():
            calls.append("check")
            raise triage_daemon.RestartRequested("x")

        return check

    def test_sync_repo_raises_before_the_index_refresh(self):
        """sync_repo() checks once the clone is on main, and skips the slow index refresh the new process redoes."""
        calls = []
        with (
            patch("triage_daemon.subprocess.run"),
            patch.object(triage_daemon, "set_aside_leftovers"),
            patch.object(triage_daemon, "install_push_guard"),
            patch.object(triage_daemon, "raise_if_daemon_changed", side_effect=self.restart_after(calls)),
            patch.object(triage_daemon, "refresh_gitnexus_index", side_effect=lambda: calls.append("index")),
        ):
            with self.assertRaises(triage_daemon.RestartRequested):
                triage_daemon.sync_repo()
        self.assertEqual(calls, ["check"])


class SelfUpdateHelperTests(DaemonPathsTestCase):
    """git_blob_id(), runs_from_clone() and the main loop's exit for a restart."""

    def test_git_blob_id_matches_git(self):
        """The id must be the one git itself computes, or every comparison with main differs."""
        path = Path(self.tmp_dir.name) / "sample.py"
        path.write_bytes(b"print('hello')\n")
        expected = subprocess.run(["git", "hash-object", str(path)], capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(triage_daemon.git_blob_id(path.read_bytes()), expected)

    def test_loaded_blob_is_this_file(self):
        """LOADED_DAEMON_BLOB names the daemon file as it was when imported."""
        self.assertEqual(triage_daemon.LOADED_DAEMON_BLOB, triage_daemon.git_blob_id(Path(triage_daemon.__file__).read_bytes()))

    def test_runs_from_clone_compares_the_loaded_path(self):
        """True only when CLONE_DIR is the checkout this module was loaded from."""
        self.assertFalse(triage_daemon.runs_from_clone())
        self._patch("CLONE_DIR", Path(triage_daemon.__file__).resolve().parent.parent)
        self.assertTrue(triage_daemon.runs_from_clone())

    def start_main(self, **overrides):
        """Run main() over one stubbed poll cycle and return its exit code."""
        stub_main_cycle(self, **overrides)
        with patch("builtins.print"), self.assertRaises(SystemExit) as raised:
            triage_daemon.main()
        return raised.exception.code

    def test_end_of_cycle_check_exits_with_the_restart_code(self):
        """An idle cycle whose update check brings in new code exits with RESTART_EXIT_CODE, state saved."""
        code = self.start_main(check_for_update=MagicMock(side_effect=triage_daemon.RestartRequested("b" * 40)))
        self.assertEqual(code, triage_daemon.RESTART_EXIT_CODE)
        self.assertEqual(json.loads(self.state_file.read_text()), {"last_processed": 3})

    def test_mid_cycle_sync_exits_before_the_flow(self):
        """A sync inside a flow that brings in new code exits at once - the rest of the cycle and the end check do not run."""
        later = MagicMock(return_value=[])
        check = MagicMock()
        code = self.start_main(fetch_new_issues=MagicMock(return_value=[{"number": 9, "title": "t"}]), process_new_issue=MagicMock(side_effect=triage_daemon.RestartRequested("b" * 40)), fetch_bot_pr_issues=later, check_for_update=check)
        self.assertEqual(code, triage_daemon.RESTART_EXIT_CODE)
        later.assert_not_called()
        check.assert_not_called()

    def run_cycles(self, count, **overrides):
        """Run main() for `count` stubbed poll cycles and return everything it printed."""
        stub_main_cycle(self, **overrides)
        with patch.object(triage_daemon.time, "sleep", side_effect=[None] * (count - 1) + [KeyboardInterrupt]), patch("builtins.print") as mock_print, self.assertRaises(KeyboardInterrupt):
            triage_daemon.main()
        return [call.args[0] for call in mock_print.call_args_list]

    def test_start_names_the_version_running(self):
        """After a restart the log shows which commit's daemon came up."""
        self.assertIn("started, daemon version abc1234", self.run_cycles(1)[0])

    def test_idle_is_said_once_not_every_poll(self):
        """Quiet polls add nothing: one line when the bot goes idle, then silence."""
        idle = [line for line in self.run_cycles(4) if " idle - " in line]
        self.assertEqual(len(idle), 1)
        self.assertIn("every 5 minutes", idle[0])

    def test_idle_is_said_again_after_a_flow(self):
        """A flow in the third cycle is followed by a new idle line, so the last line always says the bot is free."""
        fetch = MagicMock(side_effect=[[], [], [{"number": 9, "title": "t"}], []])
        lines = self.run_cycles(4, fetch_bot_review_prs=fetch, process_bot_review_pr=MagicMock(side_effect=lambda pr: triage_daemon.reset_scratch()))
        self.assertEqual(len([line for line in lines if " idle - " in line]), 2)

    def test_idle_is_said_again_after_a_flow_that_returns_early(self):
        """A flow that prints its line and returns before reset_scratch() still gets an idle line after it."""
        item = {"number": 9, "title": "t", "labels": [], "author": {"login": "r"}}
        cases = {
            "PR already open": ("fetch_bot_pr_issues", item, {"has_existing_pr": MagicMock(return_value=True), "mark_pr_opened": MagicMock()}),
            "triage label backfilled": ("fetch_bot_review_issues", item, {"find_triage_comment": MagicMock(return_value="url"), "backfill_triaged_label": MagicMock(), "remove_review_label": MagicMock()}),
            "review still pending": ("fetch_bot_cleanup_prs", {**item, "labels": [{"name": "BOT_REVIEW"}]}, {}),
            "fork PR": ("fetch_bot_cleanup_prs", item, {"pr_head_is_fork": MagicMock(return_value=True), "mark_pr_cleanup_unsupported": MagicMock()}),
        }
        for name, (fetch, found, stubs) in cases.items():
            with self.subTest(name), patch.object(triage_daemon, "reset_scratch", side_effect=AssertionError("not an early return")):
                lines = self.run_cycles(4, **{fetch: MagicMock(side_effect=[[], [], [found], []])}, **stubs)
                self.assertEqual(len([line for line in lines if " idle - " in line]), 2)
                self.assertIn(" idle - ", lines[-1])

    def test_idle_is_said_again_after_a_review_is_queued(self):
        """Queueing a settled PR prints a line of its own, so the bot is noted as having worked."""
        self._patch("_WORKED_SINCE_IDLE", False)
        pr = {"number": 9, "headRefOid": "a", "labels": []}
        state = {"review_pending": {"9": {"head": "a", "since": 0}}}
        with patch.object(triage_daemon, "fetch_pending_review_prs", return_value=[pr]), patch("triage_daemon.subprocess.run"), patch("builtins.print"):
            triage_daemon.promote_quiet_pending_reviews(state, now=triage_daemon.REVIEW_QUIET_SECONDS + 1)
        self.assertTrue(triage_daemon._WORKED_SINCE_IDLE)

    def test_idle_is_said_again_after_a_waiting_issue_is_woken(self):
        """Queueing the follow-up prints a line of its own, so the bot is noted as having worked."""
        self._patch("_WORKED_SINCE_IDLE", False)
        item = {"number": 9, "title": "t", "labels": [], "author": {"login": "r"}}
        with patch.object(triage_daemon, "reporter_replied_since_bot", return_value=True), patch("triage_daemon.subprocess.run"), patch("builtins.print"):
            self.assertTrue(triage_daemon.wake_waiting_issue(item))
        self.assertTrue(triage_daemon._WORKED_SINCE_IDLE)

    def test_a_waiting_issue_with_no_reply_is_not_work(self):
        """Issues waiting on their reporter are looked at every poll, so looking must not bring the idle line back."""
        item = {"number": 9, "title": "t", "labels": [], "author": {"login": "r"}}
        lines = self.run_cycles(4, fetch_waiting_for_user_issues=MagicMock(return_value=[item]), reporter_replied_since_bot=MagicMock(return_value=False))
        self.assertEqual(len([line for line in lines if " idle - " in line]), 1)

    def test_idle_is_said_again_after_a_journal_flush(self):
        """The journal flush does not clear the scratch directory, so it has to be counted on its own."""
        lines = self.run_cycles(3, should_flush_journal=MagicMock(side_effect=[False, True, False]), sync_repo=MagicMock(), prepare_journal_branch=MagicMock(), flush_journal=MagicMock())
        self.assertEqual(len([line for line in lines if " idle - " in line]), 2)


class RestartSafeOrderingTests(DaemonPathsTestCase):
    """State that records work is written after sync_repo(), so a restart it raises loses nothing."""

    def test_me_too_comment_is_not_marked_checked_when_the_sync_restarts(self):
        """The restarted daemon must still look at the comment."""
        state = {"me_too_since": "2026-12-01T00:00:00Z", "me_too_checked": []}
        with (
            patch.object(triage_daemon, "fetch_recently_updated_triaged_issues", return_value=[{"number": 5, "author": {"login": "r"}}]),
            patch.object(triage_daemon, "find_me_too_comments", return_value=["https://example/c1"]),
            patch.object(triage_daemon, "sync_repo", side_effect=triage_daemon.RestartRequested("b")),
            patch.object(triage_daemon, "me_too_check") as check,
        ):
            with self.assertRaises(triage_daemon.RestartRequested):
                triage_daemon.process_me_too_comments(state)
        self.assertEqual(state["me_too_checked"], [])
        check.assert_not_called()

    def test_journal_flush_is_not_stamped_when_the_sync_restarts(self):
        """The restarted daemon must still run today's flush."""
        mocks = stub_main_cycle(
            self,
            should_flush_journal=MagicMock(return_value=True),
            sync_repo=MagicMock(side_effect=triage_daemon.RestartRequested("b")),
            flush_journal=MagicMock(),
        )
        with patch("builtins.print"), self.assertRaises(SystemExit):
            triage_daemon.main()
        self.assertNotIn("last_journal_flush", json.loads(self.state_file.read_text()))
        mocks["flush_journal"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
