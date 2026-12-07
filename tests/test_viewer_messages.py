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
