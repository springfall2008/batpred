# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=consider-using-f-string
# pylint: disable=line-too-long
# pylint: disable=attribute-defined-outside-init

"""Tests for the MCP server's OAuth and authorisation checks (#5847).

Dynamic client registration must not hand out a credential, so an unauthenticated caller
cannot turn a registration into an access token.
"""

import asyncio
import base64
import hashlib
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from datetime import datetime, timedelta, timezone

import jwt_hs256
import web_mcp
from agent_tools import TOOL_DEFS
from web_mcp import PredbatMCPServer, MCPServerWrapper, MCP_STORAGE_MODULE, MCP_SIGNING_KEY_FILE

TEST_SECRET = "a-test-secret-that-is-not-the-default"


class FakeJsonRequest:
    """A minimal aiohttp-request stand-in for the OAuth and MCP handlers."""

    def __init__(self, body=None, form=None, headers=None, method="POST", query=None):
        """Store the JSON body, form data, query string and headers a handler will read."""
        self.body = body or {}
        self.form = form
        self.headers = headers or {"Content-Type": "application/json"}
        self.method = method
        self.remote = "192.0.2.1"
        self.host = "predbat.example:8199"
        self.query = query or {}

    async def json(self):
        """Return the JSON body."""
        return self.body

    async def post(self):
        """Return the form data, falling back to the JSON body."""
        return self.form if self.form is not None else self.body


class FakeStorage:
    """An in-memory stand-in for the Storage component."""

    def __init__(self, save_ok=True):
        """Start empty; save_ok False makes every save fail."""
        self.data = {}
        self.save_ok = save_ok

    async def load(self, module, filename):
        """Return what was saved, or None."""
        return self.data.get((module, filename))

    async def save(self, module, filename, data, format="yaml", expiry=None, indent=None):
        """Remember the data, or report failure."""
        if not self.save_ok:
            return False
        self.data[(module, filename)] = data
        return True


class ExplodingHost:
    """A stand-in for the expected audience whose startswith() raises, so audience_variants() explodes inside verify_access_token()."""

    def __init__(self, message):
        """Remember the message startswith() raises as a ValueError."""
        self.message = message

    def startswith(self, prefix):
        """Raise ValueError(message), the way a hostile object would."""
        raise ValueError(self.message)


class ExplodingPostRequest:
    """A request stand-in whose post() raises, so the authorize endpoint's outer guard runs."""

    def __init__(self):
        """Set the attributes the handler reads before the body read explodes."""
        self.method = "POST"
        self.remote = "192.0.2.1"
        self.headers = {"Content-Type": "application/x-www-form-urlencoded"}

    async def post(self):
        """Raise, the way an aborted or malformed upload would."""
        raise RuntimeError("the form body could not be read")


class ExplodingMCP:
    """An MCP server stand-in whose handle_mcp_request() raises, so the /mcp endpoint guards run."""

    async def handle_mcp_request(self, request, mcp_server, scopes=None):
        """Raise, the way a crashed tool layer would."""
        raise RuntimeError("the tool layer exploded")


def make_server(my_predbat, secret=TEST_SECRET, storage=None):
    """Build an initialised PredbatMCPServer without starting its web server."""
    # A subclass, because ComponentBase.storage is a read-only property looked up through the components registry
    server_class = type("TestMCPServer", (PredbatMCPServer,), {"storage": storage})
    server = server_class.__new__(server_class)
    server.base = my_predbat
    server.log = my_predbat.log
    server.initialize(mcp_enable=True, mcp_secret=secret, mcp_port=8199)
    return server


def call(handler, request):
    """Run an async handler and return (status, decoded JSON body)."""
    response = asyncio.run(handler(request))
    return response.status, json.loads(response.text)


def test_mcp_register_returns_no_secret(my_predbat):
    """A registered client is a public client: no client secret, and only the authorisation code grant (#5847)."""
    failed = False
    print("**** Testing MCP dynamic client registration hands out no credential ****")
    server = make_server(my_predbat)

    status, data = call(server.oauth_register, FakeJsonRequest({"client_name": "probe", "grant_types": ["client_credentials", "authorization_code"], "redirect_uris": ["https://example.com/cb"]}))
    if status != 201:
        print("  ERROR: registration returned {} {}".format(status, data))
        failed = True
    if "client_secret" in data or TEST_SECRET in json.dumps(data):
        print("  ERROR: registration returned a secret: {}".format(data))
        failed = True
    if data.get("token_endpoint_auth_method") != "none":
        print("  ERROR: expected token_endpoint_auth_method none, got {}".format(data.get("token_endpoint_auth_method")))
        failed = True
    if data.get("grant_types") != ["authorization_code"]:
        print("  ERROR: a registered client was granted {}".format(data.get("grant_types")))
        failed = True

    print("Test: the registered client cannot get a token through client credentials")
    status, data_token = call(server.oauth_token, FakeJsonRequest({"grant_type": "client_credentials", "client_id": data.get("client_id"), "client_secret": data.get("client_secret", "")}))
    if status == 200 or "access_token" in data_token:
        print("  ERROR: client credentials with a registered client gave {} {}".format(status, data_token))
        failed = True

    print("Test: client credentials still work with mcp_secret itself")
    status, data_token = call(server.oauth_token, FakeJsonRequest({"grant_type": "client_credentials", "client_id": "operator", "client_secret": TEST_SECRET}))
    if status != 200 or not data_token.get("access_token"):
        print("  ERROR: client credentials with mcp_secret returned {} {}".format(status, data_token))
        failed = True

    print("Test: the server metadata advertises public clients")
    status, metadata = call(server.oauth_metadata, FakeJsonRequest(method="GET"))
    if "none" not in metadata.get("token_endpoint_auth_methods_supported", []):
        print("  ERROR: metadata does not list token_endpoint_auth_method none: {}".format(metadata))
        failed = True
    return failed


def test_mcp_signing_key(my_predbat):
    """The token signing key is random and saved, not derived from mcp_secret (#5847)."""
    failed = False
    print("**** Testing MCP token signing key ****")

    print("Test: a token signed with the old key derived from mcp_secret is rejected")
    server = make_server(my_predbat)
    old_key = hashlib.sha256("jwt_signing_key_{}".format(TEST_SECRET).encode()).hexdigest()
    now = datetime.now(timezone.utc)
    forged = jwt_hs256.encode({"sub": "x", "client_id": "x", "aud": "http://localhost:8199", "scope": "mcp:read mcp:write mcp:control", "type": "access", "iat": now, "exp": now + timedelta(days=1)}, old_key)
    if server.verify_access_token(forged):
        print("  ERROR: a token signed with the key derived from mcp_secret was accepted")
        failed = True

    print("Test: two servers with the same secret and no saved key do not share a key")
    other = make_server(my_predbat)
    if server.jwt_secret == other.jwt_secret:
        print("  ERROR: two servers derived the same signing key")
        failed = True

    print("Test: the first start saves a key, and the next start loads it, so tokens survive a restart")
    storage = FakeStorage()
    first = make_server(my_predbat, storage=storage)
    asyncio.run(first.load_signing_key())
    saved = storage.data.get((MCP_STORAGE_MODULE, MCP_SIGNING_KEY_FILE))
    if not saved or saved.get("key") != first.jwt_secret:
        print("  ERROR: the signing key was not saved: {}".format(saved))
        failed = True
    token = first.generate_access_token("client")
    second = make_server(my_predbat, storage=storage)
    asyncio.run(second.load_signing_key())
    if second.jwt_secret != first.jwt_secret or not second.verify_access_token(token):
        print("  ERROR: a restarted server did not load the saved key")
        failed = True

    print("Test: changing mcp_secret replaces the saved key, so tokens issued under the old secret are revoked")
    changed = make_server(my_predbat, secret="a-different-secret-entirely", storage=storage)
    asyncio.run(changed.load_signing_key())
    if changed.jwt_secret == first.jwt_secret or changed.verify_access_token(token):
        print("  ERROR: a token issued under the old mcp_secret still verifies after the secret changed")
        failed = True
    if TEST_SECRET in json.dumps(storage.data[(MCP_STORAGE_MODULE, MCP_SIGNING_KEY_FILE)]):
        print("  ERROR: the saved key file contains mcp_secret")
        failed = True

    print("Test: a short or malformed saved key is replaced")
    storage = FakeStorage()
    storage.data[(MCP_STORAGE_MODULE, MCP_SIGNING_KEY_FILE)] = {"key": "short"}
    server = make_server(my_predbat, storage=storage)
    asyncio.run(server.load_signing_key())
    if server.jwt_secret == "short" or storage.data[(MCP_STORAGE_MODULE, MCP_SIGNING_KEY_FILE)].get("key") != server.jwt_secret:
        print("  ERROR: a short saved key was used or not replaced")
        failed = True

    print("Test: with no storage, or a failed save, the server keeps its random key")
    for storage in (None, FakeStorage(save_ok=False)):
        server = make_server(my_predbat, storage=storage)
        before = server.jwt_secret
        asyncio.run(server.load_signing_key())
        if server.jwt_secret != before or len(before) < 64:
            print("  ERROR: the per-instance key changed or is too short with storage {}".format(storage))
            failed = True
    return failed


def test_mcp_refuses_default_secret(my_predbat):
    """The server will not run with an empty or default mcp_secret, and reports why without stalling start-up (#5847)."""
    failed = False
    print("**** Testing MCP refuses the default secret ****")

    real_sleep = asyncio.sleep

    async def short_sleep(delay, *args, **kwargs):
        """The refused server checks api_stop once a second; a shorter tick lets each case stop at once rather than a second later."""
        return await real_sleep(min(delay, 0.01), *args, **kwargs)

    async def run_briefly(server):
        """Start the server, look at its state while it runs, then stop it."""
        server.api_stop = False
        with patch("asyncio.sleep", short_sleep):
            task = asyncio.create_task(server.start())
            await real_sleep(0.05)
            state = (server.api_started, server.is_alive(), server.health_message(), server.mcp_server)
            server.api_stop = True
            await asyncio.wait_for(task, timeout=10)
        return state

    for secret in ("predbat_mcp_secret", "", "   ", None):
        print("Test: mcp_secret {!r} is refused".format(secret))
        server = make_server(my_predbat, secret=secret, storage=FakeStorage())
        started, alive, message, mcp_server = asyncio.run(run_briefly(server))
        if not started:
            print("  ERROR: api_started stayed False, so start-up would wait for the server")
            failed = True
        if alive:
            print("  ERROR: a refused server reported itself healthy")
            failed = True
        if not message or "mcp_secret" not in message:
            print("  ERROR: no health message saying why: {!r}".format(message))
            failed = True
        if mcp_server is not None:
            print("  ERROR: the MCP server was created despite the default secret")
            failed = True
        if server.api_started:
            print("  ERROR: api_started still True after stopping")
            failed = True
    return failed


def test_mcp_scopes_enforced(my_predbat):
    """A token's scopes decide which tools it may call: a read-only token cannot change Predbat (#5847)."""
    failed = False
    print("**** Testing MCP token scopes are enforced ****")
    server = make_server(my_predbat)
    server.mcp_server = MCPServerWrapper(my_predbat, log_func=my_predbat.log)
    write_tools = [entry["name"] for entry in TOOL_DEFS if entry.get("writes")]
    if not write_tools:
        print("  ERROR: no write tools in TOOL_DEFS to test with")
        return True

    def call_tool(bearer, name):
        """Call one tool over POST /mcp with the given bearer token; return (isError, error text)."""
        request = FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}}}, headers={"Content-Type": "application/json", "Authorization": "Bearer " + bearer})
        status, data = call(server.html_mcp_post, request)
        result = data.get("result", {})
        text = result.get("content", [{}])[0].get("text", "")
        return status, result.get("isError", False), text

    read_token = server.generate_access_token("reader", scopes=["mcp:read"])
    write_token = server.generate_access_token("writer", scopes=["mcp:write"])
    for name in write_tools:
        print("Test: a read-only token cannot call {}".format(name))
        status, is_error, text = call_tool(read_token, name)
        if status != 200 or not is_error or "scope" not in text:
            print("  ERROR: {} with a read-only token gave {} {} {}".format(name, status, is_error, text[:200]))
            failed = True
        for label, bearer in (("an mcp:write token", write_token), ("the legacy bearer token", TEST_SECRET)):
            print("Test: {} passes the scope check for {}".format(label, name))
            status, is_error, text = call_tool(bearer, name)
            if status != 200 or "scope" in text:
                print("  ERROR: {} with {} gave {} {}".format(name, label, status, text[:200]))
                failed = True

    print("Test: a tool with no writes flag is treated as a write")
    TOOL_DEFS.append({"name": "test_unflagged_tool", "description": "test", "parameters": {"type": "object", "properties": {}, "required": []}})
    try:
        status, is_error, text = call_tool(read_token, "test_unflagged_tool")
    finally:
        TOOL_DEFS.pop()
    if not is_error or "scope" not in text:
        print("  ERROR: an unflagged tool was open to a read-only token: {} {}".format(is_error, text[:200]))
        failed = True

    print("Test: a read-only token can still call a read tool")
    status, is_error, text = call_tool(read_token, "get_status")
    if status != 200 or "scope" in text:
        print("  ERROR: get_status with a read-only token gave {} {}".format(status, text[:200]))
        failed = True

    print("Test: a token with no MCP scope cannot call a read tool")
    none_token = server.generate_access_token("nobody", scopes=["other"])
    status, is_error, text = call_tool(none_token, "get_status")
    if not is_error or "scope" not in text:
        print("  ERROR: get_status with no MCP scope gave {} {}".format(is_error, text[:200]))
        failed = True
    return failed


def test_mcp_public_client_flow(my_predbat):
    """A registered public client gets a working token through authorise + PKCE, with no client secret, and the scope it asked for at authorise is kept"""
    failed = False
    print("**** Testing MCP public client authorisation code flow ****")
    server = make_server(my_predbat)
    server.mcp_server = MCPServerWrapper(my_predbat, log_func=my_predbat.log)
    _, client = call(server.oauth_register, FakeJsonRequest({"client_name": "connector", "redirect_uris": ["https://example.com/cb"]}))
    verifier = "a-pkce-code-verifier-that-is-long-enough-for-the-test-0123456789"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    form = {"client_id": client["client_id"], "redirect_uri": "https://example.com/cb", "response_type": "code", "state": "s1", "code_challenge": challenge, "code_challenge_method": "S256", "scope": "mcp:read"}

    def authorise(secret):
        """Submit the authorise form with a secret; return the redirect location, or None."""
        response = asyncio.run(server.oauth_authorize(FakeJsonRequest(form=dict(form, secret=secret))))
        return response.headers.get("Location") if response.status in (302, 303) else None

    print("Test: the wrong secret on the authorise page gives no code")
    if authorise("wrong") is not None:
        print("  ERROR: authorise redirected with the wrong secret")
        failed = True

    print("Test: the right secret gives a code, and the code a read-only token with no client secret")
    location = authorise(TEST_SECRET)
    code = parse_qs(urlparse(location or "").query).get("code", [None])[0]
    if not code:
        print("  ERROR: no code in the authorise redirect {}".format(location))
        return True
    status, token = call(server.oauth_token, FakeJsonRequest({"grant_type": "authorization_code", "code": code, "client_id": client["client_id"], "redirect_uri": "https://example.com/cb", "code_verifier": verifier}))
    if status != 200 or token.get("scope") != "mcp:read":
        print("  ERROR: token exchange gave {} {}".format(status, token))
        return True
    payload = server.verify_access_token(token["access_token"])
    if not payload or payload.get("scope") != "mcp:read":
        print("  ERROR: the token does not carry the scope asked for at authorise: {}".format(payload))
        failed = True

    print("Test: the token request cannot widen the scope approved at authorise")
    location = authorise(TEST_SECRET)
    code = parse_qs(urlparse(location or "").query).get("code", [None])[0]
    status, token = call(server.oauth_token, FakeJsonRequest({"grant_type": "authorization_code", "code": code, "client_id": client["client_id"], "redirect_uri": "https://example.com/cb", "code_verifier": verifier, "scope": "mcp:control mcp:write"}))
    if status != 200 or token.get("scope") != "mcp:read":
        print("  ERROR: asking for more at the token endpoint gave {} {}".format(status, token.get("scope")))
        failed = True

    print("Test: a crafted state cannot add parameters to the redirect")
    response = asyncio.run(server.oauth_authorize(FakeJsonRequest(form=dict(form, secret=TEST_SECRET, state="x&code=attacker"))))
    query = parse_qs(urlparse(response.headers.get("Location", "")).query)
    if query.get("code", [None]) == ["attacker"] or len(query.get("code", [])) != 1 or query.get("state") != ["x&code=attacker"]:
        print("  ERROR: the redirect query was {}".format(query))
        failed = True

    print("Test: a request naming no MCP scope gets all three, and unknown scopes are dropped")
    if server.granted_scopes("openid profile") != ["mcp:read", "mcp:write", "mcp:control"] or server.granted_scopes("openid mcp:read") != ["mcp:read"] or server.granted_scopes(None) != ["mcp:read", "mcp:write", "mcp:control"]:
        print("  ERROR: granted_scopes gave {} / {}".format(server.granted_scopes("openid profile"), server.granted_scopes("openid mcp:read")))
        failed = True
    return failed


def test_mcp_authorise_page_escapes(my_predbat):
    """Values from the request are escaped on the authorise page, so a crafted link cannot run a script that reads the secret"""
    failed = False
    print("**** Testing MCP authorise page escapes request values ****")
    server = make_server(my_predbat)
    payload = "<script>alert(1)</script>"
    query = {"client_id": payload, "redirect_uri": 'https://example.com/cb"><script>x</script>', "response_type": "code", "state": payload, "code_challenge": "abc", "code_challenge_method": "S256", "scope": payload}
    response = asyncio.run(server.oauth_authorize(FakeJsonRequest(method="GET", query=query)))
    if "<script>alert(1)</script>" in response.text or '"><script>' in response.text:
        print("  ERROR: the authorise page contains an unescaped value")
        failed = True
    if "&lt;script&gt;alert(1)&lt;/script&gt;" not in response.text:
        print("  ERROR: the escaped client_id is missing from the page")
        failed = True
    return failed


def test_mcp_redirect_uri_checked(my_predbat):
    """An unusable redirect_uri is refused with a page of its own, never redirected to, at authorise and at registration"""
    failed = False
    print("**** Testing MCP refuses unusable redirect addresses ****")
    server = make_server(my_predbat)

    print("Test: which redirect addresses are accepted")
    accepted = ["https://claude.ai/api/mcp/auth_callback", "https://example.com/cb?x=1", "http://localhost:33418/cb", "http://127.0.0.1:8080/", "http://[::1]:9000/cb", "cursor://oauth/callback"]
    refused = [
        None,
        "",
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "data:text/html,hi",
        "file:///etc/passwd",
        "http://evil.example/cb",
        "http://192.168.1.10/cb",
        "https:///nohost",
        "https://claude.ai@evil.example/cb",
        "https://example.com/cb#frag",
        "/relative/cb",
        "not a uri",
    ]
    for uri in accepted:
        if web_mcp.redirect_uri_problem(uri):
            print("  ERROR: {} was refused: {}".format(uri, web_mcp.redirect_uri_problem(uri)))
            failed = True
    for uri in refused:
        if not web_mcp.redirect_uri_problem(uri):
            print("  ERROR: {!r} was accepted".format(uri))
            failed = True

    def get(query):
        """Open the authorise page with a query string; return the response."""
        return asyncio.run(server.oauth_authorize(FakeJsonRequest(method="GET", query=query)))

    good = {"client_id": "connector", "redirect_uri": "https://example.com/cb", "response_type": "code", "state": "s1", "code_challenge": "abc", "code_challenge_method": "S256"}

    print("Test: a bad or missing redirect_uri, or a missing client_id, shows a page and redirects nowhere")
    for label, query in (
        ("a javascript: redirect", dict(good, redirect_uri="javascript:alert(1)")),
        ("a plain http redirect to another machine", dict(good, redirect_uri="http://evil.example/cb")),
        ("no redirect_uri", {key: value for key, value in good.items() if key != "redirect_uri"}),
        ("no client_id", {key: value for key, value in good.items() if key != "client_id"}),
        ("no redirect_uri and no PKCE", {"client_id": "connector", "response_type": "code"}),
    ):
        response = get(query)
        if response.status != 400 or "Location" in response.headers or "cannot be used" not in response.text:
            print("  ERROR: {} gave {} {}".format(label, response.status, dict(response.headers)))
            failed = True

    print("Test: once the redirect_uri is checked, an error in the rest still goes back to it")
    response = get(dict(good, code_challenge_method="plain"))
    if response.status not in (302, 303) or not response.headers.get("Location", "").startswith("https://example.com/cb?"):
        print("  ERROR: a bad PKCE method gave {} {}".format(response.status, response.headers.get("Location")))
        failed = True

    print("Test: the sign-in page names where the approval goes")
    response = get(good)
    if response.status != 200 or "<strong>example.com</strong> access to Predbat" not in response.text:
        print("  ERROR: the sign-in page does not name the destination: {}".format(response.status))
        failed = True

    print("Test: a posted form with a bad redirect_uri gets no code, even with the right secret")
    form = dict(good, redirect_uri="https://example.com/cb#steal", secret=TEST_SECRET)
    response = asyncio.run(server.oauth_authorize(FakeJsonRequest(form=form)))
    if response.status != 400 or "Location" in response.headers or server.authorization_codes:
        print("  ERROR: a posted bad redirect_uri gave {} and {} codes".format(response.status, len(server.authorization_codes)))
        failed = True

    print("Test: the authorisation code and state are not written to the log")
    logged = []
    original_log = server.log
    server.log = logged.append
    try:
        response = asyncio.run(server.oauth_authorize(FakeJsonRequest(form=dict(good, state="state-that-must-not-be-logged", secret=TEST_SECRET))))
    finally:
        server.log = original_log
    code = parse_qs(urlparse(response.headers.get("Location", "")).query).get("code", [None])[0]
    if not code:
        print("  ERROR: a good form gave no code: {}".format(response.status))
        failed = True
    elif any(code in line or "state-that-must-not-be-logged" in line for line in logged):
        print("  ERROR: the log holds the code or state: {}".format(logged))
        failed = True

    print("Test: registration refuses the same addresses authorise would")
    for uris in (["javascript:alert(1)"], ["https://example.com/cb", "http://evil.example/cb"], "https://example.com/cb"):
        status, data = call(server.oauth_register, FakeJsonRequest({"client_name": "probe", "redirect_uris": uris}))
        if status != 400 or data.get("error") != "invalid_redirect_uri":
            print("  ERROR: registering {} gave {} {}".format(uris, status, data))
            failed = True
    status, data = call(server.oauth_register, FakeJsonRequest({"client_name": "desktop", "redirect_uris": ["http://127.0.0.1:33418/cb", "cursor://oauth/callback"]}))
    if status != 201:
        print("  ERROR: a loopback and an app-scheme redirect were refused: {} {}".format(status, data))
        failed = True
    return failed


def test_mcp_base_url_behind_proxy(my_predbat):
    """Behind a TLS-terminating proxy or tunnel the discovery documents advertise https, and tokens for that URL are accepted"""
    failed = False
    print("**** Testing MCP base URL behind a reverse proxy / Cloudflare Tunnel ****")
    server = make_server(my_predbat)

    def base(headers, host="predbat.example:8199"):
        """Return get_base_url for a request with these headers and Host."""
        request = FakeJsonRequest(headers=headers, method="GET")
        request.host = host
        return server.get_base_url(request)

    print("Test: the discovery documents advertise https behind a tunnel")
    tunnel = {"CF-Visitor": '{"scheme":"https"}', "X-Forwarded-Proto": "http"}
    for handler in (server.oauth_metadata, server.oauth_metadata_mcp):
        request = FakeJsonRequest(headers=tunnel, method="GET")
        request.host = "mcp.example.com"
        _, metadata = call(handler, request)
        for key in ("issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint"):
            if not str(metadata.get(key, "")).startswith("https://mcp.example.com"):
                print("  ERROR: {} {} is {}".format(handler.__name__, key, metadata.get(key)))
                failed = True
    request = FakeJsonRequest(headers=tunnel, method="GET")
    request.host = "mcp.example.com"
    _, resource_metadata = call(server.oauth_protected_resource_metadata, request)
    if resource_metadata.get("resource") != "https://mcp.example.com" or resource_metadata.get("authorization_servers") != ["https://mcp.example.com"]:
        print("  ERROR: protected resource metadata is {}".format(resource_metadata))
        failed = True

    print("Test: the /mcp challenge points at the https resource metadata behind a tunnel")
    server.mcp_server = object()  # Only checked for presence before the Authorization header is read
    for handler in (server.html_mcp_get, server.html_mcp_post):
        request = FakeJsonRequest(headers=tunnel, method="GET")
        request.host = "mcp.example.com"
        response = asyncio.run(handler(request))
        www_auth = response.headers.get("WWW-Authenticate", "")
        if response.status != 401 or 'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource"' not in www_auth:
            print("  ERROR: {} gave status {} with WWW-Authenticate {}".format(handler.__name__, response.status, www_auth))
            failed = True

    print("Test: tokens for the https resource, or its /mcp endpoint, are accepted; others are not")
    for aud in ("https://mcp.example.com", "https://mcp.example.com/mcp", "https://mcp.example.com/", "http://mcp.example.com"):
        token = server.generate_access_token("connector", resource=aud)
        if not server.verify_access_token(token, expected_audience="https://mcp.example.com"):
            print("  ERROR: token with audience {} was refused".format(aud))
            failed = True
    token = server.generate_access_token("connector", resource="https://other.example.com")
    logged = []
    server.log = lambda message, *args, **kwargs: logged.append(message)
    try:
        if server.verify_access_token(token, expected_audience="https://mcp.example.com"):
            print("  ERROR: token for another server was accepted")
            failed = True
    finally:
        server.log = my_predbat.log
    if not any("Invalid token audience" in line for line in logged):
        print("  ERROR: a wrong-audience token was not logged as one: {}".format(logged))
        failed = True

    print("Test: the base URL follows the proxy headers, and ignores bad ones")
    cases = [
        ("no proxy headers", {}, "predbat.example:8199", "http://predbat.example:8199"),
        ("underscore in Host kept", {}, "My_Predbat:8199", "http://My_Predbat:8199"),
        ("Cloudflare CF-Visitor", {"CF-Visitor": '{"scheme":"https"}', "X-Forwarded-Proto": "http"}, "mcp.example.com", "https://mcp.example.com"),
        ("X-Forwarded-Proto", {"X-Forwarded-Proto": "https"}, "mcp.example.com", "https://mcp.example.com"),
        ("X-Forwarded-Proto chain", {"X-Forwarded-Proto": "https, http"}, "mcp.example.com", "https://mcp.example.com"),
        ("X-Forwarded-Host", {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "mcp.example.com"}, "localhost:8199", "https://mcp.example.com"),
        ("default port dropped", {"X-Forwarded-Proto": "https"}, "mcp.example.com:443", "https://mcp.example.com"),
        ("bad CF-Visitor ignored", {"CF-Visitor": "not json"}, "predbat.example:8199", "http://predbat.example:8199"),
        ("unknown scheme ignored", {"X-Forwarded-Proto": "javascript"}, "predbat.example:8199", "http://predbat.example:8199"),
        ("injected host refused", {"X-Forwarded-Host": 'evil.com", x="'}, "predbat.example:8199", "http://localhost:8199"),
    ]
    for name, headers, host, expected in cases:
        got = base(headers, host)
        if got != expected:
            print("  ERROR: {}: expected {} got {}".format(name, expected, got))
            failed = True
    return failed


def test_mcp_redirect_helper_edge_shapes(my_predbat):
    """The redirect helpers handle the shapes they must not trust: an empty host, a malformed URI and an app scheme."""
    failed = False
    print("**** Testing MCP redirect helpers on shapes they must not trust ****")

    print("Test: an empty or missing host is not a loopback")
    if web_mcp.is_loopback_host("") or web_mcp.is_loopback_host(None):
        print("  ERROR: is_loopback_host accepted an empty or missing host")
        failed = True

    print("Test: a truncated IPv6 literal is refused as malformed, not crashed on")
    if web_mcp.redirect_uri_problem("http://[::1") != "redirect_uri is not a valid URI":
        print("  ERROR: the truncated IPv6 literal gave {!r}".format(web_mcp.redirect_uri_problem("http://[::1")))
        failed = True

    print("Test: an app scheme is named by its scheme on the sign-in page")
    if web_mcp.redirect_destination("cursor://oauth/callback") != "the cursor: app":
        print("  ERROR: the app scheme gave {!r}".format(web_mcp.redirect_destination("cursor://oauth/callback")))
        failed = True
    return failed


def test_mcp_bearer_auth_and_secret_matching(my_predbat):
    """authenticate_bearer refuses a token that is neither a signed access token nor the mcp_secret, and secret_matches refuses empty comparisons."""
    failed = False
    print("**** Testing MCP bearer authentication refusals ****")
    server = make_server(my_predbat)

    print("Test: a token that is neither signed correctly nor the secret is refused")
    if server.authenticate_bearer("not-a-token", "http://predbat.example:8199", "GET") != (False, None):
        print("  ERROR: an unknown bearer was accepted")
        failed = True

    print("Test: an empty value never matches the secret, and an empty secret matches nothing")
    if server.secret_matches("") or server.secret_matches(None) or not server.secret_matches(TEST_SECRET):
        print("  ERROR: secret_matches accepted an empty value or refused the real secret")
        failed = True
    empty_secret_server = make_server(my_predbat, secret="")
    if empty_secret_server.secret_matches("anything") or empty_secret_server.secret_matches(""):
        print("  ERROR: an empty mcp_secret matched a submitted value")
        failed = True

    print("Test: the legacy secret authenticates with no scopes of its own")
    if server.authenticate_bearer(TEST_SECRET, "http://predbat.example:8199", "GET") != (True, None):
        print("  ERROR: the legacy secret was refused")
        failed = True
    return failed


def test_mcp_verify_access_token_never_propagates(my_predbat):
    """verify_access_token returns None, never raises, however the token or the expected audience is hostile."""
    failed = False
    print("**** Testing MCP token verification refusals ****")
    server = make_server(my_predbat)

    print("Test: a correctly signed token that is not an access token is refused")
    refresh_token = jwt_hs256.encode({"sub": "probe", "client_id": "probe", "type": "refresh", "aud": "http://localhost:8199", "scope": "", "iat": datetime.now(timezone.utc), "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, server.jwt_secret)
    if server.verify_access_token(refresh_token) is not None:
        print("  ERROR: a refresh-type token was accepted as an access token")
        failed = True

    print("Test: a non-string expected audience cannot crash the verifier")
    if server.verify_access_token("not-a-token", expected_audience=123) is not None:
        print("  ERROR: an integer audience was accepted")
        failed = True

    print("Test: an audience whose startswith() raises is refused, whatever it claims")
    for message in ("token expired", "bad audience value", "something else entirely"):
        if server.verify_access_token("not-a-token", expected_audience=ExplodingHost(message)) is not None:
            print("  ERROR: the exploding audience {!r} was accepted".format(message))
            failed = True
    return failed


def test_mcp_get_base_url_strips_the_default_http_port(my_predbat):
    """get_base_url drops the :80 port when the proxy says the client spoke plain http, as it drops :443 for https."""
    failed = False
    print("**** Testing MCP base URL default-port handling ****")
    server = make_server(my_predbat)

    print("Test: a plain http origin on the default port keeps the scheme and loses the port")
    request = FakeJsonRequest(headers={"X-Forwarded-Proto": "http"})
    request.host = "example.com:80"
    if server.get_base_url(request) != "http://example.com":
        print("  ERROR: the http :80 host was not stripped: {}".format(server.get_base_url(request)))
        failed = True

    print("Test: an https origin on the default port keeps the scheme and loses the port")
    request = FakeJsonRequest(headers={"X-Forwarded-Proto": "https"})
    request.host = "example.com:443"
    if server.get_base_url(request) != "https://example.com":
        print("  ERROR: the https :443 host was not stripped: {}".format(server.get_base_url(request)))
        failed = True
    return failed


def test_mcp_oauth_authorize_post_missing_params(my_predbat):
    """A posted form that cannot name a valid client gets the sign-in page saying why, not a redirect."""
    failed = False
    print("**** Testing MCP authorise POST parameter checks ****")
    server = make_server(my_predbat)

    for label, form in (("no client_id", {"redirect_uri": "https://example.com/cb", "response_type": "code"}), ("a response_type that is not code", {"client_id": "connector", "redirect_uri": "https://example.com/cb", "response_type": "token"})):
        print("Test: a posted form with {} shows the sign-in page with the reason".format(label))
        response = asyncio.run(server.oauth_authorize(FakeJsonRequest(form=form)))
        if response.status != 200 or "Missing required OAuth parameters" not in response.text or "Location" in response.headers:
            print("  ERROR: {} gave {} {}".format(label, response.status, dict(response.headers)))
            failed = True
    return failed


def test_mcp_oauth_authorize_get_refusals_redirect_with_error(my_predbat):
    """A GET that cannot proceed redirects back to the client with an OAuth error, rather than showing a page."""
    failed = False
    print("**** Testing MCP authorise GET refusals ****")
    server = make_server(my_predbat)
    good = {"client_id": "connector", "redirect_uri": "https://example.com/cb", "state": "s1"}

    print("Test: a response_type that is not code goes back to the client as invalid_request")
    response = asyncio.run(server.oauth_authorize(FakeJsonRequest(method="GET", query=dict(good, response_type="token"))))
    query = parse_qs(urlparse(response.headers.get("Location", "")).query)
    if response.status not in (302, 303) or query.get("error") != ["invalid_request"] or query.get("state") != ["s1"]:
        print("  ERROR: {} {}".format(response.status, response.headers.get("Location")))
        failed = True

    print("Test: a missing PKCE challenge goes back to the client saying PKCE is required")
    response = asyncio.run(server.oauth_authorize(FakeJsonRequest(method="GET", query=dict(good, response_type="code"))))
    query = parse_qs(urlparse(response.headers.get("Location", "")).query)
    if response.status not in (302, 303) or query.get("error") != ["invalid_request"] or "PKCE required" not in query.get("error_description", [""])[0]:
        print("  ERROR: {} {}".format(response.status, response.headers.get("Location")))
        failed = True
    return failed


def test_mcp_oauth_authorize_post_exception_gives_500(my_predbat):
    """A request whose body cannot be read at all gets the endpoint's 500, not a dead route."""
    failed = False
    print("**** Testing MCP authorise endpoint exception guard ****")
    server = make_server(my_predbat)
    response = asyncio.run(server.oauth_authorize(ExplodingPostRequest()))
    if response.status != 500 or "could not be read" not in response.text:
        print("  ERROR: {} {!r}".format(response.status, response.text[:200]))
        failed = True
    return failed


def test_mcp_oauth_register_and_token_bad_shapes(my_predbat):
    """The registration and token endpoints answer malformed requests with their documented errors, and never crash."""
    failed = False
    print("**** Testing MCP register and token endpoint malformed requests ****")
    server = make_server(my_predbat)

    print("Test: a registration without a JSON content type is refused with 400")
    status, data = call(server.oauth_register, FakeJsonRequest(body={"client_name": "probe"}, headers={"Content-Type": "text/plain"}))
    if status != 400 or data.get("error") != "invalid_request":
        print("  ERROR: {} {}".format(status, data))
        failed = True

    print("Test: a registration whose body is a list gets the 500 the endpoint guard returns")
    status, data = call(server.oauth_register, FakeJsonRequest(body=[1, 2]))
    if status != 500 or data.get("error") != "server_error":
        print("  ERROR: {} {}".format(status, data))
        failed = True

    print("Test: a form-encoded token request is understood, and an unsupported grant is refused")
    status, data = call(server.oauth_token, FakeJsonRequest(form={"grant_type": "password"}, headers={"Content-Type": "application/x-www-form-urlencoded"}))
    if status != 400 or data.get("error") != "unsupported_grant_type":
        print("  ERROR: {} {}".format(status, data))
        failed = True

    print("Test: a token request whose body is a list gets the 500 the endpoint guard returns")
    status, data = call(server.oauth_token, FakeJsonRequest(body=[1, 2]))
    if status != 500 or data.get("error") != "server_error":
        print("  ERROR: {} {}".format(status, data))
        failed = True

    print("Test: client credentials with the wrong secret are refused with 401")
    status, data = call(server.oauth_token, FakeJsonRequest({"grant_type": "client_credentials", "client_id": "machine", "client_secret": "wrong-secret"}))
    if status != 401 or data.get("error") != "invalid_client":
        print("  ERROR: {} {}".format(status, data))
        failed = True
    return failed


def test_mcp_authorization_code_exchange_refusals(my_predbat):
    """The authorization code exchange refuses every way a code can be wrong, with the error the RFC names."""
    failed = False
    print("**** Testing MCP authorization code exchange refusals ****")
    server = make_server(my_predbat)

    verifier = "a-pkce-code-verifier-that-is-long-enough-for-the-test-0123456789"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")

    def seed(code, **overrides):
        """Store an authorization code for `code`, with the overrides applied."""
        data = {"client_id": "connector", "redirect_uri": "https://example.com/cb", "code_challenge": challenge, "code_challenge_method": "S256", "state": "", "scope": "", "expires": datetime.now(timezone.utc) + timedelta(minutes=5), "used": False}
        data.update(overrides)
        server.authorization_codes[code] = data

    def exchange(body):
        """POST the token endpoint for one code; return (status, error code, error description)."""
        status, data = call(server.oauth_token, FakeJsonRequest(dict({"grant_type": "authorization_code"}, **body)))
        return status, data.get("error", ""), data.get("error_description", "")

    print("Test: a request naming no code, client or redirect is refused as invalid_request")
    status, error, description = exchange({})
    if status != 400 or error != "invalid_request" or "required" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True

    print("Test: an unknown code is refused as invalid_grant")
    status, error, description = exchange({"code": "no-such-code", "client_id": "connector", "redirect_uri": "https://example.com/cb"})
    if status != 400 or error != "invalid_grant" or "Invalid or expired" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True

    print("Test: a used code is refused and removed")
    seed("used-code", used=True)
    status, error, description = exchange({"code": "used-code", "client_id": "connector", "redirect_uri": "https://example.com/cb"})
    if status != 400 or error != "invalid_grant" or "already been used" not in description or "used-code" in server.authorization_codes:
        print("  ERROR: {} {} {} {}".format(status, error, description, "used-code" in server.authorization_codes))
        failed = True

    print("Test: an expired code is refused and removed")
    seed("expired-code", expires=datetime.now(timezone.utc) - timedelta(minutes=5))
    status, error, description = exchange({"code": "expired-code", "client_id": "connector", "redirect_uri": "https://example.com/cb"})
    if status != 400 or error != "invalid_grant" or "has expired" not in description or "expired-code" in server.authorization_codes:
        print("  ERROR: {} {} {} {}".format(status, error, description, "expired-code" in server.authorization_codes))
        failed = True

    print("Test: a code issued to another client is refused")
    seed("other-client", client_id="someone-else")
    status, error, description = exchange({"code": "other-client", "client_id": "connector", "redirect_uri": "https://example.com/cb"})
    if status != 400 or error != "invalid_grant" or "client_id does not match" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True

    print("Test: a code issued for another redirect is refused")
    seed("other-uri", redirect_uri="https://elsewhere.example/cb")
    status, error, description = exchange({"code": "other-uri", "client_id": "connector", "redirect_uri": "https://example.com/cb"})
    if status != 400 or error != "invalid_grant" or "redirect_uri does not match" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True

    print("Test: a code with no PKCE challenge is refused")
    seed("no-challenge", code_challenge=None)
    status, error, description = exchange({"code": "no-challenge", "client_id": "connector", "redirect_uri": "https://example.com/cb", "code_verifier": verifier})
    if status != 400 or error != "invalid_grant" or "PKCE is required" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True

    print("Test: a request with no code_verifier is refused")
    seed("with-challenge")
    status, error, description = exchange({"code": "with-challenge", "client_id": "connector", "redirect_uri": "https://example.com/cb"})
    if status != 400 or error != "invalid_request" or "code_verifier required" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True

    print("Test: a verifier that does not match the challenge is refused")
    seed("mismatch")
    status, error, description = exchange({"code": "mismatch", "client_id": "connector", "redirect_uri": "https://example.com/cb", "code_verifier": "a-wrong-verifier-that-does-not-match-the-challenge"})
    if status != 400 or error != "invalid_grant" or "PKCE verification failed" not in description:
        print("  ERROR: {} {} {}".format(status, error, description))
        failed = True
    return failed


def test_mcp_authorization_code_cleanup_removes_used_code(my_predbat):
    """A successfully exchanged code is purged after its delay, so even a determined client cannot replay it."""
    failed = False
    print("**** Testing MCP authorization code cleanup ****")
    server = make_server(my_predbat)

    verifier = "a-pkce-code-verifier-that-is-long-enough-for-the-test-0123456789"
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    server.authorization_codes["cleanup-code"] = {
        "client_id": "connector",
        "redirect_uri": "https://example.com/cb",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "",
        "scope": "",
        "expires": datetime.now(timezone.utc) + timedelta(minutes=5),
        "used": False,
    }

    real_sleep = asyncio.sleep

    async def short_sleep(delay, *args, **kwargs):
        """The cleanup delay is a minute in production; a shorter tick lets the test see the purge at once."""
        return await real_sleep(min(delay, 0.01), *args, **kwargs)

    async def exchange_and_wait():
        """Exchange the code, then give the cleanup task its tick."""
        response = await server.oauth_token(FakeJsonRequest({"grant_type": "authorization_code", "code": "cleanup-code", "client_id": "connector", "redirect_uri": "https://example.com/cb", "code_verifier": verifier}))
        status = response.status
        await real_sleep(0.05)
        return status

    with patch("asyncio.sleep", short_sleep):
        status = asyncio.run(exchange_and_wait())
    if status != 200:
        print("  ERROR: the exchange gave {}".format(status))
        failed = True
    if "cleanup-code" in server.authorization_codes:
        print("  ERROR: the used code was not purged")
        failed = True
    return failed


def test_mcp_html_mcp_endpoint_auth(my_predbat):
    """The /mcp endpoints answer 503 with no server, 401 to a bearer that is neither a token nor the secret, and 500 when the tool layer raises."""
    failed = False
    print("**** Testing MCP /mcp endpoint authentication ****")
    server = make_server(my_predbat)
    server.mcp_server = None

    print("Test: with no MCP server, both endpoints answer 503")
    status, data = call(server.html_mcp_get, FakeJsonRequest(method="GET"))
    if status != 503 or data.get("error") != "MCP server is not available.":
        print("  ERROR: GET gave {} {}".format(status, data))
        failed = True
    status, data = call(server.html_mcp_post, FakeJsonRequest({}))
    if status != 503 or "not available" not in data.get("error", {}).get("message", ""):
        print("  ERROR: POST gave {} {}".format(status, data))
        failed = True

    server.mcp_server = MCPServerWrapper(my_predbat, log_func=my_predbat.log)
    legacy_headers = {"Content-Type": "application/json", "Authorization": "Bearer " + TEST_SECRET}
    bad_headers = {"Content-Type": "application/json", "Authorization": "Bearer not-a-token"}

    print("Test: a GET with the legacy secret reaches the JSON-RPC layer, which refuses GET")
    status, data = call(server.html_mcp_get, FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=legacy_headers, method="GET"))
    if status != 200 or data.get("error", {}).get("code") != -32600 or "GET not supported" not in data.get("error", {}).get("message", ""):
        print("  ERROR: {} {}".format(status, data))
        failed = True

    print("Test: a POST with the legacy secret runs the method")
    status, data = call(server.html_mcp_post, FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=legacy_headers))
    if status != 200 or not isinstance(data.get("result", {}).get("tools"), list):
        print("  ERROR: {} {}".format(status, data))
        failed = True

    print("Test: a bearer that is neither a token nor the secret is refused with 401 on both endpoints")
    status, data = call(server.html_mcp_get, FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=bad_headers, method="GET"))
    if status != 401 or data.get("error", {}).get("code") != -32600:
        print("  ERROR: GET gave {} {}".format(status, data))
        failed = True
    status, data = call(server.html_mcp_post, FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=bad_headers))
    if status != 401 or data.get("error", {}).get("code") != -32600:
        print("  ERROR: POST gave {} {}".format(status, data))
        failed = True

    print("Test: a raising tool layer gives 500, not a dead route")
    server.mcp_server = ExplodingMCP()
    status, data = call(server.html_mcp_get, FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=legacy_headers, method="GET"))
    if status != 500 or data.get("error", {}).get("code") != -32603:
        print("  ERROR: GET gave {} {}".format(status, data))
        failed = True
    status, data = call(server.html_mcp_post, FakeJsonRequest({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=legacy_headers))
    if status != 500 or data.get("error", {}).get("code") != -32603:
        print("  ERROR: POST gave {} {}".format(status, data))
        failed = True
    return failed


def test_mcp_start_serves_and_stops_on_an_ephemeral_port(my_predbat):
    """With a real secret the server binds an ephemeral port, serves and stops cleanly, reporting itself healthy while it runs."""
    failed = False
    print("**** Testing MCP start() binds, serves and stops ****")
    server = make_server(my_predbat)
    server.mcp_port = 0

    real_sleep = asyncio.sleep

    async def short_sleep(delay, *args, **kwargs):
        """The serving loop checks api_stop every five seconds; a shorter tick lets the test stop it at once."""
        return await real_sleep(min(delay, 0.01), *args, **kwargs)

    async def run_briefly():
        """Start the server, look at its state while it runs, then stop it."""
        server.api_stop = False
        with patch("asyncio.sleep", short_sleep):
            task = asyncio.create_task(server.start())
            await real_sleep(0.05)
            state = (server.api_started, server.is_alive(), server.mcp_server)
            server.api_stop = True
            await asyncio.wait_for(task, timeout=10)
        return state

    started, alive, mcp_server = asyncio.run(run_briefly())
    if not started:
        print("  ERROR: api_started stayed False, so start() never reported the server as up")
        failed = True
    if not alive:
        print("  ERROR: a serving server reported itself unhealthy")
        failed = True
    if not isinstance(mcp_server, MCPServerWrapper):
        print("  ERROR: the server did not create its MCP wrapper: {!r}".format(mcp_server))
        failed = True
    if server.api_started:
        print("  ERROR: api_started is still True after start() returned")
        failed = True
    return failed


def test_mcp_favicon_and_default_route(my_predbat):
    """The favicon handler returns the bat SVG, and unmatched routes get a plain 404."""
    failed = False
    print("**** Testing MCP favicon and default route ****")
    server = make_server(my_predbat)
    request = FakeJsonRequest(method="GET")
    request.path = "/favicon.ico"

    response = asyncio.run(server.favicon(request))
    if response.status != 200 or "<svg" not in response.text or response.content_type != "image/svg+xml":
        print("  ERROR: the favicon gave {} {!r}".format(response.status, response.content_type))
        failed = True

    response = asyncio.run(server.default_route(request))
    if response.status != 404 or response.text != "Not Found":
        print("  ERROR: the default route gave {} {!r}".format(response.status, response.text))
        failed = True
    return failed


def run_web_mcp_auth_tests(my_predbat):
    """Run every MCP OAuth/authorisation test, returning True if any of them failed."""
    failed = False
    failed |= test_mcp_register_returns_no_secret(my_predbat)
    failed |= test_mcp_signing_key(my_predbat)
    failed |= test_mcp_refuses_default_secret(my_predbat)
    failed |= test_mcp_scopes_enforced(my_predbat)
    failed |= test_mcp_public_client_flow(my_predbat)
    failed |= test_mcp_authorise_page_escapes(my_predbat)
    failed |= test_mcp_redirect_uri_checked(my_predbat)
    failed |= test_mcp_base_url_behind_proxy(my_predbat)
    failed |= test_mcp_redirect_helper_edge_shapes(my_predbat)
    failed |= test_mcp_bearer_auth_and_secret_matching(my_predbat)
    failed |= test_mcp_verify_access_token_never_propagates(my_predbat)
    failed |= test_mcp_get_base_url_strips_the_default_http_port(my_predbat)
    failed |= test_mcp_oauth_authorize_post_missing_params(my_predbat)
    failed |= test_mcp_oauth_authorize_get_refusals_redirect_with_error(my_predbat)
    failed |= test_mcp_oauth_authorize_post_exception_gives_500(my_predbat)
    failed |= test_mcp_oauth_register_and_token_bad_shapes(my_predbat)
    failed |= test_mcp_authorization_code_exchange_refusals(my_predbat)
    failed |= test_mcp_authorization_code_cleanup_removes_used_code(my_predbat)
    failed |= test_mcp_html_mcp_endpoint_auth(my_predbat)
    failed |= test_mcp_start_serves_and_stops_on_an_ephemeral_port(my_predbat)
    failed |= test_mcp_favicon_and_default_route(my_predbat)
    return failed
