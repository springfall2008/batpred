# 🚀 Feature: Plugin System Implementation

## Summary

**Core Plugin System (`plugin_system.py`)**

- **Auto-discovery**: Automatically finds and loads plugins from multiple directories (`plugins/`, same directory, parent directory)
- **Flexible plugin detection**: Supports multiple plugin patterns (classes ending in 'Plugin', `PREDBAT_PLUGIN` marker, `initialize_plugin()` function)
- **Lifecycle hooks**: Provides four key integration points:
    - `on_init`: Called when plugin system initialises
    - `on_update`: Called during each update cycle
    - `on_shutdown`: Called during graceful shutdown
    - `on_web_start`: Called when web interface starts
- **Error resilience**: Continues loading other plugins even if one fails
- **Base class**: Optional `PredBatPlugin` base class for standardized plugin development

**Integration Points**

- **Main application**: Plugin system initialises after web interface startup and calls update hooks during each cycle
- **Web interface**: New endpoint registration system allows plugins to add custom HTTP endpoints dynamically
- **Graceful shutdown**: Ensures all plugins are properly cleaned up

## 🔧 Technical Details

- Plugin files must end with `_plugin.py` for auto-discovery
- Plugins can be simple classes, inherit from `PredBatPlugin`, or use initialization functions
- Web endpoints can be registered by plugins for custom interfaces (e.g., metrics endpoints)
- Full error handling and logging throughout the plugin lifecycle
- No breaking changes to existing functionality

## 🎯 Use Cases

This plugin system enables:

- **Custom metrics collection** (Prometheus, InfluxDB, etc.)
- **Additional web interfaces** and dashboards
- **Third-party integrations** without modifying core code
- **Custom notification systems**
- **Extended data processing** and analysis

## 🧪 Backward Compatibility

- Fully backward compatible - no changes to existing functionality
- Plugin system is optional and gracefully handles failures
- Existing code continues to work unchanged

## Plugin pages and navigation

Plugins can add one or more pages to the **Plugins** dropdown in Predbat's web navigation.
A registered page is served by Predbat's normal page renderer: Predbat owns the document,
header, navigation and shared assets, while the plugin handler returns only an HTML fragment.

```python
def on_web_start(self):
    web = self.base.components.get_component("web")
    if not web:
        return

    web.register_page(
        page_id="example_page",
        title="Example Plugin Page",
        path="/example_page",  # Served at /plugin/example_page
        handler=self.web_page,
        icon="view-dashboard",  # Optional Material Design Icons name
    )

    # API endpoints remain separate from the page registration.
    web.register_endpoint("/api/example_page", self.web_api, "GET")


async def web_page(self, request):
    return "<section><h1>Example Plugin Page</h1><p>Plugin content</p></section>"
```

The handler must be an asynchronous function and must return an HTML
string, or an `aiohttp.web.Response` with `content_type="text/html"`.
Synchronous handlers are not supported because they would block Predbat's web
event loop. Return the content inside the page only: do not include
`<!doctype>`, `<html>`, `<head>` or `<body>` elements. Page-specific styles
and scripts may be included in the fragment; CSS should be scoped to the
plugin's own container to avoid affecting Predbat or other plugin pages.

Predbat automatically prefixes every plugin page path with `/plugin/`. For
example, `path="/example_page"` is served at `/plugin/example_page`; plugins
should provide only the path within that namespace. Paths may be supplied with
or without a leading slash. They must be safe local paths without query strings,
fragments, empty segments, or `.`/`..` segments. This reserved namespace
prevents collisions with Predbat's built-in routes.

The `page_id` must be unique across loaded plugins and contain only letters,
numbers, underscores or hyphens. The optional `icon` is a Material Design
Icons name without the `mdi-` prefix. Omit it for a text-only menu entry.

A plugin may call `register_page()` more than once to add multiple screens.

### Plugin pages in the modern web interface

Registered pages also appear under **Plugins** in the modern web interface
(`/ui/`), with no extra code in the plugin. There, a page is shown at
`/ui/plugin?id=<page_id>` inside the modern interface's own navigation, and
its fragment is fetched from `/api/plugin_page?id=<page_id>`. The same handler
serves both interfaces and the same fragment rules apply.

- **Query parameters** are passed through to the handler, so
  `request.query` works the same way in both interfaces, including a `page`
  parameter of the plugin's own. The modern interface uses `id` to choose the
  plugin page, so do not use `id` for anything else.
- **Scripts** in the fragment are run in document order, as on the classic page.
- **API URLs:** Predbat provides `window.predbat` before the fragment's scripts
  run. Use `fetch(predbat.api("example_page"))` (or
  `fetch(predbat.api("example_page?period=week"))`) for API requests. The helper
  includes the Home Assistant ingress or standard forwarded prefix where one is in use. Do not use
  `./api/...`, `../api/...`, or hard-code `/api/...`: those forms either resolve
  relative to the current shell or bypass the ingress prefix.
- **Page-local navigation:** relative links such as `?page=2` and fragment links
  such as `#details` are fine; Predbat does not change the document base URL.
  Use `predbat.api()` only for API requests.
- **Styling:** the modern interface does not load the classic stylesheet or the
  Material Design Icons font. The menu shows a generic plugin icon, and a
  fragment that relies on classic CSS classes or `mdi` icons should bring its
  own styles. For dark mode the classic page sets `body.dark-mode`, while the
  modern interface sets `data-theme="dark"` on `<html>` and provides theme
  variables such as `--color-text`, `--color-surface` and `--color-border`.
