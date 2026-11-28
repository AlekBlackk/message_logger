"""Loading and validation of the .env configuration."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from dotenv import dotenv_values


class ConfigError(Exception):
    """Raised when the configuration is missing or malformed."""


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    session_name: str
    watch_chats: tuple[str, ...]
    ignore_chats: tuple[str, ...]
    log_target: str
    log_outgoing: bool
    log_edits: bool
    log_joins: bool
    download_media: bool
    max_media_mb: int
    max_media_total_mb: int
    media_dir: Path
    db_path: Path
    retention_days: int
    backfill_on_start: bool
    backfill_limit: int
    log_level: str
    log_file: Path | None
    reconcile_interval_min: int
    reconcile_window_hours: int
    proxy_enabled: bool
    proxy_type: str
    proxy_host: str
    proxy_port: int
    log_reply_media: bool = True
    report_bot_token: str = field(default="", repr=False)

    @property
    def max_media_bytes(self) -> int:
        return self.max_media_mb * 1024 * 1024

    @property
    def max_media_total_bytes(self) -> int:
        return self.max_media_total_mb * 1024 * 1024

    def proxy_dict(self) -> dict | None:
        """Telethon proxy argument in python-socks dict format."""
        if not self.proxy_enabled:
            return None
        return {
            "proxy_type": self.proxy_type,
            "addr": self.proxy_host,
            "port": self.proxy_port,
        }


def parse_chat_list(raw: str) -> tuple[str, ...]:
    """Split a comma-separated chat list, dropping blanks and stray spaces."""
    return tuple(item.strip() for item in raw.split(",") if item.strip())


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}
_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


def _as_bool(key: str, raw: str, default: bool) -> bool:
    raw = (raw or "").strip().lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{key} must be a boolean (true/false), got {raw!r}")


def _as_int(values: dict, key: str, default: int | None) -> int:
    raw = values.get(key, "")
    raw = raw.strip() if raw else ""
    if not raw:
        if default is None:
            raise ConfigError(f"{key} is required — fill it in .env")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc


def load_config(env_path: str = "config/.env") -> Config:
    """Read env_path (falling back to the process environment) into a Config."""
    values: dict[str, str] = {}
    values.update({k: v for k, v in os.environ.items()})
    values.update({k: v for k, v in dotenv_values(env_path).items() if v is not None})

    api_hash = (values.get("API_HASH") or "").strip()
    if not api_hash:
        raise ConfigError("API_HASH is required — get it at https://my.telegram.org")

    api_id = _as_int(values, "API_ID", None)
    if api_id <= 0:
        raise ConfigError(f"API_ID must be a positive integer, got {api_id}")

    max_media_mb = _as_int(values, "MAX_MEDIA_MB", 50)
    if max_media_mb < 0:
        raise ConfigError(f"MAX_MEDIA_MB must be >= 0, got {max_media_mb}")

    max_media_total_mb = _as_int(values, "MAX_MEDIA_TOTAL_MB", 0)
    if max_media_total_mb < 0:
        raise ConfigError(f"MAX_MEDIA_TOTAL_MB must be >= 0, got {max_media_total_mb}")

    retention_days = _as_int(values, "RETENTION_DAYS", 14)
    if retention_days < 1:
        raise ConfigError(f"RETENTION_DAYS must be >= 1, got {retention_days}")

    backfill_limit = _as_int(values, "BACKFILL_LIMIT", 200)
    if backfill_limit < 0:
        raise ConfigError(f"BACKFILL_LIMIT must be >= 0, got {backfill_limit}")

    proxy_port = _as_int(values, "PROXY_PORT", 1080)
    if not (1 <= proxy_port <= 65535):
        raise ConfigError(f"PROXY_PORT must be between 1 and 65535, got {proxy_port}")

    log_level = (values.get("LOG_LEVEL") or "INFO").strip().upper()
    if log_level not in _LOG_LEVELS:
        raise ConfigError(
            f"LOG_LEVEL must be one of {', '.join(sorted(_LOG_LEVELS))}, got {log_level!r}"
        )

    raw_log_file = (values.get("LOG_FILE") or "").strip()

    reconcile_interval_min = _as_int(values, "RECONCILE_INTERVAL_MIN", 10)
    if reconcile_interval_min < 0:
        raise ConfigError(
            f"RECONCILE_INTERVAL_MIN must be >= 0, got {reconcile_interval_min}"
        )

    # Default window matches retention: nothing ages out unreconciled unless
    # the operator explicitly asks for a shorter window (see the check below).
    raw_reconcile_window = (values.get("RECONCILE_WINDOW_HOURS") or "").strip()
    reconcile_window_hours = (
        _as_int(values, "RECONCILE_WINDOW_HOURS", None)
        if raw_reconcile_window
        else retention_days * 24
    )
    if reconcile_window_hours < 1:
        raise ConfigError(
            f"RECONCILE_WINDOW_HOURS must be >= 1, got {reconcile_window_hours}"
        )
    # reconcile only checks messages younger than the window (see
    # Storage.alive_ids); anything older ages past it unchecked and purge()
    # then deletes the row on schedule — a deletion missed by the live update
    # stream out there is never reported, silently, with nothing in the logs.
    if reconcile_interval_min > 0 and reconcile_window_hours < retention_days * 24:
        raise ConfigError(
            f"RECONCILE_WINDOW_HOURS ({reconcile_window_hours}) is shorter than "
            f"RETENTION_DAYS ({retention_days} = {retention_days * 24}h) — deletions "
            "missed by the live stream on messages older than the window would be "
            "purged unreported. Raise RECONCILE_WINDOW_HOURS to at least "
            f"{retention_days * 24}, or lower RETENTION_DAYS."
        )

    report_bot_token = (values.get("REPORT_BOT_TOKEN") or "").strip()
    if report_bot_token and not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", report_bot_token):
        raise ConfigError("REPORT_BOT_TOKEN: неверный формат токена")

    return Config(
        report_bot_token=report_bot_token,
        api_id=api_id,
        api_hash=api_hash,
        session_name=(values.get("SESSION_NAME") or "logger").strip(),
        watch_chats=parse_chat_list(values.get("WATCH_CHATS") or ""),
        ignore_chats=parse_chat_list(values.get("IGNORE_CHATS") or ""),
        log_target=(values.get("LOG_TARGET") or "me").strip(),
        log_outgoing=_as_bool("LOG_OUTGOING", values.get("LOG_OUTGOING") or "", True),
        log_edits=_as_bool("LOG_EDITS", values.get("LOG_EDITS") or "", True),
        log_joins=_as_bool("LOG_JOINS", values.get("LOG_JOINS") or "", True),
        download_media=_as_bool(
            "DOWNLOAD_MEDIA", values.get("DOWNLOAD_MEDIA") or "", True
        ),
        max_media_mb=max_media_mb,
        max_media_total_mb=max_media_total_mb,
        media_dir=Path((values.get("MEDIA_DIR") or "media").strip()),
        db_path=Path((values.get("DB_PATH") or "messages.db").strip()),
        retention_days=retention_days,
        backfill_on_start=_as_bool(
            "BACKFILL_ON_START", values.get("BACKFILL_ON_START") or "", True
        ),
        backfill_limit=backfill_limit,
        log_level=log_level,
        log_file=Path(raw_log_file) if raw_log_file else None,
        reconcile_interval_min=reconcile_interval_min,
        reconcile_window_hours=reconcile_window_hours,
        proxy_enabled=_as_bool("PROXY_ENABLED", values.get("PROXY_ENABLED") or "", False),
        proxy_type=(values.get("PROXY_TYPE") or "socks5").strip(),
        proxy_host=(values.get("PROXY_HOST") or "127.0.0.1").strip(),
        proxy_port=proxy_port,
        log_reply_media=_as_bool(
            "LOG_REPLY_MEDIA", values.get("LOG_REPLY_MEDIA") or "", True
        ),
    )


def load_account_configs(default_env_path: str = "config/.env") -> list[tuple[str, Config]]:
    """One (label, Config) pair per account. ACCOUNTS_ENV is read from the real
    OS environment, never from a .env file — it names which .env files to load,
    so it can't live inside one of them. It's a comma-separated list of paths;
    each file is a complete, independent single-account config (same schema as
    load_config). label is the filename stem, used for per-account logging.

    Unset ACCOUNTS_ENV falls back to today's single-account behavior: one
    Config loaded from default_env_path, labeled by its own session_name.
    """
    raw = os.environ.get("ACCOUNTS_ENV", "")
    paths = [p.strip() for p in raw.split(",") if p.strip()]
    if not paths:
        cfg = load_config(default_env_path)
        return [(cfg.session_name, cfg)]

    accounts: list[tuple[str, Config]] = []
    for p in paths:
        if not Path(p).is_file():
            raise ConfigError(f"{p}: файл не найден")
        accounts.append((Path(p).stem, load_config(p)))

    _check_no_collisions(paths, accounts)
    tokens = {cfg.report_bot_token for _, cfg in accounts if cfg.report_bot_token}
    if len(tokens) > 1:
        raise ConfigError("REPORT_BOT_TOKEN: у аккаунтов должен быть один общий токен")
    if tokens:
        token = tokens.pop()
        return [(label, replace(cfg, report_bot_token=token)) for label, cfg in accounts]
    return accounts


def _check_no_collisions(paths: list[str], accounts: list[tuple[str, Config]]) -> None:
    """Two .env files that don't each set a distinct SESSION_NAME/DB_PATH would
    otherwise collapse into one shared Telethon session and/or one shared
    SQLite DB (including a shared watch_chats table) with zero warning."""
    for field in ("label", "session_name", "db_path"):
        seen: dict[object, str] = {}
        for path, (label, cfg) in zip(paths, accounts):
            value = label if field == "label" else getattr(cfg, field)
            if value in seen:
                raise ConfigError(
                    f"accounts {seen[value]} and {path} both use {field} {value}"
                )
            seen[value] = path
