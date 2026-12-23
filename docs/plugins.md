# Plugins

Plugins let you add your own code to Predbat - for example to collect custom metrics, add extra web pages or connect another service - without changing Predbat itself.
Predbat ships no plugins of its own. A plugin that fails to load is logged and skipped; a hook that raises an error is logged and called again next time.
Hooks run on Predbat's own update thread (or, for `on_web_start`, while the web server starts), so keep them quick: a slow hook delays Predbat.

## Writing a plugin

A plugin is a Python file whose name ends in `_plugin.py`. At start-up Predbat looks for these files in three places:

- the directory that holds Predbat's own `.py` files
- a `plugins` directory inside it
- a `plugins` directory next to it (`../plugins`)

In each file Predbat uses the first of these that it finds, checking classes in alphabetical order of name, including classes the file imports:

1. a class whose name ends in `Plugin`
2. a class with the attribute `PREDBAT_PLUGIN = True`
3. a function `initialize_plugin(base)` that returns the plugin object

A class is created with Predbat's main object as its only argument (`base` below).
You can subclass the optional `PredBatPlugin` base class in `plugin_system.py`. If you do, import the module (`import plugin_system`, then `class ExamplePlugin(plugin_system.PredBatPlugin)`) rather than the class itself: an imported `PredBatPlugin` also ends in `Plugin` and can be picked instead of your own class.

## Lifecycle hooks

Predbat only calls a plugin through the hooks it registers. Give the plugin a `register_hooks(plugin_system)` method, which Predbat calls straight after loading it, and register a callback for each hook you want with `plugin_system.register_hook()` (`base.register_hook()` does the same):

```python
class ExamplePlugin:
    def __init__(self, base):
        self.base = base

    def register_hooks(self, plugin_system):
        plugin_system.register_hook("on_web_start", self.on_web_start)
        plugin_system.register_hook("on_init", self.on_init)
        plugin_system.register_hook("on_update", self.on_update)

    def on_web_start(self):
        self.base.log("Example plugin: web server starting")

    def on_init(self):
        self.base.log("Example plugin: Predbat started")

    def on_update(self):
        self.base.log("Example plugin: update cycle finished")
```

A method with a hook's name that is not registered this way is never called. The hooks are called in this order, though not every hook runs every time:

- `on_web_start` - while the web server is starting, before it accepts requests. Register web pages and endpoints here. It is not called when the web interface is turned off (`web_enable: false`).
- `on_init` - once, early in start-up: after the core components (storage, Home Assistant, history and the web server) have started, but before Predbat reads its configuration and before the inverter, cloud and solar components start.
- `on_plan_executed` - at the end of each successful update cycle (normally every 5 minutes), whether or not the plan changed, with keyword arguments describing the plan (`charge_windows`, `charge_limits`, `export_windows`, `export_limits`, `charge_rate_w`, `discharge_rate_w`, `soc_max`, `reserve`, `best_soc_min`, `timezone`).
- `on_update` - at the end of each update cycle. Like `on_plan_executed`, it is skipped on a cycle that stops early.

`on_shutdown` and a plugin's `shutdown()` method exist in the plugin system, but Predbat does not currently call them when it stops.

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
- **API URLs:** Predbat defines `window.predbat` before the fragment's scripts
  run, in both interfaces. Use `fetch(predbat.api("example_page"))` to reach the
  endpoint registered as `/api/example_page`. It works at any page path and keeps
  the prefix when Predbat is behind Home Assistant ingress or a reverse proxy,
  which a hard-coded `/api/example_page` does not. `predbat.base` is Predbat's
  web root, for an endpoint registered outside `/api/`.
- **Links within the page:** `#details` works as it is. A link with a query must
  carry the page's `id`, such as `?id=example_page&page=2`, because the modern
  interface needs it to find the page.
- **Relative API URLs:** `../api/example_page` also reaches the endpoint, but only
  from a single-segment page path.
- **Styling:** the modern interface does not load the classic stylesheet or the
  Material Design Icons font. The menu shows a generic plugin icon, and a
  fragment that relies on classic CSS classes or `mdi` icons should bring its
  own styles. For dark mode the classic page sets `body.dark-mode`, while the
  modern interface sets `data-theme="dark"` on `<html>` and provides theme
  variables such as `--color-text`, `--color-surface` and `--color-border`.
