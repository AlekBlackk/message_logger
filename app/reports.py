"""Rendering of deletion and edit reports for Telegram (parse_mode='html')."""

from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone

from app.storage import StoredMessage

MAX_TEXT_LEN = 3500
MSK = timezone(timedelta(hours=3))
# Telethon encodes channel/supergroup peer IDs as -(10^12 + raw_channel_id).
_CHANNEL_ID_OFFSET = 1_000_000_000_000


def truncate(text: str | None, limit: int = MAX_TEXT_LEN) -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + "…"


def _esc(value: str | None, fallback: str = "?") -> str:
    return html.escape(value) if value else fallback


def _when(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=MSK).strftime("%d.%m.%Y %H:%M:%S MSK")


def _when_time(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=MSK).strftime("%H:%M")


def _mention(name: str | None, entity_id: int | None, username: str | None) -> str:
    esc_name = _esc(name, "неизвестен")
    if username:
        return f'<a href="https://t.me/{html.escape(username)}">{esc_name}</a>'
    # tg://user?id= is only valid for positive user IDs; Telegram Bot API
    # rejects negative channel/supergroup IDs (-100...) with 400 Bad Request.
    if entity_id is not None and entity_id > 0:
        return f'<a href="tg://user?id={entity_id}">{esc_name}</a>'
    return esc_name


def _who_line(
    label: str,
    name: str | None,
    entity_id: int | None,
    username: str | None,
    *,
    prefix: str = "",
) -> str:
    mention = _mention(name, entity_id, username)
    return f"<b>{label}:</b> {prefix}{mention} (<code>{entity_id if entity_id is not None else '?'}</code>)"


def _author_line(
    msg: StoredMessage,
    sender_username: str | None,
    *,
    is_channel_owner: bool = False,
    is_bot: bool = False,
) -> str:
    if is_channel_owner:
        prefix = "👑 "
    elif is_bot or msg.sender_is_bot:
        prefix = "🤖 "
    else:
        prefix = ""
    return _who_line("Автор", msg.sender_name, msg.sender_id, sender_username, prefix=prefix)


def _message_link(chat_id: int, msg_id: int, username: str | None) -> str | None:
    """Direct Telegram link to a message. Only supergroups and channels
    (peer IDs below -1000000000000) support per-message links; DMs and basic
    groups do not."""
    if msg_id <= 0 or chat_id >= -_CHANNEL_ID_OFFSET:
        return None
    if username:
        return f"https://t.me/{html.escape(username)}/{msg_id}"
    raw_id = -chat_id - _CHANNEL_ID_OFFSET
    return f"https://t.me/c/{raw_id}/{msg_id}"


def _header(
    msg: StoredMessage,
    title: str,
    username: str | None = None,
    sender_username: str | None = None,
    *,
    is_channel_owner: bool = False,
    is_bot: bool = False,
) -> list[str]:
    chat_line = f"<b>Чат:</b> {_esc(msg.chat_title, 'без названия')}"
    if username:
        chat_line += f" (@{html.escape(username)})"
    chat_line += f" (<code>{msg.chat_id}</code>)"
    msg_id_line = f"<b>ID сообщения:</b> <code>{msg.msg_id}</code>"
    link = _message_link(msg.chat_id, msg.msg_id, username)
    if link:
        msg_id_line += f' (<a href="{link}">перейти</a>)'
    return [
        title,
        chat_line,
        _author_line(
            msg,
            sender_username,
            is_channel_owner=is_channel_owner,
            is_bot=is_bot,
        ),
        f"<b>Отправлено:</b> {_when(msg.date)}",
        msg_id_line,
    ]


def _body(
    text: str | None, media_type: str | None, limit: int = MAX_TEXT_LEN
) -> str:
    escaped = html.escape(truncate(text, limit))
    if escaped:
        return escaped
    if media_type:
        return f"<i>без текста, вложение: {html.escape(media_type)}</i>"
    return "<i>без текста</i>"


def _reply_line(reply_preview: str | None) -> list[str]:
    if reply_preview is None:
        return []
    quote = html.escape(truncate(reply_preview, 150))
    return ["<b>В ответ на:</b>", f"<blockquote>{quote}</blockquote>"]


def _reply_context_lines(
    reply_preview: str | None,
    reply_context: list[StoredMessage] | None = None,
) -> list[str]:
    if reply_context and len(reply_context) > 1:
        author = _esc(reply_context[-1].sender_name, "?")
        items: list[str] = []
        for item in reply_context:
            body = truncate(item.text, 150) or (
                f"[{item.media_type}]" if item.media_type else "без текста"
            )
            items.append(f"[{_when_time(item.date)}] {html.escape(body)}")
        return [
            f"<b>Последние сообщения {author}:</b>",
            "<blockquote>" + "\n".join(items) + "</blockquote>",
        ]
    return _reply_line(reply_preview)


def format_deleted(
    msg: StoredMessage,
    username: str | None = None,
    sender_username: str | None = None,
    *,
    reply_preview: str | None = None,
    reply_context: list[StoredMessage] | None = None,
    is_channel_owner: bool = False,
    is_bot: bool = False,
) -> str:
    lines = _header(
        msg,
        "🗑 <b>Удалённое сообщение</b>",
        username,
        sender_username,
        is_channel_owner=is_channel_owner,
        is_bot=is_bot,
    )
    lines.extend(_reply_context_lines(reply_preview, reply_context))
    lines.append("")
    lines.append(_body(msg.text, msg.media_type))
    return "\n".join(lines)


def format_edited(
    msg: StoredMessage,
    old_text: str | None,
    new_text: str | None,
    username: str | None = None,
    sender_username: str | None = None,
    *,
    reply_preview: str | None = None,
    is_channel_owner: bool = False,
    is_bot: bool = False,
) -> str:
    # Two bodies in one message — halve the budget so the report stays under
    # Telegram's 4096-character ceiling.
    half = MAX_TEXT_LEN // 2
    lines = _header(
        msg,
        "✏️ <b>Сообщение отредактировано</b>",
        username,
        sender_username,
        is_channel_owner=is_channel_owner,
        is_bot=is_bot,
    )
    lines.extend(_reply_line(reply_preview))
    lines.append("")
    lines.append("<b>Было:</b>")
    lines.append(_body(old_text, msg.media_type, half))
    lines.append("")
    lines.append("<b>Стало:</b>")
    lines.append(_body(new_text, msg.media_type, half))
    return "\n".join(lines)


def _human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if size < 1024 or unit == "ГБ":
            return f"{size:.0f} {unit}" if unit == "Б" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num_bytes} Б"


def format_stats(
    *,
    total_messages: int,
    deleted_messages: int,
    total_edits: int,
    distinct_chats: int,
    watched_chats: int,
    oldest_date: int | None,
    newest_date: int | None,
    db_size_bytes: int,
    media_file_count: int,
    media_dir_bytes: int,
    top_chats: list[tuple[str, int]],
) -> str:
    lines = [
        "📊 <b>Статистика</b>",
        f"<b>Сообщений в кеше:</b> {total_messages} (удалено: {deleted_messages})",
        f"<b>Правок сохранено:</b> {total_edits}",
        f"<b>Чатов в кеше:</b> {distinct_chats}, отслеживается: {watched_chats}",
    ]
    if oldest_date is not None and newest_date is not None:
        lines.append(f"<b>Диапазон дат:</b> {_when(oldest_date)} — {_when(newest_date)}")
    lines.append(f"<b>Размер БД:</b> {_human_size(db_size_bytes)}")
    lines.append(
        f"<b>Медиафайлов на диске:</b> {media_file_count} ({_human_size(media_dir_bytes)})"
    )
    if top_chats:
        lines.append("")
        lines.append("<b>Топ чатов по числу сообщений:</b>")
        for label, count in top_chats:
            lines.append(f"— {html.escape(label)}: {count}")
    return "\n".join(lines)


def format_membership(
    *,
    joined: bool,
    chat_title: str | None,
    chat_id: int,
    chat_username: str | None,
    user_name: str | None,
    user_id: int | None,
    user_username: str | None,
    actor_name: str | None = None,
    actor_id: int | None = None,
    actor_username: str | None = None,
) -> str:
    title = "➕ <b>Вступление в чат</b>" if joined else "➖ <b>Выход из чата</b>"
    chat_line = f"<b>Чат:</b> {_esc(chat_title, 'без названия')}"
    if chat_username:
        chat_line += f" (@{html.escape(chat_username)})"
    chat_line += f" (<code>{chat_id}</code>)"
    lines = [title, chat_line, _who_line("Пользователь", user_name, user_id, user_username)]
    if actor_name is not None or actor_id is not None:
        label = "Добавил" if joined else "Удалил"
        lines.append(_who_line(label, actor_name, actor_id, actor_username))
    return "\n".join(lines)


_REPLY_MEDIA_LABELS: dict[str, str] = {
    "фото": "фото",
    "photo": "фото",
    "messagemediaphoto": "фото",
    "видео": "видео",
    "video": "видео",
    "messagemediavideo": "видео",
    "гиф": "гиф",
    "gif": "гиф",
    "animation": "гиф",
    "голос": "голос",
    "голосовое": "голос",
    "voice": "голос",
    "аудио": "аудио",
    "audio": "аудио",
    "файл": "файл",
    "file": "файл",
    "document": "файл",
    "документ": "файл",
    "messagemediadocument": "файл",
}

_NO_CAPTION_MEDIA_TYPES: set[str] = {
    "video_note",
    "видеосообщение",
    "кружочек",
    "sticker",
    "стикер",
}


def format_reply_media_caption(
    media_type: str | None, author: str | None
) -> str | None:
    """Format caption for the parent media sent in reply to a deletion report.
    Telegram does not support captions for video notes and stickers."""
    type_lower = (media_type or "").strip().lower()
    if type_lower in _NO_CAPTION_MEDIA_TYPES:
        return None
    type_label = _REPLY_MEDIA_LABELS.get(
        type_lower, media_type.strip() if media_type else "медиа"
    )
    author_clean = (author or "").strip() or "?"
    author_label = html.escape(author_clean)
    return f"↩️ В ответ на {html.escape(type_label)} от {author_label}"

