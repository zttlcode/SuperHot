import asyncio
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import previews
from app.db import Session
from app.main import app
from app.models import Post


def png():
    output = BytesIO()
    Image.new('RGB', (900, 450), 'green').save(output, 'PNG')
    return output.getvalue()


def test_preview_endpoint_checks_owner_and_shares_cover_with_asset(client, monitor, register, monkeypatch):
    row, owner = monitor
    url = 'https://p16-sign.tiktokcdn.com/cover.png'
    calls = []

    async def fetch(platform, address):
        calls.append((platform, address))
        return png()

    monkeypatch.setattr(previews, 'fetch_preview_image', fetch)
    with Session() as db:
        post = Post(owner_id=owner['id'], monitor_id=row['id'], platform_id='123',
                    kind='video', cover=url, assets=[{'kind': 'video', 'preview': url}], published_at=1)
        db.add(post)
        db.commit()
        path = f'/api/posts/{post.id}/preview'

    response = client.get(path)
    assert response.status_code == 200
    assert response.headers['content-type'] == 'image/jpeg'
    assert response.headers['cache-control'] == 'no-store'
    assert Image.open(BytesIO(response.content)).size == (720, 360)
    assert client.get(path, params={'asset': 'video'}).content == response.content
    assert client.get(path, params={'asset': 'unknown'}).status_code == 404
    with TestClient(app) as other:
        register(other, 'other-preview@example.test')
        assert other.get(path).status_code == 404
    assert calls == [('tiktok', url)]


@pytest.mark.asyncio
async def test_preview_cache_deduplicates_and_expires(monkeypatch):
    clock = 1000
    calls = []
    original = png()

    async def fetch(_platform, url):
        calls.append(url)
        await asyncio.sleep(0)
        return original

    class PreviewTime:
        @staticmethod
        def monotonic():
            return clock

    monkeypatch.setattr(previews, 'fetch_preview_image', fetch)
    monkeypatch.setattr(previews, 'time', PreviewTime)
    cache = previews.PreviewCache(max_entries=1, ttl=60)
    results = await asyncio.gather(*(cache.get('douyin', 'first') for _ in range(3)))
    assert results[0] == results[1] == results[2]
    assert calls == ['first']
    await cache.get('douyin', 'second')
    await cache.get('douyin', 'first')
    assert calls == ['first', 'second', 'first']
    clock += 61
    await cache.get('douyin', 'first')
    assert calls == ['first', 'second', 'first', 'first']
