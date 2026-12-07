import time
import types

import pytest
from telethon.tl.types import Chat, User

from app.commands import CommandHandler
from app.handlers import MessageLogger
from app.storage import Storage
from tests.test_handlers_new import make_config
from tests.test_storage import make_msg

pytestmark = pytest.mark.asyncio


def chat_entity(raw_id, title="Chat", username=None):
    entity = Chat(id=raw_id, title=title, photo=None, participants_count=0,
                  date=None, version=0)
    if username is not None:
        entity.username = username
    return entity


def user_entity(user_id, first_name="Alice", username=None):
    return User(
        id=user_id, is_self=False, contact=False, mutual_contact=False,
        deleted=False, bot=False, bot_chat_history=False, bot_nochats=False,
        verified=False, restricted=False, min=False, bot_inline_geo=False,
        support=False, scam=False, apply_min_photo=False, fake=False,
        first_name=first_name, last_name=None, username=username,
    )


class FakeClient:
    def __init__(self, entities=None):
        self.entities = entities or {}
        self.sent = []
        self.files = []
        self.get_entity_calls = []

    async def get_entity(self, ref):
        self.get_entity_calls.append(ref)
        return self.entities[ref]

    async def send_message(self, target, text, **kw):
        msg = types.SimpleNamespace(id=len(self.sent) + 1, text=text, **kw)
        self.sent.append((target, text, kw))
        return msg

    async def send_file(self, target, file, **kw):
        msg = types.SimpleNamespace(id=len(self.files) + 1, file=file, **kw)
        self.files.append((target, file, kw))
        return msg

    def add_event_handler(self, *_a, **_kw):
        pass


class FakeForward:
    def __init__(self, chat_id=None, sender_id=None):
        self.chat_id = chat_id
        self.sender_id = sender_id


class FakeReplyMessage:
    def __init__(self, forward=None):
        self.forward = forward


class FakeMessage:
    def __init__(self, text, reply=None):
        self.message = text
        self._reply = reply

    async def get_reply_message(self):
        return self._reply


class FakeEvent:
    def __init__(self, text, reply=None, out=True):
        self.message = FakeMessage(text, reply)
        self.out = out


def make_handler(tmp_path, *, entities=None, watch=None, account_label=""):
    client = FakeClient(entities=entities)
    db = Storage(tmp_path / "db.sqlite")
    cfg = make_config(tmp_path)
    logger = MessageLogger(
        client=client, storage=db, config=cfg, log_target_id=777,
        watch_ids=watch if watch is not None else set(), ignore_ids={777},
    )
    calls = []

    async def fake_backfill(_client, _logger, _cfg, peer_id):
        calls.append(peer_id)
        return 3

    handler = CommandHandler(
        client=client, storage=db, logger=logger, config=cfg,
        log_target_id=777, backfill_fn=fake_backfill,
        account_label=account_label,
    )
    return handler, client, db, calls


async def test_watch_by_username_arg_adds_and_backfills(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}
    )
    await handler.on_command(FakeEvent("/watch @a"))
    assert db.list_watch()[0][0] == -1001
    assert -1001 in handler.logger.watch_ids
    assert calls == [-1001]
    assert client.sent and "Chat A" in client.sent[-1][1]
    db.close()


async def test_watch_by_numeric_id_arg(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path, entities={-1001: chat_entity(1001, "Chat A")}
    )
    await handler.on_command(FakeEvent("/watch -1001"))
    assert db.list_watch()[0][0] == -1001
    db.close()


async def test_watch_by_reply_uses_forward_chat_id(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path, entities={-1001: chat_entity(1001, "Chat A")}
    )
    reply = FakeReplyMessage(forward=FakeForward(chat_id=-1001))
    await handler.on_command(FakeEvent("/watch", reply=reply))
    assert db.list_watch()[0][0] == -1001
    assert calls == [-1001]
    db.close()


async def test_watch_without_arg_or_forward_replies_with_error(tmp_path):
    handler, client, db, calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/watch", reply=FakeReplyMessage(forward=None)))
    assert db.list_watch() == []
    assert calls == []
    assert client.sent
    db.close()


async def test_watch_resolve_failure_replies_with_error_and_does_not_raise(tmp_path):
    handler, client, db, calls = make_handler(tmp_path, entities={})
    await handler.on_command(FakeEvent("/watch @missing"))
    assert db.list_watch() == []
    assert calls == []
    assert client.sent
    db.close()


async def test_unwatch_removes_from_db_and_live_set(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}, watch={-1001}
    )
    db.add_watch(-1001, "Chat A", 1000)
    await handler.on_command(FakeEvent("/unwatch @a"))
    assert db.list_watch() == []
    assert -1001 not in handler.logger.watch_ids
    db.close()


async def test_unwatch_last_chat_notes_watching_everything(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}, watch={-1001}
    )
    db.add_watch(-1001, "Chat A", 1000)
    await handler.on_command(FakeEvent("/unwatch @a"))
    assert "всеми" in client.sent[-1][1]
    db.close()


async def test_list_reports_empty(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/list"))
    assert "всеми" in client.sent[-1][1]
    db.close()


async def test_list_reports_watched_chats(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    db.add_watch(-1001, "Chat A", 1000)
    await handler.on_command(FakeEvent("/list"))
    assert "Chat A" in client.sent[-1][1]
    assert "-1001" in client.sent[-1][1]
    db.close()


async def test_list_tags_rows_with_account_label(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path, account_label="acc1")
    db.add_watch(-1001, "Chat A", 1000)
    await handler.on_command(FakeEvent("/list"))
    assert "acc1" in client.sent[-1][1]
    db.close()


async def test_list_omits_tag_without_account_label(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    db.add_watch(-1001, "Chat A", 1000)
    await handler.on_command(FakeEvent("/list"))
    assert "·" not in client.sent[-1][1]
    db.close()


async def test_incoming_command_from_other_sender_ignored(tmp_path):
    """A /watch sent by someone else in the log target (out=False) must not
    run — otherwise anyone in a non-"me" LOG_TARGET could control the bot."""
    handler, client, db, calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}
    )
    await handler.on_command(FakeEvent("/watch @a", out=False))
    assert db.list_watch() == []
    assert calls == []
    assert client.sent == []
    db.close()


async def test_list_paginates_when_over_message_limit(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    for i in range(400):
        db.add_watch(-1000 - i, f"Chat {i} " + "x" * 40, 1000 + i)
    await handler.on_command(FakeEvent("/list"))
    assert len(client.sent) > 1
    for target, text, _kw in client.sent:
        assert len(text) <= 3600
        assert target == 777
    assert "Chat 0 " in client.sent[0][1]
    assert "Chat 399 " in client.sent[-1][1]
    db.close()


async def test_non_command_message_ignored(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("напоминание себе"))
    assert client.sent == []
    assert db.list_watch() == []
    db.close()


async def test_unknown_slash_command_ignored(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/foo bar"))
    assert client.sent == []
    db.close()


async def test_purge_no_args_shows_usage(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/purge"))
    assert client.sent
    assert "confirm" in client.sent[-1][1]
    assert "<" not in client.sent[-1][1].replace("<b>", "").replace("</b>", "")
    db.close()


async def test_purge_by_days_dry_run_reports_count(tmp_path):
    """The `<days>` arg is a real wall-clock cutoff (now - N days), so this
    needs a date relative to time.time() — /purge <N> targets the last N
    days, not rows older than N days."""
    handler, client, db, _calls = make_handler(tmp_path)
    now = int(time.time())
    db.save_message(
        make_msg(chat_id=-1001, msg_id=1, date=now - 1 * 86400, media_path="media/1.jpg")
    )
    await handler.on_command(FakeEvent("/purge 30"))
    assert db.find_message(-1001, 1) is not None
    assert "1" in client.sent[-1][1]
    assert "confirm" in client.sent[-1][1]
    db.close()


async def test_purge_by_days_confirm_deletes(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    now = int(time.time())
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=now - 1 * 86400))
    await handler.on_command(FakeEvent("/purge 30 confirm"))
    assert db.find_message(-1001, 1) is None
    assert "✅" in client.sent[-1][1]
    db.close()


async def test_purge_by_chat_dry_run(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}
    )
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    db.save_message(make_msg(chat_id=-1002, msg_id=1, date=100))
    await handler.on_command(FakeEvent("/purge @a"))
    assert db.find_message(-1001, 1) is not None
    assert db.find_message(-1002, 1) is not None
    assert "Chat A" in client.sent[-1][1]
    db.close()


async def test_purge_by_chat_confirm_deletes_only_that_chat(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}
    )
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    db.save_message(make_msg(chat_id=-1002, msg_id=1, date=100))
    await handler.on_command(FakeEvent("/purge @a confirm"))
    assert db.find_message(-1001, 1) is None
    assert db.find_message(-1002, 1) is not None
    db.close()


async def test_purge_by_chat_and_days(tmp_path):
    """The `<days>` arg is converted to a real wall-clock cutoff (now - N days),
    so this needs dates relative to time.time() — a small fixed date like 100
    would always be within range regardless of N and wouldn't exercise the
    filter. /purge <chat> <N> targets the last N days in that chat."""
    handler, client, db, _calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}
    )
    now = int(time.time())
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=now - 10 * 86400))
    db.save_message(make_msg(chat_id=-1001, msg_id=2, date=now - 1 * 86400))
    await handler.on_command(FakeEvent("/purge @a 3 confirm"))
    assert db.find_message(-1001, 1) is not None
    assert db.find_message(-1001, 2) is None
    db.close()


async def test_purge_zero_candidates_short_circuits(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/purge 30 confirm"))
    assert "Нечего" in client.sent[-1][1]
    db.close()


async def test_purge_rejects_non_positive_days(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/purge 0"))
    assert "⚠️" in client.sent[-1][1]
    db.close()


async def test_purge_rejects_too_many_args(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/purge @a 3 4 confirm"))
    assert "⚠️" in client.sent[-1][1]
    db.close()


async def test_purge_resolve_failure_replies_with_error_and_does_not_touch_db(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path, entities={})
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    await handler.on_command(FakeEvent("/purge @missing confirm"))
    assert db.find_message(-1001, 1) is not None
    assert "⚠️" in client.sent[-1][1]
    db.close()


async def test_purge_by_negative_numeric_id_resolves_as_chat(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path, entities={-1001: chat_entity(1001, "Chat A")}
    )
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    db.save_message(make_msg(chat_id=-1002, msg_id=1, date=100))
    await handler.on_command(FakeEvent("/purge -1001 confirm"))
    assert db.find_message(-1001, 1) is None
    assert db.find_message(-1002, 1) is not None
    db.close()


async def test_purge_confirm_deletes_media_file_from_disk(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    media_file = media_dir / "1.jpg"
    media_file.write_bytes(b"fake-image-bytes")
    now = int(time.time())
    db.save_message(
        make_msg(
            chat_id=-1001, msg_id=1, date=now - 1 * 86400, media_path=str(media_file)
        )
    )
    await handler.on_command(FakeEvent("/purge 30 confirm"))
    assert db.find_message(-1001, 1) is None
    assert not media_file.exists()
    assert "1" in client.sent[-1][1]
    db.close()


async def test_purge_confirm_missing_media_file_not_counted_as_removed(tmp_path):
    """media_path in DB but file already gone from disk (e.g. deleted
    outside purge) must not be reported as removed — unlink(missing_ok=True)
    silently no-ops on a missing file, so removed must track pre-unlink
    existence, not just absence of an exception."""
    handler, client, db, _calls = make_handler(tmp_path)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    ghost_path = media_dir / "gone.jpg"  # never created
    now = int(time.time())
    db.save_message(
        make_msg(
            chat_id=-1001, msg_id=1, date=now - 1 * 86400, media_path=str(ghost_path)
        )
    )
    await handler.on_command(FakeEvent("/purge 30 confirm"))
    assert db.find_message(-1001, 1) is None
    report = client.sent[-1][1]
    assert "медиафайлов удалено 0 из 1" in report
    db.close()


async def test_purge_dry_run_reports_orphan_files(tmp_path):
    """A file sitting in media_dir with no matching media_path in any row
    (leftover from a purge/retention pass that ran before orphan sweeping
    existed) must show up in the dry-run preview, not just get silently
    swept on confirm."""
    handler, client, db, _calls = make_handler(tmp_path)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (media_dir / "orphan.jpg").write_bytes(b"leftover")
    now = int(time.time())
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=now - 1 * 86400))
    await handler.on_command(FakeEvent("/purge 30"))
    assert "файлов вне БД" in client.sent[-1][1]
    assert (media_dir / "orphan.jpg").exists()
    db.close()


async def test_purge_confirm_deletes_orphan_files(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    orphan = media_dir / "orphan.jpg"
    orphan.write_bytes(b"leftover")
    now = int(time.time())
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=now - 1 * 86400))
    await handler.on_command(FakeEvent("/purge 30 confirm"))
    assert not orphan.exists()
    assert "файлов вне БД удалено 1 из 1" in client.sent[-1][1]
    db.close()


async def test_purge_confirm_keeps_media_still_referenced_by_other_rows(tmp_path):
    """The orphan sweep only removes files with no row anywhere — a file
    referenced by a row outside the purge scope (e.g. a different chat)
    must survive."""
    handler, client, db, _calls = make_handler(
        tmp_path, entities={"@a": chat_entity(1001, "Chat A")}
    )
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    kept = media_dir / "kept.jpg"
    kept.write_bytes(b"still referenced")
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    db.save_message(make_msg(chat_id=-1002, msg_id=1, date=100, media_path=str(kept)))
    await handler.on_command(FakeEvent("/purge @a confirm"))
    assert db.find_message(-1001, 1) is None
    assert db.find_message(-1002, 1) is not None
    assert kept.exists()
    db.close()


async def test_purge_zero_candidates_but_orphans_present_still_cleans(tmp_path):
    """Even when no message rows match the purge scope, leftover orphan
    files must still be swept rather than short-circuiting on 'Нечего чистить'."""
    handler, client, db, _calls = make_handler(tmp_path)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    orphan = media_dir / "orphan.jpg"
    orphan.write_bytes(b"leftover")
    await handler.on_command(FakeEvent("/purge 30 confirm"))
    assert not orphan.exists()
    assert "Нечего" not in client.sent[-1][1]
    db.close()


async def test_purge_incoming_command_from_other_sender_ignored(tmp_path):
    """A /purge sent by someone else in the log target (out=False) must not
    run — a bypass here would mean irreversible data loss."""
    handler, client, db, _calls = make_handler(tmp_path)
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    await handler.on_command(FakeEvent("/purge 1 confirm", out=False))
    assert db.find_message(-1001, 1) is not None
    assert client.sent == []
    db.close()


async def test_purge_huge_days_rejects_without_raising(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/purge 99999999999999999999 confirm"))
    assert "⚠️" in client.sent[-1][1]
    db.close()


async def test_help_lists_all_commands(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/help"))
    text = client.sent[-1][1]
    for cmd in ("/watch", "/unwatch", "/list", "/purge", "/stats", "/help"):
        assert cmd in text
    db.close()


async def test_stats_reports_counts(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=100))
    db.save_message(make_msg(chat_id=-1001, msg_id=2, date=200))
    await handler.on_command(FakeEvent("/stats"))
    text = client.sent[-1][1]
    assert "2" in text
    assert "Статистика" in text
    db.close()


async def test_stats_on_empty_db_does_not_raise(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/stats"))
    assert client.sent
    db.close()


async def test_stats_reports_media_dir_size(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    (media_dir / "1.jpg").write_bytes(b"x" * 500)
    await handler.on_command(FakeEvent("/stats"))
    text = client.sent[-1][1]
    assert "1" in text  # media file count
    db.close()


async def test_help_does_not_touch_storage(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    db.add_watch(-1001, "Chat A", 1000)
    await handler.on_command(FakeEvent("/help"))
    assert db.list_watch() == [(-1001, "Chat A", 1000)]
    db.close()


async def test_sent_reports_are_tracked_per_account_db(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.logger.send_report("one")
    await handler.logger.send_report("two")
    assert db.report_message_ids() == [1, 2]
    db.close()


async def test_clear_deletes_only_tracked_reports_and_the_command(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    deleted = []

    async def fake_delete(target, ids):
        deleted.append((target, sorted(ids)))

    client.delete_messages = fake_delete
    await handler.logger.send_report("report")
    await handler.logger.send_report("report 2")
    event = FakeEvent("/clear")
    event.message.id = 500
    await handler.on_command(event)
    assert deleted == [(777, [1, 2, 500])]
    assert db.report_message_ids() == []
    db.close()


async def test_clear_ignores_commands_from_others(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.logger.send_report("report")
    await handler.on_command(FakeEvent("/clear", out=False))
    assert db.report_message_ids() == [1]
    db.close()


async def test_clear_with_days_deletes_only_recent_reports(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    deleted = []

    async def fake_delete(target, ids):
        deleted.append(sorted(ids))

    client.delete_messages = fake_delete
    now = int(time.time())
    db.add_report_message(10, now - 3 * 86400)  # older than a day
    db.add_report_message(11, now - 3600)
    event = FakeEvent("/clear 1")
    event.message.id = 500
    await handler.on_command(event)
    assert deleted == [[11, 500]]
    assert db.report_message_ids() == [10]
    db.close()


@pytest.mark.parametrize("arg", ["0", "-1", "abc", "36501"])
async def test_clear_rejects_bad_day_count(tmp_path, arg):
    handler, client, db, _calls = make_handler(tmp_path)
    db.add_report_message(10, int(time.time()))
    await handler.on_command(FakeEvent(f"/clear {arg}"))
    assert "/clear" in client.sent[-1][1]
    assert db.report_message_ids() == [1, 10]  # report about the bad arg is tracked too
    db.close()


async def test_clear_with_nothing_tracked_says_so(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/clear"))
    assert "Нечего" in client.sent[-1][1]
    db.close()


async def test_purge_applies_scope_to_working_database_and_own_archive(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    archive = Storage(tmp_path / "archive" / "db.sqlite")
    other_archive = Storage(tmp_path / "archive" / "other.db")
    now = int(time.time())
    for database in (db, archive, other_archive):
        database.save_message(make_msg(chat_id=-1001, msg_id=1, date=now))
        database.save_message(make_msg(chat_id=-1001, msg_id=2, date=1))

    await handler.on_command(FakeEvent("/purge 1"))
    assert "архив" in client.sent[-1][1].lower()
    assert archive.find_message(-1001, 1) is not None

    await handler.on_command(FakeEvent("/purge 1 confirm"))
    assert db.find_message(-1001, 1) is None
    assert archive.find_message(-1001, 1) is None
    assert archive.find_message(-1001, 2) is not None
    assert other_archive.find_message(-1001, 1) is not None
    for database in (db, archive, other_archive):
        database.close()


async def test_bot_dialog_clear_deletes_incoming_reports_only(tmp_path):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    handler, client, db, _calls = make_handler(tmp_path)
    handler.logger.report_bot = object()
    db.add_report_message(999, int(time.time()))
    db.save_message(make_msg(chat_id=-1001, msg_id=1, date=int(time.time())))
    client.delete_messages = AsyncMock()
    now = datetime.now(timezone.utc)

    async def iter_messages(target, *, from_user):
        assert target == from_user == 777
        yield types.SimpleNamespace(id=100, sender_id=777, out=False, date=now)
        yield types.SimpleNamespace(id=101, sender_id=10, out=True, date=now)

    client.iter_messages = iter_messages
    event = FakeEvent("/clear")
    event.message.id = 102
    await handler.on_command(event)

    client.delete_messages.assert_awaited_once_with(777, [102, 100])
    assert db.report_message_ids() == [999]
    assert db.find_message(-1001, 1) is not None
    db.close()


async def test_reports_use_bot_transport_without_sending_to_saved_messages(tmp_path):
    from unittest.mock import AsyncMock

    handler, client, db, _calls = make_handler(tmp_path)
    send = AsyncMock(return_value=types.SimpleNamespace(id=50))
    handler.logger.report_bot = types.SimpleNamespace(send_message=send)
    assert await handler.logger.send_report("Отчёт")
    send.assert_awaited_once_with("Отчёт", parse_mode="html", link_preview=False)
    assert client.sent == []
    assert db.report_message_ids() == []
    db.close()


async def test_help_mentions_sender_filter_for_watch_and_unwatch(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent("/help"))
    text = client.sent[-1][1]
    assert "[@sender|id|self]" in text
    db.close()


async def test_watch_with_sender_adds_chat_sender_and_backfills(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user": user_entity(42, "Alice", "user"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user"))
    assert [r[0] for r in db.list_watch()] == [-1001]
    assert -1001 in handler.logger.watch_ids
    senders = db.list_watch_senders(-1001)
    assert len(senders) == 1
    assert senders[0][1] == 42
    assert senders[0][2] == "Alice"
    assert handler.logger.watch_senders == {-1001: {42}}
    assert calls == [-1001]
    assert "Group" in client.sent[-1][1]
    assert "Alice" in client.sent[-1][1]
    assert "42" in client.sent[-1][1]
    db.close()


async def test_watch_with_self_uses_chat_id_without_second_get_entity(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path,
        entities={"@group": chat_entity(1001, "Channel")},
    )
    await handler.on_command(FakeEvent("/watch @group self"))
    assert client.get_entity_calls == ["@group"]
    senders = db.list_watch_senders(-1001)
    assert len(senders) == 1
    assert senders[0][1] == -1001
    assert senders[0][2] == "Channel"
    assert handler.logger.watch_senders == {-1001: {-1001}}
    assert calls == [-1001]
    db.close()


async def test_watch_second_sender_does_not_re_backfill(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user1": user_entity(42, "Alice"),
            "@user2": user_entity(43, "Bob"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user1"))
    await handler.on_command(FakeEvent("/watch @group @user2"))
    assert calls == [-1001]
    assert handler.logger.watch_senders == {-1001: {42, 43}}
    assert [s[1] for s in db.list_watch_senders(-1001)] == [42, 43]
    assert "подтянуто" not in client.sent[-1][1]
    db.close()


async def test_watch_sender_id_falls_back_to_cached_messages(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path,
        entities={"@group": chat_entity(1001, "Group")},
    )
    db.save_message(
        make_msg(chat_id=-1001, msg_id=1, date=100, sender_id=12345, sender_name="Cached User")
    )
    await handler.on_command(FakeEvent("/watch @group 12345"))
    assert handler.logger.watch_senders == {-1001: {12345}}
    senders = db.list_watch_senders(-1001)
    assert senders[0][1] == 12345
    assert senders[0][2] == "Cached User"
    assert calls == [-1001]
    db.close()


async def test_watch_sender_id_missing_everywhere_reports_error(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path,
        entities={"@group": chat_entity(1001, "Group")},
    )
    await handler.on_command(FakeEvent("/watch @group 99999"))
    assert db.list_watch() == []
    assert db.list_watch_senders() == []
    assert -1001 not in handler.logger.watch_ids
    assert calls == []
    assert "⚠️" in client.sent[-1][1]
    db.close()


async def test_watch_one_arg_clears_existing_sender_filter(tmp_path):
    handler, client, db, calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user": user_entity(42, "Alice"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user"))
    assert handler.logger.watch_senders == {-1001: {42}}

    await handler.on_command(FakeEvent("/watch @group"))
    assert db.list_watch_senders(-1001) == []
    assert -1001 not in handler.logger.watch_senders
    assert -1001 in handler.logger.watch_ids
    assert "фильтр" in client.sent[-1][1].lower()
    db.close()


async def test_unwatch_one_of_two_senders_keeps_chat(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user1": user_entity(42, "Alice"),
            "@user2": user_entity(43, "Bob"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user1"))
    await handler.on_command(FakeEvent("/watch @group @user2"))
    await handler.on_command(FakeEvent("/unwatch @group @user1"))

    assert -1001 in handler.logger.watch_ids
    assert len(db.list_watch()) == 1
    assert handler.logger.watch_senders == {-1001: {43}}
    assert [s[1] for s in db.list_watch_senders(-1001)] == [43]
    assert "Alice" in client.sent[-1][1]
    assert "1" in client.sent[-1][1]
    db.close()


async def test_unwatch_last_sender_removes_chat_and_notes_empty(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user": user_entity(42, "Alice"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user"))
    await handler.on_command(FakeEvent("/unwatch @group @user"))

    assert db.list_watch() == []
    assert db.list_watch_senders() == []
    assert -1001 not in handler.logger.watch_ids
    assert -1001 not in handler.logger.watch_senders
    assert "всеми" in client.sent[-1][1]
    db.close()


async def test_unwatch_last_self_sender_removes_chat(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path,
        entities={
            "@ch": chat_entity(1001, "Channel"),
            "@other": chat_entity(1002, "Other"),
        },
    )
    await handler.on_command(FakeEvent("/watch @other"))
    await handler.on_command(FakeEvent("/watch @ch self"))
    assert -1001 in handler.logger.watch_ids
    assert handler.logger.watch_senders == {-1001: {-1001}}

    await handler.on_command(FakeEvent("/unwatch @ch self"))

    assert [r[0] for r in db.list_watch()] == [-1002]
    assert -1001 not in handler.logger.watch_ids
    assert -1001 not in handler.logger.watch_senders
    assert "всеми" not in client.sent[-1][1]
    db.close()


async def test_unwatch_sender_not_in_filter_warns_and_keeps_chat(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user": user_entity(42, "Alice"),
            "@other": user_entity(99, "Stranger"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user"))
    await handler.on_command(FakeEvent("/unwatch @group @other"))

    assert -1001 in handler.logger.watch_ids
    assert handler.logger.watch_senders == {-1001: {42}}
    assert "⚠️" in client.sent[-1][1]
    assert "не был в фильтре" in client.sent[-1][1]
    db.close()


async def test_unwatch_sender_id_falls_back_to_existing_watch_senders(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path,
        entities={"@group": chat_entity(1001, "Group")},
        watch={-1001},
    )
    db.add_watch(-1001, "Group", 1000)
    db.add_watch_sender(-1001, 12345, "Ghost User", 1000)
    handler.logger.watch_senders[-1001] = {12345}

    await handler.on_command(FakeEvent("/unwatch @group 12345"))
    assert db.list_watch() == []
    assert db.list_watch_senders() == []
    assert -1001 not in handler.logger.watch_senders
    assert "Ghost User" in client.sent[-1][1]
    db.close()


async def test_unwatch_one_arg_removes_chat_and_clears_watch_senders(tmp_path):
    handler, client, db, _calls = make_handler(
        tmp_path,
        entities={
            "@group": chat_entity(1001, "Group"),
            "@user": user_entity(42, "Alice"),
        },
    )
    await handler.on_command(FakeEvent("/watch @group @user"))
    assert handler.logger.watch_senders == {-1001: {42}}
    await handler.on_command(FakeEvent("/unwatch @group"))

    assert db.list_watch() == []
    assert db.list_watch_senders() == []
    assert -1001 not in handler.logger.watch_ids
    assert -1001 not in handler.logger.watch_senders
    db.close()


@pytest.mark.parametrize("cmd", ["/watch @a @b @c", "/unwatch @a @b @c"])
async def test_too_many_args_reports_format_error(tmp_path, cmd):
    handler, client, db, calls = make_handler(tmp_path)
    await handler.on_command(FakeEvent(cmd))
    assert "⚠️" in client.sent[-1][1]
    assert "формат" in client.sent[-1][1]
    assert calls == []
    db.close()


async def test_list_shows_sender_filter_only_for_filtered_chats(tmp_path):
    handler, client, db, _calls = make_handler(tmp_path)
    db.add_watch(-1001, "Filtered <Chat>", 1000)
    db.add_watch(-1002, "Plain Chat", 1001)
    db.add_watch_sender(-1001, 42, "Alice <A>", 1000)
    db.add_watch_sender(-1001, 43, None, 1001)

    await handler.on_command(FakeEvent("/list"))
    lines = client.sent[-1][1].splitlines()
    filtered_line = next(line for line in lines if "-1001" in line)
    plain_line = next(line for line in lines if "-1002" in line)

    assert " [только: Alice &lt;A&gt; (<code>42</code>), 43 (<code>43</code>)]" in filtered_line
    assert "[только:" not in plain_line
    assert plain_line == "— Plain Chat (<code>-1002</code>)"
    db.close()
