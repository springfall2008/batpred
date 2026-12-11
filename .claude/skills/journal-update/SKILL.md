---
name: journal-update
description: Fold the triage bot's queued findings into the debug journal, re-check the journal against what has merged since, and open a pull request for a maintainer to merge.
allowed-tools: You can read anything in this repo and the queue directory, but you may only edit two files - the debug journal and the cspell dictionary. You can run pre-commit, commit to the bot/debug-journal-* branch the daemon checked out for you, and push that branch; the daemon opens the pull request. You cannot merge or close it, and you cannot push to main.
---

# Journal Update

You maintain `tools/debug-journal.md` — the file every triage, PR-review and PR-cleanup run reads before forming a hypothesis. Each of those runs can leave a finding in a queue directory; once a day you fold the queue in and open a PR.

Arguments: `queue=<dir> limit=<n> branch=<name> base=<name>`. Every `*.md` directly in that directory is one candidate. `<queue>/processed/` is the archive of candidates already folded in — read it for context if you like, but never treat it as new input.

**You are already on `branch`; stay on it.** The daemon checked it out before starting you. When `base` is `main`, it starts from main. Otherwise `base` is the newest journal PR still waiting for review, and your branch is stacked on it. That keeps the daily PRs from conflicting with each other. It also means the journal in front of you already includes the findings still waiting in that PR, so a candidate it covers is a duplicate to drop. Do not check out main or create another branch: that would unstack the PR, and the next merge would conflict again.

**Take only the first `limit` candidates, in plain filename sort order, and leave the rest alone.** The daemon archives exactly that slice once your PR is open, so folding in a different set means the ones you skipped get archived unread while the ones you added get offered again tomorrow. A backlog is normal and drains a slice per day; it is not a reason to reach past the limit. Say in the PR body how many were left queued.

**The journal being wrong is worse than it being stale.** Every later run trusts it, so a confidently wrong entry propagates into comments posted to real reporters. One entry recently asserted a credential leak that had already been fixed; left alone it would have had a triage run tell a reporter to rotate keys that never leaked. Your job is as much deleting and correcting as adding.

## 1. Read the current journal

Read it end to end before touching anything. You need to know what is already covered — most candidates restate something the journal says, and the right outcome for those is to drop them, or to sharpen the existing entry rather than add a second one.

Note its own "What belongs here" and "Adding to this file" sections: keep techniques and traps, one-line device or API facts, and short dated findings that explain a class of report; leave per-issue narrative (what was tried, the fix, rejected alternatives) to the PR and issue. Each entry is a symptom (the log line verbatim, or what the reporter sees), the fact or mechanism behind it, and where to start (a function or config item), plus the issue number. No file paths or line numbers: the area heading names the module, and a citation that has drifted onto unrelated code misleads more than none. Strip any that a candidate carries when you fold it in.

## 2. Verify every candidate against current main

A candidate is a claim made during one investigation, at whatever commit was checked out then. Before it goes in:

```bash
git fetch origin main && git log --oneline -1 origin/main
```

For each candidate, check the claim still holds — grep the symbol it names, read the function, check whether a merge has since fixed or contradicted it. Then choose:

**When `base` is not `main`, the code in your working tree is as old as that pending PR, so check claims against `origin/main`, not the files on disk.** Use `git grep <symbol> origin/main` and `git show origin/main:<path>`. The journal file on disk is still the one to edit.

- **Fold it in** — add it as one bullet under the right heading (the area's `###` heading under "Per-integration notes", or the topic heading under "Symptom → first place to look"), rewritten in the journal's voice. Prefer sharpening an existing bullet to adding one. Say what was verified and how.
- **Rewrite it** — the observation is real but the explanation was wrong or has been overtaken.
- **Drop it** — already covered, unverifiable, fixed since, or a per-issue narrative that belongs in the PR or issue rather than the journal. Dropping is a normal outcome; say so in the PR body with the reason.

Anything the candidate flagged as suspected rather than verified stays marked that way, or comes out. Do not upgrade a hypothesis to a fact because it reads well.

## 3. Re-check the journal against what has merged since

This is the half that keeps the file honest, and it is not optional.

```bash
git log --oneline --since="2 weeks ago" origin/main
```

Look for merges touching areas the journal makes claims about. For each, ask whether an existing entry is now wrong: a bug it calls "still live" that has been fixed, a line citation that has drifted onto unrelated code, a `confirmed on main (checked ...)` that a later merge has invalidated. Correct those in the same PR, and say plainly in the body which entries changed and why.

If a fix has landed, say so and keep the mechanism — "this was the bug, it was fixed in PR #N" is useful to a reader holding an older log. Cut the entry down to that rather than leaving the full story, and do not simply delete it. Where the code an entry describes has since changed, correct or delete the entry; do not leave it marked stale. Once a fix is more than about six weeks old and nothing still trips over the mechanism, delete the bullet: old logs that need it are rare by then, and the issue and PR still hold the story.

Keep the file compact, because every flow reads it end to end. One fact per bullet, a few hundred characters at most, and no line longer than the Read tool shows in full (2000 characters). The 730KB journal of November 2026 made this flow run out of turns just reading it. If the file has passed about 150KB, or an area's notes have grown past about 3KB, consolidate the largest areas in the same PR: merge overlapping bullets and retire old fixed-bug entries. Say in the body what you consolidated.

## 4. Spelling

New vendor and firmware terms will fail the cspell hook. Add genuine terms to `.cspell/custom-dictionary-workspace.txt`; reword ordinary English rather than adding it. The file is auto-sorted by a hook, so re-stage it after running pre-commit.

## 5. Quality gate

```bash
./run_pre_commit
```

Docs-only changes still have to pass cspell and markdownlint. Do not skip it.

## 6. Commit, push, and write the PR body

On the `branch` you were given, which is already checked out:

```bash
git add tools/debug-journal.md .cspell/custom-dictionary-workspace.txt
git commit -m "docs(debug-journal): <what changed>"
git push -u origin <branch>
```

Commit only today's work on top of what is there. Never rewrite or force-push the commits underneath, which belong to the pending PR you are stacked on.

**You do not open the pull request — the daemon opens it as soon as it sees the branch,** against `base`, and adds the merge-order note itself. You write its body, by editing `journal-pr-body.md` in the scratch directory your prompt puts in scope, replacing the placeholder line with the whole body.

Use the Edit tool for that, not a shell command. Tool parameters carry newlines and quoting without any escaping to get wrong, whereas a body assembled in the shell has to survive both the permission matcher and your own quoting — which is how an earlier flush ended up shipping a one-line body promising a per-candidate list that never arrived (PR #5011). Writing the file also means the daemon can open the PR even if this step is skipped.

The body must open with a line disclosing it is automated, then list, per candidate, what you folded in, rewrote or dropped **and why** — that list is what makes the PR reviewable in a couple of minutes instead of requiring a full re-read of the diff. Name every existing entry you corrected separately, with the merge that invalidated it.

Never put a closing keyword (fix, fixes, fixed, close, closes, closed, resolve, resolves, resolved) directly before an issue or PR reference, in the PR body or in your commit message. GitHub closes whatever it points at when this PR merges: "#6301 (fix #4756)" in #6452's body closed the unmerged PR #4756. Write "#6301, the fix proposed in #4756" instead. The daemon puts any such reference in backticks as a backstop, which also removes its link.

If you leave the placeholder alone the PR still opens, with a stub body pointing at the run log, so the work is never lost — but the review is far harder. Write the body.

Do not merge it. A human merge is the review gate on this file.

## 7. If there is nothing worth landing

If every candidate is a duplicate or fails verification, and nothing in the journal needs correcting, open no PR. Say so in your final message. An empty day is a perfectly good outcome and much better than a PR that adds noise to the file every other flow depends on.
