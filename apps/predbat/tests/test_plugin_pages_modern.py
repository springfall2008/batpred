# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Tests for plugin pages in the modern (React) web interface.

The classic interface renders a plugin page at /plugin/<path> inside its own page shell.
The modern interface lists the pages from /api/status, serves its React entry point at
/ui/plugin?id=<page_id> and fetches the bare fragment from /api/plugin_page?id=<page_id>.
"""

import asyncio
import json

from aiohttp import web as aiohttp_web
from aiohttp.test_utils import make_mocked_request

from web import WebInterface


def make_web():
    """Build the small part of WebInterface needed by the fragment API tests."""
    web = WebInterface.__new__(WebInterface)
    web.registered_endpoints = []
    web.registered_pages = {}
    web.log = lambda message: None
    return web


def fragment_request(query):
    """Build a GET request for the plugin fragment API."""
    return make_mocked_request("GET", "/api/plugin_page" + query)


def test_modern_routes_serve_plugin_page_shell_and_fragment_api(my_predbat):
    """The React entry point and the fragment API are mounted with the other modern routes."""
    web = WebInterface(my_predbat, web_port=5062)
    app = aiohttp_web.Application()
    web._register_modern_ui_routes(app)
    routes = {(route.method, route.resource.canonical) for route in app.router.routes()}
    assert ("GET", "/ui/plugin") in routes
    assert ("GET", "/api/plugin_page") in routes


def test_plugin_page_api_returns_bare_fragment_and_forwards_query():
    """The fragment comes back without Predbat's classic header, and the handler sees the page's query string."""
    web = make_web()
    seen = {}

    async def page_handler(request):
        seen["month"] = request.query.get("month")
        return "<section><h1>Plugin content</h1></section>"

    web.register_page("example_page", "Example Plugin Page", "/example_page", handler=page_handler)
    response = asyncio.run(web.html_api_plugin_page(fragment_request("?id=example_page&month=3")))

    assert response.status == 200
    assert response.content_type == "text/html"
    assert response.text == "<section><h1>Plugin content</h1></section>"
    assert response.headers["Cache-Control"] == "no-store"
    assert seen["month"] == "3"


def test_plugin_page_api_accepts_text_html_response():
    """A handler may return a text/html aiohttp response instead of a string."""
    web = make_web()

    async def page_handler(request):
        return aiohttp_web.Response(text="<p>from a response</p>", content_type="text/html")

    web.register_page("example_page", "Example", "/example_page", handler=page_handler)
    response = asyncio.run(web.html_api_plugin_page(fragment_request("?id=example_page")))

    assert response.status == 200
    assert response.text == "<p>from a response</p>"


def test_plugin_page_api_rejects_unknown_or_missing_page_id():
    """An unregistered or absent page id is a 404, not a handler call."""
    web = make_web()
    for query in ("?id=missing", ""):
        response = asyncio.run(web.html_api_plugin_page(fragment_request(query)))
        assert response.status == 404, query


def test_plugin_page_api_applies_the_fragment_contract():
    """The modern API enforces the same contract as the classic page: HTML fragments only."""
    web = make_web()

    async def document_handler(request):
        return "<!doctype html><html><body>not a fragment</body></html>"

    async def json_handler(request):
        return aiohttp_web.Response(text="{}", content_type="application/json")

    async def forbidden_handler(request):
        return aiohttp_web.Response(status=403, text="no")

    web.register_page("document", "Document", "/document", handler=document_handler)
    web.register_page("json", "JSON", "/json", handler=json_handler)
    web.register_page("forbidden", "Forbidden", "/forbidden", handler=forbidden_handler)

    document = asyncio.run(web.html_api_plugin_page(fragment_request("?id=document")))
    assert document.status == 500
    assert "return a fragment" in document.text

    assert asyncio.run(web.html_api_plugin_page(fragment_request("?id=json"))).status == 500
    assert asyncio.run(web.html_api_plugin_page(fragment_request("?id=forbidden"))).status == 403


def test_status_lists_plugin_pages(my_predbat):
    """/api/status tells the modern navigation which plugin pages exist, without exposing handlers."""
    web = WebInterface(my_predbat, web_port=5061)

    status = json.loads(asyncio.run(web.html_api_get_status(None)).text)
    assert status["plugin_pages"] == []

    async def page_handler(request):
        return "<p>content</p>"

    web.register_page("example_page", "Example Plugin Page", "/example_page", icon="view-dashboard", handler=page_handler)
    web.register_page("another", "Another", "/another", handler=page_handler)

    status = json.loads(asyncio.run(web.html_api_get_status(None)).text)
    assert status["plugin_pages"] == [
        {"id": "example_page", "title": "Example Plugin Page", "icon": "view-dashboard"},
        {"id": "another", "title": "Another", "icon": None},
    ]


def run_plugin_pages_modern_tests(my_predbat=None):
    """Run the modern-interface plugin page tests through Predbat's standard test registry."""
    import inspect
    import sys
    import traceback

    module = sys.modules[__name__]
    tests = [obj for name in dir(module) if name.startswith("test_") and callable(obj := getattr(module, name))]
    for test_func in tests:
        try:
            if inspect.signature(test_func).parameters:
                test_func(my_predbat)
            else:
                test_func()
        except Exception as err:
            print("  FAIL: {}: {}".format(test_func.__name__, err))
            traceback.print_exc()
            return True
        print("  OK: {}".format(test_func.__name__))
    return False
