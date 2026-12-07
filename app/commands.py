"""Runtime commands sent to the log target: /watch, /unwatch, /list, /purge, /clear, /help."""

from __future__ import annotations

import html
import logging
import re
import time
from pathlib import Path
from typing import Awaitable, Callable

from telethon import events, utils

from app import reports
from app.config import Config
from app.handlers import MessageLogger
from app.storage import Storage

log = logging.getLogger(__name__)

_COMMAND_RE = re.compile(
    r"^/(watch|unwatch|list|purge|clear|stats|help)\b\s*(.*)$", re.IGNORECASE
)

# Leaves headroom under Telegram's 4096-char message cap for the header line
# and HTML markup around each entry.
_LIST_CHUNK_LIMIT = reports.MAX_TEXT_LEN

# 100 years — far more than any real retention need, but small enough that
# cutoff_ts = now - days * 86400 stays well inside SQLite's INTEGER range and
# never raises OverflowError.
_PURGE_MAX_DAYS = 36500

_PURGE_USAGE = (
    "<b>/purge</b> — очистка сообщений из БД.\n"
    "/purge 7 — за последние 7 дней, все чаты (предпросмотр)\n"
    "/purge @chat — вся история чата (предпросмотр). Отрицательный id "
    "(группы/каналы) распознаётся напрямую; для личных чатов используй @username\n"
    "/purge @chat 7 — последние 7 дней в этом чате (предпросмотр)\n"
    "Добавь confirm в конец, чтобы реально удалить."
)

_HELP_TEXT = (
    "<b>Команды:</b>\n"
    "/watch [@username|id] [@sender|id|self] — начать следить за чатом "
    "или только за отправителем в нём (без аргументов — ответом на пересланное)\n"
    "/unwatch [@username|id] [@sender|id|self] — снять чат со слежения "
    "(или убрать отправителя из фильтра)\n"
    "/list — список отслеживаемых чатов\n"
    "/purge дни|@chat [дни] [confirm] — очистить сообщения из БД, "
    "подробности: /purge без аргументов\n"
    "/clear [дни] — удалить отчёты бота из этого чата: все или за последние N дней "
    "(заметки и чужие сообщения не трогает)\n"
    "/stats — статистика кеша (сообщения, чаты, размер БД и медиа)\n"
    "/help — эта справка"
)

BackfillFn = Callable[[object, MessageLogger, Config, int], Awaitable[int]]


def _is_int(value: str) -> bool:
    try:
        int(value)
    except ValueError:
        return False
    return True


class CommandHandler:
    def __init__(
        self,
        client,
        storage: Storage,
        logger: MessageLogger,
        config: Config,
        log_target_id: int,
        backfill_fn: BackfillFn,
        account_label: str = "",
    ) -> None:
        self.client = client
        self.storage = storage
        self.logger = logger
        self.config = config
        self.log_target_id = log_target_id
        self.backfill_fn = backfill_fn
        self.account_label = account_label

    def register(self) -> None:
        self.client.add_event_handler(
            self.on_command, events.NewMessage(chats=self.log_target_id)
        )

    async def on_command(self, event) -> None:
        # LOG_TARGET need not be "me" — if it's ever a group or channel, every
        # member could otherwise issue /watch, /unwatch, /list, /purge. Only
        # messages sent by the account owner (out=True) may run a command —
        # this matters most for /purge, where a bypass means irreversible
        # data loss.
        if not getattr(event, "out", False):
            return
        text = (getattr(event.message, "message", None) or "").strip()
        match = _COMMAND_RE.match(text)
        if not match:
            return
        command, arg = match.group(1).lower(), match.group(2).strip()
        if command == "watch":
            await self._watch(event, arg)
        elif command == "unwatch":
            await self._unwatch(event, arg)
        elif command == "purge":
            await self._purge(event, arg)
        elif command == "clear":
            await self._clear(event, arg)
        elif command == "stats":
            await self._stats()
        elif command == "help":
            await self._help()
        else:
            await self._list()

    async def _resolve(self, event, arg: str):
        """Return (peer_id, entity) for an explicit @username/id, or — with no
        argument — from a forwarded message the command replies to."""
        if arg:
            ref = int(arg) if _is_int(arg) else arg
            entity = await self.client.get_entity(ref)
            return utils.get_peer_id(entity), entity
        reply = await event.message.get_reply_message()
        forward = getattr(reply, "forward", None) if reply is not None else None
        if forward is None:
            raise ValueError("укажи @username/id или ответь на пересланное сообщение")
        chat_id = getattr(forward, "chat_id", None)
        if chat_id is None:
            chat_id = getattr(forward, "sender_id", None)
        if chat_id is None:
            raise ValueError("не удалось определить исходный чат пересланного сообщения")
        entity = await self.client.get_entity(chat_id)
        return utils.get_peer_id(entity), entity

    async def _resolve_sender(
        self,
        chat_id: int,
        chat_label: str | None,
        sender_arg: str,
        *,
        allow_existing: bool = False,
    ) -> tuple[int, str]:
        if sender_arg.lower() == "self":
            return chat_id, chat_label or str(chat_id)
        ref: int | str = int(sender_arg) if _is_int(sender_arg) else sender_arg
        try:
            entity = await self.client.get_entity(ref)
        except Exception:
            if not _is_int(sender_arg):
                raise
            raw_id = int(sender_arg)
            if allow_existing and raw_id in self.logger.watch_senders.get(chat_id, ()):
                for _, sid, label, _ in self.storage.list_watch_senders(chat_id):
                    if sid == raw_id:
                        return raw_id, label or str(raw_id)
                return raw_id, str(raw_id)
            found, cached_name = self.storage.find_cached_sender(chat_id, raw_id)
            if found:
                return raw_id, cached_name or str(raw_id)
            raise
        sender_id = utils.get_peer_id(entity)
        return sender_id, utils.get_display_name(entity) or str(sender_id)

    async def _watch(self, event, arg: str) -> None:
        tokens = arg.split()
        if len(tokens) > 2:
            await self.logger.send_report(
                "⚠️ /watch: формат — /watch [@chat|id] [@sender|id|self]"
            )
            return

        if len(tokens) <= 1:
            try:
                peer_id, entity = await self._resolve(
                    event, tokens[0] if tokens else ""
                )
            except Exception as exc:
                await self.logger.send_report(f"⚠️ /watch: {html.escape(str(exc))}")
                return
            label = utils.get_display_name(entity) or None
            self.logger.seed_chat_title(peer_id, label)
            self.logger.seed_chat_username(peer_id, getattr(entity, "username", None))
            cleared = self.storage.clear_watch_senders(peer_id)
            self.logger.watch_senders.pop(peer_id, None)
            self.storage.add_watch(peer_id, label, int(time.time()))
            self.logger.watch_ids.add(peer_id)
            cached = await self.backfill_fn(
                self.client, self.logger, self.config, peer_id
            )
            filter_note = (
                "; фильтр по отправителям снят — теперь слежу за всеми"
                if cleared > 0
                else ""
            )
            await self.logger.send_report(
                f"✅ теперь слежу за {html.escape(self.logger.chat_label(peer_id))} "
                f"(<code>{peer_id}</code>), подтянуто {cached} сообщений из истории"
                f"{filter_note}"
            )
            return

        try:
            peer_id, entity = await self._resolve(event, tokens[0])
            chat_label = utils.get_display_name(entity) or None
            self.logger.seed_chat_title(peer_id, chat_label)
            self.logger.seed_chat_username(peer_id, getattr(entity, "username", None))
            sender_id, sender_label = await self._resolve_sender(
                peer_id, chat_label, tokens[1]
            )
        except Exception as exc:
            await self.logger.send_report(f"⚠️ /watch: {html.escape(str(exc))}")
            return

        was_watched = peer_id in self.logger.watch_ids
        now = int(time.time())
        self.storage.add_watch(peer_id, chat_label, now)
        self.logger.watch_ids.add(peer_id)
        self.storage.add_watch_sender(peer_id, sender_id, sender_label, now)
        self.logger.watch_senders.setdefault(peer_id, set()).add(sender_id)
        backfill_note = ""
        if not was_watched:
            cached = await self.backfill_fn(
                self.client, self.logger, self.config, peer_id
            )
            backfill_note = f", подтянуто {cached} сообщений из истории"
        await self.logger.send_report(
            f"✅ теперь слежу в {html.escape(self.logger.chat_label(peer_id))} "
            f"(<code>{peer_id}</code>) за {html.escape(sender_label)} "
            f"(<code>{sender_id}</code>){backfill_note}"
        )

    async def _unwatch(self, event, arg: str) -> None:
        tokens = arg.split()
        if len(tokens) > 2:
            await self.logger.send_report(
                "⚠️ /unwatch: формат — /unwatch [@chat|id] [@sender|id|self]"
            )
            return

        if len(tokens) <= 1:
            try:
                peer_id, entity = await self._resolve(
                    event, tokens[0] if tokens else ""
                )
            except Exception as exc:
                await self.logger.send_report(f"⚠️ /unwatch: {html.escape(str(exc))}")
                return
            label = self.logger.chat_label(peer_id)
            if label == str(peer_id):
                label = utils.get_display_name(entity) or label
            self.storage.remove_watch(peer_id)
            self.logger.watch_ids.discard(peer_id)
            self.logger.watch_senders.pop(peer_id, None)
            note = ""
            if not self.logger.watch_ids:
                note = " Список пуст — теперь слежу за всеми чатами."
            await self.logger.send_report(
                f"❌ больше не слежу за {html.escape(label)} (<code>{peer_id}</code>).{note}"
            )
            return

        try:
            peer_id, entity = await self._resolve(event, tokens[0])
            chat_label = utils.get_display_name(entity) or None
            chat_display = self.logger.chat_label(peer_id)
            if chat_display == str(peer_id):
                chat_display = chat_label or chat_display
            sender_id, sender_label = await self._resolve_sender(
                peer_id, chat_label, tokens[1], allow_existing=True
            )
        except Exception as exc:
            await self.logger.send_report(f"⚠️ /unwatch: {html.escape(str(exc))}")
            return

        removed = self.storage.remove_watch_sender(peer_id, sender_id)
        if not removed:
            await self.logger.send_report(
                f"⚠️ {html.escape(sender_label)} (<code>{sender_id}</code>) "
                f"не был в фильтре для {html.escape(chat_display)}."
            )
            return

        senders = self.logger.watch_senders.get(peer_id)
        if senders is not None:
            senders.discard(sender_id)
        if not senders:
            self.logger.watch_senders.pop(peer_id, None)
            self.storage.remove_watch(peer_id)
            self.logger.watch_ids.discard(peer_id)
            note = ""
            if not self.logger.watch_ids:
                note = " Список пуст — теперь слежу за всеми чатами."
            await self.logger.send_report(
                f"❌ {html.escape(sender_label)} (<code>{sender_id}</code>) убран из фильтра; "
                f"больше не слежу за {html.escape(chat_display)} (<code>{peer_id}</code>).{note}"
            )
            return

        await self.logger.send_report(
            f"❌ {html.escape(sender_label)} (<code>{sender_id}</code>) убран из фильтра "
            f"для {html.escape(chat_display)} (<code>{peer_id}</code>), "
            f"осталось в фильтре: {len(senders)}."
        )

    async def _purge(self, event, arg: str) -> None:
        tokens = arg.split()
        confirm = False
        if tokens and tokens[-1].lower() == "confirm":
            confirm = True
            tokens = tokens[:-1]

        if not tokens:
            await self.logger.send_report(_PURGE_USAGE)
            return

        chat_ref: str | None = None
        days: int | None = None
        if len(tokens) == 1:
            if _is_int(tokens[0]) and int(tokens[0]) >= 0:
                days = int(tokens[0])
            else:
                chat_ref = tokens[0]
        elif len(tokens) == 2:
            chat_ref = tokens[0]
            if not _is_int(tokens[1]):
                await self.logger.send_report(
                    "⚠️ /purge: второй аргумент должен быть числом дней"
                )
                return
            days = int(tokens[1])
        else:
            await self.logger.send_report("⚠️ /purge: слишком много аргументов")
            return

        if days is not None and days < 1:
            await self.logger.send_report(
                "⚠️ /purge: число дней должно быть >= 1"
            )
            return
        if days is not None and days > _PURGE_MAX_DAYS:
            await self.logger.send_report(
                f"⚠️ /purge: укажи не более {_PURGE_MAX_DAYS} дней"
            )
            return

        chat_id: int | None = None
        scope_label = "все чаты"
        if chat_ref is not None:
            try:
                chat_id, entity = await self._resolve(event, chat_ref)
            except Exception as exc:
                await self.logger.send_report(f"⚠️ /purge: {html.escape(str(exc))}")
                return
            scope_label = self.logger.chat_label(chat_id)
            if scope_label == str(chat_id):
                scope_label = utils.get_display_name(entity) or scope_label
            scope_label = html.escape(scope_label)

        cutoff_ts = int(time.time()) - days * 86400 if days is not None else None
        age_desc = f", за последние {days} дн." if days is not None else ""

        count, media_count = self.storage.count_purge_candidates(cutoff_ts, chat_id)
        archive_count, archive_media_count = self.storage.count_purge_candidates(
            cutoff_ts, chat_id, archive=True
        )
        archive_desc = (
            f" В архиве: {archive_count} сообщений ({archive_media_count} с медиа)."
            if self.storage.archive_path.is_file()
            else ""
        )
        orphans = self._find_orphans()
        orphan_count = len(orphans)
        orphan_bytes = sum(self._path_size(p) for p in orphans)

        if count == 0 and archive_count == 0 and orphan_count == 0:
            await self.logger.send_report(f"Нечего чистить: {scope_label}{age_desc}.")
            return

        orphan_desc = (
            f"\nДополнительно {orphan_count} файлов вне БД "
            f"({reports._human_size(orphan_bytes)}) — будут удалены вместе с этим."
            if orphan_count
            else ""
        )

        if not confirm:
            await self.logger.send_report(
                f"⚠️ Под удаление попадёт {count} сообщений ({media_count} с медиа) "
                f"— {scope_label}{age_desc}.{archive_desc}{orphan_desc}\n"
                "Для удаления повтори команду с confirm в конце."
            )
            return

        paths = self.storage.purge(cutoff_ts, chat_id)
        removed = 0
        for path in paths:
            p = Path(path)
            existed = p.exists()
            try:
                p.unlink(missing_ok=True)
                if existed:
                    removed += 1
                else:
                    log.warning("purge: media already missing: %s", path)
            except OSError as exc:
                log.warning("purge: cannot delete media %s: %s", path, exc)

        orphans_removed = 0
        for p in orphans:
            try:
                p.unlink(missing_ok=True)
                orphans_removed += 1
            except OSError as exc:
                log.warning("purge: cannot delete orphan %s: %s", p, exc)
        orphan_result = (
            f", файлов вне БД удалено {orphans_removed} из {orphan_count}"
            if orphan_count
            else ""
        )
        await self.logger.send_report(
            f"✅ Удалено {count} сообщений, медиафайлов удалено {removed} "
            f"из {media_count + archive_media_count}{orphan_result} — {scope_label}{age_desc}."
            + (f" Из архива удалено {archive_count} сообщений." if archive_desc else "")
        )

    async def _clear(self, event, arg: str) -> None:
        """Delete the reports this account's bot sent to LOG_TARGET, plus the
        /clear command itself. Only ids recorded in report_messages are touched,
        so the user's own notes in Saved Messages are never at risk. Like /purge,
        a day count means "the last N days"."""
        since_ts: int | None = None
        if arg:
            if not _is_int(arg) or not 1 <= int(arg) <= _PURGE_MAX_DAYS:
                await self.logger.send_report(
                    f"⚠️ /clear: дни — число от 1 до {_PURGE_MAX_DAYS}"
                )
                return
            since_ts = int(time.time()) - int(arg) * 86400
        if self.logger.report_bot is not None:
            await self._clear_bot_dialog(event, since_ts)
            return
        report_ids = self.storage.report_message_ids(since_ts)
        if not report_ids:
            await self.logger.send_report("Нечего чистить: подходящих отчётов бота нет.")
            return
        to_delete = list(report_ids)
        command_id = getattr(event.message, "id", None)
        if command_id is not None:
            to_delete.append(command_id)
        try:
            await self.client.delete_messages(self.log_target_id, to_delete)
        except Exception as exc:
            log.exception("clear: cannot delete reports")
            await self.logger.send_report(f"⚠️ /clear: {exc}")
            return
        self.storage.forget_report_messages(report_ids)

    async def _clear_bot_dialog(self, event, since_ts: int | None) -> None:
        # Bot API and the user session can see different message IDs. Use
        # the user's history so stored IDs from Saved Messages stay untouched.
        command_id = getattr(event.message, "id", None)
        batch = [command_id] if command_id is not None else []
        try:
            async for message in self.client.iter_messages(
                self.log_target_id, from_user=self.log_target_id
            ):
                if since_ts is not None and message.date.timestamp() < since_ts:
                    break
                if message.out or message.sender_id != self.log_target_id:
                    continue
                batch.append(message.id)
                if len(batch) >= 100:
                    await self.client.delete_messages(self.log_target_id, batch)
                    batch.clear()
            if batch:
                await self.client.delete_messages(self.log_target_id, batch)
        except Exception:
            log.exception("clear: cannot delete reports from the bot dialog")
            await self.logger.send_report("⚠️ /clear: не удалось удалить отчёты.")

    def _find_orphans(self) -> list[Path]:
        """Media files on disk with no matching media_path in any row —
        leftovers from purges/retention that ran before this sweep existed."""
        media_dir = Path(self.config.media_dir)
        if not media_dir.exists():
            return []
        known = self.storage.known_media_paths()
        return [
            entry
            for entry in media_dir.rglob("*")
            if entry.is_file() and str(entry) not in known
        ]

    async def _list(self) -> None:
        rows = self.storage.list_watch()
        if not rows:
            await self.logger.send_report("Слежу за всеми чатами (список пуст).")
            return
        senders_by_chat: dict[int, list[tuple[int, str | None]]] = {}
        for chat_id, sender_id, s_label, _ in self.storage.list_watch_senders():
            senders_by_chat.setdefault(chat_id, []).append((sender_id, s_label))
        account_tag = f" · {html.escape(self.account_label)}" if self.account_label else ""
        entries = []
        for chat_id, label, _added_at in rows:
            title = label or self.logger.chat_title(chat_id) or str(chat_id)
            username = self.logger.chat_username(chat_id)
            display = f"{title} (@{username})" if username else title
            sender_filter = ""
            if chat_id in senders_by_chat:
                parts = [
                    f"{html.escape(s_label or str(sid))} (<code>{sid}</code>)"
                    for sid, s_label in senders_by_chat[chat_id]
                ]
                sender_filter = f" [только: {', '.join(parts)}]"
            entries.append(
                f"— {html.escape(display)} (<code>{chat_id}</code>){account_tag}{sender_filter}"
            )
        pages = self._paginate(entries)
        for i, page in enumerate(pages, start=1):
            header = "<b>Отслеживаемые чаты:</b>"
            if len(pages) > 1:
                header += f" ({i}/{len(pages)})"
            await self.logger.send_report("\n".join([header, *page]))

    async def _stats(self) -> None:
        data = self.storage.stats()
        db_size = self._path_size(Path(self.config.db_path))
        for suffix in ("-wal", "-shm"):
            db_size += self._path_size(Path(str(self.config.db_path) + suffix))
        media_count, media_bytes = self._media_dir_size(Path(self.config.media_dir))
        top_chats = [
            (self.logger.chat_label(chat_id), count) for chat_id, count in data["top_chats"]
        ]
        text = reports.format_stats(
            total_messages=data["total_messages"],
            deleted_messages=data["deleted_messages"],
            total_edits=data["total_edits"],
            distinct_chats=data["distinct_chats"],
            watched_chats=data["watched_chats"],
            oldest_date=data["oldest_date"],
            newest_date=data["newest_date"],
            db_size_bytes=db_size,
            media_file_count=media_count,
            media_dir_bytes=media_bytes,
            top_chats=top_chats,
        )
        await self.logger.send_report(text)

    @staticmethod
    def _path_size(path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    @staticmethod
    def _media_dir_size(media_dir: Path) -> tuple[int, int]:
        if not media_dir.exists():
            return 0, 0
        count = 0
        total = 0
        for entry in media_dir.rglob("*"):
            if entry.is_file():
                count += 1
                total += CommandHandler._path_size(entry)
        return count, total

    async def _help(self) -> None:
        await self.logger.send_report(_HELP_TEXT)

    @staticmethod
    def _paginate(
        entries: list[str], limit: int = _LIST_CHUNK_LIMIT
    ) -> list[list[str]]:
        """Group entries into pages that each stay under Telegram's message
        limit — a long watch list would otherwise blow past 4096 chars and
        send_report would silently drop the whole /list reply."""
        pages: list[list[str]] = []
        page: list[str] = []
        page_len = 0
        for entry in entries:
            entry_len = len(entry) + 1  # + newline joining it to the page
            if page and page_len + entry_len > limit:
                pages.append(page)
                page = []
                page_len = 0
            page.append(entry)
            page_len += entry_len
        if page:
            pages.append(page)
        return pages
