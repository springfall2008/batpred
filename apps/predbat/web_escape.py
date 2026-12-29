# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------
# fmt off
# pylint: disable=line-too-long

"""HTML escaping shared by the scripts of the classic web pages.

ESCAPE_HTML_JS defines escapeHtml() and is included once in each page script that needs it, directly or through
web_money.MONEY_JS. It lives in its own module because web_helper is loaded lazily and not every page needs it.
"""

ESCAPE_HTML_JS = r"""
// Escape text for innerHTML, either between tags or inside a quoted attribute. It does not make text safe inside a
// JavaScript string, such as an onclick handler's argument: put that in a data- attribute and read it from there.
function escapeHtml(text) {
    return String(text === null || text === undefined ? '' : text).replace(/[&<>"']/g, function (character) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character];
    });
}
"""
