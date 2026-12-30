# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""
Keep the Tesla token helpers in docs/inverter-tesla.md consistent with each other (issue #6784).

The manual Tesla Powerwall setup stores the Fleet API access and refresh tokens split across
input_text helpers, because Home Assistant caps an input_text at 255 characters. The same split
is written out by hand in the helper definitions, the two token automations, the refresh REST
payload and every Authorization header. When Tesla's tokens grew past what those helpers could
hold, the assembled token was cut short and every Tesla API call failed with
`401 invalid bearer token`. A template that misses a part fails the same way, silently.
"""

import os
import re

import yaml

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
DOC_PATH = os.path.join(REPO_ROOT, "docs", "inverter-tesla.md")

# Home Assistant's own limit on the length of an input_text value
HA_INPUT_TEXT_MAX = 255

# Length of the access token in issue #6784, which the five-part split could not hold
OBSERVED_TOKEN_LENGTH = 1421

TOKEN_KINDS = ("access", "refresh")

HELPER_RE = re.compile(r"^tesla_(access|refresh)_token_part(\d+)$")
# A Jinja expression that reads token parts back out of the helpers
JINJA_RE = re.compile(r"\{\{(.*?)\}\}", re.S)
READ_PART_RE = re.compile(r"states\('input_text\.tesla_(access|refresh)_token_part(\d+)'\)")
# An input_text.set_value that stores one slice of a token into one part
WRITE_PART_RE = re.compile(r"entity_id: input_text\.tesla_(access|refresh)_token_part(\d+)\s*\n\s*data:\s*\n\s*value: \"\{\{ ([^\[\"]+?)\[(\d*):(\d*)\] \}\}\"")
HELPER_COUNT_RE = re.compile(r"Create (\d+) input_text helpers")


def _read_doc():
    """Return the text of the Tesla docs page."""
    with open(DOC_PATH, "r") as handle:
        return handle.read()


def _load_input_text_block(text):
    """Return the input_text helper definitions from the docs as a dict, or None if absent."""
    for block in re.findall(r"```yaml\n(.*?)```", text, re.S):
        try:
            parsed = yaml.safe_load(block)
        except yaml.YAMLError:
            continue
        if isinstance(parsed, dict) and "input_text" in parsed:
            return parsed["input_text"] or {}
    return None


def _check_helpers(text, helpers):
    """Check the helper definitions, returning (failed, parts per kind, max length per part)."""
    failed = False
    parts = {kind: [] for kind in TOKEN_KINDS}
    max_length = {}
    for name, config in helpers.items():
        match = HELPER_RE.match(name)
        if not match:
            continue
        kind, index = match.group(1), int(match.group(2))
        parts[kind].append(index)
        max_length[(kind, index)] = int((config or {}).get("max", 100))
        if max_length[(kind, index)] > HA_INPUT_TEXT_MAX:
            print("ERROR: helper {} has max {} but Home Assistant caps an input_text at {}".format(name, max_length[(kind, index)], HA_INPUT_TEXT_MAX))
            failed = True

    for kind in TOKEN_KINDS:
        parts[kind].sort()
        if not parts[kind] or parts[kind] != list(range(1, len(parts[kind]) + 1)):
            print("ERROR: {} token helpers are not a contiguous part1..partN set: {}".format(kind, parts[kind]))
            failed = True
    if parts["access"] != parts["refresh"]:
        print("ERROR: access token has {} parts but refresh token has {}".format(len(parts["access"]), len(parts["refresh"])))
        failed = True

    count = HELPER_COUNT_RE.search(text)
    if not count:
        print("ERROR: docs no longer say how many input_text helpers to create")
        failed = True
    elif int(count.group(1)) != len(helpers):
        print("ERROR: docs say to create {} input_text helpers but the example defines {}".format(count.group(1), len(helpers)))
        failed = True
    return failed, parts, max_length


def _check_reads(text, parts):
    """Check every template that reassembles a token concatenates every part, in order."""
    failed = False
    reads = 0
    for expression in JINJA_RE.findall(text):
        found = READ_PART_RE.findall(expression)
        if not found:
            continue
        reads += 1
        kinds = set(kind for kind, _ in found)
        if len(kinds) != 1:
            print("ERROR: one template mixes access and refresh token parts: {}".format(found))
            failed = True
            continue
        kind = kinds.pop()
        order = [int(index) for _, index in found]
        if order != parts[kind]:
            print("ERROR: a template reassembles the {} token from parts {} but the helpers define {}".format(kind, order, parts[kind]))
            failed = True
    if reads == 0:
        print("ERROR: found no template that reassembles a token, the docs scan must be broken")
        failed = True
    return failed


def _check_writes(text, parts, max_length):
    """Check every automation that stores a token slices it into every part without losing any of it."""
    failed = False
    writes = {}
    for kind, index, source, start, end in WRITE_PART_RE.findall(text):
        writes.setdefault(source.strip(), []).append((kind, int(index), start, end))
    if not writes:
        print("ERROR: found no automation that stores a token, the docs scan must be broken")
        return True

    for source, slices in writes.items():
        kinds = set(kind for kind, _, _, _ in slices)
        if len(kinds) != 1:
            print("ERROR: {} is written into both access and refresh token parts".format(source))
            failed = True
            continue
        kind = kinds.pop()
        indexes = [index for _, index, _, _ in slices]
        if indexes != parts[kind]:
            print("ERROR: {} is stored into parts {} but the helpers define {}".format(source, indexes, parts[kind]))
            failed = True
            continue

        position = 0
        capacity = 0
        for position_in_list, (_, index, start, end) in enumerate(slices):
            last = position_in_list == len(slices) - 1
            if int(start or 0) != position:
                print("ERROR: {} part{} starts at {} but the previous part ended at {}, so characters are lost or repeated".format(source, index, start or 0, position))
                failed = True
            if end == "":
                if not last:
                    print("ERROR: {} part{} takes the rest of the token but is not the last part".format(source, index))
                    failed = True
                width = max_length[(kind, index)]
            else:
                width = int(end) - int(start or 0)
                if width > max_length[(kind, index)]:
                    print("ERROR: {} part{} stores {} characters but its helper holds only {}".format(source, index, width, max_length[(kind, index)]))
                    failed = True
            capacity += min(width, max_length[(kind, index)])
            position = int(end) if end != "" else position + width

        if capacity < OBSERVED_TOKEN_LENGTH:
            print("ERROR: {} can store at most {} characters, less than the {} character token seen in issue #6784".format(source, capacity, OBSERVED_TOKEN_LENGTH))
            failed = True
        else:
            print("Test: {} stores up to {} characters across {} parts".format(source, capacity, len(slices)))
    return failed


def test_docs_tesla_token_parts(my_predbat):
    """Check the Tesla docs store and reassemble the API tokens through one consistent set of helpers."""
    print("**** Running Tesla token helper docs tests ****")
    text = _read_doc()

    helpers = _load_input_text_block(text)
    if helpers is None:
        print("ERROR: docs/inverter-tesla.md no longer contains an input_text helper example to check")
        return True

    failed, parts, max_length = _check_helpers(text, helpers)
    failed |= _check_reads(text, parts)
    failed |= _check_writes(text, parts, max_length)

    if failed:
        print("ERROR: test_docs_tesla_token_parts FAILED")
    else:
        print("test_docs_tesla_token_parts PASSED")
    return failed
