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
Register the page's GET endpoint first, then explicitly add it to the menu with
`register_page()`. Only pages registered this way are shown; API endpoints are not
automatically exposed.

```python
def on_web_start(self):
    web = self.base.components.get_component("web")
    if not web:
        return

    web.register_endpoint("/tariff_savings", self.web_page, "GET")
    web.register_endpoint("/api/tariff_savings", self.web_api, "GET")

    web.register_page(
        page_id="tariff_savings",
        title="Tariff Savings",
        path="/tariff_savings",
        icon="currency-pound",  # Optional Material Design Icons name
    )
```

The `page_id` must be unique across loaded plugins and contain only letters,
numbers, underscores or hyphens. The page path must be a local absolute path
matching a previously registered GET endpoint; `/api/` paths cannot be added
to navigation. The optional `icon` is a Material Design Icons name without
the `mdi-` prefix. Omit it for a text-only menu entry.

A plugin may call `register_page()` more than once to add multiple screens.
