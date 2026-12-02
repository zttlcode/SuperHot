"""Email alerts for newly detected content. A no-op until SMTP is configured."""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from urllib.parse import quote

from . import config


def _share_url(platform, username, kind, platform_id):
    username, identifier = quote(username, safe=''), quote(platform_id, safe='')
    if platform == 'twitter':
        return f'https://x.com/{username}/status/{identifier}'
    if platform == 'douyin':
        return f'https://www.douyin.com/{"note" if kind == "images" else "video"}/{identifier}'
    category = 'photo' if kind == 'images' else 'video'
    return f'https://www.tiktok.com/@{username}/{category}/{identifier}'


def send_update_email(recipients, monitor, new_posts):
    if not config.SMTP_FROM_ADDR or not config.SMTP_PASSWORD or not recipients:
        return
    nickname = monitor.nickname or monitor.username
    subject = f'【SuperHot】{nickname} 更新了 {len(new_posts)} 条新内容'
    lines = [f'你监控的「{nickname}」有新内容：', '']
    for index, post in enumerate(new_posts, 1):
        text = (post.get('text') or '').strip().replace('\n', ' ')
        text = f'{text[:80]}…' if len(text) > 80 else (text or '(无文字)')
        lines.append(f'{index}. {text}')
        lines.append(f'   {_share_url(monitor.platform, monitor.username, post.get("kind"), post.get("platform_id"))}')
    lines += ['', '—— SuperHot 内容提醒']
    body = '\n'.join(lines)

    message = EmailMessage()
    message['From'] = config.SMTP_FROM_ADDR
    message['Subject'] = subject
    message.set_content(body)

    server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=30)
    try:
        server.login(config.SMTP_FROM_ADDR, config.SMTP_PASSWORD)
        for address in recipients:
            if not address:
                continue
            message['To'] = address
            server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass
