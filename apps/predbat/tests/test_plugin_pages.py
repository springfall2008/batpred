# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

import asyncio

import pytest

from web import WebInterface
from web_helper import get_menu_html


def make_web():
    web = WebInterface.__new__(WebInterface)
    web.registered_endpoints = []
    web.registered_pages = {}
    web.log = lambda message: None
    return web


def test_register_plugin_page_stores_fragment_handler():
    web = make_web()

    async def page_handler(request):
        return "<h1>Plugin content</h1>"

    web.register_page("example_page", "Example Plugin Page", "/example_page", "view-dashboard", handler=page_handler)

    # Mirror the Tariff Savings plugin: register its page first, then its
    # independent API endpoints from the same on_web_start hook.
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
        "path": "/example_page",
        "icon": "view-dashboard",
        "handler": page_handler,
    }


def test_register_plugin_page_rejects_api_endpoint():
    web = make_web()

    async def page_handler(request):
        return "<p>content</p>"

    with pytest.raises(ValueError, match="API endpoints"):
        web.register_page("example_api", "Example API", "/api/example_page", handler=page_handler)


def test_register_plugin_page_requires_handler_and_rejects_duplicates():
    web = make_web()

    async def page_handler(request):
        return "<p>content</p>"

    with pytest.raises(ValueError, match="callable"):
        web.register_page("missing", "Missing", "/missing")

    web.register_page("example_page", "Example Plugin Page", "/example_page", handler=page_handler)

    with pytest.raises(ValueError, match="unique"):
        web.register_page("example_page", "Duplicate", "/another", handler=page_handler)


def test_register_plugin_page_rejects_unsafe_paths_and_icons():
    web = make_web()
    async def page_handler(request):
        return "<p>content</p>"

    with pytest.raises(ValueError, match="safe absolute local path"):
        web.register_page("unsafe", "Unsafe", "/\\\\example.com", handler=page_handler)

    with pytest.raises(ValueError, match="Material Design Icons"):
        web.register_page("bad_icon", "Bad icon", "/example_page", "mdi mdi-home", handler=page_handler)


def test_plugin_pages_appear_in_navigation_with_optional_icon():
    menu = get_menu_html(
        False,
        "./dash",
        False,
        "test",
        "",
        "",
        plugin_pages=[
            {"id": "example_page", "title": "Example Plugin Page", "path": "/example_page", "icon": "view-dashboard"},
            {"id": "another", "title": "Another screen", "path": "/another", "icon": None},
        ],
    )

    assert 'data-menu="plugins-menu"' in menu
    assert 'href="./example_page"' in menu
    assert 'mdi-view-dashboard' in menu
    assert 'href="./another"' in menu
    assert "Another screen" in menu


def test_plugin_menu_is_omitted_when_no_pages_are_registered():
    menu = get_menu_html(False, "./dash", False, "test", "", "", plugin_pages=[])

    assert 'data-menu="plugins-menu"' not in menu



def test_plugin_page_fragment_uses_predbat_page_shell():
    web = make_web()

    async def page_handler(request):
        return "<section><h1>Plugin content</h1></section>"

    web.get_header = lambda title: "<!doctype html><html><head></head><body><nav>Predbat</nav>"
    page = {
        "id": "example_page",
        "title": "Example Plugin Page",
        "path": "/example_page",
        "icon": None,
        "handler": page_handler,
    }

    response = asyncio.run(web.html_plugin_page(None, page))

    assert response.content_type == "text/html"
    assert "<nav>Predbat</nav>" in response.text
    assert '<main class="plugin-page-content"><section><h1>Plugin content</h1></section></main>' in response.text
    assert response.text.endswith("</body></html>")


def test_plugin_page_rejects_non_html_response():
    from aiohttp import web as aiohttp_web

    web_interface = make_web()

    async def page_handler(request):
        return aiohttp_web.Response(text="not html", content_type="application/json")

    page = {"title": "Example", "handler": page_handler}
    response = asyncio.run(web_interface.html_plugin_page(None, page))

    assert response.status == 500



def test_plugin_page_rejects_complete_html_document():
    web_interface = make_web()

    async def page_handler(request):
        return "<!doctype html><html><body>not a fragment</body></html>"

    page = {"title": "Example", "handler": page_handler}
    response = asyncio.run(web_interface.html_plugin_page(None, page))

    assert response.status == 500
    assert "return a fragment" in response.text
