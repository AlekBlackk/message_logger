from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.storage import SCHEMA
from app.viewer import SelectionChanged, _delete_messages, _delete_scope, _scope


@pytest.fixture
def journal(tmp_path: Path) -> Path:
    path = tmp_path / "journal.db"
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT INTO messages(chat_id,msg_id,deleted,date) VALUES (?,?,?,100)",
            [(1, 1, 1), (2, 1, 0), (1, 2, 1), (2, 2, 0)],
        )
        conn.executemany("INSERT INTO edits(chat_id,msg_id) VALUES (?,?)", [(2, 1), (1, 2), (1, 2)])
    return path


def payload(**changes: object) -> dict:
    return {"filters": {"db": "journal", "kind": "all", "chat": "", "sender": "", "media": "", "q": ""},
            "mode": "matching", **changes}


def perform(path: Path, request: dict, fingerprint: str | None = None) -> dict:
    _, query, keys = _delete_scope(request)
    mode = "ro" if fingerprint is None else "rw"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)) as conn:
        return _delete_messages(conn, query, keys, fingerprint)


@pytest.mark.parametrize(("kind", "total"), [("all", 3), ("deleted", 2), ("edited", 2)])
def test_event_tabs_count_each_message_once(journal: Path, kind: str, total: int) -> None:
    where, params = _scope({"kind": [kind]}, with_filters=False)
    with closing(sqlite3.connect(journal)) as conn:
        assert conn.execute(f"SELECT COUNT(*) FROM messages m WHERE {where}", params).fetchone()[0] == total


def test_selected_deletion_uses_chat_and_message_key(journal: Path) -> None:
    request = payload(mode="selected", keys=[[2, 1], [1, 2], [1, 2], [2, 2]])
    preview = perform(journal, request)
    assert preview["count"] == 2
    perform(journal, request, preview["fingerprint"])
    with closing(sqlite3.connect(journal)) as conn:
        assert sorted(conn.execute("SELECT chat_id,msg_id FROM messages")) == [(1, 1), (2, 2)]
        assert not conn.execute("SELECT 1 FROM edits").fetchone()


def test_bulk_deletes_all_pages_only_in_filtered_chat(journal: Path) -> None:
    with closing(sqlite3.connect(journal)) as conn, conn:
        conn.executemany("INSERT INTO messages(chat_id,msg_id,deleted,date) VALUES (1,?,1,100)",
                         [(n,) for n in range(3, 104)])
    request = payload()
    request["filters"]["chat"] = "1"
    preview = perform(journal, request)
    assert preview["count"] == 103
    perform(journal, request, preview["fingerprint"])
    with closing(sqlite3.connect(journal)) as conn:
        assert sorted(conn.execute("SELECT chat_id,msg_id FROM messages")) == [(2, 1), (2, 2)]
        assert list(conn.execute("SELECT chat_id,msg_id FROM edits")) == [(2, 1)]


def test_replaced_match_requires_new_confirmation(journal: Path) -> None:
    request = payload()
    preview = perform(journal, request)
    with closing(sqlite3.connect(journal)) as conn, conn:
        conn.execute("UPDATE messages SET deleted=0 WHERE chat_id=1 AND msg_id=1")
        conn.execute("UPDATE messages SET deleted=1 WHERE chat_id=2 AND msg_id=2")
    with pytest.raises(SelectionChanged):
        perform(journal, request, preview["fingerprint"])
    assert perform(journal, request)["count"] == 3


@pytest.mark.parametrize("changes", [
    {"mode": "selected", "keys": []}, {"mode": "matching", "keys": []},
    {"mode": "selected", "keys": [[True, 1]]}, {"mode": "other"},
    {"filters": {"kind": "all", "db": "journal"}},
    {"filters": {"db": "journal", "kind": "deleted", "chat": "", "sender": "", "media": "", "q": "", "owner": "yes"}},
])
def test_invalid_delete_never_defaults_to_bulk(changes: dict) -> None:
    with pytest.raises(ValueError):
        _delete_scope(payload(**changes))


def test_delete_scope_accepts_owner_filter() -> None:
    db, query, keys = _delete_scope(
        payload(filters={"db": "journal", "kind": "deleted", "chat": "", "sender": "", "media": "", "q": "", "owner": "1"})
    )
    assert db == "journal"
    assert query["owner"] == ["1"]
    assert keys is None
