"""
Tests for Octopus async_refresh_token function
"""

import asyncio
import aiohttp
import base64
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from octopus import OctopusAPI
from utils import TOKEN_MINT_BACKOFF_BASE_SECONDS, TOKEN_MINT_BACKOFF_MAX_SECONDS, BACKOFF_LOG_INTERVAL_SECONDS


def test_octopus_refresh_token_wrapper(my_predbat):
    return asyncio.run(test_octopus_refresh_token(my_predbat))


async def test_octopus_refresh_token(my_predbat):
    """
    Test OctopusAPI async_refresh_token method.

    Tests:
    - Test 1: Token refresh when no existing token
    - Test 2: Token refresh when existing token expired
    - Test 3: Token reuse when existing token still valid
    - Test 4: Token refresh saves to cache
    - Test 5: Token refresh handles API failure gracefully
    - Test 5b: A rejected API key (KT-CT-1138) latches the mint; KT-CT-1139, unknown errors and KT-CT-1199 do not
    - Test 6: Token refresh handles timeout gracefully
    - Test 7: Token expiry decoding from JWT
    - Test 8: Invalid token formats handled gracefully
    - Test 9: A CDN/WAF 403 on the mint backs off instead of re-minting every poll
    - Test 10: No HTTP request is made at all while the mint backoff is active
    - Test 11: Backoff grows per block, is capped, and a success clears it
    - Test 12: A non-CDN 403 does not start a backoff
    - Test 13: An elapsed backoff deadline reopens the mint without touching the state
    - Test 14: A token inside the proactive-refresh window is still used while backing off
    - Test 15: The backoff reason is repeated but throttled
    - Test 16: A connection error on the mint (no network, DNS failure) returns None instead of raising
    - Test 17: A connection error on a GraphQL query returns None instead of raising
    - Test 18: An undecodable response body on a GraphQL query returns None instead of raising
    - Test 19: An undecodable response body on the mint (200 or 403) returns None instead of raising
    """
    print("**** Running Octopus async_refresh_token tests ****")
    failed = False

    # Helper function to create a mock JWT token
    def create_mock_jwt_token(expiry_time):
        """Create a mock JWT token with specified expiry time"""
        header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
        payload_data = {"exp": int(expiry_time.timestamp()), "user_id": "test-user"}
        payload = base64.urlsafe_b64encode(json.dumps(payload_data).encode()).decode().rstrip("=")
        signature = "mock_signature"
        return f"{header}.{payload}.{signature}"

    # Test 1: Token refresh when no existing token
    print("\n*** Test 1: Token refresh when no existing token ***")
    api = OctopusAPI(my_predbat, key="test-api-key", account_id="test-account", automatic=False)
    api.graphql_token = None

    # Create mock response
    new_token_expiry = datetime.now() + timedelta(hours=1)
    new_token = create_mock_jwt_token(new_token_expiry)

    mock_response_body = {"data": {"obtainKrakenToken": {"token": new_token}}}

    # Mock the async methods
    mock_session = MagicMock()
    mock_response = MagicMock()
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=None)
    mock_session.post = MagicMock(return_value=mock_response)

    api.api.async_create_client_session = AsyncMock(return_value=mock_session)
    api.async_read_response = AsyncMock(return_value=mock_response_body)
    api.save_octopus_cache = AsyncMock()

    result = await api.async_refresh_token()

    if result != new_token:
        print(f"ERROR: Expected token {new_token}, got {result}")
        failed = True
    elif api.graphql_token != new_token:
        print(f"ERROR: Token not stored in api.graphql_token")
        failed = True
    elif api.save_octopus_cache.call_count != 1:
        print(f"ERROR: save_octopus_cache should be called once, was called {api.save_octopus_cache.call_count} times")
        failed = True
    else:
        print("PASS: Token refreshed successfully when no existing token")

    # Test 2: Token refresh when existing token expired
    print("\n*** Test 2: Token refresh when existing token expired ***")
    api = OctopusAPI(my_predbat, key="test-api-key-2", account_id="test-account-2", automatic=False)

    # Create expired token (expired 10 minutes ago)
    old_token_expiry = datetime.now() - timedelta(minutes=10)
    old_token = create_mock_jwt_token(old_token_expiry)
    api.graphql_token = old_token

    # Create new token
    new_token_expiry = datetime.now() + timedelta(hours=2)
    new_token = create_mock_jwt_token(new_token_expiry)

    mock_response_body = {"data": {"obtainKrakenToken": {"token": new_token}}}

    api.api.async_create_client_session = AsyncMock(return_value=mock_session)
    api.async_read_response = AsyncMock(return_value=mock_response_body)
    api.save_octopus_cache = AsyncMock()

    result = await api.async_refresh_token()

    if result != new_token:
        print(f"ERROR: Expected new token, got {result}")
        failed = True
    elif api.graphql_token != new_token:
        print(f"ERROR: Token not updated in api.graphql_token")
        failed = True
    else:
        print("PASS: Expired token refreshed successfully")

    # Test 3: Token reuse when existing token still valid
    print("\n*** Test 3: Token reuse when existing token still valid ***")
    api = OctopusAPI(my_predbat, key="test-api-key-3", account_id="test-account-3", automatic=False)

    # Create token that expires in 10 minutes (should be reused, as threshold is 5 minutes)
    valid_token_expiry = datetime.now() + timedelta(minutes=10)
    valid_token = create_mock_jwt_token(valid_token_expiry)
    api.graphql_token = valid_token

    # Mock methods (should not be called)
    api.api.async_create_client_session = AsyncMock()
    api.async_read_response_retry = AsyncMock()
    api.save_octopus_cache = AsyncMock()

    result = await api.async_refresh_token()

    if result != valid_token:
        print(f"ERROR: Expected valid token to be reused, got different token")
        failed = True
    elif api.api.async_create_client_session.call_count != 0:
        print(f"ERROR: API should not be called when token is still valid")
        failed = True
    elif api.save_octopus_cache.call_count != 0:
        print(f"ERROR: Cache should not be saved when token is reused")
        failed = True
    else:
        print("PASS: Valid token reused without API call")

    # Test 4: Token near expiry triggers refresh
    print("\n*** Test 4: Token near expiry triggers refresh ***")
    api = OctopusAPI(my_predbat, key="test-api-key-4", account_id="test-account-4", automatic=False)

    # Create token that expires in 3 minutes (below 5 minute threshold)
    near_expiry_token_time = datetime.now() + timedelta(minutes=3)
    near_expiry_token = create_mock_jwt_token(near_expiry_token_time)
    api.graphql_token = near_expiry_token

    # Create new token
    new_token_expiry = datetime.now() + timedelta(hours=1)
    new_token = create_mock_jwt_token(new_token_expiry)

    mock_response_body = {"data": {"obtainKrakenToken": {"token": new_token}}}

    api.api.async_create_client_session = AsyncMock(return_value=mock_session)
    api.async_read_response_retry = AsyncMock(return_value=mock_response_body)
    api.save_octopus_cache = AsyncMock()

    result = await api.async_refresh_token()

    if result != new_token:
        print(f"ERROR: Expected new token for near-expiry case, got {result}")
        failed = True
    elif api.api.async_create_client_session.call_count != 1:
        print(f"ERROR: API should be called when token near expiry")
        failed = True
    else:
        print("PASS: Token refreshed when near expiry (< 5 minutes)")

    # Test 5: Token refresh handles API failure gracefully
    print("\n*** Test 5: Token refresh handles API failure gracefully ***")
    api = OctopusAPI(my_predbat, key="test-api-key-5", account_id="test-account-5", automatic=False)
    api.graphql_token = None

    # Mock API returning invalid response
    mock_response_body = {"data": {"obtainKrakenToken": None}}  # Invalid response

    api.api.async_create_client_session = AsyncMock(return_value=mock_session)
    api.async_read_response_retry = AsyncMock(return_value=mock_response_body)
    api.save_octopus_cache = AsyncMock()

    result = await api.async_refresh_token()

    if result is not None:
        print(f"ERROR: Expected None for failed API call, got {result}")
        failed = True
    elif api.graphql_token is not None:
        print(f"ERROR: Token should remain None after failed refresh")
        failed = True
    elif api.save_octopus_cache.call_count != 0:
        print(f"ERROR: Cache should not be saved on failed refresh")
        failed = True
    else:
        print("PASS: API failure handled gracefully, returns None")

    # Test 5b: A rejected API key (KT-CT-1138) stops minting until the key changes; other mint errors do not
    print("\n*** Test 5b: API key rejection latches the mint, transient errors do not ***")

    def create_graphql_session(bodies):
        """Build a mock session whose posts return HTTP 200 JSON bodies in turn, read by the production response reader"""
        session = MagicMock()
        responses = []
        for body in bodies:
            response = MagicMock()
            response.status = 200
            response.headers = {"Content-Type": "application/json"}
            response.request_info.headers = {"Ha-Integration-Context": "refresh-token"}
            response.text = AsyncMock(return_value=json.dumps(body))
            response.__aenter__ = AsyncMock(return_value=response)
            response.__aexit__ = AsyncMock(return_value=None)
            responses.append(response)
        session.post = MagicMock(side_effect=responses)
        return session

    def graphql_error(message, code):
        """A GraphQL error body as Kraken returns it, with no token in data"""
        return {"data": {"obtainKrakenToken": None}, "errors": [{"message": message, "path": ["obtainKrakenToken"], "extensions": {"errorCode": code}}]}

    token_body = {"data": {"obtainKrakenToken": {"token": new_token}}}

    # A rejected mint can carry a null field, a null data object, or no data key.
    rejected_mint = graphql_error("Invalid data.", "KT-CT-1138")
    for shape, rejection in (
        ("null mint field", rejected_mint),
        ("null data", {**rejected_mint, "data": None}),
        ("absent data", {"errors": rejected_mint["errors"]}),
    ):
        api = OctopusAPI(my_predbat, key="rejected-test-key", account_id="test-account-5b", automatic=False)
        api.api_started = True
        api.account_data = {"account": "test-account-5b"}
        api.graphql_token = None
        api.save_octopus_cache = AsyncMock()
        session = create_graphql_session([rejection, token_body])
        api.api.async_create_client_session = AsyncMock(return_value=session)
        results = await asyncio.gather(*(api.async_refresh_token() for _ in range(3)))
        later = await api.async_refresh_token()
        if results != [None, None, None] or later is not None:
            print(f"ERROR: Expected every caller to get None after KT-CT-1138, got {results} then {later}")
            failed = True
        elif session.post.call_count != 1:
            print(f"ERROR: Expected one mint post for a rejected key, got {session.post.call_count}")
            failed = True
        elif api.rejected_token_mint_key != "rejected-test-key" or api.token_mint_backoff.active():
            print("ERROR: KT-CT-1138 should latch the key without starting the rate-limit/edge backoff")
            failed = True
        elif api.is_alive() or api.health_message() != "API key rejected by Octopus. Update the Octopus API key, then restart Predbat or the Octopus component":
            print("ERROR: A rejected key should make the component unhealthy and explain how to recover, even with cached account data")
            failed = True
        else:
            # A replacement key is allowed to mint straight away
            api.api_key = "replacement-test-key"
            result = await api.async_refresh_token()
            if result != new_token or session.post.call_count != 2:
                print(f"ERROR: Expected the replacement key to mint, got {result} after {session.post.call_count} posts")
                failed = True
            elif not api.is_alive() or api.health_message() is not None:
                print("ERROR: A replacement key should restore component health")
                failed = True
            else:
                print(f"PASS: KT-CT-1138 with {shape} latches the rejected key, reports it as unhealthy, and clears the warning for a replacement key")

    # KT-CT-1139 (bad/expired JWT), an unknown GraphQL error, and an error with no code: each posts again next time
    for label, body in (
        ("KT-CT-1139", graphql_error("Invalid token", "KT-CT-1139")),
        ("unknown code", graphql_error("Something went wrong.", "KT-CT-9999")),
        ("no code", {"errors": [{"message": "Internal server error"}]}),
    ):
        api = OctopusAPI(my_predbat, key="valid-test-key", account_id="test-account-5b", automatic=False)
        api.graphql_token = None
        api.save_octopus_cache = AsyncMock()
        session = create_graphql_session([body, body, token_body])
        api.api.async_create_client_session = AsyncMock(return_value=session)
        first = await api.async_refresh_token()
        second = await api.async_refresh_token()
        third = await api.async_refresh_token()
        if first is not None or second is not None or third != new_token:
            print(f"ERROR: {label}: expected None, None, token; got {first}, {second}, {third}")
            failed = True
        elif session.post.call_count != 3 or api.rejected_token_mint_key is not None:
            print(f"ERROR: {label}: must not latch the key, posts={session.post.call_count} latched={api.rejected_token_mint_key}")
            failed = True
        else:
            print(f"PASS: {label} on the mint does not latch the key")

    # KT-CT-1199 is still a rate limit that backs off rather than latching
    api = OctopusAPI(my_predbat, key="valid-test-key", account_id="test-account-5b", automatic=False)
    api.graphql_token = None
    session = create_graphql_session([graphql_error("Too many requests.", "KT-CT-1199")])
    api.api.async_create_client_session = AsyncMock(return_value=session)
    result = await api.async_refresh_token()
    if result is not None or api.rejected_token_mint_key is not None or not api.token_mint_backoff.active() or api.token_mint_backoff.reason != "rate limited":
        print(f"ERROR: KT-CT-1199 should back off without latching, latched={api.rejected_token_mint_key} reason={api.token_mint_backoff.reason}")
        failed = True
    else:
        print("PASS: KT-CT-1199 on the mint backs off without latching the key")

    # Test 6: Token refresh handles timeout gracefully
    print("\n*** Test 6: Token refresh handles timeout gracefully ***")
    api = OctopusAPI(my_predbat, key="test-api-key-6", account_id="test-account-6", automatic=False)
    api.graphql_token = None
    api.api.timeout = 30

    # Mock timeout error from within the context manager
    mock_timeout_session = MagicMock()
    mock_timeout_response = MagicMock()

    async def raise_timeout(*args, **kwargs):
        raise TimeoutError("Connection timeout")

    mock_timeout_response.__aenter__ = raise_timeout
    mock_timeout_response.__aexit__ = AsyncMock(return_value=None)
    mock_timeout_session.post = MagicMock(return_value=mock_timeout_response)

    api.api.async_create_client_session = AsyncMock(return_value=mock_timeout_session)
    api.save_octopus_cache = AsyncMock()
    failures_before = api.failures_total

    result = await api.async_refresh_token()

    if result is not None:
        print(f"ERROR: Expected None for timeout, got {result}")
        failed = True
    elif api.failures_total != failures_before + 1:
        print(f"ERROR: Expected the mint to count its timeout, failures_total {failures_before} -> {api.failures_total}")
        failed = True
    elif api.save_octopus_cache.call_count != 0:
        print(f"ERROR: Cache should not be saved on timeout")
        failed = True
    else:
        print("PASS: Timeout handled gracefully, returns None")

    # Test 7: Token expiry decoding from JWT
    print("\n*** Test 7: Token expiry decoding from JWT ***")
    api = OctopusAPI(my_predbat, key="test-api-key-7", account_id="test-account-7", automatic=False)

    # Create token with known expiry
    test_expiry = datetime.now() + timedelta(hours=5)
    test_token = create_mock_jwt_token(test_expiry)

    decoded_expiry = api.decode_kraken_token_expiry(test_token)

    if decoded_expiry is None:
        print(f"ERROR: Failed to decode token expiry")
        failed = True
    elif abs((decoded_expiry - test_expiry).total_seconds()) > 1:
        print(f"ERROR: Decoded expiry doesn't match expected. Got {decoded_expiry}, expected {test_expiry}")
        failed = True
    else:
        print("PASS: Token expiry decoded correctly from JWT")

    # Test 8: Invalid token format handled gracefully
    print("\n*** Test 8: Invalid token format handled gracefully ***")
    api = OctopusAPI(my_predbat, key="test-api-key-8", account_id="test-account-8", automatic=False)

    invalid_tokens = [None, "", "invalid.token", "not.a.valid.jwt.token", "invalid_format"]

    for invalid_token in invalid_tokens:
        decoded_expiry = api.decode_kraken_token_expiry(invalid_token)
        if decoded_expiry is not None:
            print(f"ERROR: Expected None for invalid token '{invalid_token}', got {decoded_expiry}")
            failed = True
            break
    else:
        print("PASS: Invalid token formats handled gracefully")

    # Helper to build a mock session whose response carries a given status/body
    def create_mock_session(status, body_text):
        """Build a mock client session returning one response with this status and body"""
        session = MagicMock()
        response = MagicMock()
        response.status = status
        response.text = AsyncMock(return_value=body_text)
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=None)
        session.post = MagicMock(return_value=response)
        return session

    cloudfront_body = (
        '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN" "http://www.w3.org/TR/html4/loose.dtd">\n'
        "<HTML><HEAD><TITLE>ERROR: The request could not be satisfied</TITLE></HEAD><BODY>\n"
        "<H1>403 ERROR</H1><H2>The request could not be satisfied.</H2>\n"
        "Request blocked.\n"
        "Generated by cloudfront (CloudFront)\n"
        "</BODY></HTML>"
    )

    # Test 9: A CDN/WAF 403 on the mint backs off instead of re-minting every poll
    print("\n*** Test 9: CDN/WAF 403 on the token mint starts a backoff ***")
    api = OctopusAPI(my_predbat, key="test-api-key-9", account_id="test-account-9", automatic=False)
    api.graphql_token = None

    api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))
    api.async_read_response_retry = AsyncMock(return_value=None)
    api.save_octopus_cache = AsyncMock()

    result = await api.async_refresh_token()

    if result is not None:
        print(f"ERROR: Expected None for an edge-blocked mint, got {result}")
        failed = True
    elif api.token_mint_backoff.until is None or api.token_mint_backoff.until <= datetime.now(timezone.utc):
        print(f"ERROR: Expected a future mint backoff deadline, got {api.token_mint_backoff.until}")
        failed = True
    elif api.token_mint_backoff.count != 1:
        print(f"ERROR: Expected block count 1, got {api.token_mint_backoff.count}")
        failed = True
    elif api.async_read_response_retry.call_count != 0:
        print("ERROR: An edge block should short-circuit before the generic response reader")
        failed = True
    else:
        print("PASS: CDN/WAF 403 on the mint starts a backoff")

    # Test 10: No HTTP request is made at all while the mint backoff is active
    print("\n*** Test 10: Mint backoff suppresses the request entirely ***")
    api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))

    result = await api.async_refresh_token()

    if result is not None:
        print(f"ERROR: Expected None while backing off, got {result}")
        failed = True
    elif api.api.async_create_client_session.call_count != 0:
        print(f"ERROR: Expected no mint attempt while backing off, got {api.api.async_create_client_session.call_count}")
        failed = True
    elif api.token_mint_backoff.count != 1:
        print(f"ERROR: A suppressed attempt must not grow the backoff, got {api.token_mint_backoff.count}")
        failed = True
    else:
        print("PASS: No mint request is made while the backoff is active")

    # Test 11: Backoff grows per block, is capped, and a success clears it
    print("\n*** Test 11: Backoff grows, caps, and clears on success ***")
    api = OctopusAPI(my_predbat, key="test-api-key-11", account_id="test-account-11", automatic=False)
    api.graphql_token = None
    api.save_octopus_cache = AsyncMock()
    api.async_read_response_retry = AsyncMock(return_value=None)

    delays = []
    for _ in range(8):
        api.token_mint_backoff.until = None  # let each attempt through to measure its own delay
        api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))
        before = datetime.now(timezone.utc)
        await api.async_refresh_token()
        delays.append((api.token_mint_backoff.until - before).total_seconds())

    # Assert the exact schedule, not just "it grows" - a 1, 2, 2, 2... implementation would
    # satisfy a monotonicity check while backing off far too little to stop the hammering.
    expected = [min(TOKEN_MINT_BACKOFF_BASE_SECONDS * (2**i), TOKEN_MINT_BACKOFF_MAX_SECONDS) for i in range(len(delays))]
    # Measured off datetime.now(), so allow a second of jitter per entry
    if any(abs(got - want) > 1 for got, want in zip(delays, expected)):
        print(f"ERROR: Expected backoff schedule {expected}, got {[round(d) for d in delays]}")
        failed = True
    else:
        # A successful mint must clear the backoff so the next expiry refreshes normally
        good_token = create_mock_jwt_token(datetime.now() + timedelta(hours=1))
        api.token_mint_backoff.until = None
        api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(200, "{}"))
        api.async_read_response_retry = AsyncMock(return_value={"data": {"obtainKrakenToken": {"token": good_token}}})

        result = await api.async_refresh_token()

        if result != good_token:
            print(f"ERROR: Expected the mint to succeed after the block cleared, got {result}")
            failed = True
        elif api.token_mint_backoff.until is not None or api.token_mint_backoff.count != 0:
            print(f"ERROR: A successful mint must clear the backoff, got {api.token_mint_backoff.until} / {api.token_mint_backoff.count}")
            failed = True
        else:
            print(f"PASS: Backoff grows {delays[:3]}... capped at {TOKEN_MINT_BACKOFF_MAX_SECONDS}s and clears on success")

    # Test 12: A non-CDN 403 does not start a backoff
    print("\n*** Test 12: A non-CDN 403 does not start a backoff ***")
    api = OctopusAPI(my_predbat, key="test-api-key-12", account_id="test-account-12", automatic=False)
    api.graphql_token = None
    api.save_octopus_cache = AsyncMock()

    api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, json.dumps({"errors": [{"message": "Forbidden"}]})))
    api.async_read_response_retry = AsyncMock(return_value=None)

    result = await api.async_refresh_token()

    if result is not None:
        print(f"ERROR: Expected None for a forbidden mint, got {result}")
        failed = True
    elif api.token_mint_backoff.until is not None:
        print("ERROR: A JSON 403 is a credential problem, not an edge block - it must not start a backoff")
        failed = True
    elif api.async_read_response_retry.call_count != 1:
        print("ERROR: A non-CDN 403 should still go through the normal response reader")
        failed = True
    else:
        print("PASS: A non-CDN 403 keeps the existing refresh behaviour")

    # Test 13: An elapsed backoff deadline reopens the mint without touching the state
    print("\n*** Test 13: An elapsed backoff deadline reopens the mint ***")
    api = OctopusAPI(my_predbat, key="test-api-key-13", account_id="test-account-13", automatic=False)
    api.graphql_token = None
    api.save_octopus_cache = AsyncMock()

    # Block once for real, then simulate the window having elapsed by moving the deadline into
    # the past. The deadline is left SET on purpose - a guard that tests the field for presence
    # rather than comparing it against the clock would back off forever in production, and
    # nulling it here would hide exactly that bug.
    api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))
    api.async_read_response_retry = AsyncMock(return_value=None)
    await api.async_refresh_token()

    if api.token_mint_backoff.until is None:
        print("ERROR: Expected a backoff deadline to be set before the elapse test")
        failed = True
    else:
        api.token_mint_backoff.until = datetime.now(timezone.utc) - timedelta(seconds=1)
        recovered_token = create_mock_jwt_token(datetime.now() + timedelta(hours=1))
        api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(200, "{}"))
        api.async_read_response_retry = AsyncMock(return_value={"data": {"obtainKrakenToken": {"token": recovered_token}}})

        result = await api.async_refresh_token()

        if api.api.async_create_client_session.call_count != 1:
            print(f"ERROR: Expected the mint to be attempted once the deadline passed, got {api.api.async_create_client_session.call_count} attempts")
            failed = True
        elif result != recovered_token:
            print(f"ERROR: Expected the mint to succeed after the deadline passed, got {result}")
            failed = True
        elif api.token_mint_backoff.until is not None or api.token_mint_backoff.count != 0:
            print(f"ERROR: Recovery must clear the backoff, got {api.token_mint_backoff.until} / {api.token_mint_backoff.count}")
            failed = True
        else:
            print("PASS: An elapsed deadline reopens the mint and recovery clears the backoff")

    # Test 14: A token inside the proactive-refresh window is still used while backing off
    print("\n*** Test 14: A near-expiry token is still used while backing off ***")
    api = OctopusAPI(my_predbat, key="test-api-key-14", account_id="test-account-14", automatic=False)
    api.save_octopus_cache = AsyncMock()

    # Expires in 3 minutes: inside the 5 minute proactive refresh window, so a mint is due -
    # but the token itself has NOT expired. A block must not cost us those 3 minutes.
    near_expiry = create_mock_jwt_token(datetime.now() + timedelta(minutes=3))
    api.graphql_token = near_expiry
    api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))
    api.async_read_response_retry = AsyncMock(return_value=None)

    result = await api.async_refresh_token()

    # The refused mint must not fail this call either - the token it already holds is fine,
    # and the backoff guard would hand that same token to the very next caller regardless.
    if result != near_expiry:
        print(f"ERROR: Expected the still-valid token from the call that hit the block, got {result}")
        failed = True
    elif api.token_mint_backoff.until is None:
        print("ERROR: Expected a backoff to be started by the refused mint")
        failed = True
    else:
        # Next caller, still inside the backoff window, with a token good for ~3 more minutes
        api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))
        result = await api.async_refresh_token()

        if result != near_expiry:
            print(f"ERROR: Expected the still-valid token to be reused during the backoff, got {result}")
            failed = True
        elif api.api.async_create_client_session.call_count != 0:
            print("ERROR: No mint should be attempted while backing off")
            failed = True
        else:
            print("PASS: A still-valid token is reused during the backoff instead of failing")

        # Once it really has expired, the backoff suppresses and returns None
        api.graphql_token = create_mock_jwt_token(datetime.now() - timedelta(minutes=1))
        result = await api.async_refresh_token()
        if result is not None:
            print(f"ERROR: An expired token must not be handed out during the backoff, got {result}")
            failed = True
        else:
            print("PASS: An expired token is not reused during the backoff")

        # An undecodable token has no provable life left, so it must not be served either
        api.graphql_token = "not.a.valid.jwt"
        result = await api.async_refresh_token()
        if result is not None:
            print(f"ERROR: An undecodable token must not be handed out during the backoff, got {result}")
            failed = True
        else:
            print("PASS: An undecodable token is not reused during the backoff")

    # Test 15: the backoff reason is repeated, but throttled
    print("\n*** Test 15: The backoff reason is repeated but throttled ***")
    api = OctopusAPI(my_predbat, key="test-api-key-15", account_id="test-account-15", automatic=False)
    api.graphql_token = None
    api.save_octopus_cache = AsyncMock()
    api.api.async_create_client_session = AsyncMock(return_value=create_mock_session(403, cloudfront_body))
    api.async_read_response_retry = AsyncMock(return_value=None)

    logged = []
    api.log = lambda message: logged.append(message)

    await api.async_refresh_token()  # starts the backoff, logs once
    first_count = len(logged)
    for _ in range(5):
        await api.async_refresh_token()  # all suppressed, all inside the throttle window

    if len(logged) != first_count:
        print(f"ERROR: Expected suppressed calls inside the throttle window to stay quiet, got {len(logged) - first_count} extra lines")
        failed = True
    else:
        # Pretend the throttle interval has elapsed; the reason should be restated exactly once
        api.token_mint_backoff.logged_at = datetime.now(timezone.utc) - timedelta(seconds=BACKOFF_LOG_INTERVAL_SECONDS + 1)
        await api.async_refresh_token()
        await api.async_refresh_token()

        if len(logged) != first_count + 1:
            print(f"ERROR: Expected exactly one restated line after the throttle interval, got {len(logged) - first_count}")
            failed = True
        elif "still edge/WAF blocked" not in logged[-1]:
            print(f"ERROR: Expected the restated line to name the block, got {logged[-1]}")
            failed = True
        else:
            print("PASS: The backoff reason is restated once per throttle interval, not per call")

    def connection_error_session():
        """A session whose request fails the way aiohttp does when the host cannot be resolved or reached."""
        session = MagicMock()
        response = MagicMock()

        async def raise_connection_error(*args, **kwargs):
            raise aiohttp.ClientConnectionError("Cannot connect to host api.octopus.energy:443 [Temporary failure in name resolution]")

        response.__aenter__ = raise_connection_error
        response.__aexit__ = AsyncMock(return_value=None)
        session.post = MagicMock(return_value=response)
        return session

    # Test 16: a connection error on the mint returns None, as a timeout does, rather than raising out of the caller
    print("\n*** Test 16: A connection error on the mint returns None instead of raising ***")
    api = OctopusAPI(my_predbat, key="test-api-key-16", account_id="test-account-16", automatic=False)
    api.graphql_token = None
    api.api.async_create_client_session = AsyncMock(return_value=connection_error_session())
    api.save_octopus_cache = AsyncMock()
    logged = []
    api.log = lambda message, *args, **kwargs: logged.append(str(message))
    failures_before = api.failures_total
    try:
        result = await api.async_refresh_token()
    except Exception as error:
        print(f"ERROR: A connection error on the mint should not raise, got {type(error).__name__}: {error}")
        failed = True
    else:
        if result is not None:
            print(f"ERROR: Expected None for a connection error, got {result}")
            failed = True
        elif api.failures_total != failures_before + 1:
            print(f"ERROR: Expected the mint to count its connection error, failures_total {failures_before} -> {api.failures_total}")
            failed = True
        elif not any(line.startswith("Warn: OctopusAPI: Failed to connect") for line in logged):
            print(f"ERROR: Expected a Warn line naming the connection failure, got {logged}")
            failed = True
        elif api.save_octopus_cache.call_count != 0:
            print("ERROR: Cache should not be saved on a connection error")
            failed = True
        else:
            print("PASS: A connection error on the mint is handled like a timeout")

    # Test 17: a connection error on a GraphQL query returns None, so a poll keeps what the component already has
    print("\n*** Test 17: A connection error on a GraphQL query returns None instead of raising ***")
    api = OctopusAPI(my_predbat, key="test-api-key-17", account_id="test-account-17", automatic=False)
    api.graphql_token = create_mock_jwt_token(datetime.now() + timedelta(hours=1))
    api.api.async_create_client_session = AsyncMock(return_value=connection_error_session())
    logged = []
    api.log = lambda message, *args, **kwargs: logged.append(str(message))
    failures_before = api.failures_total
    try:
        result = await api.async_graphql_query("query { account }", "test-context")
    except Exception as error:
        print(f"ERROR: A connection error on a query should not raise, got {type(error).__name__}: {error}")
        failed = True
    else:
        if result is not None:
            print(f"ERROR: Expected None for a connection error, got {result}")
            failed = True
        elif api.failures_total != failures_before + 1:
            print(f"ERROR: Expected the failure to be counted, failures_total {failures_before} -> {api.failures_total}")
            failed = True
        elif not any(line.startswith("Warn: OctopusAPI: Failed to connect") for line in logged):
            print(f"ERROR: Expected a Warn line naming the connection failure, got {logged}")
            failed = True
        else:
            print("PASS: A connection error on a query is handled like a timeout")

    def undecodable_body_session(status):
        """A session whose response declares UTF-8 but ends mid-character, decoded the way aiohttp's text() does."""
        raw = b'{"data": {"obtainKrakenToken": {"token": "caf\xc3'
        session = MagicMock()
        response = MagicMock()
        response.status = status

        async def text(encoding=None, errors="strict"):
            return raw.decode(encoding or "utf-8", errors=errors)

        response.text = text
        response.__aenter__ = AsyncMock(return_value=response)
        response.__aexit__ = AsyncMock(return_value=None)
        session.post = MagicMock(return_value=response)
        return session

    # Test 18: a body that does not decode (UnicodeDecodeError, a ValueError) fails the query rather than raising past its handlers
    print("\n*** Test 18: An undecodable response body on a GraphQL query returns None instead of raising ***")
    api = OctopusAPI(my_predbat, key="test-api-key-18", account_id="test-account-18", automatic=False)
    api.graphql_token = create_mock_jwt_token(datetime.now() + timedelta(hours=1))
    api.api.async_create_client_session = AsyncMock(return_value=undecodable_body_session(200))
    logged = []
    api.log = lambda message, *args, **kwargs: logged.append(str(message))
    failures_before = api.failures_total
    try:
        result = await api.async_graphql_query("query { account }", "test-context")
    except Exception as error:
        print(f"ERROR: An undecodable body on a query should not raise, got {type(error).__name__}: {error}")
        failed = True
    else:
        if result is not None:
            print(f"ERROR: Expected None for an undecodable body, got {result}")
            failed = True
        elif api.failures_total <= failures_before:
            print(f"ERROR: Expected the failure to be counted, failures_total {failures_before} -> {api.failures_total}")
            failed = True
        elif not any(line.startswith("Warn: OctopusAPI: Failed to decode response") for line in logged):
            print(f"ERROR: Expected a Warn line naming the decode failure, got {logged}")
            failed = True
        else:
            print("PASS: An undecodable body on a query is a failed read")

    # Test 19: the same on the mint, both through the shared reader (200) and through the edge-block check (403)
    print("\n*** Test 19: An undecodable response body on the mint returns None instead of raising ***")
    for status in (200, 403):
        api = OctopusAPI(my_predbat, key="test-api-key-19-{}".format(status), account_id="test-account-19", automatic=False)
        api.graphql_token = None
        api.api.async_create_client_session = AsyncMock(return_value=undecodable_body_session(status))
        api.save_octopus_cache = AsyncMock()
        api.log = lambda message, *args, **kwargs: None
        failures_before = api.failures_total
        try:
            result = await api.async_refresh_token()
        except Exception as error:
            print(f"ERROR: An undecodable {status} body on the mint should not raise, got {type(error).__name__}: {error}")
            failed = True
            continue
        if result is not None:
            print(f"ERROR: Expected None for an undecodable {status} body on the mint, got {result}")
            failed = True
        elif api.failures_total <= failures_before:
            print(f"ERROR: Expected the {status} mint failure to be counted, failures_total {failures_before} -> {api.failures_total}")
            failed = True
        elif api.save_octopus_cache.call_count != 0:
            print(f"ERROR: Cache should not be saved for an undecodable {status} body")
            failed = True
        else:
            print(f"PASS: An undecodable {status} body on the mint is a failed read")

    # Summary
    if failed:
        print("\n**** Octopus async_refresh_token tests FAILED ****")
        raise Exception("Octopus async_refresh_token tests failed")
    else:
        print("\n**** All Octopus async_refresh_token tests PASSED ****")

    return failed
