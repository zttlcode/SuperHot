"""Download a single public TikTok video to a local folder."""

import argparse
import os
from pathlib import Path
from urllib.parse import urlsplit


def tiktok_url(value: str) -> str:
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname
    except ValueError:
        host = None

    if (
        not host
        or parts.scheme != "https"
        or (host != "tiktok.com" and not host.endswith(".tiktok.com"))
        or parts.username is not None
        or parts.password is not None
    ):
        raise argparse.ArgumentTypeError("请输入有效的 https:// TikTok 视频链接。")
    return parts.geturl()


def main() -> int:
    parser = argparse.ArgumentParser(description="下载单条公开 TikTok 视频。")
    parser.add_argument("url", type=tiktok_url, help="TikTok 视频链接")
    parser.add_argument(
        "-o", "--output-dir",
        type=Path,
        default=Path.home() / "Downloads",
        help="保存目录，默认是用户主目录下的 Downloads",
    )
    args = parser.parse_args()

    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError
    except ImportError:
        parser.exit(1, '请先安装依赖：py -m pip install -U "yt-dlp[default]"\n')

    output_dir = args.output_dir.expanduser().resolve()
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        options = {
            "format": "b[ext=mp4]/b",
            "paths": {"home": str(output_dir)},
            "outtmpl": "%(uploader|tiktok)s_%(id)s.%(ext)s",
            "windowsfilenames": True,
            "noplaylist": True,
            "playlist_items": "1",
        }
        proxy = os.getenv("SUPERHOT_TIKTOK_MEDIA_PROXY")
        if proxy:
            options["proxy"] = proxy
        with YoutubeDL(options) as downloader:
            if downloader.download([args.url]):
                return 1
    except DownloadError as error:
        parser.exit(1, f"下载失败：{error}\n")
    except OSError as error:
        parser.exit(1, f"无法写入下载目录：{error}\n")

    print(f"视频已保存到：{output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
