"""Persistent custom artwork and line positions for the modern overview."""

import asyncio
import json
import math
import os
import struct
import tempfile
from pathlib import Path
import zlib

from aiohttp import web

VARIANTS = {f"{time}-{scene}{snow}" for time in ("day", "night") for scene in ("house", "car", "heat-pump", "car-heat-pump") for snow in ("", "-snow")}
POINTS = {"cardGrid", "cardSolar", "cardHome", "cardBattery", "cardCar", "cardHeatPump", "solarStart", "solarBend", "solarEnd", "homeStart", "homeBend", "homeEnd", "gridStart", "gridBend", "gridEnd", "carStart", "carBend", "carEnd"}
MAX_IMAGE_SIZE = 10 * 1024 * 1024


def valid_positions(positions):
    """Accept only the complete set of finite image-relative points."""
    if positions is None:
        return True
    if not isinstance(positions, dict) or set(positions) != POINTS:
        return False
    for point in positions.values():
        if not isinstance(point, dict) or set(point) != {"x", "y"}:
            return False
        for axis, limit in (("x", 1500), ("y", 1200)):
            value = point[axis]
            if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= limit:
                return False
    return True


def image_type(data):
    """Validate basic PNG or WebP structure and identify its MIME type."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        offset, chunks, width, height = 8, [], 0, 0
        while offset + 12 <= len(data):
            size = int.from_bytes(data[offset : offset + 4], "big")
            end = offset + 12 + size
            if end > len(data):
                return None
            chunk = data[offset + 4 : offset + 8]
            body = data[offset + 8 : offset + 8 + size]
            if zlib.crc32(chunk + body) != int.from_bytes(data[offset + 8 + size : end], "big"):
                return None
            chunks.append(chunk)
            if len(chunks) == 1 and chunk == b"IHDR" and size == 13:
                width, height = struct.unpack(">II", body[:8])
            offset = end
            if chunk == b"IEND":
                return "image/png" if offset == len(data) and width and height and b"IDAT" in chunks else None
        return None
    if len(data) >= 20 and data[:4] == b"RIFF" and data[8:12] == b"WEBP" and int.from_bytes(data[4:8], "little") + 8 == len(data):
        offset, found_image = 12, False
        while offset + 8 <= len(data):
            kind = data[offset : offset + 4]
            size = int.from_bytes(data[offset + 4 : offset + 8], "little")
            offset += 8 + size + (size % 2)
            if offset > len(data):
                return None
            if kind in (b"VP8 ", b"VP8L", b"ANMF") and size >= 5:
                found_image = True
        if offset == len(data) and found_image:
            return "image/webp"
    return None


class WebHouse:
    """Serve and persist custom house images and shared connector positions."""

    def __init__(self, interface):
        """Keep house mutations serialised and locate persistent configuration."""
        self.lock = asyncio.Lock()
        self.directory = Path(interface.config_root) / "customisation" / "house"
        self.manifest = self.directory / "positions.json"

    def atomic_write(self, path, content):
        """Replace a file only after its complete contents have been written."""
        self.directory.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, delete=False) as handle:
                name = handle.name
                handle.write(content)
            os.replace(name, path)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)

    def remove_image(self, filename):
        """Remove an obsolete image without undoing an already saved manifest."""
        try:
            (self.directory / filename).unlink(missing_ok=True)
        except OSError:
            pass

    async def load(self):
        """Read persistent settings or return defaults before the first save."""
        try:
            if self.manifest.exists():
                data = json.loads(self.manifest.read_text(encoding="utf-8"))
            else:
                return {"images": {}, "positions": None}
        except (OSError, ValueError):
            raise web.HTTPServiceUnavailable(text="Saved house settings could not be read")
        if not isinstance(data, dict) or not isinstance(data.get("images"), dict) or not valid_positions(data.get("positions")):
            raise web.HTTPInternalServerError(text="Stored house settings are invalid")
        for variant, filename in data["images"].items():
            if variant not in VARIANTS or filename not in {f"{variant}-{slot}.{extension}" for slot in (0, 1) for extension in ("png", "webp")}:
                raise web.HTTPInternalServerError(text="Stored house settings are invalid")
        return data

    async def save(self, data):
        """Atomically save the image inventory and shared positions."""
        try:
            self.atomic_write(self.manifest, json.dumps(data, indent=2).encode("utf-8"))
        except OSError:
            raise web.HTTPServiceUnavailable(text="Unable to save house settings")

    def variant(self, request):
        """Reject unknown variant names before accessing files."""
        variant = request.match_info["variant"]
        if variant not in VARIANTS:
            raise web.HTTPNotFound()
        return variant

    async def get(self, request):
        """Return the image inventory and shared positions."""
        async with self.lock:
            return self.response(await self.load())

    def response(self, data):
        """Expose only the public image inventory and connector positions."""
        return web.json_response({"images": sorted(data["images"]), "positions": data["positions"]}, headers={"Cache-Control": "no-store"})

    async def put_positions(self, request):
        """Replace or reset the complete set of custom positions."""
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="Invalid house positions")
        if not isinstance(payload, dict) or set(payload) != {"positions"} or not valid_positions(payload["positions"]):
            raise web.HTTPBadRequest(text="Invalid house positions")
        async with self.lock:
            data = await self.load()
            data["positions"] = payload["positions"]
            await self.save(data)
            return self.response(data)

    async def get_image(self, request):
        """Return an uploaded image with a safe image content type."""
        variant = self.variant(request)
        async with self.lock:
            data = await self.load()
            if variant not in data["images"]:
                raise web.HTTPNotFound()
            path = self.directory / data["images"][variant]
            try:
                # Upload slots are reused, so the filename alone could repeat; its write time and size cannot
                stat = path.stat()
                etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
                headers = {"Cache-Control": "no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
                if request.headers.get("If-None-Match") == etag:
                    return web.Response(status=304, headers=headers)
                image = await asyncio.to_thread(path.read_bytes)
            except OSError:
                raise web.HTTPServiceUnavailable(text="Saved house image could not be read")
            mime = await asyncio.to_thread(image_type, image)
            if not mime:
                raise web.HTTPServiceUnavailable(text="Saved house image is invalid")
            return web.Response(body=image, content_type=mime, headers=headers)

    async def put_image(self, request):
        """Stream and validate an image before saving it to persistent storage."""
        variant = self.variant(request)
        if request.content_length is not None and request.content_length > MAX_IMAGE_SIZE:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_IMAGE_SIZE, actual_size=request.content_length)
        image = bytearray()
        async for chunk in request.content.iter_chunked(65536):
            image.extend(chunk)
            if len(image) > MAX_IMAGE_SIZE:
                raise web.HTTPRequestEntityTooLarge(max_size=MAX_IMAGE_SIZE, actual_size=len(image))
        # Checking and writing up to 10 MB runs off the event loop so the rest of the web interface stays responsive
        mime = await asyncio.to_thread(image_type, image)
        if not mime:
            raise web.HTTPBadRequest(text="Image must be a valid PNG or WebP")
        async with self.lock:
            data = await self.load()
            old = data["images"].get(variant)
            slot = 1 if old and old.rsplit(".", 1)[0].endswith("-0") else 0
            filename = f"{variant}-{slot}.{mime.split('/')[1]}"
            try:
                await asyncio.to_thread(self.atomic_write, self.directory / filename, image)
            except OSError:
                raise web.HTTPServiceUnavailable(text="Unable to save house image")
            data["images"][variant] = filename
            try:
                await self.save(data)
            except web.HTTPServiceUnavailable:
                self.remove_image(filename)
                raise
            if old and old != filename:
                self.remove_image(old)
            return self.response(data)

    async def delete_image(self, request):
        """Remove one image while retaining the shared line positions."""
        variant = self.variant(request)
        async with self.lock:
            data = await self.load()
            filename = data["images"].pop(variant, None)
            if filename:
                await self.save(data)
                self.remove_image(filename)
            return self.response(data)

    async def reset(self, request):
        """Remove all image references and reset the shared positions."""
        async with self.lock:
            try:
                filenames = list((await self.load())["images"].values())
            except (web.HTTPServiceUnavailable, web.HTTPInternalServerError):
                # A manifest this version cannot read must not block the one way to recover from it, so clear every image slot
                filenames = [f"{variant}-{slot}.{extension}" for variant in VARIANTS for slot in (0, 1) for extension in ("png", "webp")]
            await self.save({"images": {}, "positions": None})
            for filename in filenames:
                self.remove_image(filename)
            return self.response({"images": {}, "positions": None})
