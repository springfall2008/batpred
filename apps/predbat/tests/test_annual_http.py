# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long

"""Tests for the shared JSON-over-HTTP helper behind the annual prediction tool's fetchers."""

import aiohttp
from unittest.mock import patch

from annual_http import fetch_json
from tests.test_infra import run_async, create_aiohttp_mock_response, create_aiohttp_mock_session


class LineCollector:
    """Collects the log lines fetch_json emits so tests can assert on the warning wording.

    Behaves like a list (len(), indexing) so assertions read the same as elsewhere in the suite.
    """

    def __init__(self):
        """Start with an empty line list."""
        self.lines = []

    def __call__(self, line):
        """Append one log line, matching the log callables the fetchers pass in."""
        self.lines.append(line)

    def __len__(self):
        """Return the number of log lines collected."""
        return len(self.lines)

    def __getitem__(self, index):
        """Return the log line at the given index."""
        return self.lines[index]


def test_annual_http(my_predbat):
    """Verify fetch_json's success, bad-status and exception paths, with and without a caller session."""
    failed = False
    print("**** Testing annual_http fetch_json ****")

    print("Test: a 200 response with a caller-supplied session returns the decoded JSON and passes the request through")
    lines = LineCollector()
    session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data={"rates": [1, 2, 3]}))
    result = run_async(fetch_json("https://api.test/rates", lines, "Test request", {"accept": "application/json"}, 12.5, session=session))
    if result != {"rates": [1, 2, 3]}:
        print("  ERROR: expected the decoded JSON back, got {}".format(result))
        failed = True
    if len(session.get.call_args_list) != 1:
        print("  ERROR: expected exactly one GET, got {}".format(session.get.call_args_list))
        failed = True
    else:
        args, kwargs = session.get.call_args_list[0]
        if args and args[0] != "https://api.test/rates":
            print("  ERROR: GET was issued at {}, expected the requested URL".format(args[0]))
            failed = True
        if kwargs.get("headers") != {"accept": "application/json"}:
            print("  ERROR: headers were not passed through, got {}".format(kwargs.get("headers")))
            failed = True
        timeout = kwargs.get("timeout")
        if not isinstance(timeout, aiohttp.ClientTimeout) or timeout.total != 12.5:
            print("  ERROR: timeout was not a ClientTimeout(total=12.5), got {}".format(timeout))
            failed = True

    print("Test: a 201 response is treated as success, like the real Octopus creation endpoints")
    lines = LineCollector()
    session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=201, json_data={"created": True}))
    result = run_async(fetch_json("https://api.test/create", lines, "Test request", None, 5, session=session))
    if result != {"created": True} or lines.lines:
        print("  ERROR: a 201 must return the payload and log nothing, got {} and {}".format(result, lines))
        failed = True

    print("Test: a non-200/201 status returns None and logs the caller's prefix with the status")
    lines = LineCollector()
    session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=404, json_data={"error": "nope"}))
    result = run_async(fetch_json("https://api.test/missing", lines, "Octopus rate request", None, 5, session=session))
    if result is not None:
        print("  ERROR: a 404 must return None, got {}".format(result))
        failed = True
    if len(lines.lines) != 1 or "Octopus rate request" not in lines.lines[0] or "404" not in lines.lines[0]:
        print("  ERROR: expected one warning naming the prefix and the 404 status, got {}".format(lines.lines))
        failed = True

    print("Test: an aiohttp ClientError from the session is caught, logged as a failure and returned as None")
    lines = LineCollector()
    session = create_aiohttp_mock_session(exception=aiohttp.ClientConnectionError("connection refused"))
    result = run_async(fetch_json("https://api.test/down", lines, "Test request", None, 5, session=session))
    if result is not None:
        print("  ERROR: a ClientError must return None, got {}".format(result))
        failed = True
    if len(lines) != 1 or "failed" not in lines[0] or "connection refused" not in lines[0]:
        print("  ERROR: expected one failure warning carrying the error text, got {}".format(lines))
        failed = True

    print("Test: a ValueError while decoding the body is caught and returned as None")
    lines = LineCollector()
    session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data=None, json_exception=ValueError("not JSON")))
    result = run_async(fetch_json("https://api.test/garbage", lines, "Test request", None, 5, session=session))
    if result is not None:
        print("  ERROR: a body that fails to decode must return None, got {}".format(result))
        failed = True
    if len(lines) != 1 or "failed" not in lines[0]:
        print("  ERROR: expected one failure warning, got {}".format(lines))
        failed = True

    print("Test: a TimeoutError is caught and returned as None")
    lines = LineCollector()
    session = create_aiohttp_mock_session(exception=TimeoutError("timed out"))
    result = run_async(fetch_json("https://api.test/slow", lines, "Test request", None, 5, session=session))
    if result is not None:
        print("  ERROR: a TimeoutError must return None, got {}".format(result))
        failed = True
    if len(lines) != 1 or "failed" not in lines[0]:
        print("  ERROR: expected one failure warning, got {}".format(lines))
        failed = True

    print("Test: with no session supplied, a fresh ClientSession is opened, used and closed around the one request")
    lines = LineCollector()
    session = create_aiohttp_mock_session(create_aiohttp_mock_response(status=200, json_data={"fresh": True}))
    close_calls = []

    async def track_close(*args):
        """Record that the fresh session's async context manager exited, i.e. it was closed."""
        close_calls.append(args)

    session.__aexit__ = track_close
    with patch("annual_http.aiohttp.ClientSession", return_value=session):
        result = run_async(fetch_json("https://api.test/fresh", lines, "Test request", None, 5, session=None))
    if result != {"fresh": True}:
        print("  ERROR: the session-less path must return the payload, got {}".format(result))
        failed = True
    if len(session.get.call_args_list) != 1 or session.get.call_args_list[0][0][0] != "https://api.test/fresh":
        print("  ERROR: the fresh session must issue exactly the one GET, got {}".format(session.get.call_args_list))
        failed = True
    if len(close_calls) != 1:
        print("  ERROR: the fresh session must be closed after the request, close exits recorded: {}".format(len(close_calls)))
        failed = True

    print("Test: the session-less path applies the same error handling as the session-supplied one")
    lines = LineCollector()
    session = create_aiohttp_mock_session(exception=aiohttp.ClientError("boom"))
    with patch("annual_http.aiohttp.ClientSession", return_value=session):
        result = run_async(fetch_json("https://api.test/fresh-down", lines, "Test request", None, 5, session=None))
    if result is not None:
        print("  ERROR: the session-less path must also return None on a ClientError, got {}".format(result))
        failed = True
    if len(lines) != 1 or "failed" not in lines[0]:
        print("  ERROR: expected one failure warning from the session-less path, got {}".format(lines))
        failed = True

    return failed
