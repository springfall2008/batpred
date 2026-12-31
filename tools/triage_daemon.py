#!/usr/bin/env python3
"""Polls springfall2008/batpred for new GitHub issues and triages each one
with Claude Code, using a dedicated local clone kept in sync with main.

Setup (one-time, on whichever always-on machine will run this):

1. Update Claude Code first: `claude update`. The --max-budget-usd cap
   below only enforces spend on v2.1.217+; older versions accept the
   flag but won't actually cap anything.

2. Clone a copy of the repo dedicated to this daemon - do NOT point it
   at a machine's normal working copy. Each run does a hard reset to
   origin/main before invoking Claude, which would blow away any
   in-progress work in a real dev checkout.

       mkdir -p ~/predbat-triage-bot
       cd ~/predbat-triage-bot
       git clone https://github.com/springfall2008/batpred

3. Set up the test venv once, so the skill can run targeted tests:

       cd ~/predbat-triage-bot/batpred/coverage
       source setup.csh

4. Seed the state file with the CURRENT highest open issue number, so
   the first run doesn't triage the entire existing backlog:

       gh issue list --repo springfall2008/batpred --state open \
           --json number --limit 200 \
           | python3 -c "import json,sys; print(max(i['number'] for i in json.load(sys.stdin)))"

       echo '{"last_processed": <number from above>}' > ~/predbat-triage-bot/state.json

5. Run it. It polls every 5 minutes and keeps running until stopped
   (Ctrl-C, or run it under nohup/tmux/a LaunchAgent to survive a
   closed terminal). Start it through the supervisor, from the clone:

       python3 ~/predbat-triage-bot/batpred/tools/triage_supervisor.py

   The supervisor passes its arguments through to this daemon, and
   restarts it when main carries a new tools/triage_daemon.py (the daemon
   exits for the restart as soon as a sync brings one in, and checks main
   at the end of every poll cycle so an idle daemon updates too - see
   raise_if_daemon_changed() and check_for_update()) or when it crashes.
   Skills and the rest of the repo need no restart: every flow's `claude`
   run reads them fresh from the clone, which is reset to main first. The supervisor itself is not
   refreshed: restart it by hand when the daemon reports that main has a
   new triage_supervisor.py. Running `python3 tools/triage_daemon.py`
   directly still works, but then a merged daemon change needs a manual
   restart, and the daemon prints a reminder when one is waiting.

   Its output says which version started, when the clone moves to a newer
   main, when it restarts to update itself, and when it goes idle (once,
   not on every quiet poll).

   Add --ollama <model> to run every 'claude' invocation against an Ollama
   model instead of the default Claude model, e.g.:

       python3 tools/triage_supervisor.py --ollama glm-5.3-flash:cloud

   Or add --ollama_review <model> to use Ollama only for the read-only/
   review-ish flows - first-pass triage, follow-up review, PR review, PR
   cleanup - while PR creation (/issue-pr, the flow that actually writes
   the fix) still runs on the default Claude model:

       python3 tools/triage_supervisor.py --ollama_review glm-5.3-flash:cloud

   --ollama and --ollama_review are mutually exclusive - --ollama already
   covers every flow --ollama_review does, plus PR creation, so pass at
   most one.

   Both point the CLI at Ollama's Claude Code compatible endpoint
   (https://docs.ollama.com/integrations/claude-code), served locally at
   OLLAMA_BASE_URL (http://localhost:11434 by default) - so it needs a
   local `ollama serve` running, and, for a :cloud-suffixed model, an
   `ollama signin` on this machine. --max-budget-usd is omitted entirely
   for whichever flows are running against Ollama (see claude_budget_args()) -
   its cost estimate is priced for Anthropic's API and was observed to fire
   falsely against an Ollama model regardless of the real (near-zero) spend
   (issue #4881); --max-turns is the limit that still holds for them.

6. Optional - shared team memory. To give every flow the `shared-memory`
   MCP server (https://github.com/springfall2008/agent-memory-supabase),
   put the BOT's credentials in ~/predbat-triage-bot/agent-memory.env
   (mode 0600), or pass --memory_env <path>:

       AGENT_MEMORY_URL=https://<project-ref>.supabase.co/functions/v1/agent-memory
       AGENT_MEMORY_TOKEN=amm_...

   Use a token for a bot member granted the open-source scope only - the
   server enforces that grant, so a prompt-injected run can't reach any
   other scope. The daemon reads these two values from that file and
   nowhere else: an AGENT_MEMORY_* exported in the operator's shell (say a
   personal all-scopes token) is ignored and stripped from the claude
   environment. Without the file, flows run without the memory tools.

What it does per new issue: syncs the dedicated clone to origin/main,
empties the scratch directory used for issue attachments, then runs
`claude -p "/issue-triage <number> scratch=<dir>"` (the skill at
.claude/skills/issue-triage/SKILL.md) with a permission mode that denies
anything not explicitly listed in ALLOWED_TOOLS: gh, git history and
re-sync, running one targeted test, downloading and grepping issue
attachments (logs are routinely far larger than WebFetch will return),
and editing files inside the clone or the scratch directory.
DISALLOWED_TOOLS blocks all MCP tools plus the git/gh commands that
would publish something, and --max-turns/--max-budget-usd cap a single
invocation from running away.

Everything Claude prints for an issue is captured to
~/predbat-triage-bot/logs/issue-<number>.log - appended, not truncated, so a
run that failed and got retried keeps the failed attempt too. The daemon's own
console output just says which issue it is working on and where that log is;
`tail -f` it to watch a triage in progress. Logs are never pruned, so clear the
directory out yourself if it grows.

A PR labelled BOT_REVIEW gets one /pr-review run, and the PR is then tagged with the review's
verdict: REVIEW_GREEN, REVIEW_AMBER or REVIEW_RED (created at startup by
ensure_review_labels()). The .github/workflows/bot-review-label.yml workflow queues the
review: it adds BOT_REVIEW when a PR is opened or marked ready. On every push it strips the
verdict label at once, since it no longer describes the code, and adds BOT_REVIEW_PENDING
unless the PR is a draft or parked with BOT_FAILED; promote_quiet_pending_reviews() swaps
that for BOT_REVIEW once the PR has had no push for an hour, so a burst of pushes is
reviewed once.

An issue the bot has triaged and parked with `waiting_for_user` is woken automatically:
when its reporter comments after the bot's last comment, the daemon swaps
`waiting_for_user` for BOT_REVIEW, and the follow-up review re-applies it if the reply
still falls short. Only the reporter's comments count, and a `waiting_for_user` on an
issue the bot never commented on is left for a human to clear.

A substantial comment on a bot-triaged issue from someone other than the reporter or a
maintainer - a "me too", often a different problem - gets one `/issue-me-too` run. Posts are trusted
as related by default; one that is clearly a different problem is recorded as unrelated
and its author is asked to file their own issue. The first poll only sets
the watermark, so the backlog is never swept.

Every flow also carries JOURNAL_CAPTURE_PROMPT, asking it to leave any finding a future
run would want in ~/predbat-triage-bot/journal-queue/ - outside the clone, because
sync_repo() resets and cleans the checkout before every flow and would otherwise destroy
it. Once a day, if anything is queued, the daemon runs `/journal-update` under
ALLOWED_TOOLS_JOURNAL: the only flow that can both edit a file and push, and correspondingly
the narrowest edit scope of any (the debug journal and the cspell dictionary, named by exact
path, nothing else). Its branch is stacked on the newest journal PR still open, so the daily
PRs never conflict with each other and each is opened against the one before it (or main);
it cannot merge them - a human merge is the review gate, because every other flow reads that
journal and trusts it.

The allowlist deliberately includes general-purpose tools (python3,
curl, ./run_all), which together amount to arbitrary code execution
inside the clone - the triage skill needs to open a reporter's log,
parse their debug yaml and run a test. That is what the dedicated
throwaway clone in step 2 is protecting: treat this checkout as
disposable, and don't run the daemon on a machine holding credentials
you wouldn't hand to an issue reporter. DISALLOWED_TOOLS is a backstop
against the obvious mistakes, not a sandbox boundary.
"""

import argparse
import datetime
import functools
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

REPO = "springfall2008/batpred"
# Bounds the best-effort gh calls that link a bot PR to its requester, so a stalled call
# can't hang the single-threaded poll loop.
GH_LINK_TIMEOUT_SECONDS = 120
BASE_DIR = Path.home() / "predbat-triage-bot"
CLONE_DIR = BASE_DIR / "batpred"
SCRATCH_DIR = BASE_DIR / "scratch"
LOG_DIR = BASE_DIR / "logs"
STATE_FILE = BASE_DIR / "state.json"
POLL_SECONDS = 300
# Self-update, shared with tools/triage_supervisor.py (test_triage_supervisor.py checks they
# match). The clone is reset to main before every flow, so the file on disk was always current;
# the running interpreter was not, and every merged daemon fix waited for someone to notice and
# restart the process by hand. 75 is the conventional Unix "temporary failure, try again" exit status.
RESTART_EXIT_CODE = 75
SUPERVISED_ENV = "TRIAGE_SUPERVISED"
SUPERVISOR_BLOB_ENV = "TRIAGE_SUPERVISOR_BLOB"
DAEMON_RELPATH = "tools/triage_daemon.py"
SUPERVISOR_RELPATH = "tools/triage_supervisor.py"

# The verdict /pr-review opens every review with (step 4a of its SKILL.md), and the label
# the daemon tags the PR with for each. The bot-review-label workflow strips these again
# when new commits are pushed, because the verdict then describes code that has changed.
VERDICT_LABELS = {"Green": "REVIEW_GREEN", "Amber": "REVIEW_AMBER", "Red": "REVIEW_RED"}
VERDICT_LABEL_STYLE = {
    "REVIEW_GREEN": ("2da44e", "Triage bot review verdict: recommend approval"),
    "REVIEW_AMBER": ("d29922", "Triage bot review verdict: address the feedback, then approval"),
    "REVIEW_RED": ("cf222e", "Triage bot review verdict: needs a closer look"),
}
VERDICT_LINE_RE = re.compile(r"\*\*Verdict: \S+ (Green|Amber|Red) - ")

# A push puts BOT_REVIEW_PENDING on the PR instead of BOT_REVIEW, and the daemon swaps it for
# BOT_REVIEW once the head has stayed the same for REVIEW_QUIET_SECONDS. A burst of pushes -
# fixing CI, pre-commit.ci's auto-fixes, a run of review fixes - then costs one review of the
# final head, not one per push. The wait is timed from when the daemon first saw that head.
PENDING_REVIEW_LABEL = "BOT_REVIEW_PENDING"
PENDING_REVIEW_LABEL_STYLE = ("c5def5", "New commits pushed: triage bot re-reviews once the PR has had no push for an hour")
REVIEW_QUIET_SECONDS = 3600
# CLAUDE.md requires an impact() call before editing any symbol, and no flow could make one:
# mcp__* was denied outright, so the tools it names were never available and runs fell back
# to grepping for callers by hand and saying so in their reports. The index lives under
# .gitnexus/, which the clone's .git/info/exclude lists, so `git clean -fd` leaves it alone.
GITNEXUS_RUNNER = CLONE_DIR / ".gitnexus" / "run.cjs"
# The commit the index was last built from. analyze takes ~37s on this repo and sync_repo()
# runs before every flow, so re-analyzing unconditionally would spend minutes an hour
# rebuilding an index for a tree that had not moved. HEAD is the only input that changes it.
GITNEXUS_HEAD_FILE = BASE_DIR / "gitnexus-head"
# Set once refresh_gitnexus_index() has reported a missing runner, so it says so per process
# rather than on every sync.
_GITNEXUS_RUNNER_WARNED = False
# A dedicated MCP config, passed with --strict-mcp-config. The operator's own configuration
# carries unrelated servers and a bot session has no business reaching those; scoping the
# subprocess to this one server is what makes lifting the blanket mcp__* denial safe.
MCP_CONFIG_FILE = BASE_DIR / "mcp-gitnexus.json"
# The shared team memory (agent-memory-supabase), added to that same config when credentials are
# present. Read from this file only - outside the clone, because sync_repo() resets and cleans it
# - and never from the daemon's own environment, so a personal all-scopes token exported in the
# operator's shell cannot reach a bot session. Overridden by --memory_env.
MEMORY_ENV_FILE = BASE_DIR / "agent-memory.env"
MEMORY_SERVER = "shared-memory"
MEMORY_ENV_KEYS = ("AGENT_MEMORY_URL", "AGENT_MEMORY_TOKEN")
# Set from --ollama/--ollama_review by main() - see effective_ollama_model() for how the
# two interact. OLLAMA_BASE_URL is Ollama's own Claude Code compatible endpoint
# (https://docs.ollama.com/integrations/claude-code); a :cloud-suffixed model is still
# routed through it, forwarded using the machine's `ollama signin` credentials rather
# than a separate API key.
OLLAMA_MODEL = None
OLLAMA_REVIEW_MODEL = None
OLLAMA_BASE_URL = "http://localhost:11434"
# Real context window per Ollama model, in tokens. Claude Code does not recognise these
# model names, so it assumes 200k and auto-compacts to fit - and every compaction costs
# turns, which is a plausible route to the "Reached max turns (150)" that failed the #4992
# cleanup on 2026-09-07. Telling it the real window stops the premature compaction.
#
# Keyed by model rather than set as one constant on purpose: overstating a window is worse
# than understating it. Too low only compacts early; too high lets a request run past what
# the model will accept and fail outright. A model absent from this map keeps Claude Code's
# 200k assumption, which is wrong but safe - add an entry when you know the real number.
OLLAMA_CONTEXT_TOKENS = {
    "glm-5.3-flash:cloud": "1000000",
    "deepseek-v4.1-flash:cloud": "1000000",
}

EDIT_SCOPE = f"//{CLONE_DIR.relative_to('/')}/**"
SCRATCH_SCOPE = f"//{SCRATCH_DIR.relative_to('/')}/**"
# Findings destined for the debug journal are parked here, deliberately OUTSIDE the clone:
# sync_repo() runs `git reset --hard origin/main` and `git clean -fd` before every flow, so a
# note written inside the checkout is destroyed before anything can pick it up. That, more
# than any permission rule, is why the journal never got maintained by the bot.
QUEUE_DIR = BASE_DIR / "journal-queue"
QUEUE_SCOPE = f"//{QUEUE_DIR.relative_to('/')}/**"
# The two files the daily flush may touch. Scoped to the exact paths rather than the clone,
# because this is the only flow that can both edit and push.
# The journal must NOT live under .claude/: Claude Code refuses the Edit and Write tools
# anywhere in that directory and no allowlist entry overrides it, so a journal kept beside
# the skill that reads it verifies fine and then silently fails to be written. Reads are
# unaffected, which is what made that failure so quiet. See test_triage_daemon.py's
# test_the_journal_lives_outside_the_dot_claude_directory.
JOURNAL_RELPATH = "tools/debug-journal.md"
DICTIONARY_RELPATH = ".cspell/custom-dictionary-workspace.txt"
JOURNAL_SCOPE = f"//{(CLONE_DIR / JOURNAL_RELPATH).relative_to('/')}"
DICTIONARY_SCOPE = f"//{(CLONE_DIR / DICTIONARY_RELPATH).relative_to('/')}"
JOURNAL_BRANCH_PREFIX = "bot/debug-journal-"
# How many queued candidates one flush is asked to fold in. Every other flow handles exactly
# one issue or one pull request; the flush is the only one whose workload is unbounded,
# because the queue fills from all five flows and drains only when a flush succeeds. On
# 2026-09-13 it first outran its turn budget - seven candidates against a journal that had
# grown from 73KB to 128KB in a week - and since archiving waits for a PR, the failure fed
# itself: seven candidates became sixty-two over six nights and no later run stood a chance.
# A cap makes a bad night cost a day of latency instead of permanently outrunning the budget.
JOURNAL_MAX_CANDIDATES_PER_FLUSH = 15
# Where the flush writes its pull request body, and what it finds there to replace.
# A body is many lines of markdown. Assembling one in the shell means getting both the
# permission matcher and the quoting right - `--body-file` needs a file the flush has no
# grant to create, and a `--body "$(cat <<EOF ...)"` heredoc does work but puts the whole
# body through shell quoting. PR #5011 shipped a one-line body promising a per-candidate
# list that never arrived. Editing a file avoids the question: tool parameters carry
# newlines and quoting untouched, and having the daemon open the PR means a flush that
# skips this step still produces a reviewable pull request rather than none.
# Pre-created with a placeholder because Edit needs an existing file to work on, and a
# Write grant is not an option: Write() rules do not match a path, and bare Write would
# hand the one flow that can push the ability to write anywhere in the clone.
JOURNAL_BODY_FILE = SCRATCH_DIR / "journal-pr-body.md"
JOURNAL_BODY_SCOPE = f"//{JOURNAL_BODY_FILE.relative_to('/')}"
# A GitHub closing keyword followed by an issue or PR reference: fix/fixes/fixed, close/closes/closed,
# resolve/resolves/resolved (any case, bold/italic markup allowed around it), an optional colon, then #N,
# owner/repo#N or an issue/PR URL (taken whole, anchor included).
CLOSING_KEYWORD_REF = re.compile(
    r"(?<![A-Za-z0-9])((?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)[*_]*)(:\s*<?|\s+<?)((?:[\w.-]+/[\w.-]+)?#\d+(?![0-9A-Za-z])|https?://(?:www\.)?github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/\d+(?:[^\s()<>]*[^\s()<>.,;:!?])?)",
    re.IGNORECASE,
)
# Fenced code blocks and inline code spans: GitHub parses no references inside them, so they are left alone.
MARKDOWN_CODE = re.compile(r"(```[\s\S]*?```|`[^`\n]*`)")
JOURNAL_COMMIT_CLOSING_WARNING = (
    "> [!WARNING]\n"
    "> A commit message on this branch puts a closing keyword (fix, closes, resolves...) straight before an issue or PR "
    "reference. **Squash-merge this PR**: a merge commit or rebase merge would land that message on main and close what it names."
)
JOURNAL_BODY_PLACEHOLDER = "<!-- Replace this line with the pull request body. -->\n"
# Branch prefixes the PR flow may create, matching issue-pr/SKILL.md.
PR_BRANCH_PREFIXES = ("fix/", "feat/")
# How many times one issue may fail triage before the daemon gives up and moves past it.
# Retrying is worth doing - #4899 and #5003 each failed twice and succeeded on the third
# attempt - but it has to be bounded: with no limit, #5004 burned a full 60-turn run every
# ten minutes on 2026-09-08 and never advanced.
TRIAGE_MAX_ATTEMPTS = 3
# The clone's own refusal to update main, and the only layer that actually enforces it.
# Permission rules are prefix globs over a command string: they cannot see what a ref
# expression resolves to, so "git push origin HEAD:main" reads to them as an ordinary
# push. That is precisely how an unreviewed commit reached upstream main on 2026-09-06 -
# a cleanup run could not push to a fork-owned PR branch, improvised a push to origin,
# and the CI credential's branch-protection bypass let it through. A pre-push hook is
# handed the resolved remote ref by git itself, so it holds however the command is spelled.
PUSH_GUARD_HOOK = """#!/bin/sh
# Installed by tools/triage_daemon.py before every flow - edits will be overwritten.
# The triage bot opens pull requests; a human merges them. It never updates main.
while read -r _local_ref _local_sha remote_ref _remote_sha; do
    if [ "$remote_ref" = "refs/heads/main" ]; then
        echo "pre-push: refusing to update main - the triage bot opens pull requests, it does not merge them." >&2
        exit 1
    fi
done
exit 0
"""
_ALLOWED_TOOLS_NON_GH = [
    # Git history, and the re-sync/discard the skill does before investigating
    "Bash(git log*)",
    "Bash(git diff*)",
    "Bash(git show*)",
    "Bash(git blame*)",
    "Bash(git grep*)",
    "Bash(git status*)",
    "Bash(git branch*)",
    "Bash(git tag*)",
    "Bash(git describe*)",
    "Bash(git rev-parse*)",
    "Bash(git remote -v*)",
    "Bash(git remote show*)",
    "Bash(git fetch*)",
    "Bash(git reset*)",
    "Bash(git checkout*)",
    "Bash(git restore*)",
    "Bash(git clean*)",
    "Bash(git stash*)",
    # Running one targeted test. tools/triage_test.sh keeps the cd into
    # coverage/ and the output redirect inside the script, because Claude Code
    # prompts on a cd combined with an output redirect - which is what the
    # obvious "cd coverage && ./run_all --test X > log 2>&1" form is, so it is
    # denied outright under dontAsk no matter what rules are listed here.
    "Bash(tools/triage_test.sh *)",
    "Bash(./tools/triage_test.sh *)",
    "Bash(cd *)",
    "Bash(./run_all *)",
    "Bash(./run_all)",
    "Bash(python3 *)",
    # Pulling issue attachments down and picking them apart. A predbat.log
    # is often tens of MB - too big for WebFetch and too big to read into
    # context, so it gets downloaded and grepped instead.
    "Bash(curl *)",
    "Bash(mkdir *)",
    "Bash(unzip *)",
    "Bash(gunzip *)",
    "Bash(zcat *)",
    "Bash(tar *)",
    "Bash(file *)",
    "Bash(ls *)",
    "Bash(find *)",
    "Bash(wc *)",
    "Bash(head *)",
    "Bash(tail *)",
    "Bash(cat *)",
    "Bash(grep *)",
    "Bash(rg *)",
    "Bash(sed *)",
    "Bash(awk *)",
    "Bash(sort *)",
    "Bash(uniq *)",
    "Bash(cut *)",
    "Bash(tr *)",
    "Bash(tee *)",
    "Bash(echo *)",
    # Under dontAsk every command in a pipeline must match a rule, so the scoped gh api grant
    # alone does not cover `printf '%s' '<json>' | gh api repos/.../comments --input -` - which
    # is how PR #5250's review wrote every comment, and so posted none of them.
    "Bash(printf *)",
    # Edit rules cover every file-editing tool (Write included) - a Write(path)
    # rule is not matched by the file permission check, so don't add one.
    f"Edit({EDIT_SCOPE})",
    f"Edit({SCRATCH_SCOPE})",
    # Every flow may leave a journal finding behind. In the shared base list rather than
    # added per flow, so a new flow inherits it instead of silently losing its findings.
    f"Edit({QUEUE_SCOPE})",
    # Only this server's tools, never a blanket mcp__*. Two independent layers keep the
    # operator's other MCP servers out of a bot session: --strict-mcp-config stops them being
    # loaded at all, and under dontAsk anything not named here is denied even if one were.
    "mcp__gitnexus__*",
    # The shared team memory: recall what earlier runs and maintainers learnt, store what this
    # run learns. Named server, not mcp__*. delete and prune are carved back out in
    # _DISALLOWED_TOOLS_BASE - a bot run should add to the memory, never remove from it.
    f"mcp__{MEMORY_SERVER}__*",
    # Write is what makes shell redirection work: `printf ... > file` is refused with a Bash
    # grant alone and permitted once Write is present (checked both ways). Every flow holding
    # this already has clone-wide Edit, so it is not new reach - it is the same reach without
    # the workarounds runs kept having to invent. The journal flush drops it below.
    "Write",
    "WebFetch",
    "Read",
    "Grep",
    "Glob",
]
# Read the issue, search for duplicates, post the triage comment
_ALLOWED_TOOLS_BASE = ["Bash(gh *)"] + _ALLOWED_TOOLS_NON_GH
ALLOWED_TOOLS = ",".join(_ALLOWED_TOOLS_BASE)
# The /issue-pr invocation needs everything the read-only triage flow has, plus
# committing/pushing its branch, opening the PR, and running pre-commit as a quality gate.
# One entry per (flag, prefix) spelling rather than a bare "git push*": prefix-glob
# matching is literal, and an unscoped push grant is what let "git push origin HEAD:main"
# through on 2026-09-06. The bare "git push" form is kept for a follow-up push once the
# branch has an upstream. PUSH_GUARD_HOOK is the layer that actually enforces this; these
# rules stop the attempt earlier and say why.
_PR_PUSH_ALLOWED = ["Bash(git push)"] + [f"Bash(git push{flag} origin {prefix}*)" for prefix in PR_BRANCH_PREFIXES for flag in ("", " -u")]
# The Modern UI in frontend/ is a React app whose built files (apps/predbat/predbat_ui*) are committed, and
# the Frontend build workflow fails any PR whose bundle does not match its source - so without these a PR or
# cleanup run could not fix a Modern UI bug at all (#6679). They are the commands frontend/README.md asks of a
# contributor, run from frontend/: install from the lockfile, test, lint (not a CI check), build. Not "npm *": no npm install
# (it rewrites the lockfile), no publish, exec or npx, and no dev server. This narrows the subcommands, not the reach:
# the trailing " *" also admits npm config flags, and package.json scripts run arbitrary code anyway, which is no
# wider than the Bash(python3 *) grant every flow already has.
_FRONTEND_BUILD_ALLOWED = [f"Bash(npm {command}{suffix})" for command in ("ci", "test", "run lint", "run build") for suffix in ("", " *")]
_ALLOWED_TOOLS_PR_EXTRA = [
    "Bash(git add*)",
    "Bash(git commit*)",
    *_PR_PUSH_ALLOWED,
    "Bash(gh pr create*)",
    "Bash(./run_pre_commit*)",
    "Bash(./run_pre_commit)",
    *_FRONTEND_BUILD_ALLOWED,
]
ALLOWED_TOOLS_PR = ",".join(_ALLOWED_TOOLS_BASE + _ALLOWED_TOOLS_PR_EXTRA)
# Deny wins over allow, so these carve the publishing commands back out of
# the broad "Bash(gh *)" / "Bash(git ...)" entries above.
_DISALLOWED_TOOLS_BASE = [
    "Bash(git push*)",
    "Bash(git commit*)",
    "Bash(git remote add*)",
    "Bash(git remote set-url*)",
    "Bash(gh pr create*)",
    "Bash(gh pr merge*)",
    "Bash(gh pr close*)",
    "Bash(gh repo*)",
    "Bash(gh release*)",
    "Bash(gh workflow*)",
    "Bash(gh auth*)",
    "Bash(gh secret*)",
    "Bash(gh api*)",
    # Shared memory is add-and-amend only for the bot. Soft deletes are recoverable by an admin,
    # but a prompt-injected run could still blank out what maintainers rely on. Removing a link is
    # the same kind of loss, so both kinds are denied too (unrelate_memories between memories,
    # unlink_memory between a memory and a thread); claiming and releasing a claim stay allowed (the
    # bot claims a ticket while it works and releases it when done), and forcing someone else's
    # claim is ruled out by CLAUDE.md, since an argument cannot be denied here.
    f"mcp__{MEMORY_SERVER}__delete",
    f"mcp__{MEMORY_SERVER}__prune",
    f"mcp__{MEMORY_SERVER}__unrelate_memories",
    f"mcp__{MEMORY_SERVER}__unlink_memory",
]
DISALLOWED_TOOLS = ",".join(_DISALLOWED_TOOLS_BASE)
# The PR flow needs to push its branch and open the PR - carve those three back out of
# the base denial list. Everything else (merge, close, repo/release/workflow/auth/secret/
# api admin) stays denied. MCP is no longer denied wholesale: the allowlist names
# mcp__gitnexus__* specifically, so every other server's tools are denied by omission under
# dontAsk, and --strict-mcp-config stops them being loaded in the first place.
_PR_REMOVED_DENIALS = {"Bash(git push*)", "Bash(git commit*)", "Bash(gh pr create*)"}
# Even though the PR flow can push, force-push variants stay denied - defense in depth
# against a prompt-injected instruction attempting to rewrite history. Prefix-glob
# matching can't parse flags, so this is a heuristic, not a guarantee.
#
# The "-f" entry needs a space on both sides of the flag, not "git push*-f*" - that
# unanchored form matches "-f" as a substring anywhere in the command, including
# inside a perfectly ordinary branch name. "git push -u origin
# fix/power-flow-car-outside-ct-clamp-4788" contains "-flow", which the old pattern
# read as a force-push flag and denied outright (issue #4788: the branch never made
# it past a manual push). Anchoring "-f" to its own token still catches "git push -f
# ...", "git push ... -f" and "--force"/"--force-with-lease", without also catching
# "-flow", "-fix", "-format" or any other word that merely contains "-f".
_PR_FORCE_PUSH_DENIALS = ["Bash(git push* --force*)", "Bash(git push* -f)", "Bash(git push* -f *)"]
# --no-verify skips the pre-push hook, so it has to be denied wherever pushing is granted
# or the guard is one flag away from being off. The rest name main directly: belt and
# braces with the hook, and they fail the run with a legible reason rather than a hook
# rejection buried in git output. "*" matches the empty string, so each covers the form
# with and without trailing arguments.
_PUSH_TO_MAIN_DENIALS = [
    "Bash(git push* --no-verify*)",
    "Bash(git push* origin main*)",
    "Bash(git push*:main)",
    "Bash(git push*:main *)",
    "Bash(git push*refs/heads/main*)",
]
DISALLOWED_TOOLS_PR = ",".join([item for item in _DISALLOWED_TOOLS_BASE if item not in _PR_REMOVED_DENIALS] + _PR_FORCE_PUSH_DENIALS + _PUSH_TO_MAIN_DENIALS)
# The review and cleanup flows do NOT inherit the broad "Bash(gh *)" grant: with it
# present, carving a scoped exception out of the gh api denial below would do nothing,
# since "Bash(gh *)" already allows every gh api call once that denial is lifted, and
# a narrower allow gets no precedence over a broader one - only "deny wins over allow"
# is a real rule here. Instead, list the specific gh subcommands actually needed, so
# there is no catch-all for the scoped gh api grant to hide behind.
_ALLOWED_GH_PR_READ = [
    "Bash(gh pr view*)",
    "Bash(gh pr diff*)",
    "Bash(gh pr list*)",
    "Bash(gh pr comment*)",
    # Enough to correct a PR body or answer a thread. Deliberately not "gh issue edit": the
    # daemon owns the BOT_* labels, and a flow relabelling itself would race its own driver.
    "Bash(gh pr edit*)",
    "Bash(gh issue comment*)",
    "Bash(gh issue view*)",
    "Bash(gh issue list*)",
    "Bash(gh search*)",
]
# /pr-review posts findings as a PR review, which needs gh api against the PR-reviews
# endpoint - scoped to this repo only. No write/push/commit access, and
# deliberately no "gh pr review*" either: that would also allow --approve/
# --request-changes, a governance action beyond "post a comment."
_REVIEW_REMOVED_DENIALS = {"Bash(gh api*)"}
# Prefix-glob matching is literal, so a single "Bash(gh api repos/O/R/*)" rule only fires
# when the endpoint is the very next token, bare. Two forms the agent reaches for miss it
# and are denied outright under dontAsk: a quoted endpoint, and a method flag ahead of the
# endpoint - which is the canonical way to write a POST, and therefore exactly the form the
# comment-posting step picks. That is what silently reduced PR #4758's review to printed
# findings, while #4759's POST happened to be endpoint-first and went through. Enumerate the
# realistic (method flag, quoting) combinations instead. Only POST and PATCH are listed -
# the flow creates and edits comments, it never needs DELETE or PUT - and every variant stays
# pinned to this repo, so the extra forms widen the accepted spelling, not the reach.
# GH_API_ENDPOINT_FIRST_PROMPT below steers the agent onto the bare form, making this list a
# safety net for the spellings we did not think of rather than the primary mechanism.
_GH_API_METHOD_FLAGS = ["", "--method POST ", "--method PATCH ", "-X POST ", "-X PATCH "]
_GH_API_ENDPOINT_QUOTES = ["", '"', "'"]
_REVIEW_EXTRA_ALLOWED = [f"Bash(gh api {flag}{quote}repos/{REPO}/*)" for flag in _GH_API_METHOD_FLAGS for quote in _GH_API_ENDPOINT_QUOTES]
ALLOWED_TOOLS_REVIEW = ",".join(_ALLOWED_GH_PR_READ + _ALLOWED_TOOLS_NON_GH + _REVIEW_EXTRA_ALLOWED)
DISALLOWED_TOOLS_REVIEW = ",".join(item for item in _DISALLOWED_TOOLS_BASE if item not in _REVIEW_REMOVED_DENIALS)
# BOT_CLEANUP needs the review flow's read access and scoped gh api grant, plus
# committing/pushing/pre-commit and checking out the PR's own branch (the review flow
# never needs a local checkout, and never gh pr checks/run view - it doesn't touch CI).
# Deliberately not the full _ALLOWED_TOOLS_PR_EXTRA: no "gh pr create*" - cleanup
# pushes to the existing PR's branch, it never opens a new one. The merge grant below
# is what lets it sync a stale PR branch with main and resolve conflicts, per
# pr-cleanup/SKILL.md step 2 - no other flow checks out an existing branch that can
# be behind, so it's cleanup-only.
_CLEANUP_EXTRA_GH = ["Bash(gh pr checkout*)", "Bash(gh pr checks*)", "Bash(gh run view*)", "Bash(gh run list*)"]
# Enumerated spellings rather than a bare "git merge*" - unscoped, that would let the
# agent merge any ref, not just origin/main, contradicting pr-cleanup/SKILL.md's own
# guardrail ("Only ever merge origin/main into the branch, never any other ref"). One
# entry has to cover a flag ahead of the ref too: "git merge --no-edit origin/main"
# (SKILL.md's own example command, chosen to avoid hanging on an interactive editor
# prompt for the merge commit message) - prefix-glob matching is literal, so a bare
# "git merge origin/main*" rule would not match it, the same footgun already
# documented against _PR_FORCE_PUSH_DENIALS and the gh api endpoint-first form above.
_CLEANUP_EXTRA_MERGE = [
    "Bash(git merge origin/main*)",
    "Bash(git merge --no-edit origin/main*)",
    "Bash(git merge --abort)",
]
# Only the bare "git push" - the one form pr-cleanup/SKILL.md uses. Cleanup works on a
# branch `gh pr checkout` has already given an upstream, so it never needs to name a remote
# or a ref, and naming one is how the 2026-09-06 push to main was spelled. A PR whose head
# is a fork cannot be pushed to with this credential at all; fetch_bot_cleanup_prs() now
# filters those out rather than leaving the run to improvise a target.
_CLEANUP_EXTRA_WRITE = [
    "Bash(git add*)",
    "Bash(git commit*)",
    "Bash(git push)",
    "Bash(./run_pre_commit*)",
    "Bash(./run_pre_commit)",
    *_FRONTEND_BUILD_ALLOWED,
]
ALLOWED_TOOLS_CLEANUP = ",".join(_ALLOWED_GH_PR_READ + _CLEANUP_EXTRA_GH + _ALLOWED_TOOLS_NON_GH + _CLEANUP_EXTRA_MERGE + _CLEANUP_EXTRA_WRITE + _REVIEW_EXTRA_ALLOWED)
_CLEANUP_REMOVED_DENIALS = {"Bash(git push*)", "Bash(git commit*)"} | _REVIEW_REMOVED_DENIALS
DISALLOWED_TOOLS_CLEANUP = ",".join([item for item in _DISALLOWED_TOOLS_BASE if item not in _CLEANUP_REMOVED_DENIALS] + _PR_FORCE_PUSH_DENIALS + _PUSH_TO_MAIN_DENIALS)
# The other half of the #4758 fix. /code-review is a built-in skill, so the command form it
# has to use cannot be pinned in a SKILL.md we own - it goes in as an appended system prompt
# on the two flows holding the scoped gh api grant. Belt and braces with _REVIEW_EXTRA_ALLOWED
# above: the allowlist covers the spellings we enumerated, this keeps the agent on the one
# spelling that is certain to be covered, and asks it to say so loudly when a call is denied
# anyway - #4758 quietly degraded to printing the comments it could not post, which reads like
# a finished review in the log. It also moves comment bodies into a scratch file: PR #5229's
# POSTs were endpoint-first and still denied, because a double-quoted body holding backticks is
# command substitution to the shell, and the permission check denies the substituted commands
# that no rule allows. It also closes /code-review's own escape hatch: with its preferred
# mcp__github_inline_comment tool missing (never loaded, see --strict-mcp-config), the skill
# says "fall back to gh api ... or print the findings instead", and PR #5283's run (2026-09-28)
# took the print branch without trying gh api at all - nothing was denied, so the denial rule
# alone never fired. Also carries the bot-disclosure requirement for these two flows:
# /code-review's own instructions live in a skill we don't own, so this prompt is the only
# lever available for it; /pr-cleanup's SKILL.md already asks for disclosure directly, and
# this is the belt-and-braces backup for it, same reasoning as the endpoint-first steer.
# Correction, found on PR #5304 (2026-09-29): none of the above ever reached /code-review.
# It reviews in a forked subagent, and --append-system-prompt only reaches the main session
# (checked with a codeword: the main session saw it, the fork did not) - no review comment
# ever carried the disclosure line. The review flow now runs /pr-review, which does the
# review itself in the main session and posts from there, where this prompt does apply.
# The daily journal flush. This is the only flow that can edit a file AND push, so its edit
# scope is the narrowest of any: the journal itself, the cspell dictionary (a new vendor term
# in an entry fails the pre-commit hook without it), and the queue it consumes. It gets no
# broad "Bash(gh *)" - same reasoning as the review and cleanup flows - and its push grant
# names the bot branch prefix, so it cannot push to main even though main is where the file
# lives. A human merging the PR is the review gate on journal content, and the journal being
# wrong is worse than it being stale: an entry asserting a fixed credential leak would have a
# later triage run tell a reporter to rotate keys that never leaked.
# No "gh pr create" here any more: open_journal_pr() does it, so the flow that can push
# no longer also opens pull requests, and the body no longer depends on what fits on a
# command line.
_ALLOWED_TOOLS_JOURNAL_EXTRA = [
    "Bash(git add*)",
    "Bash(git commit*)",
    f"Bash(git push origin {JOURNAL_BRANCH_PREFIX}*)",
    f"Bash(git push -u origin {JOURNAL_BRANCH_PREFIX}*)",
    "Bash(./run_pre_commit*)",
    "Bash(./run_pre_commit)",
]
# Write goes too: this is the one flow whose edit scope is deliberately a few exact files
# rather than the clone, precisely because it is also the one that can push. A bare Write
# would let it author anything in the clone and then commit it, which is the whole thing
# the narrow scope exists to prevent. It does not need redirection anyway - the PR body
# below is written with the Edit tool.
_JOURNAL_DROPPED_EDITS = {"Write", f"Edit({EDIT_SCOPE})", f"Edit({SCRATCH_SCOPE})", f"Edit({QUEUE_SCOPE})"}
ALLOWED_TOOLS_JOURNAL = ",".join([rule for rule in _ALLOWED_TOOLS_NON_GH if rule not in _JOURNAL_DROPPED_EDITS] + [f"Edit({JOURNAL_SCOPE})", f"Edit({DICTIONARY_SCOPE})", f"Edit({JOURNAL_BODY_SCOPE})"] + _ALLOWED_TOOLS_JOURNAL_EXTRA)
# gh pr merge/close stay denied from the base list - the bot never merges its own journal PR.
# "Bash(gh pr create*)" deliberately stays denied: open_journal_pr() does that job now, so
# the flow needs no grant for it, and the denial is what stops a future broad gh allow rule
# quietly handing it back.
_JOURNAL_REMOVED_DENIALS = {"Bash(git push*)", "Bash(git commit*)"}
DISALLOWED_TOOLS_JOURNAL = ",".join([rule for rule in _DISALLOWED_TOOLS_BASE if rule not in _JOURNAL_REMOVED_DENIALS] + _PR_FORCE_PUSH_DENIALS + _PUSH_TO_MAIN_DENIALS)

# Appended to every flow's system prompt. Until this existed no skill asked for a journal
# finding at all, so upkeep was self-motivated and happened in maybe one run in ten - and
# a SKILL.md cannot carry it for every flow at once. It reaches the review flow too, now
# that /pr-review reviews in the main session rather than in a forked /code-review.
JOURNAL_CAPTURE_PROMPT = (
    "Before you finish, consider whether this investigation turned up something a future triage run would have wanted to know "
    "- a config item that explains a whole class of report, an API or firmware quirk, a symptom that maps to a module, a trap "
    "that wasted your time, or an existing debug-journal entry you found to be out of date. "
    "Keep it to what would save time on a different issue - not the story of this ticket (what you tried, the fix, the alternatives), which belongs in the issue or PR. "
    "Write it as the symptom (the log line or what the reporter sees), the fact or mechanism behind it, and the function or config item to start from. "
    "No file paths or line numbers: they drift as the code moves, and the journal's area headings already name the module. "
    f"If so, write it as a single markdown file in {QUEUE_DIR} named <issue-or-pr-number>-<short-slug>.md. "
    "Record only what you actually verified, and say how you verified it (read the symbol, ran the test, replayed the debug "
    "file, probed the live API) - separate that from anything you merely suspect, and name the issue or PR number so the next "
    "reader can check the original. A daily job folds these into the journal after re-checking each one against main. "
    "If this run learned nothing that generalises beyond the ticket in front of you, write nothing at all - that is the "
    "normal outcome, and an empty queue is much better than one full of restatements of what the journal already says."
)

# The disclosure lines that open everything a flow posts. A review-thread reply uses the reply
# marker: resolve_addressed_threads() only resolves a thread whose newest comment is a reply the
# bot posted, and it recognises the bot by these lines, so the prompt below names both.
BOT_COMMENT_MARKER = "_Automated comment from the triage bot._"
BOT_REPLY_MARKER = "_Automated reply from the triage bot._"

GH_API_ENDPOINT_FIRST_PROMPT = (
    "The `mcp__github_inline_comment__create_inline_comment` tool is never available in this session, so post every PR comment "
    "with `gh api` - that is the required path, not one option among several. Printing the findings instead of posting them is "
    "not an acceptable substitute, even where a skill's instructions offer it as a fallback; it is permitted only after a `gh api` "
    "call has actually been denied. "
    "Permission rules in this session match a literal command prefix, so `gh api` calls are only permitted when the current allowlist covers the exact spelling you use. "
    "Prefer the endpoint-first, unquoted form (endpoint immediately after `gh api`) and put flags after the endpoint - for example "
    f"`gh api repos/{REPO}/pulls/123/comments --method POST -f path=apps/predbat/example.py -F body=@{SCRATCH_DIR}/comment-1.md`. "
    'Other spellings (e.g. `gh api --method POST repos/...`, `gh api -X POST repos/...`, `gh api -H ... repos/...` or `gh api "repos/..."`) may be denied in restricted sessions even when the same request is allowed in endpoint-first form. '
    f"Never put a comment body on the command line: write it to a file in {SCRATCH_DIR} with the Write tool first and pass it as `-F body=@<file>`. "
    "An inline body in double quotes turns any backticks or `$(...)` in it into command substitution, which the permission check "
    "sees as extra commands and denies - that is what blocked every comment in PR #5229's review. "
    "Keep each call to a single command: piping into head/tail/grep is fine, but redirecting output anywhere outside "
    f"{SCRATCH_DIR} or the repository clone - /tmp included - is denied as well. "
    "If a call is denied regardless, state that plainly in your final message and name the command; do not quietly fall back "
    "to printing the comments you would have posted. "
    "Every comment or reply you post in this session - an inline review comment, a review-thread reply - must open with a "
    f"short line disclosing it is automated - '{BOT_COMMENT_MARKER}' for a comment or review, and '{BOT_REPLY_MARKER}' for a "
    "review-thread reply - so a maintainer can tell bot-authored feedback apart from a human reviewer's, without needing to check the author field."
)


def load_state():
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text())
    except json.JSONDecodeError:
        return {"last_processed": 0}
    return {"last_processed": 0}


def save_state(state):
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = STATE_FILE.with_suffix(STATE_FILE.suffix + ".tmp")
    tmp_path.write_text(json.dumps(state))
    tmp_path.replace(STATE_FILE)


def issue_url(issue_number):
    """Return the GitHub URL for an issue, for easy opening from the daemon's log."""
    return f"https://github.com/{REPO}/issues/{issue_number}"


def pr_url(pr_number):
    """Return the GitHub URL for a PR, for easy opening from the daemon's log."""
    return f"https://github.com/{REPO}/pull/{pr_number}"


def fetch_new_issues(since_number):
    result = subprocess.run(
        ["gh", "issue", "list", "--repo", REPO, "--state", "open", "--json", "number,createdAt,title", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    issues = json.loads(result.stdout)
    new = [i for i in issues if i["number"] > since_number]
    return sorted(new, key=lambda i: i["number"])


def fetch_bot_pr_issues():
    """Return open issues currently labelled BOT_PR, each with its full label list."""
    result = subprocess.run(
        ["gh", "issue", "list", "--repo", REPO, "--state", "open", "--label", "BOT_PR", "--json", "number,labels,title", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


TRIAGE_DISCLOSURE_MARKER = "automated first-pass triage"


def has_disclosure(body, markers):
    """Return True if a comment body carries any of the given disclosure markers, ignoring case.

    The skills word their own opening line, so the case varies: 46 of 62 sampled triage comments
    open "Automated first-pass triage". A case-sensitive match missed them, and an issue whose
    BOT_TRIAGED label a maintainer swapped for BOT_PR or BOT_REVIEW was triaged all over again
    (#5964, #5741). The markers are lower case, so only the body needs folding.
    """
    folded = (body or "").casefold()
    return any(marker in folded for marker in markers)


def is_already_triaged(labels):
    """Return True if BOT_TRIAGED is present in a gh --json labels list."""
    return any(label["name"] == "BOT_TRIAGED" for label in labels)


def find_triage_comment(issue_number):
    """Return True if the issue already carries a bot triage comment (pre-BOT_TRIAGED-label issues)."""
    result = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "--repo", REPO, "--json", "comments"],
        capture_output=True,
        text=True,
        check=True,
    )
    comments = json.loads(result.stdout).get("comments", [])
    return any(has_disclosure(comment.get("body"), (TRIAGE_DISCLOSURE_MARKER,)) for comment in comments)


def backfill_triaged_label(issue_number):
    """Apply BOT_TRIAGED to an issue found to already have a bot triage comment."""
    subprocess.run(["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--add-label", "BOT_TRIAGED"], check=True)


def ensure_triaged(issue_number, labels):
    """Return True if the issue is (now) marked BOT_TRIAGED; False if /issue-triage still needs to run.

    Checks the label first, then falls back to scanning comments for issues triaged
    before BOT_TRIAGED existed, backfilling the label onto them when found.
    """
    if is_already_triaged(labels):
        return True
    if find_triage_comment(issue_number):
        backfill_triaged_label(issue_number)
        return True
    return False


def build_duplicate_search_query(issue_number):
    """Build the gh pr list --search query used to detect an existing PR for an issue.

    Matches the exact "Fixes #N" phrase the issue-pr skill always includes in its PR
    body, rather than a bare issue number, which could match an unrelated PR.
    """
    return f'"Fixes #{issue_number}" in:body'


def find_pr_number_for_issue(issue_number):
    """Return the number of the PR referencing this issue (matching the exact
    "Fixes #N" phrase /issue-pr always includes), or None if none exists yet.
    """
    query = build_duplicate_search_query(issue_number)
    result = subprocess.run(
        ["gh", "pr", "list", "--repo", REPO, "--search", query, "--state", "all", "--json", "number", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    prs = json.loads(result.stdout)
    return prs[0]["number"] if prs else None


def has_existing_pr(issue_number):
    """Return True if a PR already references this issue, in any state."""
    return find_pr_number_for_issue(issue_number) is not None


def is_actionable(issue_number):
    """Return True if the issue is open and classified bug or enhancement - the only
    classifications /issue-pr should attempt to implement. Guards against an inline
    /issue-triage call classifying the ticket as a duplicate (and closing it), a
    question, or a configuration issue, which create_pr() must never run against.
    """
    result = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "--repo", REPO, "--json", "state,labels"],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(result.stdout)
    if data["state"] != "OPEN":
        return False
    label_names = {label["name"] for label in data["labels"]}
    return bool(label_names & {"bug", "enhancement"})


def flag_pr_for_review(pr_number, cleanup=False, opened_by_bot=False):
    """Add BOT_REVIEW to a PR, so the next poll cycle runs /pr-review against it - and
    with cleanup, BOT_CLEANUP too, so /pr-cleanup then acts on what the review found.
    Both go in one edit: a cycle that saw BOT_CLEANUP alone would run the cleanup before
    the review existed. Idempotent - adding a label the PR already carries is a no-op.

    opened_by_bot adds BOT_PR_OPENED to the PR as well (not just the issue), so PRs the
    BOT_PR flow opened can be listed by label - their author is always the bot's credential.
    """
    labels = ["--add-label", "BOT_REVIEW"] + (["--add-label", "BOT_CLEANUP"] if cleanup else []) + (["--add-label", "BOT_PR_OPENED"] if opened_by_bot else [])
    subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO] + labels, check=True)


def mark_pr_opened(issue_number, cleanup=False, opened_by_bot=False):
    """Swap BOT_PR for BOT_PR_OPENED once the draft PR has been confirmed open, and
    flag the PR itself with BOT_REVIEW so a code review runs against it automatically -
    /issue-pr's own quality gate (step 4 of its SKILL.md) is pre-commit and a targeted
    test, not an LLM review of the diff.

    cleanup also queues BOT_CLEANUP. Only process_bot_pr_issue() passes it, and only for a
    PR its own create_pr() just opened: a PR found already open on entry may be someone's
    own branch, and BOT_CLEANUP is the label that commits and pushes to it.

    opened_by_bot, passed under the same condition, labels the PR as the bot's and assigns
    it to whoever added BOT_PR (assign_bot_pr_requester()).
    """
    subprocess.run(
        ["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--remove-label", "BOT_PR", "--add-label", "BOT_PR_OPENED"],
        check=True,
    )
    pr_number = find_pr_number_for_issue(issue_number)
    if pr_number is not None:
        flag_pr_for_review(pr_number, cleanup=cleanup, opened_by_bot=opened_by_bot)
        if opened_by_bot:
            assign_bot_pr_requester(pr_number, issue_number)


def find_bot_pr_requester(issue_number):
    """Return the login of whoever last added BOT_PR to the issue, or None if it can't be found.

    The PR is always authored by the bot's credential, so the issue's label event is the only
    record of who asked for it. Read after mark_pr_opened() has swapped BOT_PR off: the
    labeled event stays in the issue's history either way. Events come oldest first and
    --paginate walks the pages in order, so the last line is the latest request.
    """
    result = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{REPO}/issues/{issue_number}/events", "--jq", '.[] | select(.event == "labeled" and .label.name == "BOT_PR" and .actor != null) | .actor.login'],
        capture_output=True,
        text=True,
        check=False,
        timeout=GH_LINK_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        # Said why, so a failed lookup (auth expiry, rate limit) is not mistaken for an issue nobody asked on
        print(f"[pr] issue #{issue_number}: BOT_PR requester lookup failed: {(result.stderr or '').strip() or 'exit ' + str(result.returncode)}", flush=True)
        return None
    logins = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    return logins[-1] if logins else None


def assign_bot_pr_requester(pr_number, issue_number):
    """Assign a PR the BOT_PR flow just opened to whoever added BOT_PR to its issue.

    The PR's author is always the bot's credential, so this is what makes it show up under
    the requester's assigned PRs. Best effort: the PR is already open and labelled, so any
    failure - no requester found, an unassignable login, gh erroring or hanging - is logged
    and must not fail the flow.
    """
    try:
        requester = find_bot_pr_requester(issue_number)
        if requester is None:
            print(f"[pr] PR #{pr_number}: no BOT_PR requester found on issue #{issue_number}, not assigning", flush=True)
            return
        assign = subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--add-assignee", requester], capture_output=True, text=True, check=False, timeout=GH_LINK_TIMEOUT_SECONDS)
        if assign.returncode != 0:
            print(f"[pr] PR #{pr_number}: could not assign requester {requester}: {(assign.stderr or '').strip()}", flush=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[pr] PR #{pr_number}: assigning the BOT_PR requester failed: {exc}", flush=True)


class FlowFailed(subprocess.CalledProcessError):
    """A claude run that exited non-zero, carrying the log its output went to.

    A CalledProcessError on its own says only that something exited non-zero. Keeping the log
    path lets failure_cause() look inside the run for why, and lets the comment name the file
    a maintainer on the bot's host should open.
    """

    def __init__(self, returncode, cmd, log_path):
        """Record the log the failed run wrote to alongside the usual exit status and command."""
        super().__init__(returncode, cmd)
        self.log_path = log_path


# What a failed claude run says in its own log, most specific first. Matched only against the
# end of the last run's output (see failure_log_cause), because the agent quotes the issue it is
# reading and an issue about "Reached max turns" must not classify its own triage. These are the
# strings Claude Code prints at the point it gives up; an unrecognised failure falls back to the
# exit status, so a wrong or stale entry costs a less specific comment, not a wrong label.
FAILURE_LOG_SIGNATURES = (
    (re.compile(r"Reached max turns", re.IGNORECASE), "Claude ran out of turns before finishing (--max-turns)"),
    (re.compile(r"Exceeded USD budget|budget .{0,40}exceeded", re.IGNORECASE), "Claude hit the spend limit set for this run (--max-budget-usd)"),
    (re.compile(r"credit balance is too low|usage limit reached|usage limit exceeded", re.IGNORECASE), "The bot's Claude account is out of credit or at its usage limit"),
    (re.compile(r"Invalid API key|authentication_error|OAuth token has expired|API Error: 401|Please run /login", re.IGNORECASE), "Claude could not authenticate - the bot's login has expired or been revoked"),
    (re.compile(r"API Error: 429|rate_limit_error", re.IGNORECASE), "Claude was rate limited by the API"),
    (re.compile(r"API Error: 529|overloaded_error", re.IGNORECASE), "The Claude API reported it was overloaded"),
    (re.compile(r"ECONNRESET|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|Connection error|fetch failed", re.IGNORECASE), "Claude lost its network connection to the API"),
)
FAILURE_LOG_SECTION_CHARS = 4000
FAILURE_LOG_READ_BYTES = 262144
FAILURE_RUN_START = re.compile(r"^==== .* started .* ====$", re.MULTILINE)


def failure_log_cause(log_path):
    """Name why the last run in a flow's log gave up, or "" if the log says nothing recognisable.

    The log is appended to across retries, so only the text after the final "started" marker
    belongs to this failure, and only its last few thousand characters are searched.
    """
    try:
        with open(log_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - FAILURE_LOG_READ_BYTES))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    starts = list(FAILURE_RUN_START.finditer(text))
    if starts:
        text = text[starts[-1].end() :]
    text = text[-FAILURE_LOG_SECTION_CHARS:]
    for pattern, reason in FAILURE_LOG_SIGNATURES:
        if pattern.search(text):
            return reason
    return ""


def failure_cause(exc):
    """Say in a sentence what failed, from the exit status, the command and the run's log.

    Commands are named by their leading words only: the arguments of a `gh ... --body` call can
    be a whole comment, and these sentences are posted publicly.
    """
    status = exc.returncode
    command = exc.cmd if isinstance(exc.cmd, (list, tuple)) else str(exc.cmd).split()
    program = Path(str(command[0])).name if command else "a command"
    if status < 0:
        try:
            name = signal.Signals(-status).name
        except ValueError:
            name = f"signal {-status}"
        return f"`{program}` was killed by {name}, which usually means the bot's host ran out of memory or the process was stopped by hand"
    if program in ("gh", "git"):
        words = [str(word) for word in command[1:] if not str(word).startswith("-")][:2]
        return f"`{' '.join([program] + words)}` exited with status {status}"
    cause = failure_log_cause(exc.log_path) if isinstance(exc, FlowFailed) else ""
    if cause:
        return f"{cause} (exit status {status})"
    return f"The Claude run exited with status {status} and its log shows no recognised cause"


def git_blob_id(data):
    """Return the id git gives a file with these bytes, so it can be compared with a commit's tree."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


# Read once at import: the code this process is running, whatever the file on disk says later.
LOADED_DAEMON_BLOB = git_blob_id(Path(__file__).read_bytes())
# The newest blob each "restart by hand" reminder has been printed for, so an idle daemon says
# it once per change rather than every five minutes.
_UPDATE_REMINDED = {}


def blob_on_main(relpath):
    """Return the blob id of `relpath` on origin/main in the clone, or "" when it cannot be read."""
    result = subprocess.run(["git", "-C", str(CLONE_DIR), "rev-parse", f"origin/main:{relpath}"], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def remind_once(key, blob, message):
    """Print `message` the first time `blob` is seen for `key`, and stay quiet after that."""
    if _UPDATE_REMINDED.get(key) != blob:
        _UPDATE_REMINDED[key] = blob
        print(message, flush=True)


def runs_from_clone():
    """True when this process was loaded from the bot's clone, the only copy sync_repo() keeps current.

    A daemon started from anywhere else (a dev checkout, say) would come back on the same old
    file after a restart, and find main still different - a restart every poll, forever.
    """
    try:
        return Path(__file__).resolve() == (CLONE_DIR / DAEMON_RELPATH).resolve()
    except OSError:
        return False


class RestartRequested(BaseException):
    """Raised by sync_repo() when it has just brought in a new triage_daemon.py, for main() to exit on.

    A BaseException, like SystemExit: it must reach main() through every flow's error handling,
    and nothing between them should mistake it for a failed flow.
    """


def may_restart():
    """True when exiting would get the daemon restarted on new code: under the supervisor, from the clone."""
    return os.environ.get(SUPERVISED_ENV) == "1" and runs_from_clone()


def remind_daemon_update(blob):
    """Say once per change that a newer daemon is waiting and this one cannot restart itself onto it."""
    where = "" if runs_from_clone() else f" (this one runs from {Path(__file__).resolve()}, not {CLONE_DIR})"
    remind_once("daemon", blob, f"[triage] main has a new {DAEMON_RELPATH} - restart the daemon to run it, or run it from the clone under {SUPERVISOR_RELPATH} to restart automatically{where}")


def raise_if_daemon_changed():
    """Raise RestartRequested when the clone's triage_daemon.py is no longer the code this process runs.

    Called by sync_repo() once the clone is on main, before any flow starts. Skills, CLAUDE.md and
    the test scripts are read fresh by every `claude -p` run, so they take effect at the very next
    flow; only this file's code lives on in the process. Restarting here, rather than letting the
    flow run, keeps a skill and the daemon code that reads its output from ever running out of step
    when one PR changes both. Not restartable (see may_restart()): remind once instead.
    """
    try:
        blob = git_blob_id((CLONE_DIR / DAEMON_RELPATH).read_bytes())
    except OSError:
        return
    if blob == LOADED_DAEMON_BLOB:
        return
    if not may_restart():
        remind_daemon_update(blob)
        return
    if not daemon_starts(blob):
        return
    raise RestartRequested(blob)


# Blob ids of daemon files that failed daemon_starts(), so a broken main is tried once, not every sync.
_BROKEN_DAEMON_BLOBS = set()


def daemon_starts(blob):
    """True when the clone's new triage_daemon.py gets as far as parsing its arguments.

    Runs it with --help, which imports the module and builds the parser, then exits 0. A file
    that cannot even do that - two PRs that merged cleanly but combine into a SyntaxError, say -
    would crash on every relaunch. Restarting onto it would swap last good code for a bot that
    is down, so the restart is skipped and this process carries on. The next sync after main
    changes again tries the new file. The supervisor's own re-sync after a crash covers what
    this cannot: code that imports but fails once running.
    """
    if blob in _BROKEN_DAEMON_BLOBS:
        return False
    try:
        result = subprocess.run([sys.executable, str(CLONE_DIR / DAEMON_RELPATH), "--help"], capture_output=True, text=True, check=False, timeout=60)
        ok = result.returncode == 0
        detail = (result.stderr.strip().splitlines() or [f"exit status {result.returncode}"])[-1]
    except (OSError, subprocess.TimeoutExpired) as exc:
        ok, detail = False, str(exc)
    if not ok:
        _BROKEN_DAEMON_BLOBS.add(blob)
        print(f"[triage] main has a new {DAEMON_RELPATH} ({blob[:8]}) that does not start ({detail}) - staying on the running code until main changes again", flush=True)
    return ok


def check_for_update():
    """End-of-cycle check for new daemon code on main, so an idle daemon updates too.

    Flows only sync when there is work, so a quiet day would otherwise never pick up a fix. Fetches
    main and, when tools/triage_daemon.py there differs from the code this process loaded, runs
    sync_repo() - which raises RestartRequested via raise_if_daemon_changed(). A daemon that cannot
    restart (see may_restart()) is only reminded, without resetting the clone every cycle. A failed
    fetch or sync is logged and retried next cycle: a stale daemon is better than none.

    Also reminds, once per change, when main has a triage_supervisor.py other than the running
    one: the supervisor cannot refresh itself.
    """
    fetch = subprocess.run(["git", "-C", str(CLONE_DIR), "fetch", "origin", "main"], capture_output=True, text=True, check=False)
    if fetch.returncode != 0:
        print(f"[triage] update check: could not fetch main ({fetch.stderr.strip()}) - trying again next cycle", flush=True)
        return
    supervisor_blob = os.environ.get(SUPERVISOR_BLOB_ENV, "")
    if os.environ.get(SUPERVISED_ENV) == "1" and supervisor_blob:
        main_supervisor = blob_on_main(SUPERVISOR_RELPATH)
        if main_supervisor and main_supervisor != supervisor_blob:
            remind_once("supervisor", main_supervisor, f"[triage] main has a new {SUPERVISOR_RELPATH} - restart the supervisor by hand to run it")
    main_daemon = blob_on_main(DAEMON_RELPATH)
    if not main_daemon or main_daemon == LOADED_DAEMON_BLOB:
        return
    if not may_restart():
        remind_daemon_update(main_daemon)
        return
    try:
        sync_repo()
    except subprocess.CalledProcessError as exc:
        print(f"[triage] update check: could not reset the clone to main ({exc}) - trying again next cycle", flush=True)


@functools.lru_cache(maxsize=1)
def daemon_version():
    """Short commit of the checkout the daemon is running from, so a line number can be read
    against the right file, or "" when it is not in a git checkout."""
    try:
        result = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False)
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def failure_origin(exc=None):
    """Return "file:line in function()" for where in this file a failure arose.

    With an exception, the innermost frame in this file: a subprocess.run(check=True) fails
    inside the subprocess module, but the line that matters is the call in the daemon. Without
    one - a run that exited 0 and left its work undone - the place that spotted the problem,
    which is the caller of the mark_*_failed() function that called failure_detail().
    """
    this_file = Path(__file__).resolve()
    if exc is not None and exc.__traceback__ is not None:
        frames = [frame for frame in traceback.extract_tb(exc.__traceback__) if Path(frame.filename).resolve() == this_file]
    else:
        frames = [frame for frame in traceback.extract_stack() if Path(frame.filename).resolve() == this_file]
        while frames and (frames[-1].name in ("failure_origin", "failure_detail") or frames[-1].name.startswith("mark_")):
            frames.pop()
    if not frames:
        return ""
    frame = frames[-1]
    version = daemon_version()
    return f"{this_file.name}:{frame.lineno} in {frame.name}(){f' (daemon {version})' if version else ''}"


def failure_detail(reason="", exc=None):
    """Build the part of a BOT_FAILED comment that says why, where and which log.

    `reason` is a specific explanation a caller already has; `exc` adds what the exception
    itself shows. Never includes log text - only a classification of it - because a log can
    hold a reporter's attachment, a token or the bot's paths.
    """
    causes = [text for text in (reason, failure_cause(exc) if exc is not None else "") if text]
    parts = []
    if causes:
        parts.append("**Reason:** " + "; ".join(text.rstrip(".") for text in causes) + ".")
    origin = failure_origin(exc)
    if origin:
        parts.append(f"**Failed at:** `{origin}`.")
    if isinstance(exc, FlowFailed):
        parts.append(f"**Log:** `{Path(exc.log_path).name}` in the bot's logs directory.")
    return (" " + " ".join(parts)) if parts else ""


def mark_triage_failed(issue_number, attempts, exc=None):
    """Note on an issue that triage never completed, label it, and let the queue move on.

    The watermark advances past the issue afterwards, so nothing re-triages it by itself.
    BOT_REVIEW is the documented way back in - that is the label the follow-up flow watches.
    Unlike the other markers there is no label to swap out: a new issue carries no trigger
    label, so BOT_FAILED is added rather than exchanged. That makes saying "remove BOT_FAILED
    first" load-bearing - remove_review_label() clears only BOT_REVIEW on success, and nothing
    in this file ever removes BOT_FAILED, so it would otherwise outlive the failure it records.
    """
    subprocess.run(
        [
            "gh",
            "issue",
            "comment",
            str(issue_number),
            "--repo",
            REPO,
            "--body",
            f"Automated triage did not complete for this issue after {attempts} attempts.{failure_detail(exc=exc)} "
            "It has been skipped so that it does not hold up triage of later issues. Remove `BOT_FAILED` and add `BOT_REVIEW` "
            "to have the bot look at it again - nothing removes `BOT_FAILED` on its own, so leaving it on would outlive a later successful run.",
        ],
        check=True,
    )
    subprocess.run(
        ["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--add-label", "BOT_FAILED"],
        check=True,
    )


# Shared-memory claims. /issue-pr claims the issue's memory and /pr-cleanup the PR's before
# working; when another member already holds the claim, the skill writes this file to the
# scratch directory and stops without changing anything, and the daemon reports the claim
# and swaps the trigger label for a *_CLAIMED one so the run isn't retried every poll.
# BOT_FORCE is a maintainer-applied label: it makes the next run take the claim over (the
# skill passes force), and the daemon removes it after that run so it forces only once.
# Issue text cannot add a label, which is why forcing hangs off one and not off anything a
# run reads.
FORCE_LABEL = "BOT_FORCE"
CLAIM_BLOCKED_FILENAME = "claim-blocked.json"


def has_force_label(labels):
    """Return True if a gh --json labels list carries BOT_FORCE."""
    return any(label["name"] == FORCE_LABEL for label in labels or [])


def remove_force_label(kind, number):
    """Remove BOT_FORCE from an issue or PR ("issue" or "pr") once a run has used it.

    Best effort: the run has already happened, so a failure here must not mark it failed.
    """
    subprocess.run(["gh", kind, "edit", str(number), "--repo", REPO, "--remove-label", FORCE_LABEL], check=False)


def read_claim_blocked():
    """Return the stop file a skill wrote when another member holds the claim, or None.

    A file that cannot be parsed still means the skill decided to stop, so it is reported
    as a claim by an unknown member rather than treated as a PR attempt or a failure.
    """
    path = SCRATCH_DIR / CLAIM_BLOCKED_FILENAME
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        return {"holder": "another member", "until": None, "description": ""}
    return data


def claim_blocked_note(blocked, retry_label):
    """The public comment explaining that the run did not start because the work is claimed."""
    holder = " ".join(str(blocked.get("holder") or "another member").split())[:100]
    until = blocked.get("until")
    when = f"until {until}" if until else "indefinitely"
    reason = " ".join(str(blocked.get("description") or "").split())[:200]
    note = f"Automated run not started: **{holder}** has claimed this work in the shared team memory {when}."
    if reason:
        note += f" Reason: {reason}."
    note += f" To take over, a maintainer can add `{FORCE_LABEL}` and re-add `{retry_label}`."
    return note


def mark_pr_claimed(issue_number, blocked):
    """Explain the claim on the issue and swap BOT_PR for BOT_PR_CLAIMED."""
    subprocess.run(["gh", "issue", "comment", str(issue_number), "--repo", REPO, "--body", claim_blocked_note(blocked, "BOT_PR")], check=True)
    subprocess.run(
        ["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--remove-label", "BOT_PR", "--add-label", "BOT_PR_CLAIMED"],
        check=True,
    )


def mark_pr_cleanup_claimed(pr_number, blocked):
    """Explain the claim on the PR and swap BOT_CLEANUP for BOT_CLEANUP_CLAIMED."""
    subprocess.run(["gh", "pr", "comment", str(pr_number), "--repo", REPO, "--body", claim_blocked_note(blocked, "BOT_CLEANUP")], check=True)
    subprocess.run(
        ["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_CLEANUP", "--add-label", "BOT_CLEANUP_CLAIMED"],
        check=True,
    )


def mark_pr_failed(issue_number):
    """Swap BOT_PR for BOT_PR_FAILED so a failed run isn't retried every poll cycle."""
    subprocess.run(
        ["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--remove-label", "BOT_PR", "--add-label", "BOT_PR_FAILED"],
        check=True,
    )


def mark_pr_not_actionable(issue_number):
    """Post a note explaining why no PR was attempted, then reuse mark_pr_failed for
    the label swap - the issue turned out closed, or not classified bug/enhancement.
    """
    subprocess.run(
        [
            "gh",
            "issue",
            "comment",
            str(issue_number),
            "--repo",
            REPO,
            "--body",
            "Automated PR creation skipped: `BOT_PR` was added but this issue isn't actionable for an automated implementation " "(closed, or not classified `bug`/`enhancement`). Remove `BOT_PR_FAILED` and re-add `BOT_PR` once the classification changes.",
        ],
        check=True,
    )
    mark_pr_failed(issue_number)


def install_push_guard():
    """Write the clone's pre-push hook, which refuses any update to main.

    Rewritten before every flow rather than once at setup. `.git/hooks` is not tracked, so
    `git clean -fd` never restores it and a hook removed by hand would stay removed - and
    this is the only layer that sees what a ref expression actually resolves to, so it must
    not be possible for it to be quietly missing.
    """
    hooks_dir = CLONE_DIR / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "pre-push"
    hook_path.write_text(PUSH_GUARD_HOOK)
    hook_path.chmod(0o755)


def read_memory_env(path=None):
    """Return {AGENT_MEMORY_URL, AGENT_MEMORY_TOKEN} from the memory credentials file, or None.

    Only the file is consulted - deliberately not os.environ - so the operator's own token can
    never stand in for the bot's. A missing file is the normal "no shared memory" case and is
    silent; a present-but-unusable one says why, since that is a setup mistake.
    """
    path = Path(path) if path else MEMORY_ENV_FILE
    if not path.exists():
        return None
    values = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if not sep or key.strip() not in MEMORY_ENV_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    url, token = values.get("AGENT_MEMORY_URL", ""), values.get("AGENT_MEMORY_TOKEN", "")
    if not url.startswith(("https://", "http://")) or not token.startswith("amm_"):
        print(f"[triage] {path} needs AGENT_MEMORY_URL=https://... and AGENT_MEMORY_TOKEN=amm_... - flows will run without shared memory", flush=True)
        return None
    if path.stat().st_mode & 0o077:
        print(f"[triage] warning: {path} holds a token and is readable by other users - chmod 600 it", flush=True)
    return {"AGENT_MEMORY_URL": url, "AGENT_MEMORY_TOKEN": token}


def write_mcp_config(memory_env_path=None):
    """Write the MCP config every flow is pinned to: gitnexus, plus shared memory when configured.

    Generated rather than checked in: the gitnexus executable is wherever this machine put it,
    and the memory token is a secret. Each server is optional; with neither, the file is
    absent, the flags unset, and the flows running exactly as they did before - degraded, not
    broken. The file holds the bot's memory token, so it is written owner-only.
    """
    servers = {}
    executable = shutil.which("gitnexus")
    if executable:
        servers["gitnexus"] = {"command": executable, "args": ["mcp"]}
    else:
        print("[triage] gitnexus not on PATH - flows will run without the MCP tools CLAUDE.md expects", flush=True)
    memory = read_memory_env(memory_env_path)
    if memory:
        servers[MEMORY_SERVER] = {"type": "http", "url": memory["AGENT_MEMORY_URL"], "headers": {"Authorization": f"Bearer {memory['AGENT_MEMORY_TOKEN']}"}}
        print(f"[triage] shared memory enabled ({memory['AGENT_MEMORY_URL']})", flush=True)
    if not servers:
        # Delete rather than merely decline to write: claude_mcp_args() keys off the file
        # existing, so a config left over from when a server was available would keep being
        # passed with --strict-mcp-config, pointing every flow at servers that are gone.
        MCP_CONFIG_FILE.unlink(missing_ok=True)
        return False
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    # Create owner-only from the start and replace atomically: never a moment where the token
    # sits in a world-readable file, nor a half-written config a flow could start against.
    tmp = MCP_CONFIG_FILE.with_name(MCP_CONFIG_FILE.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps({"mcpServers": servers}, indent=2))
    os.replace(tmp, MCP_CONFIG_FILE)
    return True


def claude_mcp_args():
    """Pin a claude invocation to the daemon's own servers (gitnexus, shared memory) and nothing else.

    --strict-mcp-config is the load-bearing half: without it the subprocess inherits every
    server in the operator's own configuration, which for a bot session is far too much.
    """
    if not MCP_CONFIG_FILE.exists():
        return []
    return ["--mcp-config", str(MCP_CONFIG_FILE), "--strict-mcp-config"]


def refresh_gitnexus_index():
    """Re-analyze the clone when HEAD has moved since the last index build.

    Guarded on HEAD rather than run unconditionally: analyze takes about 37 seconds on this
    repo and sync_repo() runs before every flow, so an unguarded call would spend minutes an
    hour rebuilding an index for a tree that had not changed. Failures are reported and
    ignored - a stale index degrades a flow's answers, a raised exception would stop the
    daemon, and check=False keeps this from becoming the latter.

    --index-only, because a plain analyze also rewrites tracked files - the GitNexus section
    of AGENTS.md and CLAUDE.md, and the skills under .claude/skills/gitnexus/ - undoing the
    markdownlint fixes main carries. That left every flow starting on a dirty clone, and
    unfinished_cleanup_reason() took those six files for unpushed fixes: PR #5997's cleanup
    pushed its commit on 2026-11-06 and was still marked BOT_FAILED.
    """
    global _GITNEXUS_RUNNER_WARNED
    if not GITNEXUS_RUNNER.exists():
        # Once per process, not once per sync: this runs before every flow, and a clone that
        # has never been analyzed would otherwise print the same line every few minutes.
        if not _GITNEXUS_RUNNER_WARNED:
            print(f"[triage] gitnexus: no runner at {GITNEXUS_RUNNER} - flows will run without an index", flush=True)
            _GITNEXUS_RUNNER_WARNED = True
        return
    head = subprocess.run(["git", "-C", str(CLONE_DIR), "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    if not head:
        # Without a HEAD there is no way to tell whether the index is stale, and no marker
        # worth writing afterwards - an empty one would never match and would re-analyze on
        # every sync from then on. sync_repo()'s own git calls use check=True, so reaching
        # here at all means git is unwell; leave the existing index alone.
        print("[triage] gitnexus: could not read HEAD - leaving the existing index alone", flush=True)
        return
    if GITNEXUS_HEAD_FILE.exists() and GITNEXUS_HEAD_FILE.read_text().strip() == head:
        return
    print(f"[triage] gitnexus: re-analyzing at {head[:8] or 'unknown'}", flush=True)
    result = subprocess.run(["node", str(GITNEXUS_RUNNER), "analyze", "--index-only"], cwd=str(CLONE_DIR), capture_output=True, text=True, check=False)
    if result.returncode == 0:
        BASE_DIR.mkdir(parents=True, exist_ok=True)
        GITNEXUS_HEAD_FILE.write_text(head)
    else:
        print(f"[triage] gitnexus: analyze failed ({result.returncode}) - flows will use the previous index", flush=True)


def set_aside_leftovers():
    """Stash whatever the previous flow left uncommitted in the clone, so main can be checked out.

    `git checkout main` refuses to overwrite local changes to a file that differs between the
    two branches, and sync_repo() runs before every flow - so one run that exits with its edits
    uncommitted wedges the daemon for good. PR #5216's cleanup did exactly that on 2026-09-26
    and every later flow failed at the checkout. Stashing, rather than `checkout --force`, keeps
    the work recoverable: the daemon has no way to tell a half-finished fix from noise.

    An unfinished merge is aborted first, because `git stash` refuses a tree with unmerged paths
    and `git checkout` refuses one mid-merge. The merge itself is always origin/main into a PR
    branch, so nothing is lost that cannot be redone.
    """
    if (CLONE_DIR / ".git" / "MERGE_HEAD").exists():
        subprocess.run(["git", "-C", str(CLONE_DIR), "merge", "--abort"], check=False)
    label = f"triage-daemon: left behind by the previous flow, set aside {time.strftime('%Y-%m-%d %H:%M:%S')}"
    result = subprocess.run(["git", "-C", str(CLONE_DIR), "stash", "push", "-m", label], capture_output=True, text=True, check=True)
    if "Saved working directory" in result.stdout:
        print(f"[triage] warning: the previous flow left uncommitted changes in the clone - stashed as '{label}' (see `git stash list` in {CLONE_DIR})", flush=True)


def clone_head():
    """Return the commit the clone has checked out, or "" when git cannot say."""
    result = subprocess.run(["git", "-C", str(CLONE_DIR), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else ""


def sync_repo():
    """Sync the clone to origin/main, always returning to main first.

    A crashed BOT_PR run can leave the clone checked out on a fix/*|feat/* branch;
    without an explicit checkout, reset --hard would reset that branch instead of
    main, leaving the clone stuck off main for every subsequent operation. Anything
    such a run left uncommitted is stashed first - see set_aside_leftovers().

    Raises RestartRequested when the reset brought in a new triage_daemon.py, so no flow runs
    the new skills on the old daemon (see raise_if_daemon_changed()). Callers therefore call it
    before recording anything about the work they are about to start.
    """
    subprocess.run(["git", "-C", str(CLONE_DIR), "fetch", "origin", "main"], check=True)
    set_aside_leftovers()
    subprocess.run(["git", "-C", str(CLONE_DIR), "checkout", "main"], check=True)
    before = clone_head()
    subprocess.run(["git", "-C", str(CLONE_DIR), "reset", "--hard", "origin/main"], check=True)
    after = clone_head()
    if before != after:
        print(f"[triage] {log_time()} updated the clone to main {after[:9]} (was {before[:9]})", flush=True)
    # Drop untracked leftovers from the previous run's investigation. Not -x:
    # coverage/venv/ is gitignored and expensive to rebuild every issue.
    subprocess.run(["git", "-C", str(CLONE_DIR), "clean", "-fd"], check=True)
    install_push_guard()
    # Before the index refresh: a restart is about to happen, and the new process's first sync
    # does that refresh itself.
    raise_if_daemon_changed()
    refresh_gitnexus_index()


# True until the bot has said it is idle, and again once a flow has run since.
_WORKED_SINCE_IDLE = True


def log_time():
    """Local date and time for the daemon's own status lines."""
    return time.strftime("%Y-%m-%d %H:%M:%S")


def note_work():
    """Record that the bot is doing something, so it says when it is idle again afterwards.

    reset_scratch() calls this for every flow that gets as far as running Claude. Anything that
    prints a line and can finish without reset_scratch() has to call it as well.
    """
    global _WORKED_SINCE_IDLE
    _WORKED_SINCE_IDLE = True


def report_idle():
    """Say the bot is idle, once each time it runs out of work rather than on every quiet poll."""
    global _WORKED_SINCE_IDLE
    if _WORKED_SINCE_IDLE:
        _WORKED_SINCE_IDLE = False
        print(f"[triage] {log_time()} idle - checking GitHub for work every {POLL_SECONDS // 60} minutes", flush=True)


def reset_scratch():
    """Empty the scratch directory for a flow that is about to start."""
    note_work()
    shutil.rmtree(SCRATCH_DIR, ignore_errors=True)
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)


def effective_ollama_model(review_only=False):
    """Return the Ollama model this claude invocation should use, or None to use the
    default Claude model. --ollama (OLLAMA_MODEL) always wins and applies to every
    invocation, including PR creation. --ollama_review (OLLAMA_REVIEW_MODEL) applies
    only when the caller passes review_only=True - triage(), triage_followup(),
    review_pr() and cleanup_pr() do; create_pr() never does, so PR creation still runs
    on the full Claude model even when --ollama_review is set.
    """
    if OLLAMA_MODEL:
        return OLLAMA_MODEL
    if review_only and OLLAMA_REVIEW_MODEL:
        return OLLAMA_REVIEW_MODEL
    return None


def claude_model_args(review_only=False):
    """Return the extra 'claude' CLI args selecting the Ollama model for this
    invocation, or [] to use the default Claude model. Appended to every claude
    invocation's cmd list below.
    """
    model = effective_ollama_model(review_only)
    return ["--model", model] if model else []


def claude_env(review_only=False):
    """Return the subprocess environment for a 'claude' invocation: the daemon's own
    environment with background tasks switched off, plus - when this invocation is using
    an Ollama model - the Anthropic-compatible overrides Ollama's Claude Code integration
    documents, so the CLI talks to the local Ollama server instead of Anthropic's API,
    and the model's real context window where we know it.
    """
    env = os.environ.copy()
    # A `claude -p` run is over the moment it writes its final message, and a command it put
    # in the background dies with it - nothing ever comes back to read the result. PR #5216's
    # cleanup (2026-09-26) backgrounded its pre-commit run, ended on "I'll push and reply once
    # it finishes", and exited 0 with its fixes uncommitted, which then wedged the clone for
    # every later flow. This removes run_in_background from the Bash tool outright (checked
    # against Claude Code 2.1.283). Assigned rather than setdefault: it is a correctness guard,
    # not a tuning knob, so an exported value must not turn backgrounding back on.
    env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
    # The bot's memory token travels only in the generated MCP config. Anything AGENT_MEMORY_*
    # inherited from the operator's shell is theirs, and a bot run has no use for it.
    for key in list(env):
        if key.startswith("AGENT_MEMORY_"):
            del env[key]
    model = effective_ollama_model(review_only)
    if not model:
        return env
    env["ANTHROPIC_BASE_URL"] = OLLAMA_BASE_URL
    env["ANTHROPIC_AUTH_TOKEN"] = "ollama"
    env["ANTHROPIC_API_KEY"] = ""
    context_tokens = OLLAMA_CONTEXT_TOKENS.get(model)
    if context_tokens:
        # setdefault, not assignment: an operator who has exported their own value for a
        # one-off run keeps it rather than having it silently overridden here.
        env.setdefault("CLAUDE_CODE_MAX_CONTEXT_TOKENS", context_tokens)
    return env


def claude_budget_args(amount, review_only=False):
    """Return the extra 'claude' CLI args capping spend at `amount` USD, or [] when
    this invocation is running against an Ollama model. --max-budget-usd's cost
    estimate is priced for Anthropic's API, and has been observed to fire falsely
    against an Ollama model regardless: issue #4881's first triage attempt completed
    its real work (comment posted, BOT_TRIAGED applied) and then kept running until
    the estimate crossed $10, aborting with a non-zero exit that made the daemon
    retry an already-finished issue. --max-turns is the circuit-breaker that still
    applies in Ollama mode.
    """
    if effective_ollama_model(review_only):
        return []
    return ["--max-budget-usd", amount]


def append_system_prompt(*parts):
    """Return the --append-system-prompt CLI pair carrying every non-empty part.

    Joined into one value rather than passed as repeated flags: two
    --append-system-prompt flags is not a documented way to supply two prompts, and the
    review/cleanup flows need both the gh-api endpoint steer and the journal capture text.
    """
    joined = "\n\n".join(part for part in parts if part)
    return ["--append-system-prompt", joined] if joined else []


def journal_queue_entries():
    """Return the queued journal candidates, oldest filename first.

    Filtered to *.md so a stray download or editor swap file left in the directory is not
    mistaken for a finding, and sorted so the flush reads them in a stable order.
    """
    if not QUEUE_DIR.exists():
        return []
    return sorted(path for path in QUEUE_DIR.glob("*.md") if path.is_file())


def should_flush_journal(state, today):
    """True when there is something queued and today's flush has not run yet.

    The daemon polls every POLL_SECONDS, so without the date gate a non-empty queue would
    open a pull request on every poll. One finding is enough to justify a PR - the daily
    gate already bounds how often a maintainer is asked to review one.
    """
    if not journal_queue_entries():
        return False
    return state.get("last_journal_flush") != today


def archive_journal_queue(entries):
    """Move consumed candidates into QUEUE_DIR/processed/.

    Moved rather than deleted: no `rm` grant is needed anywhere, a dropped candidate stays
    auditable next to the PR that dropped it, and journal_queue_entries()'s non-recursive
    glob stops an archived finding being folded in twice.
    """
    if not entries:
        return
    archive_dir = QUEUE_DIR / "processed"
    archive_dir.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        entry.replace(archive_dir / entry.name)


def journal_pr_opened(today):
    """True when a pull request exists for today's journal branch.

    The flush is only allowed to consume the queue once its findings are safely on a
    branch a maintainer can see. A `claude -p` run that is denied the permissions it needs
    still exits 0 - it stops and explains rather than crashing - so the exit code alone
    cannot distinguish "folded everything in" from "could not write a single byte". Asking
    GitHub whether the PR exists is the only check that actually means the work landed.
    """
    branch = f"{JOURNAL_BRANCH_PREFIX}{today}"
    result = subprocess.run(
        ["gh", "pr", "list", "--repo", REPO, "--head", branch, "--state", "all", "--json", "number"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        # Treat an unreachable API as "no PR": leaving the queue intact costs a re-verify
        # tomorrow, whereas archiving on a failed check silently loses the findings.
        return False
    return bool(json.loads(result.stdout or "[]"))


def prepare_journal_body():
    """Put the placeholder body file in place for the flush to edit."""
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    JOURNAL_BODY_FILE.write_text(JOURNAL_BODY_PLACEHOLDER)


def defuse_closing_keywords(body):
    """Put the reference after a GitHub closing keyword in backticks, so merging the PR closes nothing.

    The journal PR body names many issues and PRs, and GitHub reads "fix #4756" (or "closes:",
    "resolved", an owner/repo#N or an issue URL) as a closing reference: merging #6452 closed the
    unrelated PR #4756 that way. A reference in a code span is not parsed, so it can't close anything.
    Text already in code is left as it is.
    """
    parts = MARKDOWN_CODE.split(body)
    for index in range(0, len(parts), 2):
        parts[index] = CLOSING_KEYWORD_REF.sub(lambda match: f"{match.group(1)}{match.group(2)}`{match.group(3)}`", parts[index])
    return "".join(parts)


def commit_has_closing_reference(message):
    """Does a commit message close an issue or PR if it lands on main? Text in code is not counted."""
    return any(CLOSING_KEYWORD_REF.search(part) for part in MARKDOWN_CODE.split(message or "")[::2])


def journal_pr_body():
    """Return the body the flush wrote, or a fallback if it left the placeholder alone."""
    try:
        body = JOURNAL_BODY_FILE.read_text().strip()
    except OSError:
        body = ""
    if not body or body == JOURNAL_BODY_PLACEHOLDER.strip():
        return "Automated debug-journal update. The flush did not write a summary this run - see the triage bot's journal-update log for what changed and why."
    return defuse_closing_keywords(body)


def journal_stack_base(today):
    """Return the branch today's journal update should build on: the newest open journal PR's, else main.

    Every flush used to branch from main, so the daily PRs all rewrote the same entries
    from the same starting point, and once the oldest merged every later one conflicted
    with it (2026-12-05: four PRs pending, each needing a hand merge). Building on the
    newest pending PR instead makes each one a fast-forward of the last, and it means
    the flush reads a journal that already holds the pending findings, so it no longer
    folds in a second copy of one waiting for review. The repository deletes a head
    branch on merge, which retargets the PR stacked on it to main.

    Today's own branch is never its own base - a restart can re-run the flush on a day
    whose branch is already open. A PR from a fork is skipped even if its branch name
    matches, and so is anything unreadable: an unreachable API falls back to main, which
    costs at worst the old conflict, never a branch built on something unexpected.
    """
    today_branch = f"{JOURNAL_BRANCH_PREFIX}{today}"
    result = subprocess.run(
        ["gh", "pr", "list", "--repo", REPO, "--state", "open", "--limit", "500", "--json", "headRefName,isCrossRepository"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        print(f"[triage] journal: could not list open PRs ({result.stderr.strip()}) - building on main", flush=True)
        return "main"
    try:
        prs = json.loads(result.stdout or "[]")
    except ValueError:
        return "main"
    candidates = [pr.get("headRefName", "") for pr in prs if isinstance(pr, dict) and not pr.get("isCrossRepository") and str(pr.get("headRefName", "")).startswith(JOURNAL_BRANCH_PREFIX) and pr.get("headRefName") < today_branch]
    # The branch names end in an ISO date, so the largest name is the newest PR.
    return max(candidates) if candidates else "main"


def prepare_journal_branch(today):
    """Check out today's journal branch in the clone, stacked on any pending journal PR, and return its base.

    Runs after sync_repo(), so the clone is on a clean main. When today's branch is already
    on the remote (the flush ran earlier today and the daemon restarted), it continues from
    that branch, so the push stays a fast-forward - force pushes are denied to this flow.

    Each fetch names its destination ref explicitly rather than relying on the clone's
    configured fetch mapping, so origin/<branch> exists however the clone was made. If the base
    branch cannot be fetched (its PR merged in the last few seconds and the branch was
    deleted), the update builds on main, which by then holds that PR's work.
    """
    branch = f"{JOURNAL_BRANCH_PREFIX}{today}"
    base = journal_stack_base(today)
    start = "origin/main"
    own = subprocess.run(["git", "-C", str(CLONE_DIR), "fetch", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], capture_output=True, text=True, check=False)
    if own.returncode == 0:
        start = f"origin/{branch}"
    elif base != "main":
        fetched = subprocess.run(["git", "-C", str(CLONE_DIR), "fetch", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"], capture_output=True, text=True, check=False)
        if fetched.returncode == 0:
            start = f"origin/{base}"
        else:
            print(f"[triage] journal: could not fetch {base} - building on main", flush=True)
            base = "main"
    subprocess.run(["git", "-C", str(CLONE_DIR), "checkout", "-B", branch, start], check=True)
    print(f"[triage] journal: {branch} starts from {start}, PR base {base}", flush=True)
    return base


def journal_stack_note(base):
    """Return the line that tells a reviewer this PR is stacked, or "" when it targets main.

    It also warns that the diff grows once the base merges. Journal PRs are squash-merged, so
    the base's own commits never become ancestors of main. When GitHub retargets this PR, it
    diffs from the original fork point, and the base's edits show again as additions although
    main already holds them (PR #6534 review). The squash merge is still a no-op for those lines.
    """
    if base == "main":
        return ""
    return (
        f"Stacked on `{base}`: this branch contains that pending journal PR's commits, so merge that one first. "
        "GitHub retargets this PR to main when its branch is deleted on merge. "
        "After that, the diff also shows that PR's journal edits again: it was squash-merged, so its commits are not in main's history, "
        "but its content is, and merging this one changes nothing on those lines - review only the entries this PR's body lists. "
        "If that PR is closed without merging, close this one too - its commits are in here.\n\n"
    )


def open_journal_pr(today, base="main"):
    """Open the draft PR for a journal branch the flush pushed, if it did not already exist.

    Done here rather than inside the flush because the body is written to a pre-created file: the flush
    can edit it but has no grant to create it for --body-file. Building a real
    per-candidate list into a --body argument would also require careful shell quoting over many
    lines of markdown. Opening it from the daemon also means the one flow that can push no
    longer needs a `gh pr create` grant at all.

    A flush that deliberately landed nothing pushes no branch, so there is nothing to open.

    `base` is what prepare_journal_branch() built on. A stacked PR names that branch as its
    base, so its diff is only today's work. If the base branch has gone by now (its PR merged
    during the flush), the PR targets main instead, which already holds that work.
    """
    branch = f"{JOURNAL_BRANCH_PREFIX}{today}"
    exists = subprocess.run(
        ["git", "-C", str(CLONE_DIR), "ls-remote", "--exit-code", "--heads", "origin", branch],
        capture_output=True,
        text=True,
        check=False,
    )
    if exists.returncode != 0:
        print(f"[triage] journal: no {branch} pushed - nothing to open", flush=True)
        return
    if journal_pr_opened(today):
        return
    if base != "main":
        base_exists = subprocess.run(
            ["git", "-C", str(CLONE_DIR), "ls-remote", "--exit-code", "--heads", "origin", base],
            capture_output=True,
            text=True,
            check=False,
        )
        if base_exists.returncode != 0:
            print(f"[triage] journal: {base} is gone (merged during the flush?) - opening against main", flush=True)
            base = "main"
    # The local branch, not origin/<branch>: both are present after either granted push form
    # (checked), but the local ref is the one the flush definitely created, so reading it needs
    # no assumption about what a push does to remote-tracking refs.
    # Every commit the branch adds, whole messages, newest first: the first line is the tip's subject,
    # which is the title, and all of it is checked for closing references (below). The skill asks for
    # one commit, but a flush that commits again after a failed hook leaves earlier messages that a
    # merge commit or rebase merge would land on main too. The range starts at the branch the flush
    # built on: origin/main, or for a stacked PR the pending journal PR's branch, whose commits are
    # that PR's to report. The base is fetched again here, because prepare_journal_branch() skips it
    # when today's branch already existed; if it can't be fetched, the range falls back to origin/main,
    # which can only add commits to the check, never hide one.
    since = "origin/main"
    if base != "main":
        fetched = subprocess.run(["git", "-C", str(CLONE_DIR), "fetch", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"], capture_output=True, text=True, check=False)
        if fetched.returncode == 0:
            since = f"origin/{base}"
    message = subprocess.run(
        ["git", "-C", str(CLONE_DIR), "log", "--format=%B", f"{since}..{branch}"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    title = message.splitlines()[0].strip() if message else ""
    # Re-use the one body path rather than a second file, and re-create the directory: the
    # resolved body has to land somewhere for --body-file, and an OSError here is not a
    # CalledProcessError, so it would escape the daemon's poll loop and kill the process
    # rather than merely failing to open the PR.
    body_path = JOURNAL_BODY_FILE
    body = journal_pr_body()
    # The stack note goes straight after the body's first line, which the skill keeps for the
    # automated-update disclosure, so a reviewer sees the merge order before the details.
    note = journal_stack_note(base)
    if note:
        first, _, rest = body.partition("\n")
        body = f"{first}\n\n{note}{rest.lstrip(chr(10))}".rstrip()
    # The daemon can't rewrite a pushed commit, and a merge commit or rebase merge lands its message on
    # main verbatim, where a closing reference in it closes that issue or PR. Say so at the top, so the
    # person merging squash-merges (a squash takes the defused title and body instead).
    if commit_has_closing_reference(message):
        print(f"[triage] journal: a commit message on {branch} has a closing reference", flush=True)
        body = f"{JOURNAL_COMMIT_CLOSING_WARNING}\n\n{body}"
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    body_path.write_text(f"{body}\n")
    result = subprocess.run(
        [
            "gh",
            "pr",
            "create",
            "--repo",
            REPO,
            "--draft",
            "--base",
            base,
            "--head",
            branch,
            "--title",
            defuse_closing_keywords(title) or f"docs(debug-journal): update {today}",
            "--body-file",
            str(body_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        print(f"[triage] journal: opened {result.stdout.strip()}", flush=True)
    else:
        print(f"[triage] journal: could not open the PR for {branch}: {result.stderr.strip()}", flush=True)


def flush_journal(today, base="main"):
    """Fold the queued findings into the debug journal and open a PR for a human to merge.

    Deliberately not a straight append. The skill re-checks each candidate against current
    main before folding it in, and re-checks the entries already in the journal against
    what has merged since - a journal that only ever grows becomes wrong, and a wrong entry
    is worse than a missing one because every later triage run trusts it.

    `base` is the branch prepare_journal_branch() stacked today's branch on, already checked
    out in the clone; the skill commits on it and the PR is opened against it.
    """
    cmd = (
        [
            "claude",
            "-p",
            f"/journal-update queue={QUEUE_DIR} limit={JOURNAL_MAX_CANDIDATES_PER_FLUSH} branch={JOURNAL_BRANCH_PREFIX}{today} base={base}",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS_JOURNAL,
            "--disallowedTools",
            DISALLOWED_TOOLS_JOURNAL,
            "--verbose",
            # The queue lives outside the clone, so it needs to be in scope for Read/Grep
            # as well as covered by the Edit rule.
            "--add-dir",
            str(QUEUE_DIR),
            # The body file lives in the scratch directory, outside the clone, so that has to
            # be in scope for the Edit grant above to be usable.
            "--add-dir",
            str(SCRATCH_DIR),
            # 150, matching issue-pr and pr-cleanup - the other flows that edit, commit and
            # push. 80 was set when the journal was 30KB and the flush was a near-append;
            # it reads a 130KB file end to end and verifies every candidate against main,
            # and from 2026-09-13 every single run died on "Reached max turns (80)".
            # 250 from 2026-11-05: the journal reached 730KB, and four of the five flushes
            # from 2026-10-31 died on "Reached max turns (150)". The 2026-11-04 run spent 80 of
            # its 201 tool calls reading the journal in pieces, and the 2026-11-05 run made every
            # edit, then ran out on ./run_pre_commit before it could commit, so nothing was pushed.
            "--max-turns",
            "250",
        ]
        + claude_model_args(review_only=True)
        + claude_budget_args("10.00", review_only=True)
        + claude_mcp_args()
    )
    # The same slice the prompt above asks the skill to fold in, so what gets archived below
    # is what was offered. Both ends take it from the front of journal_queue_entries()'s
    # filename order, which means a candidate that missed one flush leads the next rather
    # than being skipped indefinitely.
    consumed = journal_queue_entries()[:JOURNAL_MAX_CANDIDATES_PER_FLUSH]
    prepare_journal_body()
    log_path = LOG_DIR / "journal-update.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[triage] journal: folding {len(consumed)} finding(s) in, logging to {log_path}", flush=True)
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== journal update started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env(review_only=True))
        log_handle.write(f"==== journal update exited {result.returncode} ====\n")
    # Deliberately not gated on the exit code. A flush can finish the entire job - journal
    # edited, pre-commit run, branch committed and pushed - and still exit non-zero by
    # exhausting --max-turns on the way out. That is exactly what happened on 2026-09-14:
    # commit 78d396c7 folded in 14 findings and reached the remote, the exit-code gate
    # skipped the one step that would have made it reviewable, and the branch sat there
    # unnoticed for five days. open_journal_pr() already no-ops when no branch was pushed
    # and when a PR exists, so the pushed branch is the honest test of what to open.
    open_journal_pr(today, base)
    # Archive only once the findings are on a branch a maintainer can review. Exit 0 from a
    # blocked run would otherwise sweep verified candidates into processed/ having landed
    # nothing, and journal_queue_entries()'s non-recursive glob means they are never
    # offered again - the failure mode that lost GH#4965/#4967/#4973 on 2026-09-07. The
    # exit code was only ever a weaker proxy for the same question, and demanding both
    # means a run that landed its work but died on the last turn never drains the queue.
    if journal_pr_opened(today):
        archive_journal_queue(consumed)
    else:
        print(
            f"[triage] journal: no PR for {JOURNAL_BRANCH_PREFIX}{today} - leaving {len(consumed)} finding(s) queued for the next flush",
            flush=True,
        )
    print(f"[triage] journal: exited {result.returncode}", flush=True)


def triage(issue_number):
    cmd = (
        [
            "claude",
            "-p",
            f"/issue-triage {issue_number} scratch={SCRATCH_DIR}",
        ]
        + append_system_prompt(JOURNAL_CAPTURE_PROMPT)
        + [
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS,
            "--disallowedTools",
            DISALLOWED_TOOLS,
            # Turn-by-turn trace rather than just the final message, so the per-issue
            # log below shows which tool calls ran and which were denied.
            "--verbose",
            # Downloads land outside the clone, so the session needs the scratch
            # directory in scope for Read/Grep as well as for the Bash rules above.
            "--add-dir",
            str(SCRATCH_DIR),
            # Raised from 60 on 2026-09-08: triage had the smallest budget of any flow while
            # doing the most open-ended work, and five separate issues have exhausted it
            # (#4899, #4900, #4984, #5003, #5004). A long issue body plus a debug-file replay
            # spends turns quickly. Raised again to 150 on 2026-11-05: 13 of 154 triage runs in
            # the previous three weeks still died on "Reached max turns (100)", and the run that
            # finally finished #5889 took 94 tool calls. The failed runs were grep-heavy
            # investigation, not loops.
            "--max-turns",
            "150",
            # Client-side token-usage estimate, not a real spend cap under subscription
            # auth (see agent-sdk/cost-tracking) - just a circuit-breaker against a
            # runaway invocation, sized generously since one issue can need several
            # file reads plus a test run.
        ]
        + claude_model_args(review_only=True)
        + claude_budget_args("10.00", review_only=True)
        + claude_mcp_args()
    )
    log_path = LOG_DIR / f"issue-{issue_number}.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[triage] issue #{issue_number}: starting, logging to {log_path}", flush=True)
    # Append rather than truncate: a failed run leaves the issue unprocessed, so the
    # next poll retries it - and the failed attempt's output is the part worth keeping.
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== issue #{issue_number} started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env(review_only=True))
        log_handle.write(f"==== issue #{issue_number} exited {result.returncode} ====\n")
    if result.returncode != 0:
        raise FlowFailed(result.returncode, cmd, log_path)
    print(f"[triage] issue #{issue_number}: exited {result.returncode}", flush=True)


def triage_followup(issue_number):
    """Run the /issue-triage-followup skill for one issue - a re-review incorporating
    information added since the original triage, under the same triage permission
    set as first-pass /issue-triage (no commits, pushes, or PR creation).
    """
    cmd = (
        [
            "claude",
            "-p",
            f"/issue-triage-followup {issue_number} scratch={SCRATCH_DIR}",
        ]
        + append_system_prompt(JOURNAL_CAPTURE_PROMPT)
        + [
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS,
            "--disallowedTools",
            DISALLOWED_TOOLS,
            "--verbose",
            "--add-dir",
            str(SCRATCH_DIR),
            # 100, in line with first-pass triage's old budget: a follow-up re-reads the
            # original investigation as well as what was added since, and #5955 and #5556
            # both died on "Reached max turns (60)" in the first week of November 2026.
            "--max-turns",
            "100",
        ]
        + claude_model_args(review_only=True)
        + claude_budget_args("10.00", review_only=True)
        + claude_mcp_args()
    )
    log_path = LOG_DIR / f"issue-{issue_number}-followup.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[review] issue #{issue_number}: starting follow-up, logging to {log_path}", flush=True)
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== issue #{issue_number} follow-up started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env(review_only=True))
        log_handle.write(f"==== issue #{issue_number} follow-up exited {result.returncode} ====\n")
    if result.returncode != 0:
        raise FlowFailed(result.returncode, cmd, log_path)
    print(f"[review] issue #{issue_number}: follow-up exited {result.returncode}", flush=True)


def create_pr(issue_number, force=False):
    """Run the /issue-pr skill for one issue under the push/PR-create-capable permission set.

    Whether it succeeded is judged by the caller re-checking has_existing_pr()
    afterwards, not by this function's return value or the invocation's exit code -
    a claude -p session that completes normally exits 0 whether it opened a PR or
    decided the quality gate failed and posted a comment instead.
    """
    cmd = (
        [
            "claude",
            "-p",
            f"/issue-pr {issue_number} scratch={SCRATCH_DIR}" + (" force=true" if force else ""),
        ]
        + append_system_prompt(JOURNAL_CAPTURE_PROMPT)
        + [
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS_PR,
            "--disallowedTools",
            DISALLOWED_TOOLS_PR,
            "--verbose",
            "--add-dir",
            str(SCRATCH_DIR),
            "--max-turns",
            "150",
        ]
        + claude_model_args()
        + claude_budget_args("25.00")
        + claude_mcp_args()
    )
    log_path = LOG_DIR / f"issue-{issue_number}-pr.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[pr] issue #{issue_number}: starting, logging to {log_path}", flush=True)
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== issue #{issue_number} PR flow started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env())
        log_handle.write(f"==== issue #{issue_number} PR flow exited {result.returncode} ====\n")
    print(f"[pr] issue #{issue_number}: exited {result.returncode}", flush=True)


def process_bot_pr_issue(issue):
    """Run the full BOT_PR flow for one issue: guard against duplicate work, ensure it's
    triaged and actionable, run the PR flow, then swap the label based on whether a PR
    now exists.
    """
    issue_number = issue["number"]
    labels = issue.get("labels", [])
    note_work()
    print(f'[pr] issue #{issue_number}: "{issue["title"]}" - {issue_url(issue_number)}', flush=True)
    if has_existing_pr(issue_number):
        print(f"[pr] issue #{issue_number}: a PR already references this issue, marking opened", flush=True)
        mark_pr_opened(issue_number)
        return
    sync_repo()
    reset_scratch()
    if not ensure_triaged(issue_number, labels):
        triage(issue_number)
    if not is_actionable(issue_number):
        print(f"[pr] issue #{issue_number}: not actionable (closed, or not classified bug/enhancement), skipping", flush=True)
        mark_pr_not_actionable(issue_number)
        return
    force = has_force_label(labels)
    if force:
        create_pr(issue_number, force=True)
        remove_force_label("issue", issue_number)
    else:
        create_pr(issue_number)
    blocked = read_claim_blocked()
    if blocked:
        print(f"[pr] issue #{issue_number}: claimed by {blocked.get('holder')}, not started", flush=True)
        mark_pr_claimed(issue_number, blocked)
        return
    if has_existing_pr(issue_number):
        mark_pr_opened(issue_number, cleanup=True, opened_by_bot=True)
    else:
        mark_pr_failed(issue_number)


def fetch_bot_review_issues():
    """Return open issues currently labelled BOT_REVIEW, each with its full label list."""
    result = subprocess.run(
        ["gh", "issue", "list", "--repo", REPO, "--state", "open", "--label", "BOT_REVIEW", "--json", "number,labels,title", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


# The follow-up flow's disclosure line, alongside TRIAGE_DISCLOSURE_MARKER - between them they
# identify every comment the bot's own skills post, which is how the waiting_for_user wake-up
# finds where the bot last spoke. Matched on body text rather than author because the bot
# posts under a maintainer's credential.
FOLLOWUP_DISCLOSURE_MARKER = "automated follow-up triage review"
WAITING_FOR_USER_LABEL = "waiting_for_user"


def fetch_waiting_for_user_issues():
    """Return open, bot-triaged issues labelled waiting_for_user, with labels and author.

    BOT_TRIAGED is required as well so the wake-up only ever leads to a follow-up review: an
    issue without it would get a first-pass /issue-triage from the BOT_REVIEW flow instead.
    """
    result = subprocess.run(
        ["gh", "issue", "list", "--repo", REPO, "--state", "open", "--label", WAITING_FOR_USER_LABEL, "--label", "BOT_TRIAGED", "--json", "number,labels,title,author", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def reporter_replied_since_bot(issue_number, reporter):
    """Return True if the issue's reporter has commented after the bot's most recent comment.

    Only the reporter counts: a maintainer's or a bystander's comment is not the answer the
    label is waiting for. False when the bot has never commented, since then the label is a
    human's request the bot knows nothing about.
    """
    result = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "--repo", REPO, "--json", "comments"],
        capture_output=True,
        text=True,
        check=True,
    )
    comments = json.loads(result.stdout).get("comments", [])
    markers = (TRIAGE_DISCLOSURE_MARKER, FOLLOWUP_DISCLOSURE_MARKER)
    last_bot = max((index for index, comment in enumerate(comments) if has_disclosure(comment.get("body"), markers)), default=None)
    if last_bot is None:
        return False
    return any((comment.get("author") or {}).get("login") == reporter for comment in comments[last_bot + 1 :])


def wake_waiting_issue(issue):
    """Swap waiting_for_user for BOT_REVIEW once the reporter has replied, returning True if it did.

    The follow-up review queued by BOT_REVIEW re-applies waiting_for_user if the reply still
    doesn't provide what was asked for, so the next reply wakes it again. Issues already
    carrying BOT_REVIEW (queued anyway) or BOT_FAILED (deliberately parked) are left alone.
    """
    issue_number = issue["number"]
    label_names = {label["name"] for label in issue.get("labels", [])}
    if label_names & {"BOT_REVIEW", "BOT_FAILED"}:
        return False
    reporter = (issue.get("author") or {}).get("login")
    if not reporter or not reporter_replied_since_bot(issue_number, reporter):
        return False
    note_work()
    print(f'[waiting] issue #{issue_number}: "{issue["title"]}" - reporter replied, queueing follow-up - {issue_url(issue_number)}', flush=True)
    subprocess.run(
        ["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--remove-label", WAITING_FOR_USER_LABEL, "--add-label", "BOT_REVIEW"],
        check=True,
    )
    return True


# "Me too" comments: someone other than the reporter posting what they believe is the same
# problem. They are trusted by default, but one that is clearly a different problem would
# muddy the original's analysis, so each is checked by /issue-me-too. If it is clearly
# unrelated, the check asks its author to file their own issue and records the post as
# unrelated, so later reviews leave it out. A related post gets no reply.
ME_TOO_DISCLOSURE_MARKER = "automated me-too check"
# Opens the comment .github/workflows/issue-attachment-nudge.yml posts on a new issue that offers
# its log files rather than attaching them. It comes from github-actions, so without this it
# looks like a long me-too post from a third party (tools/issue_attachment_nudge.py MARKER).
ATTACHMENT_NUDGE_MARKER = "predbat-attachment-nudge"
# The maintainers' own comments are never "me too" reports.
MAINTAINER_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}
# A comment shorter than this, once quoted lines are dropped, with no attachment, is a +1 or
# an "any update?" - not worth a Claude run to classify.
ME_TOO_MIN_CHARS = 150
ATTACHMENT_HINTS = ("github.com/user-attachments/", "/files/", ".log", ".yaml", ".zip", ".tgz")
# Comment URLs already checked, capped so the state file cannot grow without bound. Only a
# re-check of a comment that fell off the end could result, and the watermark below makes
# even that unlikely.
ME_TOO_CHECKED_CAP = 500
# The issue-listing watermark is set back by this much, so a clock skew between this machine
# and GitHub cannot skip a comment. ME_TOO_CHECKED dedupes the overlap.
ME_TOO_WATERMARK_MARGIN_SECONDS = 600


def is_bot_comment(comment):
    """Return True if a comment was posted by one of the bot's own flows or the attachment nudge, judged by its disclosure line."""
    return has_disclosure(comment.get("body"), (TRIAGE_DISCLOSURE_MARKER, FOLLOWUP_DISCLOSURE_MARKER, ME_TOO_DISCLOSURE_MARKER, ATTACHMENT_NUDGE_MARKER))


def looks_like_a_report(body):
    """Return True if a comment carries enough to be a report of its own: an attachment, or real text beyond quotes."""
    text = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith(">"))
    return any(hint in text for hint in ATTACHMENT_HINTS) or len(text.strip()) >= ME_TOO_MIN_CHARS


def fetch_recently_updated_triaged_issues(since):
    """Return open BOT_TRIAGED issues updated at or after `since` (an ISO-8601 UTC string)."""
    result = subprocess.run(
        ["gh", "issue", "list", "--repo", REPO, "--state", "open", "--label", "BOT_TRIAGED", "--search", "sort:updated-desc", "--json", "number,title,author,updatedAt", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    # ISO-8601 UTC timestamps in the same format compare correctly as strings.
    return [issue for issue in json.loads(result.stdout) if issue.get("updatedAt", "") >= since]


def find_me_too_comments(issue_number, reporter, since, checked):
    """Return the URLs of comments on an issue that need a me-too check.

    That is a comment created at or after `since`, not already checked, from someone other
    than the reporter or a maintainer, not posted by the bot, and substantial enough to be a
    report of its own.
    """
    result = subprocess.run(
        ["gh", "issue", "view", str(issue_number), "--repo", REPO, "--json", "comments"],
        capture_output=True,
        text=True,
        check=True,
    )
    candidates = []
    for comment in json.loads(result.stdout).get("comments", []):
        login = (comment.get("author") or {}).get("login")
        if comment.get("createdAt", "") < since or comment.get("url") in checked:
            continue
        if login == reporter or comment.get("authorAssociation") in MAINTAINER_ASSOCIATIONS or is_bot_comment(comment):
            continue
        if looks_like_a_report(comment.get("body", "")):
            candidates.append(comment["url"])
    return candidates


def me_too_check(issue_number, comment_url):
    """Run the /issue-me-too skill for one comment, under the read-only triage permission set."""
    cmd = (
        [
            "claude",
            "-p",
            f"/issue-me-too {issue_number} comment={comment_url} scratch={SCRATCH_DIR}",
        ]
        + [
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS,
            "--disallowedTools",
            DISALLOWED_TOOLS,
            "--verbose",
            "--add-dir",
            str(SCRATCH_DIR),
            "--max-turns",
            "30",
        ]
        + claude_model_args(review_only=True)
        + claude_budget_args("3.00", review_only=True)
        + claude_mcp_args()
    )
    log_path = LOG_DIR / f"issue-{issue_number}-me-too.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[me-too] issue #{issue_number}: checking {comment_url}, logging to {log_path}", flush=True)
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== issue #{issue_number} me-too check of {comment_url} started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env(review_only=True))
        log_handle.write(f"==== issue #{issue_number} me-too check exited {result.returncode} ====\n")
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, cmd)


def process_me_too_comments(state):
    """Check every new, substantial non-reporter comment on a bot-triaged issue.

    The first run only sets the watermark, so switching this on never sweeps the backlog.
    Each comment is recorded as checked before its run starts, so a failing check costs one
    run, not one per poll. The watermark only moves once a whole pass has completed.
    """
    poll_started = time.time()
    if "me_too_since" not in state:
        state["me_too_since"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(poll_started))
        state["me_too_checked"] = []
        save_state(state)
        return
    since = state["me_too_since"]
    checked = state.setdefault("me_too_checked", [])
    for issue in fetch_recently_updated_triaged_issues(since):
        reporter = (issue.get("author") or {}).get("login")
        for comment_url in find_me_too_comments(issue["number"], reporter, since, checked):
            # Sync before marking the comment checked: sync_repo() can raise RestartRequested,
            # and a comment marked first would never be looked at by the restarted daemon.
            sync_repo()
            reset_scratch()
            checked.append(comment_url)
            del checked[:-ME_TOO_CHECKED_CAP]
            save_state(state)
            try:
                me_too_check(issue["number"], comment_url)
            except subprocess.CalledProcessError as exc:
                print(f"[me-too] issue #{issue['number']}: check of {comment_url} failed, not retrying: {exc}", flush=True)
    state["me_too_since"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(poll_started - ME_TOO_WATERMARK_MARGIN_SECONDS))
    save_state(state)


def fetch_bot_review_prs():
    """Return open PRs currently labelled BOT_REVIEW, each with its title."""
    result = subprocess.run(
        ["gh", "pr", "list", "--repo", REPO, "--state", "open", "--label", "BOT_REVIEW", "--json", "number,title", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def pr_head_is_fork(pr):
    """True when the PR's head branch lives in someone else's fork of the repo.

    The bot's credential can write to REPO and nowhere else, so a fork-head PR branch is
    not writable however the command is spelled. Left undetected that is a dead end a run has
    to discover for itself mid-flight, which on 2026-09-06 it did by retrying against
    `origin` - i.e. this repo's main.
    """
    owner = (pr.get("headRepositoryOwner") or {}).get("login")
    return bool(owner) and owner != REPO.split("/")[0]


def fetch_bot_cleanup_prs():
    """Return open PRs currently labelled BOT_CLEANUP, each with its title and labels."""
    result = subprocess.run(
        ["gh", "pr", "list", "--repo", REPO, "--state", "open", "--label", "BOT_CLEANUP", "--json", "number,title,headRepositoryOwner,labels", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def remove_review_label(issue_number):
    """Remove BOT_REVIEW once the issue is confirmed triaged, so it isn't reprocessed."""
    subprocess.run(["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--remove-label", "BOT_REVIEW"], check=True)


def mark_review_failed(issue_number, exc=None):
    """Post a note and swap BOT_REVIEW for BOT_FAILED, so a failing triage isn't
    retried (and re-billed) every poll cycle. Remove BOT_FAILED and re-add BOT_REVIEW
    to retry once the underlying issue is fixed.
    """
    subprocess.run(
        [
            "gh",
            "issue",
            "comment",
            str(issue_number),
            "--repo",
            REPO,
            "--body",
            f"Automated triage failed to complete for this issue.{failure_detail(exc=exc)} " "Not retrying automatically; remove `BOT_FAILED` and re-add `BOT_REVIEW` to try again.",
        ],
        check=True,
    )
    subprocess.run(
        ["gh", "issue", "edit", str(issue_number), "--repo", REPO, "--remove-label", "BOT_REVIEW", "--add-label", "BOT_FAILED"],
        check=True,
    )


def remove_pr_review_label(pr_number):
    """Remove BOT_REVIEW from a PR once the review has been posted, so it isn't reprocessed."""
    subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_REVIEW"], check=True)


def ensure_review_labels():
    """Create the three REVIEW_* verdict labels and BOT_REVIEW_PENDING, or bring an existing
    one's colour and description back in line. Idempotent (`--force`), so it runs once at every daemon start.
    A failure is logged, not raised: labelling a verdict is a convenience on top of the
    review, and must not stop the daemon from triaging.
    """
    for label, (colour, description) in list(VERDICT_LABEL_STYLE.items()) + [(PENDING_REVIEW_LABEL, PENDING_REVIEW_LABEL_STYLE)]:
        try:
            subprocess.run(["gh", "label", "create", label, "--repo", REPO, "--color", colour, "--description", description, "--force"], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as exc:
            print(f"[triage] could not create label {label}: {exc}", flush=True)


def pr_head_and_labels(pr_number):
    """Return a PR's head commit SHA and the set of label names it carries now."""
    result = subprocess.run(["gh", "pr", "view", str(pr_number), "--repo", REPO, "--json", "headRefOid,labels"], capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    return data["headRefOid"], {label["name"] for label in data.get("labels", [])}


def parse_review_verdict(body):
    """Return "Green", "Amber" or "Red" from a review body's verdict line, or None if it has none."""
    match = VERDICT_LINE_RE.search(body or "")
    return match.group(1) if match else None


def latest_review_verdict(pr_number, head_sha=None):
    """Return the verdict colour of the newest review on the PR that carries one, or None.

    With head_sha, only reviews posted against that commit count, so a verdict written for
    an earlier head is never applied to the code that replaced it. Each review comes back as
    one JSON line, because a review body spans many lines and could not be split otherwise.
    """
    result = subprocess.run(
        ["gh", "api", f"repos/{REPO}/pulls/{pr_number}/reviews", "--paginate", "--jq", ".[] | {commit_id, body} | @json"],
        capture_output=True,
        text=True,
        check=True,
    )
    verdict = None
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        review = json.loads(line)
        if head_sha and review.get("commit_id") != head_sha:
            continue
        verdict = parse_review_verdict(review.get("body")) or verdict
    return verdict


def apply_verdict_label(pr_number, verdict, current_labels):
    """Put the label for `verdict` on the PR and take off any other verdict label it carries,
    so the PR shows exactly one colour: that of its latest review."""
    label = VERDICT_LABELS[verdict]
    stale = sorted(name for name in VERDICT_LABELS.values() if name != label and name in current_labels)
    if label in current_labels and not stale:
        return
    args = ["--add-label", label]
    for name in stale:
        args += ["--remove-label", name]
    subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO] + args, check=True)


def label_review_verdict(pr_number, head_sha, current_labels):
    """Tag the PR with the verdict of the review just posted against head_sha. Never raises:
    the review itself has landed, and a labelling failure must not turn it into BOT_FAILED."""
    try:
        verdict = latest_review_verdict(pr_number, head_sha)
        if verdict is None:
            print(f"[review-pr] PR #{pr_number}: no verdict line found in the review, leaving the verdict labels alone", flush=True)
            return
        apply_verdict_label(pr_number, verdict, current_labels)
        print(f"[review-pr] PR #{pr_number}: verdict {verdict}, labelled {VERDICT_LABELS[verdict]}", flush=True)
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        print(f"[review-pr] PR #{pr_number}: could not label the verdict: {exc}", flush=True)


def fetch_pending_review_prs():
    """Return open PRs labelled BOT_REVIEW_PENDING, with head commit, draft flag and labels."""
    result = subprocess.run(
        ["gh", "pr", "list", "--repo", REPO, "--state", "open", "--label", PENDING_REVIEW_LABEL, "--json", "number,title,headRefOid,isDraft,labels", "--limit", "100"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def promote_quiet_pending_reviews(state, now=None):
    """Swap BOT_REVIEW_PENDING for BOT_REVIEW on each PR whose head has not changed for
    REVIEW_QUIET_SECONDS, so a burst of pushes is reviewed once, after it settles.

    GitHub gives no reliable "last pushed at" for a PR (a commit's dates are whatever the
    author's git wrote), so the clock is the daemon's own: state["review_pending"] records the
    head it saw on each PR and when it first saw it, and a new head restarts the clock. The
    record survives restarts; a PR that has lost the label is forgotten. Drafts and PRs
    already queued with BOT_REVIEW or parked with BOT_FAILED are left as they are: the
    review that BOT_REVIEW runs clears BOT_REVIEW_PENDING itself.

    Never raises: main() runs this ahead of the review and cleanup polls, so a gh failure here
    must not cost them their cycle. A failed list skips promotion until the next poll; a failed
    swap leaves that PR's clock running, so it is retried next poll.
    """
    now = time.time() if now is None else now
    tracked = state.setdefault("review_pending", {})
    try:
        prs = fetch_pending_review_prs()
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        print(f"[review-pr] could not list {PENDING_REVIEW_LABEL} PRs, skipping promotion this cycle: {exc}", flush=True)
        return
    seen = set()
    changed = False
    for pr in prs:
        key = str(pr["number"])
        seen.add(key)
        head = pr["headRefOid"]
        entry = tracked.get(key)
        if not entry or entry.get("head") != head:
            tracked[key] = {"head": head, "since": now}
            changed = True
            continue
        labels = {label["name"] for label in pr.get("labels", [])}
        if pr.get("isDraft") or labels & {"BOT_REVIEW", "BOT_FAILED"}:
            continue
        quiet_for = now - entry["since"]
        if quiet_for < REVIEW_QUIET_SECONDS:
            continue
        try:
            subprocess.run(["gh", "pr", "edit", key, "--repo", REPO, "--remove-label", PENDING_REVIEW_LABEL, "--add-label", "BOT_REVIEW"], check=True)
        except subprocess.CalledProcessError as exc:
            print(f"[review-pr] PR #{key}: could not queue the review, retrying next poll: {exc}", flush=True)
            continue
        note_work()
        print(f"[review-pr] PR #{key}: no push for {int(quiet_for // 60)} minutes, queued for review - {pr_url(pr['number'])}", flush=True)
        del tracked[key]
        changed = True
    for key in [key for key in tracked if key not in seen]:
        del tracked[key]
        changed = True
    if changed:
        save_state(state)


def defer_pr_review(pr_number):
    """Swap BOT_REVIEW for BOT_REVIEW_PENDING, so a head pushed mid-review waits for the pushes
    to settle like any other push. On failure BOT_REVIEW stays, and the next poll reviews it."""
    try:
        subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_REVIEW", "--add-label", PENDING_REVIEW_LABEL], check=True)
    except subprocess.CalledProcessError as exc:
        print(f"[review-pr] PR #{pr_number}: could not swap BOT_REVIEW for {PENDING_REVIEW_LABEL}: {exc}", flush=True)


def remove_pending_review_label(pr_number):
    """Remove BOT_REVIEW_PENDING once the head it was waiting on has been reviewed. A failure
    only costs one extra review an hour later, so it is logged, not raised."""
    try:
        subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", PENDING_REVIEW_LABEL], check=True)
    except subprocess.CalledProcessError as exc:
        print(f"[review-pr] PR #{pr_number}: could not remove {PENDING_REVIEW_LABEL}: {exc}", flush=True)


def mark_pr_review_failed(pr_number, reason="", exc=None):
    """Post a note and swap BOT_REVIEW for BOT_FAILED on a PR, so a failing review isn't
    retried every poll cycle. Remove BOT_FAILED and re-add BOT_REVIEW to retry. `reason`
    names the specific failure when there is one, and `exc` is the exception behind it, if
    any: the comment says why, where in the daemon it arose and which log to open. "See the
    logs" alone is poor advice for the run that exits 0 having posted nothing, because its
    log reads like a finished review.
    """
    detail = failure_detail(reason, exc)
    subprocess.run(
        [
            "gh",
            "pr",
            "comment",
            str(pr_number),
            "--repo",
            REPO,
            "--body",
            f"Automated review failed to complete for this PR.{detail} " "Not retrying automatically; remove `BOT_FAILED` and re-add `BOT_REVIEW` to try again.",
        ],
        check=True,
    )
    subprocess.run(
        ["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_REVIEW", "--add-label", "BOT_FAILED"],
        check=True,
    )


def remove_pr_cleanup_label(pr_number):
    """Remove BOT_CLEANUP once fixes have been committed and pushed, so it isn't reprocessed."""
    subprocess.run(["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_CLEANUP"], check=True)


def mark_pr_cleanup_unsupported(pr_number):
    """Explain that a fork-head PR cannot be cleaned up, and clear the trigger label.

    Uses the same BOT_FAILED swap as a real failure so the PR stops being picked up every
    poll, but says what is actually wrong - the maintainer's options are to push the branch
    into this repo or to apply the review by hand.
    """
    subprocess.run(
        [
            "gh",
            "pr",
            "comment",
            str(pr_number),
            "--repo",
            REPO,
            "--body",
            "Automated cleanup skipped: this PR's head branch lives in a fork, and the bot's credential can only write to "
            f"`{REPO}`, so it cannot push the fixes back to this PR. Re-open the change from a branch in `{REPO}` to use the "
            "cleanup flow, or apply the review feedback manually.",
        ],
        check=True,
    )
    subprocess.run(
        ["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_CLEANUP", "--add-label", "BOT_FAILED"],
        check=True,
    )


def mark_pr_cleanup_failed(pr_number, reason="", exc=None):
    """Post a note and swap BOT_CLEANUP for BOT_FAILED on a PR, so a failing cleanup
    isn't retried every poll cycle. Remove BOT_FAILED and re-add BOT_CLEANUP to retry.
    `reason` and `exc` name the failure when there is one, as for mark_pr_review_failed().
    """
    detail = failure_detail(reason, exc)
    subprocess.run(
        [
            "gh",
            "pr",
            "comment",
            str(pr_number),
            "--repo",
            REPO,
            "--body",
            f"Automated cleanup failed to complete for this PR.{detail} " "Not retrying automatically; remove `BOT_FAILED` and re-add `BOT_CLEANUP` to try again.",
        ],
        check=True,
    )
    subprocess.run(
        ["gh", "pr", "edit", str(pr_number), "--repo", REPO, "--remove-label", "BOT_CLEANUP", "--add-label", "BOT_FAILED"],
        check=True,
    )


def process_bot_review_issue(issue):
    """Run the right BOT_REVIEW action for one issue, then remove the trigger label.

    Three cases: an issue already carrying BOT_TRIAGED gets a follow-up review via
    /issue-triage-followup, incorporating anything new since the original triage. An
    old, pre-BOT_TRIAGED-label issue that already has a bot triage comment is just
    backfilled with the label - catching up on backlog isn't the same as new
    information having arrived, so no follow-up runs for it. Anything else gets a
    first-pass /issue-triage, for issues older than the daemon's last_processed
    pointer, which the new-issue poll never sees.

    A failed triage or follow-up swaps BOT_REVIEW for BOT_FAILED instead of leaving
    BOT_REVIEW in place, so a persistently failing issue isn't retried every poll cycle.
    """
    issue_number = issue["number"]
    labels = issue.get("labels", [])
    note_work()
    print(f'[review] issue #{issue_number}: "{issue["title"]}" - {issue_url(issue_number)}', flush=True)

    if is_already_triaged(labels):
        action_name, action = "follow-up", triage_followup
    elif find_triage_comment(issue_number):
        backfill_triaged_label(issue_number)
        remove_review_label(issue_number)
        return
    else:
        action_name, action = "first-pass triage", triage

    sync_repo()
    reset_scratch()
    try:
        action(issue_number)
    except subprocess.CalledProcessError as exc:
        print(f"[review] issue #{issue_number}: {action_name} failed: {exc}", flush=True)
        mark_review_failed(issue_number, exc=exc)
        return
    remove_review_label(issue_number)


def review_pr(pr_number):
    """Run the /pr-review skill against a PR: it reviews the PR's head in this session and
    posts the findings as one review. Read-only otherwise: no code changes, no push, no PR
    actions.

    Not the built-in /code-review: it reviews in a forked subagent, which sees neither a
    SKILL.md we own nor the appended system prompt below, so it posted with whatever gh api
    spelling it chose - PR #5304's run passed `-f body="$(cat ...)"`, #5574's an inline body
    holding backticks, and every call was denied. /pr-review does the whole review in the
    main session, where both do reach it.
    """
    cmd = (
        [
            "claude",
            "-p",
            f"/pr-review {pr_number} scratch={SCRATCH_DIR}",
        ]
        + append_system_prompt(GH_API_ENDPOINT_FIRST_PROMPT, JOURNAL_CAPTURE_PROMPT)
        + [
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS_REVIEW,
            "--disallowedTools",
            DISALLOWED_TOOLS_REVIEW,
            "--verbose",
            "--add-dir",
            str(SCRATCH_DIR),
            "--max-turns",
            "100",
        ]
        + claude_model_args(review_only=True)
        + claude_budget_args("20.00", review_only=True)
        + claude_mcp_args()
    )
    log_path = LOG_DIR / f"pr-{pr_number}-review.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[review-pr] PR #{pr_number}: starting, logging to {log_path}", flush=True)
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== PR #{pr_number} review started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env(review_only=True))
        log_handle.write(f"==== PR #{pr_number} review exited {result.returncode} ====\n")
    if result.returncode != 0:
        raise FlowFailed(result.returncode, cmd, log_path)
    print(f"[review-pr] PR #{pr_number}: exited {result.returncode}", flush=True)


def pr_review_activity_count(pr_number):
    """Return how many review bodies sit on a PR: submitted reviews, inline review
    comments and plain PR comments, summed. process_bot_review_pr() samples this before
    and after a run, because the exit status cannot answer the question that matters -
    `claude -p` exits 0 whether or not the posting step was actually permitted, so the
    count moving is the only available evidence that a review landed.
    """
    total = 0
    for endpoint in (f"repos/{REPO}/pulls/{pr_number}/reviews", f"repos/{REPO}/pulls/{pr_number}/comments", f"repos/{REPO}/issues/{pr_number}/comments"):
        result = subprocess.run(["gh", "api", endpoint, "--paginate", "--jq", "length"], capture_output=True, text=True, check=True)
        total += sum(int(page) for page in result.stdout.split())
    return total


def process_bot_review_pr(pr):
    """Run the BOT_REVIEW flow for one PR: /pr-review posts findings as a review,
    nothing here ever touches the PR's code. On success, remove BOT_REVIEW - the
    posted review is the artifact, there's no separate "done" state to track. A
    failed invocation swaps to BOT_FAILED instead, with an explanatory comment, as
    does a run that exits 0 without posting anything: PR #4758's review had every
    inline comment denied by the permission rules, still exited 0, and had BOT_REVIEW
    cleared - leaving no review, no BOT_FAILED, and nothing marking it for retry.

    A review that posted also tags the PR with its verdict (REVIEW_GREEN, REVIEW_AMBER or
    REVIEW_RED). The head commit is read before the review starts: if commits were pushed
    while it ran, the verdict describes code that has already changed, so no verdict label
    is applied and BOT_REVIEW is swapped for BOT_REVIEW_PENDING, so the new head is reviewed
    once the pushes have settled. Otherwise any BOT_REVIEW_PENDING is cleared with BOT_REVIEW,
    because the head it was waiting on has now been reviewed.
    """
    pr_number = pr["number"]
    print(f'[review-pr] PR #{pr_number}: "{pr["title"]}" - {pr_url(pr_number)}', flush=True)
    sync_repo()
    reset_scratch()

    try:
        head_before, _ = pr_head_and_labels(pr_number)
    except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError) as exc:
        print(f"[review-pr] PR #{pr_number}: could not read the head commit, the verdict will not be pinned to one: {exc}", flush=True)
        head_before = None

    try:
        before = pr_review_activity_count(pr_number)
    except subprocess.CalledProcessError as exc:
        print(f"[review-pr] PR #{pr_number}: failed to sample activity count before review: {exc}", flush=True)
        mark_pr_review_failed(pr_number, "Unable to sample PR review activity before running the review, so the result could not be verified.", exc)
        return

    try:
        review_pr(pr_number)
    except subprocess.CalledProcessError as exc:
        print(f"[review-pr] PR #{pr_number}: review failed: {exc}", flush=True)
        mark_pr_review_failed(pr_number, exc=exc)
        return

    try:
        after = pr_review_activity_count(pr_number)
    except subprocess.CalledProcessError as exc:
        print(f"[review-pr] PR #{pr_number}: failed to sample activity count after review: {exc}", flush=True)
        mark_pr_review_failed(pr_number, "The review run finished, but the activity count check failed, so it could not be verified that anything was posted.", exc)
        return

    if after <= before:
        print(f"[review-pr] PR #{pr_number}: exited cleanly but posted nothing, marking failed", flush=True)
        mark_pr_review_failed(pr_number, "The run exited cleanly but posted nothing, so the review step itself did not complete.")
        return

    try:
        head_after, current_labels = pr_head_and_labels(pr_number)
    except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError) as exc:
        print(f"[review-pr] PR #{pr_number}: could not re-read the PR after the review, skipping the verdict label: {exc}", flush=True)
    else:
        if head_before and head_after != head_before:
            print(f"[review-pr] PR #{pr_number}: new commits arrived during the review ({head_before[:9]} -> {head_after[:9]}), re-reviewing once the pushes settle", flush=True)
            defer_pr_review(pr_number)
            return
        label_review_verdict(pr_number, head_before, current_labels)
        if PENDING_REVIEW_LABEL in current_labels:
            remove_pending_review_label(pr_number)
    remove_pr_review_label(pr_number)


def cleanup_pr(pr_number, force=False):
    """Run the /pr-cleanup skill against a PR: address review feedback and CI
    failures, then commit and push - under the write-capable cleanup permission set.

    Deliberately not review_only: this is the flow that edits a maintainer's branch and
    pushes it, so it runs on the full Claude model rather than the review model. The worst
    outputs of 2026-09 came from here - overriding a contributor's deliberate spelling on
    circular evidence, and improvising a push to main after a fork branch refused one.
    """
    cmd = (
        [
            "claude",
            "-p",
            f"/pr-cleanup {pr_number} scratch={SCRATCH_DIR}" + (" force=true" if force else ""),
        ]
        + append_system_prompt(GH_API_ENDPOINT_FIRST_PROMPT, JOURNAL_CAPTURE_PROMPT)
        + [
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            ALLOWED_TOOLS_CLEANUP,
            "--disallowedTools",
            DISALLOWED_TOOLS_CLEANUP,
            "--verbose",
            "--add-dir",
            str(SCRATCH_DIR),
            "--max-turns",
            "150",
        ]
        + claude_model_args()
        + claude_budget_args("25.00")
        + claude_mcp_args()
    )
    log_path = LOG_DIR / f"pr-{pr_number}-cleanup.log"
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"[cleanup-pr] PR #{pr_number}: starting, logging to {log_path}", flush=True)
    with log_path.open("a") as log_handle:
        log_handle.write(f"\n==== PR #{pr_number} cleanup started {time.strftime('%Y-%m-%d %H:%M:%S')} ====\n")
        log_handle.flush()
        result = subprocess.run(cmd, cwd=str(CLONE_DIR), stdout=log_handle, stderr=subprocess.STDOUT, env=claude_env())
        log_handle.write(f"==== PR #{pr_number} cleanup exited {result.returncode} ====\n")
    if result.returncode != 0:
        raise FlowFailed(result.returncode, cmd, log_path)
    print(f"[cleanup-pr] PR #{pr_number}: exited {result.returncode}", flush=True)


def unfinished_cleanup_reason():
    """Return why a cleanup run that exited 0 did not actually finish, or "" if it did.

    Every path through /pr-cleanup ends with the clone clean and level with its upstream:
    fixes committed and pushed, or nothing to push. Exit status cannot tell those apart from a
    run that stopped early - PR #5216's cleanup exited 0 on 2026-09-26 with two files edited and
    a merge of origin/main unpushed, and BOT_CLEANUP was cleared as though it had finished. The
    clone's state is the evidence, the same way process_bot_review_pr() counts comments.
    """
    status = subprocess.run(["git", "-C", str(CLONE_DIR), "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, check=False)
    changed = [line for line in status.stdout.splitlines() if line.strip()]
    if changed:
        return f"The run exited cleanly but left {len(changed)} file(s) with uncommitted changes, so its fixes were never pushed. They are stashed in the bot's clone before the next flow runs."
    ahead = subprocess.run(["git", "-C", str(CLONE_DIR), "rev-list", "--count", "@{upstream}..HEAD"], capture_output=True, text=True, check=False)
    if ahead.returncode != 0:
        return "The run exited cleanly, but its branch has no upstream to compare against, so there is no evidence that anything was pushed."
    count = int(ahead.stdout.strip() or 0)
    if count:
        return f"The run exited cleanly but left {count} local commit(s) that were never pushed."
    return ""


# A PR cannot merge while a review thread is unresolved, so /pr-cleanup has to resolve the threads
# it has addressed - those a bot raised; a thread a person opened is left for them to resolve. GitHub only resolves a thread through GraphQL, and granting the cleanup flow
# "gh api graphql" would grant every mutation with it - merging or closing the PR included - because
# a permission rule cannot pin the query a command carries. Instead the skill lists the threads it
# addressed in this scratch file, and the daemon resolves them itself once the push is confirmed,
# the same hand-off as CLAIM_BLOCKED_FILENAME.
RESOLVED_THREADS_FILENAME = "resolved-threads.json"
REVIEW_THREADS_QUERY = (
    "query($owner: String!, $name: String!, $pr: Int!, $cursor: String) {"
    " repository(owner: $owner, name: $name) { pullRequest(number: $pr) {"
    " reviewThreads(first: 100, after: $cursor) { pageInfo { hasNextPage endCursor }"
    " nodes { id isResolved first: comments(first: 1) { nodes { databaseId body author { __typename } } } last: comments(last: 1) { totalCount nodes { body createdAt } } } } } } }"
)
RESOLVE_THREAD_MUTATION = "mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }"


def read_resolved_threads():
    """Return the set of review comment ids /pr-cleanup listed as addressed, or an empty set.

    The file holds {"comment_ids": [...]}, each the id of a thread's first comment - the id the
    skill replied to. Anything malformed resolves nothing, since leaving a thread open is safe.
    """
    path = SCRATCH_DIR / RESOLVED_THREADS_FILENAME
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return set()
    ids = data.get("comment_ids") if isinstance(data, dict) else None
    if not isinstance(ids, list):
        return set()
    return {value for value in ids if isinstance(value, int) and not isinstance(value, bool)}


def parse_github_time(value):
    """Return a GitHub ISO 8601 timestamp such as "2026-11-28T15:43:06Z" as epoch seconds, or None if it is missing or malformed."""
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


def is_raised_by_bot(thread):
    """Return True if a review thread's first comment came from a bot, so the bot may close it once fixed.

    The triage bot posts with a user account's credential, so its own findings are known by their
    disclosure line; a review app such as Copilot carries no such line but GitHub reports it as a
    Bot. A thread a person opened is theirs to resolve: they may not agree the fix is done.
    """
    if thread["first_author_type"] == "Bot":
        return True
    return thread["first_body"].lstrip().startswith((BOT_COMMENT_MARKER, BOT_REPLY_MARKER))


def is_bot_reply_since(thread, since):
    """Return True if a thread's newest comment is a reply the bot posted at or after `since` (epoch seconds).

    A reply, so a thread holding only the bot's own review comment does not count. Posted during this
    run, so a thread resolved earlier and then reopened by a reviewer without commenting is not
    resolved again on the strength of an old reply. Either disclosure line is accepted, because the
    appended prompt and the skill name both.
    """
    if thread["comment_count"] < 2 or thread["last_created"] is None or thread["last_created"] < since:
        return False
    return thread["last_body"].lstrip().startswith((BOT_REPLY_MARKER, BOT_COMMENT_MARKER))


def fetch_review_threads(pr_number):
    """Return every review thread on a PR as {"id", "resolved", "first_comment_id", "first_body", "first_author_type", "comment_count", "last_body", "last_created"} dicts.

    last_created is the newest comment's creation time in epoch seconds, or None if GitHub gave none.
    """
    owner, name = REPO.split("/")
    threads, cursor = [], None
    while True:
        cmd = ["gh", "api", "graphql", "-f", f"query={REVIEW_THREADS_QUERY}", "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"pr={pr_number}"]
        if cursor:
            cmd += ["-f", f"cursor={cursor}"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True)
        connection = json.loads(result.stdout)["data"]["repository"]["pullRequest"]["reviewThreads"]
        for node in connection["nodes"]:
            first, last = node["first"]["nodes"], node["last"]["nodes"]
            threads.append(
                {
                    "id": node["id"],
                    "resolved": node["isResolved"],
                    "first_comment_id": first[0]["databaseId"] if first else None,
                    "first_body": (first[0].get("body") or "") if first else "",
                    "first_author_type": ((first[0].get("author") or {}).get("__typename") or "") if first else "",
                    "comment_count": node["last"].get("totalCount") or 0,
                    "last_body": (last[0]["body"] or "") if last else "",
                    "last_created": parse_github_time(last[0].get("createdAt")) if last else None,
                }
            )
        if not connection["pageInfo"]["hasNextPage"]:
            return threads
        cursor = connection["pageInfo"]["endCursor"]


def resolve_addressed_threads(pr_number, since):
    """Resolve the review threads /pr-cleanup reported as addressed, and return how many it resolved.

    Called only after the run's push is confirmed, with `since` the run's start in epoch seconds. A
    listed thread stays open if it is already resolved, if a person raised it (is_raised_by_bot()):
    theirs to close once they agree, or if its newest comment is not a bot reply from this run
    (is_bot_reply_since()): a reviewer who has answered since may not agree the fix is done. Best effort: the fixes have landed, so a GitHub error here is logged rather than marking
    the run failed.
    """
    wanted = read_resolved_threads()
    if not wanted:
        return 0
    try:
        threads = fetch_review_threads(pr_number)
    except (subprocess.CalledProcessError, ValueError, KeyError, TypeError) as exc:
        print(f"[cleanup-pr] PR #{pr_number}: could not list review threads to resolve: {exc}", flush=True)
        return 0
    resolved = 0
    for thread in threads:
        if thread["resolved"] or thread["first_comment_id"] not in wanted:
            continue
        if not is_raised_by_bot(thread):
            print(f"[cleanup-pr] PR #{pr_number}: thread on comment {thread['first_comment_id']} was raised by a person, leaving it for them to resolve", flush=True)
            continue
        if not is_bot_reply_since(thread, since):
            print(f"[cleanup-pr] PR #{pr_number}: thread on comment {thread['first_comment_id']} has no bot reply from this run as its newest comment, leaving it open", flush=True)
            continue
        result = subprocess.run(["gh", "api", "graphql", "-f", f"query={RESOLVE_THREAD_MUTATION}", "-f", f"id={thread['id']}"], capture_output=True, text=True, check=False)
        if result.returncode == 0:
            resolved += 1
        else:
            print(f"[cleanup-pr] PR #{pr_number}: could not resolve thread on comment {thread['first_comment_id']}: {result.stderr.strip()}", flush=True)
    print(f"[cleanup-pr] PR #{pr_number}: resolved {resolved} of {len(wanted)} addressed review thread(s)", flush=True)
    return resolved


def process_new_issue(issue, state):
    """Triage one new issue. Returns False when the caller should stop for this poll cycle.

    Previously the triage call sat bare in the main loop, so a failure propagated out of the
    whole `try` and took the rest of the cycle with it: the same issue was retried on every
    poll forever, and the PR, review, cleanup and journal flows behind it never ran at all.
    #5004 did exactly that on 2026-09-08 - ten consecutive 60-turn runs, watermark stuck.

    Failures are counted instead. Below the limit we stop the issue loop and try again next
    cycle, because retrying genuinely works (#4899 and #5003 both passed on their third go)
    and because the watermark is a high-water mark - skipping ahead to a later issue would
    strand this one permanently. Once the attempts are spent the issue is marked and the
    watermark moves past it. Either way the rest of the poll cycle now runs.
    """
    number = issue["number"]
    print(f'[triage] issue #{number}: "{issue["title"]}" - {issue_url(number)}', flush=True)
    sync_repo()
    reset_scratch()
    attempts = state.setdefault("triage_attempts", {})
    try:
        triage(number)
    except subprocess.CalledProcessError as exc:
        count = attempts.get(str(number), 0) + 1
        attempts[str(number)] = count
        if count < TRIAGE_MAX_ATTEMPTS:
            print(f"[triage] issue #{number}: failed ({exc}) - attempt {count} of {TRIAGE_MAX_ATTEMPTS}, retrying next cycle", flush=True)
            save_state(state)
            return False
        print(f"[triage] issue #{number}: failed {count} times - marking it and moving on", flush=True)
        try:
            mark_triage_failed(number, count, exc)
        except subprocess.CalledProcessError as mark_exc:
            # Advancing matters more than the label. Letting this escape would abort the rest
            # of the poll cycle and leave the watermark behind - the precise failure this
            # function exists to prevent, at the one point we have already decided to move on.
            print(f"[triage] issue #{number}: could not label the failed triage ({mark_exc}) - moving on anyway", flush=True)
    attempts.pop(str(number), None)
    state["last_processed"] = number
    save_state(state)
    return True


def process_bot_cleanup_pr(pr):
    """Run the BOT_CLEANUP flow for one PR: address review feedback and CI failures,
    then remove the trigger label. A failed run swaps to BOT_FAILED instead, with an
    explanatory comment - and so does one that exits 0 having left its work uncommitted
    or unpushed (see unfinished_cleanup_reason()). A finished run then has its addressed
    review threads resolved (see resolve_addressed_threads()), since an unresolved thread
    blocks the merge.

    A PR still carrying BOT_REVIEW is left alone, label and all: the cleanup acts on the
    review's findings, so the review goes first and a later poll picks this PR up again.
    """
    pr_number = pr["number"]
    note_work()
    print(f'[cleanup-pr] PR #{pr_number}: "{pr["title"]}" - {pr_url(pr_number)}', flush=True)
    if "BOT_REVIEW" in {label["name"] for label in pr.get("labels", [])}:
        print(f"[cleanup-pr] PR #{pr_number}: BOT_REVIEW still pending - waiting for the review before cleaning up", flush=True)
        return
    if pr_head_is_fork(pr):
        print(f"[cleanup-pr] PR #{pr_number}: head branch is in a fork - not writable with this credential, skipping", flush=True)
        mark_pr_cleanup_unsupported(pr_number)
        return
    sync_repo()
    reset_scratch()
    force = has_force_label(pr.get("labels"))
    started = time.time()
    try:
        if force:
            cleanup_pr(pr_number, force=True)
        else:
            cleanup_pr(pr_number)
    except subprocess.CalledProcessError as exc:
        print(f"[cleanup-pr] PR #{pr_number}: cleanup failed: {exc}", flush=True)
        mark_pr_cleanup_failed(pr_number, exc=exc)
        return
    finally:
        if force:
            remove_force_label("pr", pr_number)
    blocked = read_claim_blocked()
    if blocked:
        print(f"[cleanup-pr] PR #{pr_number}: claimed by {blocked.get('holder')}, not started", flush=True)
        mark_pr_cleanup_claimed(pr_number, blocked)
        return
    reason = unfinished_cleanup_reason()
    if reason:
        print(f"[cleanup-pr] PR #{pr_number}: exited cleanly but did not finish - {reason}", flush=True)
        mark_pr_cleanup_failed(pr_number, reason)
        return
    resolve_addressed_threads(pr_number, started)
    remove_pr_cleanup_label(pr_number)


def exit_for_restart(state, update):
    """Save the state and exit with RESTART_EXIT_CODE, for the supervisor to start the new code."""
    save_state(state)
    print(f"[triage] {log_time()} updating: {DAEMON_RELPATH} changed on main ({LOADED_DAEMON_BLOB[:8]} -> {str(update)[:8]}) - exiting for the supervisor to restart it", flush=True)
    raise SystemExit(RESTART_EXIT_CODE)


def parse_args():
    """Parse the daemon's CLI arguments - --ollama and --ollama_review, to run
    'claude' invocations against an Ollama model instead of the default Claude model.
    """
    parser = argparse.ArgumentParser(description="Poll batpred issues/PRs and triage them with Claude Code.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--ollama",
        metavar="MODEL",
        help="Run every 'claude' invocation against an Ollama model served at "
        f"{OLLAMA_BASE_URL} instead of the default Claude model - e.g. --ollama glm-5.3-flash:cloud. "
        "Uses Ollama's Claude Code compatible endpoint (https://docs.ollama.com/integrations/claude-code); "
        "a :cloud-suffixed model is still routed through the local Ollama server, forwarded using this "
        "machine's `ollama signin` credentials rather than a separate API key.",
    )
    group.add_argument(
        "--ollama_review",
        metavar="MODEL",
        help="Like --ollama, but only for the read-only/review-ish flows - first-pass " "triage, follow-up review, PR review, PR cleanup. PR creation (/issue-pr, the " "flow that writes the actual fix) still runs on the default Claude model.",
    )
    parser.add_argument(
        "--memory_env",
        metavar="PATH",
        help=f"File holding the bot's AGENT_MEMORY_URL and AGENT_MEMORY_TOKEN for the shared-memory MCP server (default {MEMORY_ENV_FILE}). " "Only this file is read - AGENT_MEMORY_* in the environment is ignored. Absent: flows run without shared memory.",
    )
    return parser.parse_args()


def main():
    global OLLAMA_MODEL, OLLAMA_REVIEW_MODEL
    args = parse_args()
    OLLAMA_MODEL = args.ollama
    OLLAMA_REVIEW_MODEL = args.ollama_review

    if not CLONE_DIR.exists():
        raise SystemExit(f"Expected a git clone at {CLONE_DIR} - see setup steps before running this daemon.")
    print(f"[triage] {log_time()} started, daemon version {daemon_version() or 'unknown'}", flush=True)
    if OLLAMA_MODEL:
        print(f"[triage] using Ollama model {OLLAMA_MODEL!r} via {OLLAMA_BASE_URL} for every claude invocation", flush=True)
    elif OLLAMA_REVIEW_MODEL:
        print(f"[triage] using Ollama model {OLLAMA_REVIEW_MODEL!r} via {OLLAMA_BASE_URL} for review flows only (PR creation still uses Claude)", flush=True)

    write_mcp_config(args.memory_env)
    ensure_review_labels()
    state = load_state()
    while True:
        try:
            for issue in fetch_new_issues(state["last_processed"]):
                if not process_new_issue(issue, state):
                    # Retry pending on this issue. Stop the issue loop to keep the watermark
                    # ordering intact, but fall through to the flows below rather than
                    # abandoning the whole cycle.
                    break
            for issue in fetch_bot_pr_issues():
                process_bot_pr_issue(issue)
            # Before the BOT_REVIEW poll, so a woken issue is reviewed in this same cycle.
            for issue in fetch_waiting_for_user_issues():
                wake_waiting_issue(issue)
            for issue in fetch_bot_review_issues():
                process_bot_review_issue(issue)
            process_me_too_comments(state)
            # Before the BOT_REVIEW poll, so a PR whose pushes have settled is reviewed this cycle.
            promote_quiet_pending_reviews(state)
            # Reviews before cleanups, so a PR carrying both is reviewed and cleaned up in
            # the same cycle; process_bot_cleanup_pr() holds any PR whose review is pending.
            for pr in fetch_bot_review_prs():
                process_bot_review_pr(pr)
            for pr in fetch_bot_cleanup_prs():
                process_bot_cleanup_pr(pr)
            today = time.strftime("%Y-%m-%d")
            if should_flush_journal(state, today):
                # Sync first: it can raise RestartRequested, and a date stamped before it would
                # skip today's flush in the restarted daemon. Then stamp the date before
                # running, not after: a flush that fails would otherwise be retried on every
                # poll for the rest of the day. The queue survives a failure, so the findings
                # just wait for tomorrow.
                sync_repo()
                note_work()
                state["last_journal_flush"] = today
                save_state(state)
                flush_journal(today, prepare_journal_branch(today))
        except subprocess.CalledProcessError as exc:
            print(f"[triage] error: {exc}", flush=True)
        except RestartRequested as update:
            exit_for_restart(state, update)
        try:
            check_for_update()
        except RestartRequested as update:
            exit_for_restart(state, update)
        report_idle()
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
