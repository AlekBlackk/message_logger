import pytest

from app.storage import StoredMessage
from tests.test_handlers_new import fake_event, make_logger

pytestmark = pytest.mark.asyncio


def seed(
    db,
    text="old",
    chat_id=-1001,
    msg_id=5,
    is_channel=True,
    reply_to_msg_id=None,
    sender_id=42,
    sender_name="Alice",
):
    db.save_message(
        StoredMessage(
            chat_id=chat_id,
            msg_id=msg_id,
            is_channel=is_channel,
            chat_title="My Chat",
            sender_id=sender_id,
            sender_name=sender_name,
            text=text,
            media_path=None,
            media_type=None,
            date=1700000000,
            deleted=False,
            reply_to_msg_id=reply_to_msg_id,
        )
    )


async def test_edit_records_history(tmp_path):
    logger, _client, db = make_logger(tmp_path)
    seed(db, text="old")
    await logger.on_message_edited(fake_event(text="new"))
    assert db.get_edits(-1001, 5) == [("old", "new", 1700000000)]
    db.close()


async def test_edit_updates_stored_text(tmp_path):
    logger, _client, db = make_logger(tmp_path)
    seed(db, text="old")
    await logger.on_message_edited(fake_event(text="new"))
    assert db.find_message(-1001, 5).text == "new"
    db.close()


async def test_edit_sends_report(tmp_path):
    logger, client, db = make_logger(tmp_path)
    seed(db, text="old")
    await logger.on_message_edited(fake_event(text="new"))
    assert len(client.sent) == 1
    body = client.sent[0][1]
    assert "old" in body
    assert "new" in body
    db.close()


async def test_edit_report_suppressed_when_disabled(tmp_path):
    logger, client, db = make_logger(tmp_path, log_edits=False)
    seed(db, text="old")
    await logger.on_message_edited(fake_event(text="new"))
    assert client.sent == []
    assert db.get_edits(-1001, 5) != []
    db.close()


async def test_edit_of_unknown_message_stores_it(tmp_path):
    """First sighting of a message is an edit only if we were offline — cache it."""
    logger, client, db = make_logger(tmp_path)
    await logger.on_message_edited(fake_event(text="new"))
    assert db.find_message(-1001, 5) is not None
    assert client.sent == []
    db.close()


async def test_edit_in_ignored_chat_does_nothing(tmp_path):
    logger, client, db = make_logger(tmp_path, ignore={777, -1001})
    seed(db, text="old")
    await logger.on_message_edited(fake_event(text="new"))
    assert client.sent == []
    assert db.get_edits(-1001, 5) == []
    db.close()


async def test_edit_with_identical_text_is_ignored(tmp_path):
    """Telegram fires MessageEdited for reactions and link-preview loads too."""
    logger, client, db = make_logger(tmp_path)
    seed(db, text="same")
    await logger.on_message_edited(fake_event(text="same"))
    assert client.sent == []
    assert db.get_edits(-1001, 5) == []
    db.close()


async def test_edit_report_includes_reply_context(tmp_path):
    logger, client, db = make_logger(tmp_path)
    seed(db, chat_id=-1001, msg_id=1, text="original")
    seed(db, chat_id=-1001, msg_id=5, text="old", reply_to_msg_id=1)
    await logger.on_message_edited(fake_event(text="new"))
    assert "В ответ на" in client.sent[0][1]
    assert "original" in client.sent[0][1]
    db.close()


async def test_edit_records_edit_date_not_send_date(tmp_path):
    """Telegram's Message.date is the original send time and never changes on
    edit — the edit timestamp lives in the separate edit_date field."""
    logger, _client, db = make_logger(tmp_path)
    seed(db, text="old")
    await logger.on_message_edited(
        fake_event(text="new", date_ts=1700000000, edit_date_ts=1700005000)
    )
    edits = db.get_edits(-1001, 5)
    assert edits == [("old", "new", 1700005000)]
    db.close()


async def test_replayed_edit_after_cache_replay_is_not_reported_twice(tmp_path):
    logger, client, db = make_logger(tmp_path)
    seed(db)
    event = fake_event(text="new")
    await logger.on_message_edited(event)
    db.update_text(-1001, 5, "old")
    await logger.on_message_edited(event)
    assert len(client.sent) == 1
    assert db.get_edits(-1001, 5) == [("old", "new", 1700000000)]
    assert db.find_message(-1001, 5).text == "new"
    db.close()


async def test_edit_from_tracked_sender_and_anon_admin_is_reported(tmp_path):
    from telethon.tl.types import Channel

    anon_chat_id = -1000000000001
    logger, client, db = make_logger(
        tmp_path,
        watch_senders={-1001: {42}, anon_chat_id: {anon_chat_id}},
    )
    seed(db, chat_id=-1001, msg_id=5, sender_id=42, text="old user")
    await logger.on_message_edited(
        fake_event(chat_id=-1001, msg_id=5, sender_id=42, text="new user")
    )
    assert db.get_edits(-1001, 5) == [("old user", "new user", 1700000000)]
    assert len(client.sent) == 1
    assert "new user" in client.sent[0][1]

    seed(db, chat_id=anon_chat_id, msg_id=6, sender_id=anon_chat_id, text="old anon")
    anon_event = fake_event(chat_id=anon_chat_id, msg_id=6, sender_id=anon_chat_id, text="new anon")
    anon_event.sender = Channel(id=1, title="My Chat", photo=None, date=None)
    await logger.on_message_edited(anon_event)
    assert db.get_edits(anon_chat_id, 6) == [("old anon", "new anon", 1700000000)]
    assert len(client.sent) == 2
    assert "new anon" in client.sent[1][1]
    db.close()


async def test_edit_from_untracked_sender_updates_cache_without_report_or_history(tmp_path):
    logger, client, db = make_logger(tmp_path, watch_senders={-1001: {100}})
    seed(db, chat_id=-1001, msg_id=5, sender_id=42, text="old")
    await logger.on_message_edited(
        fake_event(chat_id=-1001, msg_id=5, sender_id=42, text="new")
    )
    assert db.find_message(-1001, 5).text == "new"
    assert db.get_edits(-1001, 5) == []
    assert client.sent == []
    db.close()


async def test_edit_from_linked_channel_has_owner_badge(tmp_path):
    logger, client, db = make_logger(tmp_path)
    chat_id = -1001182415833
    linked_peer_id = -1001156119007
    client.linked_chats[chat_id] = 1156119007

    seed(db, chat_id=chat_id, msg_id=5, sender_id=linked_peer_id, text="old post")
    await logger.on_message_edited(
        fake_event(chat_id=chat_id, msg_id=5, sender_id=linked_peer_id, text="new post")
    )
    assert len(client.sent) == 1
    assert "<b>Автор:</b> 👑 " in client.sent[0][1]
    assert "Alice" in client.sent[0][1]
    db.close()


async def test_edit_from_same_channel_has_owner_badge(tmp_path):
    logger, client, db = make_logger(tmp_path)
    chat_id = -1001182415833

    seed(db, chat_id=chat_id, msg_id=5, sender_id=chat_id, text="old anon")
    await logger.on_message_edited(
        fake_event(chat_id=chat_id, msg_id=5, sender_id=chat_id, text="new anon")
    )
    assert len(client.sent) == 1
    assert "<b>Автор:</b> 👑 " in client.sent[0][1]
    assert "Alice" in client.sent[0][1]
    assert client.full_channel_calls == []
    db.close()


async def test_edit_from_anonymous_supergroup_admin_has_owner_badge(tmp_path):
    logger, client, db = make_logger(tmp_path)
    chat_id = -1003448417792

    seed(db, chat_id=chat_id, msg_id=5, sender_id=None, sender_name=None, text="old anon")
    await logger.on_message_edited(
        fake_event(chat_id=chat_id, msg_id=5, sender_id=None, text="new anon")
    )
    assert len(client.sent) == 1
    assert "<b>Автор:</b> 👑 неизвестен (<code>?</code>)" in client.sent[0][1]
    assert client.full_channel_calls == []
    db.close()


async def test_edit_from_bot_has_bot_badge(tmp_path):
    logger, client, db = make_logger(tmp_path)
    seed(db, chat_id=-1001, msg_id=5, sender_id=8339847515, text="old bot msg")
    await logger.on_message_edited(
        fake_event(
            chat_id=-1001,
            msg_id=5,
            sender_id=8339847515,
            text="new bot msg",
            sender_is_bot=True,
        )
    )
    assert len(client.sent) == 1
    assert "<b>Автор:</b> 🤖 " in client.sent[0][1]
    db.close()


async def test_edit_from_anonymous_admin_matches_self_sender_filter(tmp_path):
    chat_id = -1002492616054
    logger, client, db = make_logger(
        tmp_path, watch={chat_id}, watch_senders={chat_id: {chat_id}}
    )
    seed(db, chat_id=chat_id, msg_id=5, sender_id=None, sender_name=None, text="old anon")

    await logger.on_message_edited(
        fake_event(chat_id=chat_id, msg_id=5, sender_id=None, text="new anon")
    )

    assert len(client.sent) == 1
    assert "old anon" in client.sent[0][1]
    assert "new anon" in client.sent[0][1]
    assert len(db.get_edits(chat_id, 5)) == 1
    db.close()

