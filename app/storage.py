"""SQLite persistence for cached messages and their edit history."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    chat_id         INTEGER NOT NULL,
    msg_id          INTEGER NOT NULL,
    is_channel      INTEGER NOT NULL DEFAULT 0,
    chat_title      TEXT,
    sender_id       INTEGER,
    sender_name     TEXT,
    text            TEXT,
    media_path      TEXT,
    media_type      TEXT,
    date            INTEGER NOT NULL,
    deleted         INTEGER NOT NULL DEFAULT 0,
    deleted_at      INTEGER,
    media_size      INTEGER,
    reply_to_msg_id INTEGER,
    sender_username TEXT,
    sender_is_bot   INTEGER NOT NULL DEFAULT 0,
    sender_is_owner INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_msg_id ON messages(msg_id);
CREATE INDEX IF NOT EXISTS idx_date   ON messages(date);

CREATE TABLE IF NOT EXISTS edits (
    chat_id  INTEGER,
    msg_id   INTEGER,
    old_text TEXT,
    new_text TEXT,
    date     INTEGER
);
CREATE INDEX IF NOT EXISTS idx_edits_msg ON edits(chat_id, msg_id);

CREATE TABLE IF NOT EXISTS watch_chats (
    chat_id  INTEGER PRIMARY KEY,
    label    TEXT,
    added_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS watch_senders (
    chat_id   INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    label     TEXT,
    added_at  INTEGER NOT NULL,
    PRIMARY KEY (chat_id, sender_id)
);

CREATE TABLE IF NOT EXISTS report_messages (
    msg_id INTEGER PRIMARY KEY,
    date   INTEGER
);
"""

_COLUMNS = (
    "chat_id, msg_id, is_channel, chat_title, sender_id, sender_name, "
    "text, media_path, media_type, date, deleted, deleted_at, media_size, "
    "reply_to_msg_id, sender_username, sender_is_bot, sender_is_owner"
)


@dataclass
class StoredMessage:
    chat_id: int
    msg_id: int
    is_channel: bool
    chat_title: str | None
    sender_id: int | None
    sender_name: str | None
    text: str | None
    media_path: str | None
    media_type: str | None
    date: int
    deleted: bool = False
    deleted_at: int | None = None
    media_size: int | None = None
    reply_to_msg_id: int | None = None
    sender_username: str | None = None
    sender_is_bot: bool = False
    sender_is_owner: bool = False


class Storage:
    """One connection, one thread — the whole app runs in a single event loop."""

    def __init__(self, db_path: str | Path) -> None:
        path = Path(db_path)
        if path.parent and str(path.parent) not in ("", "."):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path.resolve()
        self.conn = sqlite3.connect(self.path.as_uri(), uri=True)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a database already existed on disk —
        CREATE TABLE IF NOT EXISTS in SCHEMA never touches an existing table."""
        cols = {row["name"] for row in self.conn.execute("PRAGMA table_info(messages)")}
        if "media_size" not in cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN media_size INTEGER")
        if "reply_to_msg_id" not in cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN reply_to_msg_id INTEGER")
        if "sender_username" not in cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN sender_username TEXT")
        if "deleted_at" not in cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN deleted_at INTEGER")
        if "sender_is_bot" not in cols:
            self.conn.execute(
                "ALTER TABLE messages ADD COLUMN sender_is_bot INTEGER NOT NULL DEFAULT 0"
            )
        if "sender_is_owner" not in cols:
            self.conn.execute(
                "ALTER TABLE messages ADD COLUMN sender_is_owner INTEGER NOT NULL DEFAULT 0"
            )
            self.conn.execute(
                "UPDATE messages SET sender_is_owner = 1 "
                "WHERE is_channel = 1 AND (sender_id IS NULL OR sender_id = chat_id)"
            )
        report_cols = {
            row["name"] for row in self.conn.execute("PRAGMA table_info(report_messages)")
        }
        if "date" not in report_cols:
            self.conn.execute("ALTER TABLE report_messages ADD COLUMN date INTEGER")

    # An overwrite refreshes the content columns only. deleted, media_path and
    # media_size describe what we already know and did about the message, and
    # the incoming row never carries them — a plain INSERT OR REPLACE would
    # reset the flag and drop the downloaded file reference. That matters
    # because catch_up replays NewMessage updates after a reconnect: a replay
    # of an already-reported deletion would resurrect the row and the next
    # reconcile pass would report the same deletion again.
    _UPSERT_SUFFIX = """
        ON CONFLICT(chat_id, msg_id) DO UPDATE SET
            is_channel      = excluded.is_channel,
            chat_title      = excluded.chat_title,
            sender_id       = excluded.sender_id,
            sender_name     = excluded.sender_name,
            sender_username = excluded.sender_username,
            sender_is_bot   = excluded.sender_is_bot,
            sender_is_owner = excluded.sender_is_owner,
            text            = excluded.text,
            media_type      = excluded.media_type,
            date            = excluded.date,
            reply_to_msg_id = excluded.reply_to_msg_id
        WHERE messages.deleted = 0
    """

    def save_message(self, msg: StoredMessage, *, overwrite: bool = True) -> None:
        suffix = self._UPSERT_SUFFIX if overwrite else "ON CONFLICT DO NOTHING"
        self.conn.execute(
            f"INSERT INTO messages ({_COLUMNS}) "
            f"VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) {suffix}",
            (
                msg.chat_id,
                msg.msg_id,
                int(msg.is_channel),
                msg.chat_title,
                msg.sender_id,
                msg.sender_name,
                msg.text,
                msg.media_path,
                msg.media_type,
                msg.date,
                int(msg.deleted),
                msg.deleted_at,
                msg.media_size,
                msg.reply_to_msg_id,
                msg.sender_username,
                int(msg.sender_is_bot),
                int(msg.sender_is_owner),
            ),
        )
        self.conn.commit()

    def find_message(self, chat_id: int | None, msg_id: int) -> StoredMessage | None:
        """Look up a message.

        Deletion events only carry chat_id for channels and supergroups. When it
        is None the message came from a DM or a basic group, where msg_id is a
        single account-wide sequence — so the is_channel flag is what keeps a
        channel message with the same id from being reported by mistake.
        """
        if chat_id is not None:
            row = self.conn.execute(
                f"SELECT {_COLUMNS} FROM messages WHERE chat_id = ? AND msg_id = ?",
                (chat_id, msg_id),
            ).fetchone()
        else:
            row = self.conn.execute(
                f"SELECT {_COLUMNS} FROM messages "
                "WHERE msg_id = ? AND is_channel = 0 "
                "ORDER BY date DESC LIMIT 1",
                (msg_id,),
            ).fetchone()
        return self._to_message(row)

    def mark_deleted(
        self, chat_id: int, msg_id: int, deleted_at: int | None = None
    ) -> None:
        ts = int(time.time()) if deleted_at is None else deleted_at
        self.conn.execute(
            "UPDATE messages SET deleted = 1, deleted_at = COALESCE(deleted_at, ?) "
            "WHERE chat_id = ? AND msg_id = ?",
            (ts, chat_id, msg_id),
        )
        self.conn.commit()

    def mark_sender_owner(self, chat_id: int, sender_id: int) -> int:
        cur = self.conn.execute(
            "UPDATE messages SET sender_is_owner = 1 "
            "WHERE chat_id = ? AND sender_id = ? AND sender_is_owner = 0",
            (chat_id, sender_id),
        )
        self.conn.commit()
        return cur.rowcount

    def chats_with_unmarked_channel_senders(self) -> list[int]:
        rows = self.conn.execute(
            "SELECT DISTINCT chat_id FROM messages "
            "WHERE is_channel = 1 AND sender_id < 0 AND sender_id != chat_id "
            "AND sender_is_owner = 0"
        ).fetchall()
        return [r["chat_id"] for r in rows]

    def update_media_path(
        self, chat_id: int, msg_id: int, media_path: str, media_size: int | None = None
    ) -> None:
        self.conn.execute(
            "UPDATE messages SET media_path = ?, media_size = ? "
            "WHERE chat_id = ? AND msg_id = ?",
            (media_path, media_size, chat_id, msg_id),
        )
        self.conn.commit()

    def set_media_size(self, chat_id: int, msg_id: int, media_size: int) -> None:
        self.conn.execute(
            "UPDATE messages SET media_size = ? WHERE chat_id = ? AND msg_id = ?",
            (media_size, chat_id, msg_id),
        )
        self.conn.commit()

    def rows_missing_media_size(self) -> list[tuple[int, int, str]]:
        """(chat_id, msg_id, media_path) for rows downloaded before media_size
        was tracked — used to backfill it once from the files already on disk."""
        rows = self.conn.execute(
            "SELECT chat_id, msg_id, media_path FROM messages "
            "WHERE media_path IS NOT NULL AND media_size IS NULL"
        ).fetchall()
        return [(r["chat_id"], r["msg_id"], r["media_path"]) for r in rows]

    def media_total_bytes(self) -> int:
        return self.conn.execute(
            "SELECT COALESCE(SUM(media_size), 0) FROM messages WHERE media_path IS NOT NULL"
        ).fetchone()[0]

    def evict_oldest_media(self, target_bytes: int) -> list[str]:
        """Drop the media reference (oldest message first) from rows until the
        tracked total is back under target_bytes. Message rows and their text
        stay — only media_path/media_size are cleared. Returns the freed file
        paths for the caller to unlink from disk."""
        if self.media_total_bytes() <= target_bytes:
            return []
        paths: list[str] = []
        with self.conn:
            # Recheck under the write lock: the viewer can delete rows concurrently.
            if not self.conn.in_transaction:
                self.conn.execute("BEGIN IMMEDIATE")
            total = self.media_total_bytes()
            if total <= target_bytes:
                return []
            row_ids: list[tuple[int]] = []
            with closing(self.conn.execute(
                "SELECT rowid, media_path, media_size FROM messages "
                "WHERE media_path IS NOT NULL ORDER BY date, rowid"
            )) as rows:
                for row in rows:
                    paths.append(row["media_path"])
                    row_ids.append((row["rowid"],))
                    total -= row["media_size"] or 0
                    if total <= target_bytes:
                        break
            self.conn.executemany(
                "UPDATE messages SET media_path = NULL, media_size = NULL "
                "WHERE rowid = ?", row_ids,
            )
        return paths

    def alive_ids(
        self,
        chat_id: int,
        since_ts: int,
        sender_ids: set[int] | None = None,
    ) -> list[int]:
        """Ids this chat is still believed to hold, for reconciliation against
        Telegram — anything missing there was deleted without an update."""
        if sender_ids is not None and len(sender_ids) == 0:
            return []
        query = (
            "SELECT msg_id FROM messages "
            "WHERE chat_id = ? AND deleted = 0 AND date >= ?"
        )
        params: list[int] = [chat_id, since_ts]
        if sender_ids is not None:
            ordered = sorted(sender_ids)
            placeholders = ", ".join("?" for _ in ordered)
            if chat_id < 0 and chat_id in sender_ids:
                query += f" AND (sender_id IN ({placeholders}) OR sender_id IS NULL)"
            else:
                query += f" AND sender_id IN ({placeholders})"
            params.extend(ordered)
        query += " ORDER BY msg_id ASC"
        rows = self.conn.execute(query, params).fetchall()
        return [r["msg_id"] for r in rows]

    def recent_chats(self, since_ts: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT chat_id FROM messages WHERE deleted = 0 AND date >= ? "
            "GROUP BY chat_id ORDER BY MAX(date) DESC",
            (since_ts,),
        ).fetchall()
        return [r["chat_id"] for r in rows]

    def update_text(self, chat_id: int, msg_id: int, new_text: str | None) -> None:
        self.conn.execute(
            "UPDATE messages SET text = ? WHERE chat_id = ? AND msg_id = ?",
            (new_text, chat_id, msg_id),
        )
        self.conn.commit()

    def add_edit(
        self,
        chat_id: int,
        msg_id: int,
        old_text: str | None,
        new_text: str | None,
        date: int,
    ) -> None:
        self.conn.execute(
            "INSERT INTO edits (chat_id, msg_id, old_text, new_text, date) "
            "VALUES (?, ?, ?, ?, ?)",
            (chat_id, msg_id, old_text, new_text, date),
        )
        self.conn.commit()

    def get_edits(
        self, chat_id: int, msg_id: int
    ) -> list[tuple[str | None, str | None, int]]:
        rows = self.conn.execute(
            "SELECT old_text, new_text, date FROM edits "
            "WHERE chat_id = ? AND msg_id = ? ORDER BY date ASC, rowid ASC",
            (chat_id, msg_id),
        ).fetchall()
        return [(r["old_text"], r["new_text"], r["date"]) for r in rows]

    def add_watch(self, chat_id: int, label: str | None, added_at: int) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO watch_chats (chat_id, label, added_at) "
            "VALUES (?, ?, ?)",
            (chat_id, label, added_at),
        )
        self.conn.commit()

    def remove_watch(self, chat_id: int) -> None:
        self.conn.execute("DELETE FROM watch_chats WHERE chat_id = ?", (chat_id,))
        self.conn.execute("DELETE FROM watch_senders WHERE chat_id = ?", (chat_id,))
        self.conn.commit()

    def list_watch(self) -> list[tuple[int, str | None, int]]:
        rows = self.conn.execute(
            "SELECT chat_id, label, added_at FROM watch_chats ORDER BY added_at ASC"
        ).fetchall()
        return [(r["chat_id"], r["label"], r["added_at"]) for r in rows]

    def add_watch_sender(
        self, chat_id: int, sender_id: int, label: str | None, added_at: int
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO watch_senders (chat_id, sender_id, label, added_at) "
            "VALUES (?, ?, ?, ?)",
            (chat_id, sender_id, label, added_at),
        )
        self.conn.commit()

    def remove_watch_sender(self, chat_id: int, sender_id: int) -> bool:
        cur = self.conn.execute(
            "DELETE FROM watch_senders WHERE chat_id = ? AND sender_id = ?",
            (chat_id, sender_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def clear_watch_senders(self, chat_id: int) -> int:
        cur = self.conn.execute(
            "DELETE FROM watch_senders WHERE chat_id = ?",
            (chat_id,),
        )
        self.conn.commit()
        return cur.rowcount

    def list_watch_senders(
        self, chat_id: int | None = None
    ) -> list[tuple[int, int, str | None, int]]:
        if chat_id is None:
            rows = self.conn.execute(
                "SELECT chat_id, sender_id, label, added_at FROM watch_senders "
                "ORDER BY added_at ASC, sender_id ASC"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT chat_id, sender_id, label, added_at FROM watch_senders "
                "WHERE chat_id = ? ORDER BY added_at ASC, sender_id ASC",
                (chat_id,),
            ).fetchall()
        return [
            (r["chat_id"], r["sender_id"], r["label"], r["added_at"]) for r in rows
        ]

    def watch_senders_map(self) -> dict[int, set[int]]:
        result: dict[int, set[int]] = {}
        for chat_id, sender_id, _, _ in self.list_watch_senders():
            result.setdefault(chat_id, set()).add(sender_id)
        return result

    def find_cached_sender(self, chat_id: int, sender_id: int) -> tuple[bool, str | None]:
        row = self.conn.execute(
            "SELECT sender_name FROM messages "
            "WHERE chat_id = ? AND sender_id = ? "
            "ORDER BY date DESC, msg_id DESC LIMIT 1",
            (chat_id, sender_id),
        ).fetchone()
        if row is None:
            return (False, None)
        return (True, row["sender_name"])

    def recent_sender_messages(
        self,
        chat_id: int,
        sender_id: int,
        *,
        until_date: int,
        until_msg_id: int,
        since_date: int,
        limit: int = 5,
    ) -> list[StoredMessage]:
        """Up to `limit` messages by `sender_id` in `chat_id` within
        `[since_date, until_date]` up to `until_msg_id`, oldest first."""
        rows = self.conn.execute(
            f"SELECT {_COLUMNS} FROM messages "
            "WHERE chat_id = ? AND sender_id = ? "
            "AND date >= ? "
            "AND (date < ? OR (date = ? AND msg_id <= ?)) "
            "ORDER BY date DESC, msg_id DESC LIMIT ?",
            (
                chat_id,
                sender_id,
                since_date,
                until_date,
                until_date,
                until_msg_id,
                limit,
            ),
        ).fetchall()
        result: list[StoredMessage] = []
        for row in reversed(rows):
            msg = self._to_message(row)
            if msg is not None:
                result.append(msg)
        return result

    # Ids of messages this account's bot sent to LOG_TARGET, so /clear removes
    # only its own reports and never the user's notes. Each account has its own
    # DB, which is what keeps one account's /clear away from another's reports.
    def add_report_message(self, msg_id: int, date: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO report_messages (msg_id, date) VALUES (?, ?)",
            (msg_id, date),
        )
        self.conn.commit()

    def report_message_ids(self, since_ts: int | None = None) -> list[int]:
        """Tracked report ids, optionally only those sent at or after since_ts.
        Rows tracked before dates were recorded have date NULL and only ever
        match the unfiltered call."""
        if since_ts is None:
            rows = self.conn.execute(
                "SELECT msg_id FROM report_messages ORDER BY msg_id ASC"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT msg_id FROM report_messages WHERE date >= ? ORDER BY msg_id ASC",
                (since_ts,),
            ).fetchall()
        return [r["msg_id"] for r in rows]

    def forget_report_messages(self, msg_ids: list[int]) -> None:
        self.conn.executemany(
            "DELETE FROM report_messages WHERE msg_id = ?", [(i,) for i in msg_ids]
        )
        self.conn.commit()

    def purge_older_than(self, cutoff_ts: int) -> tuple[int, list[str]]:
        """Drop rows older than cutoff_ts, returning (rows purged, media paths to unlink)."""
        rows = self.conn.execute(
            "SELECT media_path FROM messages WHERE date < ? AND media_path IS NOT NULL",
            (cutoff_ts,),
        ).fetchall()
        paths = [r["media_path"] for r in rows]
        row_count = self.conn.execute(
            "SELECT COUNT(*) AS n FROM messages WHERE date < ?", (cutoff_ts,)
        ).fetchone()["n"]
        self.conn.execute(
            "DELETE FROM edits WHERE (chat_id, msg_id) IN "
            "(SELECT chat_id, msg_id FROM messages WHERE date < ?)",
            (cutoff_ts,),
        )
        self.conn.execute("DELETE FROM messages WHERE date < ?", (cutoff_ts,))
        self.conn.commit()
        return row_count, paths

    def _purge_conditions(
        self, cutoff_ts: int | None, chat_id: int | None
    ) -> tuple[str, list[int]]:
        """Build the WHERE conditions shared by count_purge_candidates and purge.
        cutoff_ts is a lower bound — /purge <N> targets rows from the last N
        days (date >= cutoff), not rows older than it.
        Requiring at least one filter keeps a bare (None, None) call from ever
        matching the whole table."""
        conditions = []
        params: list[int] = []
        if cutoff_ts is not None:
            conditions.append("date >= ?")
            params.append(cutoff_ts)
        if chat_id is not None:
            conditions.append("chat_id = ?")
            params.append(chat_id)
        if not conditions:
            raise ValueError("cutoff_ts and chat_id cannot both be None")
        return " AND ".join(conditions), params

    def count_purge_candidates(
        self, cutoff_ts: int | None, chat_id: int | None, *, archive: bool = False
    ) -> tuple[int, int]:
        """Return (message_count, media_count) matching the scope, for a
        /purge dry-run report."""
        where, params = self._purge_conditions(cutoff_ts, chat_id)
        with (self._purge_schemas() if archive else nullcontext(("main",))) as schemas:
            if archive and len(schemas) == 1:
                return 0, 0
            schema = schemas[-1]
            total, media = self.conn.execute(
                f"SELECT COUNT(*), COUNT(media_path) FROM {schema}.messages WHERE {where}",
                params,
            ).fetchone()
            return total, media

    @property
    def archive_path(self) -> Path:
        return self.path.parent / "archive" / self.path.name

    @contextmanager
    def _purge_schemas(self) -> Iterator[tuple[str, ...]]:
        if not self.archive_path.is_file():
            yield ("main",)
            return
        self.conn.execute("ATTACH DATABASE ? AS archive", (self.archive_path.as_uri() + "?mode=rw",))
        try:
            yield ("main", "archive")
        finally:
            self.conn.execute("DETACH DATABASE archive")

    def known_media_paths(self) -> set[str]:
        """All media_path values still referenced by any row, across every
        chat. Used to find orphan files on disk — media whose row was
        already deleted (by a prior purge/retention pass) but whose file
        was never swept, because that sweep only ever touched paths pulled
        from the rows it was deleting."""
        rows = self.conn.execute(
            "SELECT media_path FROM messages WHERE media_path IS NOT NULL"
        ).fetchall()
        paths = {r["media_path"] for r in rows}
        # The account databases in data/ share the media directory.
        if self.archive_path.parent.is_dir():
            databases = set(self.path.parent.glob("*.db"))
            databases.update(self.archive_path.parent.glob("*.db"))
            if self.archive_path.is_file():
                databases.add(self.archive_path)
            for database in sorted(databases - {self.path}):
                with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
                    paths.update(
                        path for path, in conn.execute(
                            "SELECT media_path FROM messages WHERE media_path IS NOT NULL"
                        )
                    )
        return paths

    def purge(self, cutoff_ts: int | None, chat_id: int | None) -> list[str]:
        """Drop rows matching the scope, returning media paths to unlink."""
        where, params = self._purge_conditions(cutoff_ts, chat_id)
        paths: set[str] = set()
        with self._purge_schemas() as schemas, self.conn:
            for schema in schemas:
                messages = f"{schema}.messages"
                paths.update(
                    path for path, in self.conn.execute(
                        f"SELECT media_path FROM {messages} WHERE {where} AND media_path IS NOT NULL",
                        params,
                    )
                )
                self.conn.execute(
                    f"DELETE FROM {schema}.edits WHERE (chat_id, msg_id) IN "
                    f"(SELECT chat_id, msg_id FROM {messages} WHERE {where})",
                    params,
                )
                self.conn.execute(f"DELETE FROM {messages} WHERE {where}", params)
        return sorted(paths - self.known_media_paths())

    def stats(self, top_n: int = 10) -> dict:
        """Snapshot for /stats: counts, date range, and the busiest chats.
        Disk sizes (DB file, media directory) are not SQLite's business — the
        caller stats those paths itself."""
        total_messages = self.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        deleted_messages = self.conn.execute(
            "SELECT COUNT(*) FROM messages WHERE deleted = 1"
        ).fetchone()[0]
        total_edits = self.conn.execute("SELECT COUNT(*) FROM edits").fetchone()[0]
        distinct_chats = self.conn.execute(
            "SELECT COUNT(DISTINCT chat_id) FROM messages"
        ).fetchone()[0]
        watched_chats = self.conn.execute("SELECT COUNT(*) FROM watch_chats").fetchone()[0]
        oldest, newest = self.conn.execute(
            "SELECT MIN(date), MAX(date) FROM messages"
        ).fetchone()
        top_rows = self.conn.execute(
            "SELECT chat_id, COUNT(*) AS cnt FROM messages "
            "GROUP BY chat_id ORDER BY cnt DESC LIMIT ?",
            (top_n,),
        ).fetchall()
        return {
            "total_messages": total_messages,
            "deleted_messages": deleted_messages,
            "total_edits": total_edits,
            "distinct_chats": distinct_chats,
            "watched_chats": watched_chats,
            "oldest_date": oldest,
            "newest_date": newest,
            "top_chats": [(r["chat_id"], r["cnt"]) for r in top_rows],
        }

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _to_message(row: sqlite3.Row | None) -> StoredMessage | None:
        if row is None:
            return None
        return StoredMessage(
            chat_id=row["chat_id"],
            msg_id=row["msg_id"],
            is_channel=bool(row["is_channel"]),
            chat_title=row["chat_title"],
            sender_id=row["sender_id"],
            sender_name=row["sender_name"],
            text=row["text"],
            media_path=row["media_path"],
            media_type=row["media_type"],
            date=row["date"],
            deleted=bool(row["deleted"]),
            deleted_at=row["deleted_at"],
            media_size=row["media_size"],
            reply_to_msg_id=row["reply_to_msg_id"],
            sender_username=row["sender_username"],
            sender_is_bot=bool(row["sender_is_bot"]),
            sender_is_owner=bool(row["sender_is_owner"]),
        )
