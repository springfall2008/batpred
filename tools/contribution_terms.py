#!/usr/bin/env python3
"""Decide whether a pull request has accepted the contribution terms (License.md clause 8).

Used by .github/workflows/contribution-terms.yml, which records the result as the
contribution-terms commit status on the PR's head commit. A PR passes when its description
has the contribution terms checkbox ticked. The repository owner (who is the Licensor, and
whose account the triage bot opens PRs under) and bot accounts are exempt. When the box is
missing altogether, it also gives the comment the workflow posts to ask the author for it.

Usage: contribution_terms.py <pull request JSON file> <repository owner>
       contribution_terms.py --marker
Prints {"state": "success" | "pending", "description": "...", "comment": "..." | null} as JSON,
or the marker that starts the comment.

The PR description is untrusted input: it is only ever read from the JSON file here, never
passed through a shell.
"""

import json
import re
import sys

# The words that identify the contribution terms checkbox: the consent statement itself, so a
# ticked note that only mentions clause 8 does not count. The PR template and docs/developing.md
# carry the full line; only this part has to match, ignoring case and spacing
TERMS_PHRASE = "I agree that this contribution is made under clause 8 of the Predbat licence"

# The full checkbox line, as the PR template has it, for a PR opened without the template
CHECKBOX_LINE = "- [ ] I agree that this contribution is made under clause 8 of the Predbat licence (License.md), and that it is my own work or I have the right to submit it."

# Starts the comment that asks for a missing box, so the workflow can see it has already asked
COMMENT_MARKER = "<!-- predbat-contribution-terms -->"

# {mention} is a comma and the PR author's @login, or empty
COMMENT = (
    COMMENT_MARKER
    + """
Thanks for the pull request{mention}! Its description is missing the contribution terms checkbox, and the PR can't be merged until the terms are accepted. They are in clause 8 of the [Predbat licence](https://github.com/springfall2008/batpred/blob/main/License.md).

Please read the terms and, if you agree, edit the PR description, paste this at the end and save it:

```text
## Contribution terms

"""
    + CHECKBOX_LINE
    + """
```

Then tick the box in the description yourself, or change `[ ]` to `[x]` before you save. Only a box in the PR description counts, not one in a comment. The `contribution-terms` check then updates on its own, with no need to push anything.
"""
)

# GitHub caps a commit status description at 140 characters
MAX_DESCRIPTION = 140

HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# A Markdown task list item: "- [x] text" or "* [X] text", optionally indented
TASK_ITEM = re.compile(r"^\s*[-*+]\s+\[([ xX])\]\s+(.*)$")
# A line that starts a new block rather than continuing a wrapped list item: another list item,
# a heading, a block quote or a code fence
NEW_BLOCK = re.compile(r"^\s*([-*+]\s|\d+[.)]\s|#|>|```|~~~)")


def normalise(text):
    """Return `text` in lower case with runs of whitespace collapsed to one space."""
    return " ".join(text.lower().split())


def task_items(body):
    """Return (mark, text) for each task list item in `body`, outside HTML comments.

    A wrapped item's continuation lines (the non-blank lines after it, up to the next blank line
    or block) are joined onto its text, as Markdown renders them, so a consent line that was
    hard-wrapped when it was pasted still reads as one item.
    """
    items = []
    for line in HTML_COMMENT.sub("", body).splitlines():
        match = TASK_ITEM.match(line)
        if match:
            items.append([match.group(1), match.group(2)])
        elif items and items[-1] is not None and line.strip() and not NEW_BLOCK.match(line):
            items[-1][1] += " " + line
        elif items and items[-1] is not None:
            items.append(None)
    return [tuple(item) for item in items if item is not None]


def find_checkbox(body):
    """Return True if the terms checkbox is ticked, False if it is present but not ticked, None if it is missing.

    Text inside HTML comments does not count, so a ticked box hidden in a comment is ignored.
    If the box appears more than once, any ticked copy counts.
    """
    if not body:
        return None
    found = None
    for mark, text in task_items(body):
        if normalise(TERMS_PHRASE) not in normalise(text):
            continue
        if mark in "xX":
            return True
        found = False
    return found


def decide(pr, owner):
    """Return (state, description) for the contribution-terms status of pull request `pr`."""
    user = pr.get("user") or {}
    login = user.get("login") or ""
    if login == owner:
        state, description = "success", f"Opened by {owner}, the Licensor - no contribution terms needed"
    elif user.get("type") == "Bot" or login.endswith("[bot]"):
        state, description = "success", f"Opened by the bot {login} - no contribution terms needed"
    else:
        ticked = find_checkbox(pr.get("body"))
        if ticked:
            state, description = "success", "Contribution terms accepted (License.md clause 8)"
        elif ticked is False:
            state, description = "pending", "Tick the contribution terms box in the PR description to accept License.md clause 8"
        else:
            state, description = "pending", "Add the contribution terms checkbox to the PR description and tick it - see docs/developing.md"
    return state, description[:MAX_DESCRIPTION]


def comment_for(pr, owner):
    """Return the comment asking the author of `pr` to add the terms checkbox, or None if there is nothing to ask.

    Only a missing box needs the comment: an unticked one is already in front of the author. A closed
    PR gets none, because editing an old description also runs the workflow.
    """
    if pr.get("state") != "open" or decide(pr, owner)[0] == "success" or find_checkbox(pr.get("body")) is not None:
        return None
    login = (pr.get("user") or {}).get("login")
    return COMMENT.format(mention=f", @{login}" if login else "")


def main(argv):
    """Read the PR JSON file named in argv and print the verdict as JSON, or print the comment marker."""
    if argv[1:] == ["--marker"]:
        print(COMMENT_MARKER)
        return
    if len(argv) != 3:
        sys.exit("usage: contribution_terms.py <pull request JSON file> <repository owner> | --marker")
    with open(argv[1], encoding="utf-8") as handle:
        pr = json.load(handle)
    state, description = decide(pr, argv[2])
    print(json.dumps({"state": state, "description": description, "comment": comment_for(pr, argv[2])}))


if __name__ == "__main__":
    main(sys.argv)
