"""Deliver reports from the bot to the account that produced them."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
from telethon.errors import FloodWaitError, MediaCaptionTooLongError, PhotoInvalidDimensionsError

BOT_USERNAME = "message_logger_chats_bot"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class ReportBotError(RuntimeError):
    pass


class ReportBot:
    def __init__(self, token: str, recipient_id: int) -> None:
        self._url = f"https://api.telegram.org/bot{token}"
        self.recipient_id = recipient_id
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120))

    async def close(self) -> None:
        await self._session.close()

    async def _request(
        self, method: str, fields: dict[str, Any], *, multipart: bool = False
    ) -> dict[str, Any]:
        try:
            options = {"data" if multipart else "json": fields}
            async with self._session.post(
                f"{self._url}/{method}", allow_redirects=False, **options
            ) as response:
                payload = await response.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            # HTTP exceptions can include the request URL and therefore the token.
            raise ReportBotError(f"{method}: ошибка соединения с Telegram Bot API") from None
        if payload.get("ok"):
            return payload["result"]
        code = payload.get("error_code")
        raw_description = str(payload.get("description", "")).strip()
        description = raw_description.lower()
        if code == 429:
            retry = payload.get("parameters", {}).get("retry_after", 1)
            raise FloodWaitError(request=None, capture=retry)
        if "caption is too long" in description or "media_caption_too_long" in description:
            raise MediaCaptionTooLongError(request=None)
        if method == "sendPhoto" and code == 400:
            raise PhotoInvalidDimensionsError(request=None)
        detail = f": {raw_description}" if raw_description else ""
        raise ReportBotError(f"{method}: Telegram Bot API вернул ошибку {code}{detail}")

    async def verify(self) -> int:
        bot = await self._request("getMe", {})
        if bot.get("username", "").casefold() != BOT_USERNAME:
            raise ReportBotError(f"Токен должен принадлежать @{BOT_USERNAME}")
        chat = await self._request("getChat", {"chat_id": self.recipient_id})
        if chat.get("id") != self.recipient_id or chat.get("type") != "private":
            raise ReportBotError("Telegram не подтвердил личный чат получателя")
        return int(bot["id"])

    async def send_message(self, text: str, *, parse_mode: str = "html", link_preview: bool = False) -> SimpleNamespace:
        result = await self._request("sendMessage", {
            "chat_id": self.recipient_id,
            "text": text,
            "parse_mode": parse_mode,
            "link_preview_options": {"is_disabled": not link_preview},
        })
        return SimpleNamespace(id=result["message_id"])

    async def send_file(
        self,
        path: str,
        *,
        caption: str | None = None,
        parse_mode: str = "html",
        supports_streaming: bool = False,
        reply_to: int | None = None,
        force_document: bool = False,
        video_note: bool = False,
        voice_note: bool = False,
        attributes: list | None = None,
    ) -> SimpleNamespace:
        file = Path(path)
        size = file.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            if caption:
                return await self.send_message(caption, parse_mode=parse_mode)
            raise ReportBotError("Вложение превышает лимит Bot API в 50 МБ")

        suffix = file.suffix.lower()
        method, parameter = "sendDocument", "document"
        if not force_document:
            if video_note and not caption:
                method, parameter = "sendVideoNote", "video_note"
            elif voice_note:
                method, parameter = "sendVoice", "voice"
            elif attributes or suffix == ".gif":
                method, parameter = "sendAnimation", "animation"
            elif suffix in {".jpg", ".jpeg", ".png"} and size <= 10 * 1024 * 1024:
                method, parameter = "sendPhoto", "photo"
            elif suffix == ".mp4":
                method, parameter = "sendVideo", "video"
        fields = {"chat_id": str(self.recipient_id)}
        if caption:
            fields.update(caption=caption, parse_mode=parse_mode)
        if reply_to is not None:
            fields["reply_parameters"] = json.dumps({"message_id": reply_to})
        if supports_streaming and method == "sendVideo":
            fields["supports_streaming"] = "true"
        with file.open("rb") as attachment:
            result = await self._request(method, {**fields, parameter: attachment}, multipart=True)
        return SimpleNamespace(id=result["message_id"])
