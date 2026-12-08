"""Fetch and normalize private feed previews without writing image files."""
import asyncio
import time
from collections import OrderedDict
from contextlib import aclosing
from io import BytesIO

import httpx
from fastapi import HTTPException
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from .media import stream_media

register_heif_opener(thumbnails=False, decode_threads=1)

MAX_DOWNLOAD = 8 * 1024 * 1024
MAX_PIXELS = 12_000_000
THUMBNAIL_SIZE = 720
ORIGINAL_MIME = {
    'JPEG': 'image/jpeg',
    'PNG': 'image/png',
    'WEBP': 'image/webp',
    'GIF': 'image/gif',
    'AVIF': 'image/avif',
}


def make_preview(data: bytes) -> tuple[bytes, str]:
    try:
        with Image.open(BytesIO(data), formats=(*ORIGINAL_MIME, 'HEIF')) as image:
            if image.width * image.height > MAX_PIXELS:
                raise HTTPException(413, '预览图尺寸过大')
            if image.format in ORIGINAL_MIME and max(image.size) <= THUMBNAIL_SIZE and len(data) <= 512 * 1024:
                return data, ORIGINAL_MIME[image.format]
            preview = ImageOps.exif_transpose(image)
            preview.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE))
            output = BytesIO()
            preview.convert('RGB').save(output, format='JPEG', quality=82)
            return output.getvalue(), 'image/jpeg'
    except Image.DecompressionBombError:
        raise HTTPException(413, '预览图尺寸过大') from None
    except (OSError, ValueError, SyntaxError):
        raise HTTPException(502, '无法解码预览图') from None


async def fetch_preview_image(platform: str, url: str) -> bytes:
    try:
        async with asyncio.timeout(10):
            response = await stream_media(url, 'preview', platform=platform)
            data = bytearray()
            async with aclosing(response.body_iterator) as chunks:
                async for chunk in chunks:
                    if len(data) + len(chunk) > MAX_DOWNLOAD:
                        raise HTTPException(413, '预览图文件过大')
                    data.extend(chunk)
            return bytes(data)
    except (TimeoutError, httpx.HTTPError):
        raise HTTPException(502, '预览图暂时无法加载') from None


class PreviewCache:
    """Process-local LRU. Lock stripes coalesce requests for the same URL."""

    def __init__(self, max_bytes=32 * 1024 * 1024, max_entries=384, ttl=900):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.ttl = ttl
        self.entries = OrderedDict()
        self.size = 0
        self.locks = [asyncio.Lock() for _ in range(64)]
        self.capacity = asyncio.Semaphore(4)

    def _lookup(self, key):
        entry = self.entries.get(key)
        if entry is None:
            return None
        expires, result = entry
        if expires <= time.monotonic():
            del self.entries[key]
            self.size -= len(result[0])
            return None
        self.entries.move_to_end(key)
        return result

    async def get(self, platform: str, url: str) -> tuple[bytes, str]:
        key = (platform, url)
        if (result := self._lookup(key)) is not None:
            return result
        async with self.locks[hash(key) % len(self.locks)]:
            if (result := self._lookup(key)) is not None:
                return result
            async with self.capacity:
                data = await fetch_preview_image(platform, url)
                result = await asyncio.to_thread(make_preview, data)
            size = len(result[0])
            if size <= self.max_bytes:
                self.entries[key] = (time.monotonic() + self.ttl, result)
                self.size += size
                while self.size > self.max_bytes or len(self.entries) > self.max_entries:
                    _, (_, evicted) = self.entries.popitem(last=False)
                    self.size -= len(evicted[0])
            return result
