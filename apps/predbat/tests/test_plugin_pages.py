# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

import pytest

from web import WebInterface
from web_helper import get_menu_html


def make_web():
    web = WebInterface.__new__(WebInterface)
    web.registered_endpoints = []
    web.registered_pages = {}
    web.log = lambda message: None
    return web


def test_register_plugin_page_requires_registered_get_endpoint():
    web = make_web()
    web.register_endpoint("/tariff_savings", lambda request: None)
    web.register_page("tariff_savings", "Tariff Savings", "/tariff_savings", "currency-pound")

    assert web.registered_pages == {
        "tariff_savings": {
            "id": "tariff_savings",
            "title": "Tariff Savings",
            "path": "/tariff_savings",
            "icon": "currency-pound",
        }
    }


def test_register_plugin_page_rejects_api_endpoint():
    web = make_web()
    web.register_endpoint("/api/tariff_savings", lambda request: None)

    with pytest.raises(ValueError, match="API endpoints"):
        web.register_page("tariff_api", "Tariff API", "/api/tariff_savings")


def test_register_plugin_page_rejects_unregistered_path_and_duplicates():
    web = make_web()

    with pytest.raises(ValueError, match="GET endpoint"):
        web.register_page("missing", "Missing", "/missing")

    web.register_endpoint("/tariff_savings", lambda request: None)
    web.register_page("tariff_savings", "Tariff Savings", "/tariff_savings")

    with pytest.raises(ValueError, match="unique"):
        web.register_page("tariff_savings", "Duplicate", "/tariff_savings")


def test_register_plugin_page_rejects_unsafe_paths_and_icons():
    web = make_web()
    web.register_endpoint("/tariff_savings", lambda request: None)

    with pytest.raises(ValueError, match="safe absolute local path"):
        web.register_page("unsafe", "Unsafe", "/\\\\example.com")

    with pytest.raises(ValueError, match="Material Design Icons"):
        web.register_page("bad_icon", "Bad icon", "/tariff_savings", "mdi mdi-home")


def test_plugin_pages_appear_in_navigation_with_optional_icon():
    menu = get_menu_html(
        False,
        "./dash",
        False,
        "test",
        "",
        "",
        plugin_pages=[
            {"id": "tariff_savings", "title": "Tariff Savings", "path": "/tariff_savings", "icon": "currency-pound"},
            {"id": "another", "title": "Another screen", "path": "/another", "icon": None},
        ],
    )

    assert 'data-menu="plugins-menu"' in menu
    assert 'href="./tariff_savings"' in menu
    assert 'mdi-currency-pound' in menu
    assert 'href="./another"' in menu
    assert "Another screen" in menu


def test_plugin_menu_is_omitted_when_no_pages_are_registered():
    menu = get_menu_html(False, "./dash", False, "test", "", "", plugin_pages=[])

    assert 'data-menu="plugins-menu"' not in menu
