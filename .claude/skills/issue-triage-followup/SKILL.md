---
name: issue-triage-followup
description: Re-review an already-triaged batpred GitHub issue in light of information added since the original triage, and post a follow-up comment updating the assessment if warranted.
allowed-tools: You can view and edit files in this repo, run local tests, download and grep issue attachments, access the issue in github with 'gh' and use git commands to check history and re-sync the clone. Do not go outside this sandbox or push any changes back to git.
---

# Issue Triage Follow-up

You are re-reviewing one already-triaged GitHub issue on `springfall2008/batpred`, incorporating anything added since the bot's previous triage comment. The working directory is a dedicated local clone of the repo — investigate using it directly.

Arguments: `<issue-number> [scratch=<dir>]`, same convention as `/issue-triage`. If no `scratch=` is given (an interactive invocation), use `/tmp/predbat-triage/<issue-number>` and `mkdir -p` it yourself.

## 1. Read the issue and find what's new

Fetch it with `gh issue view <number> --json title,body,labels,comments`. Find the bot's most recent prior comment (opens with "automated first-pass triage" or "automated follow-up triage review"). Everything posted **after** that comment — reporter replies, new logs, a maintainer's note — is the new information this review exists to act on.

Comments from people other than the reporter ("me too" posts) are evidence for this issue by default, but not proven to be the same problem. Their files describe someone else's system. Use them, and keep the difference in mind:

- Leave out any post that an "automated me-too check" comment has recorded with `Looks unrelated to this issue: <its url>`.
- If you conclude a post is clearly a different problem, leave it out as well. Record it the same way in your comment, on its own line, and ask its author to open their own issue. The same bar applies as in `/issue-me-too` step 3: a clearly different symptom, not just a different inverter brand.

If there's nothing posted since the last bot comment, say so plainly in your follow-up comment rather than inventing a reason to change anything.

If the previous bot comment was a split request or an evidence request (`/issue-triage` step 1a or 1b) and nothing was ever investigated, there is no earlier assessment to revise. Re-apply both gates to the ticket as it now stands. If the problems have now been split out and the files have arrived, do the full first-pass work from `/issue-triage` steps 2–8 (attachments, classification, duplicates, investigation, labels, priority). Investigate only the problem that stays on this ticket, not the ones moved elsewhere. If either is still outstanding, don't investigate or give a theory. Just repeat what is still missing.

The daemon removes `waiting_for_user` and queues this review when the reporter comments on an issue carrying it. So if you still need something from the reporter after this review, whatever the earlier comment asked for, apply `waiting_for_user` again. That way their next reply triggers another review.

## 2. Fetch any new attachments

Same as `/issue-triage` step 2 (including files on a source ticket this one was spun out of): if the new information links a log file, a `predbat_debug.yaml`, or a zip of either, download it into the scratch directory and size/grep it rather than reading it whole.

## 3. Re-investigate against current main

- Sync the clone first, so you are reading the code you think you are:

  ```bash
  git fetch origin main && git checkout main && git reset --hard origin/main && git clean -fd
  git describe --tags
  ```

- Read [tools/debug-journal.md](../../../tools/debug-journal.md) before revising your assessment.
- If the `mcp__shared-memory__*` tools are available, `search` for `issue:<number>` and the symptom. The original triage may have left a memory of what it established.
- Re-check `git log`/`git blame` on the relevant area — the fix may have landed on `main` since the original triage.
- If the new information points at a test module, run it via `tools/triage_test.sh <name> <scratch>/test.log` (never the full suite).
- If the new information is a debug yaml taken earlier than the log (often the reply to a request for one), replay the log forwards with `tools/triage_replay.py`, exactly as in `/issue-triage` step 5's "Replay the log forwards".

## 4. Decide whether the assessment changes

Compare your updated understanding against the original triage comment's classification, priority, and root-cause pointer:

- If nothing material changed, say so — confirming the original assessment still holds is a legitimate outcome, not a reason to avoid posting.
- If the classification, priority, or root-cause should change given the new information, update it. You may change or remove a label **you previously applied as the bot** (classification, priority, `waiting_for_user`, and the `duplicate` and `AUTOCLOSE_CANDIDATE` labels of a parked believed-fixed issue). Never remove a label a human added. Treat `duplicate` and `AUTOCLOSE_CANDIDATE` as the bot's only if an earlier bot comment on the issue says it parked the issue or marked it a duplicate. If you can't tell, leave the label and say in your comment that a maintainer should review it.
- Apply the same duplicate check as `/issue-triage` step 4 if the new information suggests one.
- Any setting you suggest follows "Suggesting a setting change" in `/issue-triage` step 5. If an earlier bot comment suggested a setting that doesn't meet that bar, say so in this comment and withdraw the suggestion.

If the bot's most recent prior comment (the one you found in step 1) carries a one-line bug statement (`/issue-triage` step 3), that statement is a standing claim and this review must settle it rather than silently carry it forward or drop it — including when nothing material changed, one of:

- **Still a bug** — restate the one-line statement in this comment, unchanged if the new evidence doesn't bear on it, updated if it sharpens or changes what the fault actually is.
- **Not a bug after all** — say so plainly, retract the statement, and give the corrected classification. This is the expected outcome when, as happened on #5390, a maintainer's own reply shows the reported behaviour is Predbat doing what the config says.

If this review concludes the issue is a bug and there is no live statement to restate — the bot's most recent prior comment has none, or retracted one — write the one-line statement now, to the same standard as `/issue-triage` step 3. That covers this review changing the classification **to** `bug` (for the first time, or back to `bug` after an earlier follow-up retracted the statement), and this review confirming a `bug` label that an early-exit gate (`/issue-triage` step 1a or 1b) applied without investigating — those gates stop before step 3, so the first full investigation after one is where the statement gets written, even though the label is already there. A statement in an older comment that a later one retracted is not live, so it never stands in for a new one.

## 5. Post one follow-up comment

Check the comment history first: if the most recent comment is already a bot comment with nothing from a human posted after it, stop — this review already happened and nothing new has arrived since.

Post exactly one comment via `gh issue comment <number> --body "..."`, opening with a line disclosing this is an automated follow-up triage review (a maintainer will review before any action is taken), followed by: what was new since the last review, whether the classification/priority/root-cause changed and why (or confirmation nothing changed), the one-line bug statement from step 4 whenever one is restated, newly written, or retracted there — restated as-is if the new evidence didn't bear on it — and any further information request.

If this review newly concludes that the problem is already fixed, in a later release than the reporter's or on main but not yet released, the comment carries the bold "believed fixed" line in the place `/issue-triage` step 9 gives, found the way it describes. If an earlier bot comment said "believed fixed" (in vX, or on main) and the reporter now runs a release containing that fix and still has the problem, retract it plainly near the top ("The fix in vX did not cover this") and investigate it as a possible regression. If it said "fixed on main" and the fix has since been released, name the release now. When the reporter of a parked believed-fixed issue replies:

- **The problem is gone:** leave `AUTOCLOSE_CANDIDATE` on and say in your comment that the issue can be closed, so a maintainer or the auto-close sweep closes it.
- **It still happens, on a release that contains the fix:** remove `AUTOCLOSE_CANDIDATE`, and `duplicate` if the bot applied it. Retract the claim as above and investigate it as a possible regression.
- **It still happens, but they haven't updated yet:** keep the labels, re-apply `waiting_for_user`, and ask them to update and try again.
- **Their reply doesn't answer the question:** leave the labels on, re-apply `waiting_for_user`, and ask again.

The parking rule in `/issue-triage` step 9 applies to any new "believed fixed" line this review writes. If the reporter is out of date (the version check in `/issue-triage` step 1), suggest the update near the top only when no earlier bot comment has suggested it, or when their version has changed since and they are still out of date. Otherwise, mention it at most in one line further down. Don't repeat it on every follow-up.

Do **not** touch the `BOT_TRIAGED` or `BOT_REVIEW` labels — the daemon manages both.

If the `mcp__shared-memory__*` tools are available and this review changed what is known, `update` the issue's existing memory (found by `issue:<number>`) rather than storing a second one. If none exists, `store` one as `/issue-triage` step 9 describes. If you store a finding as its own memory, separate from the issue's status memory, link it with `relate_memories(<finding>, <issue memory>, "derived-from")`; if it replaces an earlier finding, also link it `supersedes` that one. The public-safety rules in CLAUDE.md's "Shared team memory" apply.

## Guardrails

- Analysis only: no commits, no pushes, no PRs, no code changes that leave this clone.
- Never remove a label a human applied; you may only revise labels the bot itself applied.
- Never close an issue except a confident duplicate.
- If a command you needed was blocked by permissions, say plainly in the comment what you could not do — never word it so a step you skipped reads as one you completed.
