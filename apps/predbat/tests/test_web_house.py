"""Tests for custom house artwork storage and validation."""

import asyncio
import tempfile
from pathlib import Path
import copy
import json
import struct
import zlib
from types import SimpleNamespace

from aiohttp import web
from web_house import MAX_IMAGE_SIZE, POINTS, WebHouse, image_type


class Request:
    """Minimal JSON or streamed image request."""

    def __init__(self, data=None, variant="day-house", body=b"", headers=None):
        """Capture the request payload."""
        self.data = data
        self.headers = headers or {}
        self.body = body
        self.match_info = {"variant": variant}
        self.content_length = len(body)
        self.content = self

    async def json(self):
        """Return the JSON payload."""
        return copy.deepcopy(self.data)

    async def iter_chunked(self, size):
        """Yield the image body in bounded chunks."""
        for offset in range(0, len(self.body), size):
            yield self.body[offset : offset + size]


def png_image():
    """Create a structurally valid transparent one-pixel PNG."""

    def chunk(kind, data):
        """Encode a PNG chunk with its checksum."""
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00\x00")) + chunk(b"IEND", b"")


async def check_house_api(root):
    """Exercise validation, saving, reload, removal and storage failures."""
    api = WebHouse(SimpleNamespace(config_root=root))
    assert json.loads((await api.get(None)).text) == {"images": [], "positions": None}
    image = png_image()
    assert image_type(image) == "image/png" and image_type(image[:-1]) is None
    await api.put_image(Request(body=image))
    positions = {key: {"x": 42, "y": 31} for key in POINTS}
    await api.put_positions(Request(data={"positions": positions}))
    restarted = WebHouse(SimpleNamespace(config_root=root))
    result = json.loads((await restarted.get(None)).text)
    assert result == {"images": ["day-house"], "positions": positions}
    response = await restarted.get_image(Request())
    assert response.body == image and response.content_type == "image/png"
    etag = response.headers["ETag"]
    assert (await restarted.get_image(Request(headers={"If-None-Match": etag}))).status == 304
    webp = b"RIFF" + struct.pack("<I", 18) + b"WEBP" + b"VP8L" + struct.pack("<I", 5) + b"12345\x00"
    assert image_type(webp) == "image/webp" and image_type(webp[:-1]) is None
    original_write = api.atomic_write

    def fail_manifest(path, content):
        """Simulate an interrupted manifest write."""
        if path == api.manifest:
            raise OSError("write failed")
        original_write(path, content)

    api.atomic_write = fail_manifest
    try:
        await api.put_image(Request(body=image))
        assert False, "failed manifest writes must be reported"
    except web.HTTPServiceUnavailable:
        assert (await restarted.get_image(Request())).body == image
    api.atomic_write = original_write
    await api.put_image(Request(body=webp))
    assert (Path(root) / "customisation" / "house" / "day-house-1.webp").read_bytes() == webp
    assert (await restarted.get_image(Request())).content_type == "image/webp"
    assert (await restarted.get_image(Request(headers={"If-None-Match": etag}))).status == 200, "a replaced image must not match the old ETag"
    try:
        await api.put_image(Request(body=b"bad image"))
        assert False, "invalid images must be rejected"
    except web.HTTPBadRequest:
        pass
    oversized = Request(body=b"")
    oversized.content_length = MAX_IMAGE_SIZE + 1
    try:
        await api.put_image(oversized)
        assert False, "oversized images must be rejected"
    except web.HTTPRequestEntityTooLarge:
        pass
    for invalid in ({}, {**positions, "solarStart": {"x": float("nan"), "y": 0}}, {**positions, "solarStart": {"x": 1501, "y": 0}}):
        try:
            await api.put_positions(Request(data={"positions": invalid}))
            assert False, "invalid points must be rejected"
        except web.HTTPBadRequest:
            pass
    api.atomic_write = fail_manifest
    try:
        await api.put_positions(Request(data={"positions": None}))
        assert False, "failed writes must be reported"
    except web.HTTPServiceUnavailable:
        pass
    api.atomic_write = original_write
    await api.delete_image(Request())
    assert json.loads((await api.get(None)).text) == {"images": [], "positions": positions}
    await api.put_image(Request(body=image))
    assert json.loads((await api.reset(None)).text) == {"images": [], "positions": None}
    assert not list((Path(root) / "customisation" / "house").glob("*.png"))


async def check_house_storage_corruption(root):
    """Corrupt the stored manifest in turn; load() must refuse each corruption with a 5xx."""
    api = WebHouse(SimpleNamespace(config_root=root))
    directory = Path(root) / "customisation" / "house"
    directory.mkdir(parents=True, exist_ok=True)
    api.manifest.write_text("{not json")
    try:
        await api.load()
        assert False, "an unparseable manifest must be reported"
    except web.HTTPServiceUnavailable:
        pass
    api.manifest.write_text(json.dumps({"images": [], "positions": None}))
    try:
        await api.load()
        assert False, "a non-dict image inventory must be reported as invalid"
    except web.HTTPInternalServerError:
        pass
    api.manifest.write_text(json.dumps({"images": {"day-house": "not-a-slot.png"}, "positions": None}))
    try:
        await api.load()
        assert False, "a filename outside the variant slots must be reported as invalid"
    except web.HTTPInternalServerError:
        pass
    (directory / "day-car-1.png").write_bytes(png_image())
    api.manifest.write_text(json.dumps({"images": {}, "positions": {"retiredPoint": {"x": 1, "y": 1}}}))
    assert json.loads((await api.reset(None)).text) == {"images": [], "positions": None}, "reset must recover from a manifest it cannot read"
    assert not (directory / "day-car-1.png").exists() and await api.load() == {"images": {}, "positions": None}


def run_web_house_tests(my_predbat=None):
    """Run the custom house tests from the standard test suite. Returns True on failure, False on success."""
    with tempfile.TemporaryDirectory() as root:
        try:
            asyncio.run(check_house_api(root))
            asyncio.run(check_house_storage_corruption(root))
            print("PASS: custom house storage")
            return False
        except Exception:
            import traceback

            traceback.print_exc()
            print("FAIL: custom house storage")
            return True
