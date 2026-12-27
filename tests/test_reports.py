from app.reports import (
    MAX_TEXT_LEN,
    format_deleted,
    format_edited,
    format_membership,
    format_reply_media_caption,
    format_stats,
    truncate,
)
from app.storage import StoredMessage


def make_msg(**kw):
    base = dict(
        chat_id=-1001,
        msg_id=10,
        is_channel=True,
        chat_title="My Chat",
        sender_id=42,
        sender_name="Alice",
        text="hello",
        media_path=None,
        media_type=None,
        date=1700000000,
        deleted=False,
    )
    base.update(kw)
    return StoredMessage(**base)


def test_truncate_short_text_unchanged():
    assert truncate("hi") == "hi"


def test_truncate_none_is_empty():
    assert truncate(None) == ""


def test_truncate_long_text():
    out = truncate("x" * (MAX_TEXT_LEN + 100))
    assert len(out) <= MAX_TEXT_LEN + 1
    assert out.endswith("…")


def test_format_deleted_contains_fields():
    out = format_deleted(make_msg())
    assert "My Chat" in out
    assert "Alice" in out
    assert "42" in out
    assert "hello" in out
    assert "10" in out


def test_format_deleted_escapes_html():
    out = format_deleted(make_msg(text="<b>bold</b> & stuff"))
    assert "&lt;b&gt;bold&lt;/b&gt; &amp; stuff" in out
    assert "<b>bold</b>" not in out


def test_format_deleted_escapes_names():
    out = format_deleted(make_msg(sender_name="<script>", chat_title="a&b"))
    assert "<script>" not in out
    assert "&lt;script&gt;" in out
    assert "a&amp;b" in out


def test_format_deleted_empty_text_has_placeholder():
    out = format_deleted(make_msg(text=None, media_type="photo"))
    assert "photo" in out


def test_format_deleted_truncates():
    out = format_deleted(make_msg(text="y" * (MAX_TEXT_LEN + 500)))
    assert len(out) < MAX_TEXT_LEN + 800


def test_format_edited_shows_both_versions():
    out = format_edited(make_msg(), "before", "after")
    assert "before" in out
    assert "after" in out
    assert "My Chat" in out


def test_format_edited_escapes_html():
    out = format_edited(make_msg(), "<i>a</i>", "<i>b</i>")
    assert "<i>a</i>" not in out
    assert "&lt;i&gt;a&lt;/i&gt;" in out


def make_membership(**kw):
    base = dict(
        joined=True,
        chat_title="My Chat",
        chat_id=-1001,
        chat_username=None,
        user_name="Bob",
        user_id=99,
        user_username="bobby",
    )
    base.update(kw)
    return format_membership(**base)


def test_format_membership_joined_contains_fields():
    out = make_membership()
    assert "Вступление" in out
    assert "My Chat" in out
    assert "Bob" in out
    assert "99" in out


def test_format_membership_left():
    out = make_membership(joined=False)
    assert "Выход" in out


def test_format_membership_with_actor():
    out = make_membership(actor_name="Carl", actor_id=7, actor_username="carl")
    assert "Carl" in out
    assert "Добавил" in out


def test_format_membership_left_with_actor_says_kicked():
    out = make_membership(joined=False, actor_name="Dana", actor_id=8)
    assert "Удалил" in out


def test_format_membership_without_actor_omits_line():
    out = make_membership()
    assert "Добавил" not in out
    assert "Удалил" not in out


def test_format_deleted_includes_reply_preview():
    out = format_deleted(make_msg(), reply_preview="Bob: original text")
    assert "<b>В ответ на:</b>\n<blockquote>Bob: original text</blockquote>" in out


def test_format_deleted_omits_reply_line_when_none():
    out = format_deleted(make_msg())
    assert "В ответ на" not in out


def test_format_deleted_escapes_reply_preview():
    out = format_deleted(make_msg(), reply_preview="<script>x</script>")
    assert "<script>x</script>" not in out
    assert "&lt;script&gt;" in out


def test_format_edited_includes_reply_preview():
    out = format_edited(make_msg(), "before", "after", reply_preview="Bob: original")
    assert "<b>В ответ на:</b>\n<blockquote>Bob: original</blockquote>" in out


def test_format_stats_contains_counts():
    out = format_stats(
        total_messages=10,
        deleted_messages=2,
        total_edits=3,
        distinct_chats=4,
        watched_chats=1,
        oldest_date=1700000000,
        newest_date=1700003600,
        db_size_bytes=2048,
        media_file_count=5,
        media_dir_bytes=1024 * 1024,
        top_chats=[("Chat A", 7), ("Chat B", 3)],
    )
    assert "10" in out
    assert "Chat A" in out
    assert "7" in out
    assert "2.0 КБ" in out
    assert "1.0 МБ" in out


def test_format_stats_omits_date_range_when_empty():
    out = format_stats(
        total_messages=0,
        deleted_messages=0,
        total_edits=0,
        distinct_chats=0,
        watched_chats=0,
        oldest_date=None,
        newest_date=None,
        db_size_bytes=0,
        media_file_count=0,
        media_dir_bytes=0,
        top_chats=[],
    )
    assert "Диапазон дат" not in out


def test_format_stats_escapes_chat_labels():
    out = format_stats(
        total_messages=1,
        deleted_messages=0,
        total_edits=0,
        distinct_chats=1,
        watched_chats=0,
        oldest_date=None,
        newest_date=None,
        db_size_bytes=0,
        media_file_count=0,
        media_dir_bytes=0,
        top_chats=[("<script>", 1)],
    )
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_format_membership_escapes_html():
    out = make_membership(user_name="<script>", chat_title="a&b")
    assert "<script>" not in out
    assert "&lt;script&gt;" in out
    assert "a&amp;b" in out


def test_format_reply_media_caption():
    assert format_reply_media_caption("фото", "Alice") == "↩️ В ответ на фото от Alice"
    assert format_reply_media_caption("видео", "Bob") == "↩️ В ответ на видео от Bob"
    assert format_reply_media_caption("гиф", "Charlie") == "↩️ В ответ на гиф от Charlie"
    assert format_reply_media_caption("animation", "Charlie") == "↩️ В ответ на гиф от Charlie"
    assert format_reply_media_caption("голос", "David") == "↩️ В ответ на голос от David"
    assert format_reply_media_caption("голосовое", "Eve") == "↩️ В ответ на голос от Eve"
    assert format_reply_media_caption("файл", "Frank") == "↩️ В ответ на файл от Frank"
    assert format_reply_media_caption("документ", "Frank") == "↩️ В ответ на файл от Frank"
    assert format_reply_media_caption("video_note", "Grace") is None
    assert format_reply_media_caption("  video_note  ", "Grace") is None
    assert format_reply_media_caption("видеосообщение", "Grace") is None
    assert format_reply_media_caption("кружочек", "Grace") is None
    assert format_reply_media_caption("sticker", "Heidi") is None
    assert format_reply_media_caption("стикер", "Heidi") is None
    assert format_reply_media_caption(" стикер \n", "Heidi") is None
    assert format_reply_media_caption(None, "Ivan") == "↩️ В ответ на медиа от Ivan"
    assert format_reply_media_caption("фото", None) == "↩️ В ответ на фото от ?"
    assert format_reply_media_caption("фото", "   ") == "↩️ В ответ на фото от ?"
    assert (
        format_reply_media_caption("фото", "<b>Alice</b>")
        == "↩️ В ответ на фото от &lt;b&gt;Alice&lt;/b&gt;"
    )


def test_format_deleted_negative_sender_id_without_username_has_no_user_link():
    out = format_deleted(
        make_msg(sender_id=-1001234567890, sender_name="My Channel"),
        sender_username=None,
    )
    assert "tg://user?id=" not in out
    assert "<b>Автор:</b> My Channel (<code>-1001234567890</code>)" in out


def test_format_deleted_negative_sender_id_with_username_uses_tme_link():
    out = format_deleted(
        make_msg(sender_id=-1001234567890, sender_name="My Channel"),
        sender_username="mychannel",
    )
    assert 'href="https://t.me/mychannel"' in out
    assert "tg://user?id=" not in out


def test_format_deleted_positive_sender_id_without_username_uses_tg_user_link():
    out = format_deleted(
        make_msg(sender_id=42, sender_name="Alice"),
        sender_username=None,
    )
    assert 'href="tg://user?id=42"' in out


def test_format_deleted_channel_owner_badge():
    out = format_deleted(
        make_msg(sender_id=-1001156119007, sender_name="почему лоли плачет"),
        is_channel_owner=True,
    )
    assert "<b>Автор:</b> 👑 почему лоли плачет (<code>-1001156119007</code>)" in out


def test_format_deleted_channel_owner_badge_with_username_outside_link():
    out = format_deleted(
        make_msg(sender_id=-1001156119007, sender_name="My Channel"),
        sender_username="mychannel",
        is_channel_owner=True,
    )
    assert (
        '<b>Автор:</b> 👑 <a href="https://t.me/mychannel">My Channel</a> '
        "(<code>-1001156119007</code>)"
    ) in out


def test_format_edited_channel_owner_badge():
    out = format_edited(
        make_msg(sender_id=-1001156119007, sender_name="My Channel"),
        "old",
        "new",
        is_channel_owner=True,
    )
    assert "<b>Автор:</b> 👑 My Channel (<code>-1001156119007</code>)" in out


def test_format_deleted_and_edited_no_owner_badge_by_default():
    assert "👑" not in format_deleted(make_msg())
    assert "👑" not in format_edited(make_msg(), "old", "new")


def test_format_deleted_bot_badge_from_flag_or_stored_field():
    out = format_deleted(
        make_msg(sender_id=8339847515, sender_name="♡"),
        is_bot=True,
    )
    assert (
        '<b>Автор:</b> 🤖 <a href="tg://user?id=8339847515">♡</a> '
        "(<code>8339847515</code>)"
    ) in out

    out_stored = format_deleted(
        make_msg(sender_id=8339847515, sender_name="♡", sender_is_bot=True),
        sender_username="my_bot",
    )
    assert (
        '<b>Автор:</b> 🤖 <a href="https://t.me/my_bot">♡</a> '
        "(<code>8339847515</code>)"
    ) in out_stored


def test_format_edited_bot_badge():
    out = format_edited(
        make_msg(sender_id=8339847515, sender_name="♡"),
        "old",
        "new",
        is_bot=True,
    )
    assert (
        '<b>Автор:</b> 🤖 <a href="tg://user?id=8339847515">♡</a> '
        "(<code>8339847515</code>)"
    ) in out


def test_format_deleted_and_edited_no_bot_badge_by_default():
    assert "🤖" not in format_deleted(make_msg())
    assert "🤖" not in format_edited(make_msg(), "old", "new")


def test_format_deleted_owner_badge_takes_precedence_over_bot():
    out = format_deleted(
        make_msg(sender_id=-1001156119007, sender_name="Channel", sender_is_bot=True),
        is_channel_owner=True,
        is_bot=True,
    )
    assert "<b>Автор:</b> 👑 Channel" in out
    assert "🤖" not in out


def test_format_message_link_public_supergroup():
    out = format_edited(
        make_msg(chat_id=-1003448417792, msg_id=448210),
        "old",
        "new",
        username="chatDano4ki",
    )
    assert (
        '<b>ID сообщения:</b> <code>448210</code> '
        '(<a href="https://t.me/chatDano4ki/448210">перейти</a>)'
    ) in out


def test_format_message_link_private_supergroup():
    out = format_deleted(
        make_msg(chat_id=-1003448417792, msg_id=448214),
        username=None,
    )
    assert (
        '<b>ID сообщения:</b> <code>448214</code> '
        '(<a href="https://t.me/c/3448417792/448214">перейти</a>)'
    ) in out


def test_format_message_link_omitted_for_dm_and_basic_group():
    dm_out = format_edited(
        make_msg(chat_id=8669682589, msg_id=123, is_channel=False),
        "old",
        "new",
        username="alice",
    )
    assert "<b>ID сообщения:</b> <code>123</code>\n" in dm_out
    assert "перейти" not in dm_out

    group_out = format_deleted(
        make_msg(chat_id=-1001, msg_id=55, is_channel=False),
        username=None,
    )
    assert "<b>ID сообщения:</b> <code>55</code>\n" in group_out
    assert "перейти" not in group_out


def test_format_deleted_with_reply_context_renders_multiple_messages():
    ctx = [
        make_msg(msg_id=1, sender_name="enssype", text="<b>first</b>", date=1700000000),
        make_msg(msg_id=2, sender_name="enssype", text=None, media_type="фото", date=1700000060),
        make_msg(msg_id=3, sender_name="enssype", text="third", date=1700000120),
    ]
    out = format_deleted(
        make_msg(msg_id=4, text="/mute 30m"),
        reply_preview="enssype: third",
        reply_context=ctx,
    )
    assert "<b>Последние сообщения enssype:</b>" in out
    assert "В ответ на:" not in out
    assert "&lt;b&gt;first&lt;/b&gt;" in out
    assert "[фото]" in out
    assert "third" in out


def test_format_deleted_with_single_reply_context_falls_back_to_reply_preview():
    ctx = [make_msg(msg_id=1, sender_name="enssype", text="only one")]
    out = format_deleted(
        make_msg(msg_id=2, text="/mute 30m"),
        reply_preview="enssype: only one",
        reply_context=ctx,
    )
    assert "<b>В ответ на:</b>\n<blockquote>enssype: only one</blockquote>" in out
    assert "Последние сообщения" not in out



