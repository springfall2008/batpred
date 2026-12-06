    async def auth_middleware(self, request, handler):
        """Ask for the web login on protected requests, and pass everything else straight through."""
        if self.web_auth_enabled() and self.web_auth_required(request) and not self.web_auth_valid(request):
            return web.Response(status=401, text="Login required", headers={"WWW-Authenticate": 'Basic realm="Predbat", charset="UTF-8"'})
        return await handler(request)

    def register_endpoint(self, path, handler, method="GET"):
        """
        Register a new endpoint with the web interface

        Args:
            path (str): URL path for the endpoint (e.g., '/metrics')
            handler (callable): Async handler function
            method (str): HTTP method ('GET', 'POST', etc.)
        """
        self.registered_endpoints.append({"path": path, "handler": handler, "method": method.upper()})
        self.log(f"Registered endpoint: {method.upper()} {path}")

    def register_page(self, page_id, title, path, icon=None, handler=None):
        """Register a plugin HTML-fragment page in the dashboard Plugins menu."""
        if not isinstance(page_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", page_id):
            raise ValueError("Invalid plugin page id")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Plugin page title must not be empty")
        if not isinstance(path, str) or not re.fullmatch(r"/[a-zA-Z0-9_./-]+", path) or path.startswith("//") or ".." in path.split("/"):
            raise ValueError("Plugin page path must be a safe absolute local path")
        if path.startswith("/api/"):
            raise ValueError("API endpoints cannot be registered as navigation pages")
        # A plugin may have registered this URL as a standalone endpoint before
        # opting into the page API. The page route owns the URL, so discard any
        # earlier endpoint registration rather than failing the entire web
        # startup. API endpoints remain separate and are unaffected.
        conflicting_endpoints = [endpoint for endpoint in self.registered_endpoints if endpoint["path"] == path]
        if conflicting_endpoints:
            self.registered_endpoints = [endpoint for endpoint in self.registered_endpoints if endpoint["path"] != path]
            self.log(f"Plugin page {path} replaces {len(conflicting_endpoints)} standalone endpoint registration(s)")
        if not callable(handler):
            raise ValueError("Plugin page handler must be callable and return an HTML fragment")
        if page_id in self.registered_pages or any(page["path"] == path for page in self.registered_pages.values()):
            raise ValueError("Plugin page id and path must be unique")
        if icon is not None and (not isinstance(icon, str) or not re.fullmatch(r"[a-zA-Z0-9-]+", icon)):
            raise ValueError("Icon must be a Material Design Icons name without mdi- prefix")
        self.registered_pages[page_id] = {
            "id": page_id,
            "title": title.strip(),
            "path": path,
            "icon": icon,
            "handler": handler,
        }
        self.log(f"Registered plugin page: {title.strip()} ({path})")

    async def html_plugin_page(self, request, page):
        """Render a plugin's HTML fragment inside Predbat's standard page shell."""
        result = page["handler"](request)
        if asyncio.iscoroutine(result):
            result = await result

        if isinstance(result, web.Response):
            if result.status != 200:
                return result
            if result.content_type != "text/html":
                return web.Response(status=500, text="Plugin page handlers must return an HTML fragment")
            fragment = result.text
        elif isinstance(result, str):
            fragment = result
        else:
            return web.Response(status=500, text="Plugin page handlers must return an HTML string or text/html response")