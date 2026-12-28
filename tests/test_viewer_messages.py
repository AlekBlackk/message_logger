from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from app.storage import SCHEMA
from app.viewer import ViewerHandler


@pytest.mark.parametrize(("offset", "query_count"), [(0, 3), (50, 2), (100, 1)])
def test_page_loads_only_its_messages_and_batches_edits(
    tmp_path: Path, offset: int, query_count: int
) -> None:
    path = tmp_path / "journal.db"
    keys = [(1 + i % 2, i // 2) for i in range(52)]
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT INTO messages(chat_id, msg_id, date, deleted) VALUES (?, ?, ?, 1)",
            [(chat, msg, 100 - i) for i, (chat, msg) in enumerate(keys)],
        )
        db.executemany(
            "INSERT INTO edits(chat_id, msg_id, old_text, new_text, date) VALUES (?, ?, ?, ?, ?)",
            [(chat, msg, None, f"{chat}-{msg}-{n}", date)
             for chat, msg in keys if msg % 2 for n, date in [(0, 4), (1, 3), (2, 4)]],
        )
    handler = object.__new__(ViewerHandler)
    handler.databases = {"journal": path}
    db = handler._connect("journal")
    statements: list[str] = []
    db.set_trace_callback(statements.append)
    handler._connect = Mock(return_value=db)
    handler._json = Mock()
    handler._messages({"db": ["journal"], "offset": [str(offset)]})
    page = handler._json.call_args.args[0]
    assert page.get("total") == (52 if offset == 0 else None)
    assert page["has_more"] == (offset == 0)
    assert [(item["chat_id"], item["msg_id"]) for item in page["items"]] == keys[offset:offset + 50]
    for item in page["items"]:
        chat, msg = item["chat_id"], item["msg_id"]
        assert item["edits"] == [
            {"old_text": None, "new_text": f"{chat}-{msg}-{n}", "date": date}
            for n, date in [(1, 3), (0, 4), (2, 4)] if msg % 2
        ]
    assert len(statements) == query_count


def test_messages_returns_deleted_at_and_handles_legacy_schema(tmp_path: Path) -> None:
    path = tmp_path / "journal.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO messages(chat_id, msg_id, date, deleted, deleted_at) "
            "VALUES (1, 10, 1700000000, 1, 1700000500)"
        )
    handler = object.__new__(ViewerHandler)
    handler.databases = {"journal": path}
    handler._json = Mock()
    handler._messages({"db": ["journal"], "kind": ["deleted"]})
    item = handler._json.call_args.args[0]["items"][0]
    assert item["deleted"] is True
    assert item["deleted_at"] == 1700000500

    legacy = tmp_path / "legacy.db"
    with closing(sqlite3.connect(legacy)) as db, db:
        db.execute(
            "CREATE TABLE messages ("
            "chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, "
            "chat_title TEXT, sender_id INTEGER, sender_name TEXT, "
            "text TEXT, media_path TEXT, media_type TEXT, "
            "date INTEGER NOT NULL, deleted INTEGER NOT NULL DEFAULT 0, "
            "PRIMARY KEY (chat_id, msg_id))"
        )
        db.execute(
            "CREATE TABLE edits (chat_id INTEGER, msg_id INTEGER, old_text TEXT, new_text TEXT, date INTEGER)"
        )
        db.execute(
            "INSERT INTO messages(chat_id, msg_id, date, deleted) VALUES (1, 11, 1700000000, 1)"
        )
    handler.databases = {"legacy": legacy}
    handler._json = Mock()
    handler._messages({"db": ["legacy"], "kind": ["deleted"]})
    legacy_item = handler._json.call_args.args[0]["items"][0]
    assert legacy_item["deleted"] is True
    assert legacy_item["deleted_at"] is None


def test_deleted_tab_sorts_and_filters_by_deleted_at(tmp_path: Path) -> None:
    path = tmp_path / "journal.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT INTO messages(chat_id, msg_id, chat_title, date, deleted, deleted_at) "
            "VALUES (?, ?, 'Chat', ?, 1, ?)",
            [
                (1, 1, 100, 500),   # sent earliest, deleted latest
                (1, 2, 300, 305),   # sent middle, deleted earliest
                (1, 3, 400, None),  # legacy row without deleted_at -> falls back to date=400
            ],
        )
    handler = object.__new__(ViewerHandler)
    handler.databases = {"journal": path}
    handler._json = Mock()

    handler._messages({"db": ["journal"], "kind": ["deleted"]})
    items = handler._json.call_args.args[0]["items"]
    assert [item["msg_id"] for item in items] == [1, 3, 2]

    # Date range on deleted tab uses deletion time: msg 1 (sent 100, deleted 500) matches [400, 600).
    handler._json.reset_mock()
    handler._messages({"db": ["journal"], "kind": ["deleted"], "from": ["400"], "to": ["600"]})
    ranged = handler._json.call_args.args[0]["items"]
    assert [item["msg_id"] for item in ranged] == [1, 3]

    handler._json.reset_mock()
    handler._facets({"db": ["journal"], "kind": ["deleted"], "from": ["400"], "to": ["600"]})
    facets = handler._json.call_args.args[0]
    assert facets["chats"][0]["count"] == 2

    # "all" tab also sorts by latest event time (deletion or edit), so newly deleted old messages stay on top.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO messages(chat_id, msg_id, chat_title, date, deleted, deleted_at) "
            "VALUES (1, 4, 'Chat', 50, 0, NULL)"
        )
        db.execute(
            "INSERT INTO edits(chat_id, msg_id, old_text, new_text, date) "
            "VALUES (1, 4, 'a', 'b', 450)"
        )
    handler._json.reset_mock()
    handler._messages({"db": ["journal"], "kind": ["all"]})
    all_items = handler._json.call_args.args[0]["items"]
    assert [item["msg_id"] for item in all_items] == [1, 4, 3, 2]

    handler._json.reset_mock()
    handler._messages({"db": ["journal"], "kind": ["edited"]})
    edited_items = handler._json.call_args.args[0]["items"]
    assert [item["msg_id"] for item in edited_items] == [4]


def test_messages_exposes_is_owner_and_filters_by_owner(tmp_path: Path) -> None:
    path = tmp_path / "journal.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.executemany(
            "INSERT INTO messages(chat_id, msg_id, is_channel, chat_title, sender_id, sender_name, date, deleted, deleted_at, sender_is_owner) "
            "VALUES (?, ?, ?, 'помойка', ?, ?, ?, 1, ?, ?)",
            [
                (-1001, 1, 1, -1009, "почему лоли плачет", 100, 500, 1),  # linked channel owner
                (-1001, 2, 1, None, None, 200, 400, 0),                   # anon supergroup admin
                (-1001, 3, 1, 42, "Alice", 300, 300, 0),                  # regular member
                (-1001, 4, 1, -1008, "чужой канал", 350, 350, 0),         # foreign channel
            ],
        )
    handler = object.__new__(ViewerHandler)
    handler.databases = {"journal": path}
    handler._json = Mock()

    handler._messages({"db": ["journal"], "kind": ["deleted"]})
    all_items = handler._json.call_args.args[0]["items"]
    by_id = {item["msg_id"]: item for item in all_items}
    assert by_id[1]["is_owner"] is True
    assert by_id[2]["is_owner"] is True
    assert by_id[3]["is_owner"] is False
    assert by_id[4]["is_owner"] is False

    handler._json.reset_mock()
    handler._messages({"db": ["journal"], "kind": ["deleted"], "owner": ["1"]})
    owner_items = handler._json.call_args.args[0]["items"]
    assert [item["msg_id"] for item in owner_items] == [1, 2]
    assert handler._json.call_args.args[0]["total"] == 2
