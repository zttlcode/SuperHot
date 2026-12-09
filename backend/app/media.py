import asyncio
import ipaddress
import os
import socket
import subprocess
import sys
from contextlib import aclosing
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlparse
import httpx
from fastapi import HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask
from .config import ROOT

SUFFIXES = ('tiktokcdn.com', 'tiktokcdn-us.com', 'tiktokcdn-eu.com', 'tiktok.com', 'byteoversea.com', 'ibytedtos.com', 'byteimg.com', 'muscdn.com', 'musical.ly', 'bytegecko.com', 'tiktokv.com')
TWITTER_HOSTS = ('pbs.twimg.com', 'video.twimg.com')
DOUYIN_SUFFIXES = ('douyinpic.com', 'douyinvod.com', 'douyincdn.com', 'zjcdn.com', 'byteimg.com', 'ibytedtos.com')
DOUYIN_HOSTS = ('api-play.amemv.com', 'aweme.snssdk.com')


async def validate_media_url(url, platform='tiktok'):
    parsed = urlparse(url)
    host = parsed.hostname or ''
    try:
        valid_port = parsed.port in (None, 443)
    except ValueError:
        valid_port = False
    allowed = host in TWITTER_HOSTS if platform == 'twitter' else platform == 'tiktok' and any(host == suffix or host.endswith('.' + suffix) for suffix in SUFFIXES)
    if platform == 'douyin':
        allowed = host in DOUYIN_HOSTS or any(host == suffix or host.endswith('.' + suffix) for suffix in DOUYIN_SUFFIXES)
    if parsed.scheme != 'https' or parsed.username or parsed.password or not valid_port or not allowed:
        raise HTTPException(400, '媒体来源不在该平台已验证的 CDN 域名中')
    try:
        addresses = await asyncio.to_thread(socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(row[4][0]).is_global for row in addresses):
            raise ValueError()
    except (OSError, ValueError):
        raise HTTPException(400, '媒体地址无法安全解析') from None


async def stream_media(url, filename, platform='tiktok'):
    proxy = (os.getenv('SUPERHOT_TIKTOK_MEDIA_PROXY') or None) if platform == 'tiktok' else None
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(30, read=60), follow_redirects=False, trust_env=False, proxy=proxy,
    )
    upstream = None
    try:
        for _ in range(5):
            await validate_media_url(url, platform)
            upstream = await client.send(client.build_request('GET', url, headers={'User-Agent': 'Mozilla/5.0'}), stream=True)
            if upstream.is_redirect:
                target = upstream.headers.get('location', '')
                await upstream.aclose()
                if not target.startswith('https://'):
                    raise HTTPException(502, '媒体重定向不可用')
                url = target
                continue
            break
        if upstream is None or upstream.status_code != 200:
            raise HTTPException(502, '媒体暂时无法下载，可能已过期或受到平台限制')
        content_type = upstream.headers.get('content-type', '').split(';')[0]
        if not (content_type.startswith('image/') or content_type.startswith('video/') or content_type == 'application/octet-stream'):
            raise HTTPException(502, '平台返回的内容不是图片或视频')
        if int(upstream.headers.get('content-length', '0')) > 256 * 1024 * 1024:
            raise HTTPException(413, '本地首版暂支持 256 MB 以内的单个素材')
    except (Exception, asyncio.CancelledError) as error:
        if upstream:
            await upstream.aclose()
        await client.aclose()
        if isinstance(error, (HTTPException, asyncio.CancelledError)):
            raise
        raise HTTPException(502, '连接媒体服务器失败，请稍后再试') from None

    async def chunks():
        try:
            total = 0
            async for chunk in upstream.aiter_bytes(65536):
                total += len(chunk)
                if total > 256 * 1024 * 1024:
                    raise RuntimeError('Media exceeded the configured download size limit')
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()
    extensions = {'image/webp': 'webp', 'image/png': 'png', 'image/gif': 'gif', 'image/avif': 'avif', 'image/jpeg': 'jpg', 'video/webm': 'webm', 'video/mp4': 'mp4'}
    if content_type in extensions:
        filename = filename.rsplit('.', 1)[0] + '.' + extensions[content_type]
    return StreamingResponse(chunks(), media_type=content_type, headers={'Content-Disposition': f'attachment; filename="{filename}"', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


async def save_tiktok_video(url: str, directory: Path | None = None) -> bool:
    command = [sys.executable, str(ROOT / 'scripts' / 'tiktok_download.py'), url]
    if directory is not None:
        command.extend(['--output-dir', str(directory)])
    env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
    try:
        result = await asyncio.to_thread(subprocess.run, command, capture_output=True, timeout=180, env=env)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, '下载超时，请稍后重试') from None
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode('utf-8', 'replace').strip()
        raise HTTPException(502, detail[-500:] or '视频下载失败')
    output = (result.stdout + result.stderr).decode('utf-8', 'replace')
    return 'has already been downloaded' in output


async def stream_tiktok_video(url: str, identifier: str) -> FileResponse:
    staging = TemporaryDirectory(prefix='superhot-tiktok-')
    directory = Path(staging.name)
    try:
        await save_tiktok_video(url, directory)
        video = next((path for path in directory.iterdir()
                      if path.is_file() and path.suffix.lower() in ('.mp4', '.webm', '.mov', '.m4v', '.mkv')), None)
        if video is None or not video.stat().st_size:
            raise HTTPException(502, '未取得可下载的视频文件')
        return FileResponse(video, filename=f'tiktok-{identifier}{video.suffix.lower()}',
                            background=BackgroundTask(staging.cleanup))
    except BaseException:
        staging.cleanup()
        raise


async def save_douyin_video(url: str | None, identifier: str, directory: Path) -> bool:
    """Save a collected video. Return True when a file already exists."""
    if not identifier.isascii() or not identifier.isdecimal():
        raise HTTPException(422, '抖音作品 ID 无效')
    mp4 = directory / f'douyin_{identifier}.mp4'
    webm = mp4.with_suffix('.webm')
    if mp4.is_file() or webm.is_file():
        return True
    if not url:
        raise HTTPException(422, '这条作品没有已采集的视频地址，请打开原作品查看')

    temporary = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, prefix=f'.{mp4.stem}-', suffix='.part', delete=False) as output:
            temporary = Path(output.name)
            response = await stream_media(url, mp4.name, platform='douyin')
            async with aclosing(response.body_iterator) as chunks:
                first = await anext(chunks, b'')
                if response.media_type in ('video/mp4', 'application/octet-stream') and first[4:8] == b'ftyp':
                    destination = mp4
                elif response.media_type == 'video/webm' and first.startswith(b'\x1aE\xdf\xa3'):
                    destination = webm
                else:
                    raise HTTPException(502, '抖音返回的内容不是可保存的 MP4 或 WebM 视频')
                output.write(first)
                async for chunk in chunks:
                    output.write(chunk)
        try:
            # Publish the completed file without overwriting an existing download.
            if os.name == 'nt':
                temporary.rename(destination)
            else:
                destination.hardlink_to(temporary)
        except FileExistsError:
            if destination.is_file():
                return True
            raise
        return False
    except (httpx.HTTPError, RuntimeError):
        raise HTTPException(502, '抖音视频下载中断，请稍后重试') from None
    except OSError:
        raise HTTPException(500, '无法写入本机下载文件夹') from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
