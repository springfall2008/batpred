# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Tests for plugin page registration, routing, navigation and rendering."""

import asyncio

from aiohttp import web as aiohttp_web

from web import WebInterface
from web_helper import get_menu_html


def make_web():
    """Build the small part of WebInterface needed by registration tests."""
    web = WebInterface.__new__(WebInterface)
    web.registered_endpoints = []
    web.registered_pages = {}
    web.log = lambda message: None
    return web


def test_plugin_endpoints_are_registered_once_at_the_canonical_route():
    web = make_web()

    async def handler(request):
        return aiohttp_web.Response(text="ok")

    web.register_endpoint("/api/tariff_savings", handler, "GET")
    web.register_endpoint("/api/example/run", handler, "POST")
    web.register_endpoint("/metrics", handler, "GET")

    class Router:
        def __init__(self):
            self.routes = []

        def add_get(self, path, route_handler):
            self.routes.append(("GET", path, route_handler))

        def add_post(self, path, route_handler):
            self.routes.append(("POST", path, route_handler))

    app = type("App", (), {"router": Router()})()
    web.register_plugin_endpoint_routes(app)

    assert [(method, path) for method, path, _ in app.router.routes] == [
        ("GET", "/api/tariff_savings"),
        ("POST", "/api/example/run"),
        ("GET", "/metrics"),
    ]
    assert all(route_handler is handler for _, _, route_handler in app.router.routes)


def test_auth_rules_only_apply_to_the_canonical_api_route():
    web = make_web()
    protected = type("Request", (), {"path": "/api/apps_yaml", "method": "GET"})()
    exempt = type("Request", (), {"path": "/api/login", "method": "GET"})()
    write = type("Request", (), {"path": "/api/tariff_savings", "method": "POST"})()
    assert web.web_auth_required(protected) is True
    assert web.web_auth_required(exempt) is False
    assert web.web_auth_required(write) is True


def test_classic_plugin_page_bootstraps_ingress_aware_api_helper_without_base_tag():
    web = make_web()

    async def page_handler(request):
        return "<section>content</section>"

    web.web_root_from_request = lambda request: "/api/hassio_ingress/abc123/"
    web.get_header = lambda title, web_root=None: (
        '<!doctype html><html><head></head><body><a href="' + web_root + 'plan">'
        '<img src="' + web_root + 'images/logo.svg"><a href="?page=2">'
    )
    page = {"title": "Example", "path": "/plugin/example", "handler": page_handler}
    request = type("Request", (), {"headers": {}})()
    response = asyncio.run(web.html_plugin_page(request, page))
    assert response.status == 200
    assert 'window.predbat={base:"/api/hassio_ingress/abc123/",api:function(route)' in response.text
    assert '<base ' not in response.text
    assert 'href="/api/hassio_ingress/abc123/plan"' in response.text
    assert 'src="/api/hassio_ingress/abc123/images/logo.svg"' in response.text
    assert 'href="?page=2"' in response.text


def test_web_root_from_request_handles_ingress_forwarded_prefix_and_direct_access():
    web = make_web()
    request = type("Request", (), {"headers": {"X-Ingress-Path": "/api/hassio_ingress/token"}})()
    assert web.web_root_from_request(request) == "/api/hassio_ingress/token/"
    request.headers = {"X-Forwarded-Prefix": "/proxy/predbat"}
    assert web.web_root_from_request(request) == "/proxy/predbat/"
    request.headers = {"X-Ingress-Path": "/../outside"}
    assert web.web_root_from_request(request) == "/"
    request.headers = {}
    assert web.web_root_from_request(request) == "/"


def test_register_plugin_page_stores_namespaced_fragment_handler():
    web = make_web()

    async def page_handler(request):
        return "<h1>Plugin content</h1>"

    web.register_page("example_page", "Example Plugin Page", "/example_page", "view-dashboard", handler=page_handler)
    web.register_endpoint("/api/example_page", page_handler, "GET")
    web.register_endpoint("/api/example_page/run", page_handler, "GET")
    web.register_endpoint("/api/example_page/run_all", page_handler, "GET")

    assert [endpoint["path"] for endpoint in web.registered_endpoints] == [
        "/api/example_page",
        "/api/example_page/run",
        "/api/example_page/run_all",
    ]
    assert web.registered_pages["example_page"] == {
        "id": "example_page",
        "title": "Example Plugin Page",
        "path": "/plugin/example_page",
        "icon": "view-dashboard",
        "handler": page_handler,
    }


def test_register_plugin_page_accepts_relative_path_and_rejects_duplicate_routes():
    web = make_web()

    async def page_handler(request):
        return "<p>content</p>"

    web.register_page("first", "First", "reports/monthly", handler=page_handler)
    assert web.registered_pages["first"]["path"] == "/plugin/reports/monthly"

    try:
        web.register_page("second", "Second", "/reports/monthly", handler=page_handler)
    except ValueError as err:
        assert "unique" in str(err)
    else:
        raise AssertionError("A duplicate plugin route should be rejected")


def test_register_plugin_page_requires_async_handler():
    web = make_web()

    async def async_handler(request):
        return "<p>content</p>"

    def sync_handler(request):
        return "<p>content</p>"

    try:
        web.register_page("missing", "Missing", "/missing")
    except ValueError as err:
        assert "asynchronous" in str(err)
    else:
        raise AssertionError("A missing handler should be rejected")

    try:
        web.register_page("sync", "Synchronous", "/sync", handler=sync_handler)
    except ValueError as err:
        assert "asynchronous" in str(err)
    else:
        raise AssertionError("A synchronous handler should be rejected")

    web.register_page("async", "Asynchronous", "/async", handler=async_handler)


def test_register_plugin_page_validates_page_ids():
    web = make_web()

    async def page_handler(request):
        return "<p>content</p>"

    for page_id in ("", "has spaces", "has.dots", "has/slash", "ümlaut"):
        try:
            web.register_page(page_id, "Invalid", "/invalid-" + str(len(page_id)), handler=page_handler)
        except ValueError as err:
            assert "letters, numbers, underscores or hyphens" in str(err)
        else:
            raise AssertionError("Invalid page ID was accepted: {!r}".format(page_id))

    web.register_page("valid-Page_123", "Valid", "/valid", handler=page_handler)


def test_register_plugin_page_rejects_unsafe_paths_and_endpoint_collisions():
    web = make_web()

    async def page_handler(request):
        return "<p>content</p>"

    for path in ("", "/", "//example.com", "/../outside", "/nested/../outside", "/bad?query", "/bad#fragment", "/bad\\path"):
        try:
            web.register_page("unsafe{}".format(len(web.registered_pages)), "Unsafe", path, handler=page_handler)
        except ValueError as err:
            assert "safe plugin-local path" in str(err)
        else:
            raise AssertionError("Unsafe plugin path was accepted: {!r}".format(path))

    web.register_endpoint("/plugin/collision", page_handler, "GET")
    try:
        web.register_page("collision", "Collision", "/collision", handler=page_handler)
    except ValueError as err:
        assert "registered as an endpoint" in str(err)
    else:
        raise AssertionError("A plugin page must not collide with a registered endpoint")


def test_plugin_pages_appear_in_navigation_with_namespaced_paths_and_optional_icons():
    menu = get_menu_html(
        False,
        "./dash",
        False,
        "test",
        "",
        "",
        plugin_pages=[
            {"id": "example_page", "title": "Example Plugin Page", "path": "/plugin/example_page", "icon": "view-dashboard"},
            {"id": "another", "title": "Another screen", "path": "/plugin/another", "icon": None},
        ],
    )

    assert 'data-menu="plugins-menu"' in menu
    assert 'href="./plugin/example_page"' in menu
    assert "mdi-view-dashboard" in menu
    assert 'href="./plugin/another"' in menu
    assert "Another screen" in menu


def test_plugin_menu_is_omitted_when_no_pages_are_registered():
    menu = get_menu_html(False, "./dash", False, "test", "", "", plugin_pages=[])
    assert 'data-menu="plugins-menu"' not in menu


def test_plugin_page_fragment_uses_predbat_page_shell():
    web = make_web()

    async def page_handler(request):
        return "<section><h1>Plugin content</h1></section>"

    web.web_root_from_request = lambda request: "/"
    web.get_header = lambda title, web_root=None: "<!doctype html><html><head></head><body><nav>Predbat</nav>"
    page = {"id": "example_page", "title": "Example Plugin Page", "path": "/plugin/example_page", "icon": None, "handler": page_handler}
    request = type("Request", (), {"headers": {}})()

    response = asyncio.run(web.html_plugin_page(request, page))

    assert response.content_type == "text/html"
    assert 'window.predbat={base:"/",api:function(route)' in response.text
    assert '<base ' not in response.text
    assert "<nav>Predbat</nav>" in response.text
    assert '<main class="plugin-page-content"><section><h1>Plugin content</h1></section></main>' in response.text
    assert response.text.endswith("</body></html>")

def test_plugin_page_rejects_non_html_response():
    web_interface = make_web()

    async def page_handler(request):
        return aiohttp_web.Response(text="not html", content_type="application/json")

    page = {"title": "Example", "handler": page_handler}
    response = asyncio.run(web_interface.html_plugin_page(None, page))
    assert response.status == 500


def test_plugin_page_rejects_complete_html_documents():
    web_interface = make_web()

    async def page_handler(request):
        return "<!doctype html><html><head></head><body>not a fragment</body></html>"

    page = {"title": "Example", "handler": page_handler}
    response = asyncio.run(web_interface.html_plugin_page(None, page))

    assert response.status == 500
    assert "return a fragment" in response.text


def run_plugin_pages_tests(my_predbat=None):
    """Run plugin page tests through Predbat's standard test registry."""
    import inspect
    import sys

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
            import traceback

            traceback.print_exc()
            return True
        print("  OK: {}".format(test_func.__name__))
    return False
