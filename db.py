import os
import sqlite3
from typing import Any, Dict, List, Optional

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
SQLITE_PATH = os.getenv("SAB_MM2_DB", "/tmp/hub.db").strip()
IS_POSTGRES = DATABASE_URL.startswith(("postgres://", "postgresql://"))

_PG_POOL = None

if IS_POSTGRES:
    try:
        from psycopg_pool import ConnectionPool
        from psycopg.rows import dict_row
    except Exception:
        ConnectionPool = None
        dict_row = None


def _pg_sql(sql: str) -> str:
    return sql.replace("?", "%s")


def _get_pg_pool():
    global _PG_POOL
    if _PG_POOL is None and ConnectionPool is not None:
        _PG_POOL = ConnectionPool(conninfo=DATABASE_URL, min_size=1, max_size=5, kwargs={"row_factory": dict_row})
    return _PG_POOL


def _sqlite_conn():
    os.makedirs(os.path.dirname(SQLITE_PATH) or ".", exist_ok=True)
    conn = sqlite3.connect(SQLITE_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(force: bool = False) -> None:
    statements = [
        """
        CREATE TABLE IF NOT EXISTS meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS giveaways (
            message_id TEXT PRIMARY KEY,
            channel_id TEXT NOT NULL,
            game TEXT NOT NULL DEFAULT 'MIXED',
            prize TEXT NOT NULL,
            image_url TEXT,
            winners_count INTEGER NOT NULL DEFAULT 1,
            host_id TEXT NOT NULL,
            starts_at BIGINT NOT NULL DEFAULT 0,
            ends_at BIGINT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open',
            booster_mult INTEGER NOT NULL DEFAULT 1,
            entries_json TEXT NOT NULL DEFAULT '[]',
            winners_json TEXT NOT NULL DEFAULT '[]',
            created_at BIGINT NOT NULL DEFAULT 0,
            updated_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS trades (
            id TEXT PRIMARY KEY,
            message_id TEXT NOT NULL,
            channel_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            username TEXT NOT NULL,
            trusted INTEGER NOT NULL DEFAULT 0,
            game TEXT NOT NULL,
            offering TEXT NOT NULL,
            wanting TEXT NOT NULL,
            private_server_link TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            last_bump BIGINT NOT NULL,
            created_at BIGINT NOT NULL,
            expires_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS listing_images (
            id TEXT PRIMARY KEY,
            trade_id TEXT NOT NULL,
            image_data BYTEA NOT NULL,
            content_type TEXT NOT NULL,
            created_at BIGINT NOT NULL
        )
        """ if IS_POSTGRES else """
        CREATE TABLE IF NOT EXISTS listing_images (
            id TEXT PRIMARY KEY,
            trade_id TEXT NOT NULL,
            image_data BLOB NOT NULL,
            content_type TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS listing_images_trade_idx ON listing_images (trade_id)",
        """
        CREATE TABLE IF NOT EXISTS vouches (
            id SERIAL PRIMARY KEY,
            target_user_id TEXT NOT NULL,
            voucher_user_id TEXT NOT NULL,
            item TEXT NOT NULL,
            proof_url TEXT,
            status TEXT NOT NULL DEFAULT 'valid',
            created_at BIGINT NOT NULL
        )
        """ if IS_POSTGRES else """
        CREATE TABLE IF NOT EXISTS vouches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            target_user_id TEXT NOT NULL,
            voucher_user_id TEXT NOT NULL,
            item TEXT NOT NULL,
            proof_url TEXT,
            status TEXT NOT NULL DEFAULT 'valid',
            created_at INTEGER NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS reports (
            id SERIAL PRIMARY KEY,
            reporter_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            proof_url TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at BIGINT NOT NULL
        )
        """ if IS_POSTGRES else """
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reporter_id TEXT NOT NULL,
            target_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            proof_url TEXT,
            status TEXT NOT NULL DEFAULT 'open',
            created_at INTEGER NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS watchlist (
            user_id TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            added_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS member_profiles (
            discord_id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            avatar_hash TEXT NOT NULL DEFAULT '',
            public_profile INTEGER NOT NULL DEFAULT 0,
            accent_color TEXT NOT NULL DEFAULT 'violet',
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS member_preferences (
            discord_id TEXT PRIMARY KEY,
            push_enabled INTEGER NOT NULL DEFAULT 0,
            games_json TEXT NOT NULL DEFAULT '[\"SAB\",\"MM2\"]',
            muted_categories_json TEXT NOT NULL DEFAULT '[]',
            event_reminders INTEGER NOT NULL DEFAULT 1,
            quiet_start TEXT NOT NULL DEFAULT '',
            quiet_end TEXT NOT NULL DEFAULT '',
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            endpoint TEXT PRIMARY KEY,
            discord_id TEXT NOT NULL,
            subscription_json TEXT NOT NULL,
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS push_subscriptions_user_idx ON push_subscriptions (discord_id)",
        """
        CREATE TABLE IF NOT EXISTS notification_history (
            id SERIAL PRIMARY KEY,
            discord_id TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            target_url TEXT NOT NULL DEFAULT '/',
            created_at BIGINT NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued'
        )
        """ if IS_POSTGRES else """
        CREATE TABLE IF NOT EXISTS notification_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            discord_id TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            target_url TEXT NOT NULL DEFAULT '/',
            created_at INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'queued'
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS site_notices (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'info',
            active INTEGER NOT NULL DEFAULT 0,
            updated_by TEXT NOT NULL,
            updated_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS community_suggestions (
            id TEXT PRIMARY KEY,
            author_id TEXT NOT NULL,
            title TEXT NOT NULL,
            details TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at BIGINT NOT NULL,
            updated_at BIGINT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS community_suggestion_votes (
            suggestion_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            created_at BIGINT NOT NULL,
            PRIMARY KEY (suggestion_id, member_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS community_suggestions_status_idx ON community_suggestions (status, created_at)",
        "CREATE INDEX IF NOT EXISTS community_suggestion_votes_member_idx ON community_suggestion_votes (member_id)",
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id SERIAL PRIMARY KEY,
            actor_id TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT NOT NULL,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at BIGINT NOT NULL
        )
        """ if IS_POSTGRES else """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT NOT NULL,
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        )
        """,
    ]

    if IS_POSTGRES:
        pool = _get_pg_pool()
        if not pool:
            return
        with pool.connection() as conn:
            with conn.cursor() as cur:
                for sql in statements:
                    cur.execute(sql)
                cur.execute("ALTER TABLE giveaways ADD COLUMN IF NOT EXISTS starts_at BIGINT NOT NULL DEFAULT 0")
                cur.execute("ALTER TABLE giveaways ADD COLUMN IF NOT EXISTS image_url TEXT")
                cur.execute("ALTER TABLE giveaways ADD COLUMN IF NOT EXISTS created_at BIGINT NOT NULL DEFAULT 0")
                cur.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'other'")
                cur.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS images_json TEXT NOT NULL DEFAULT '[]'")
                cur.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS updated_at BIGINT NOT NULL DEFAULT 0")
                cur.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'discord'")
            conn.commit()
    else:
        conn = _sqlite_conn()
        try:
            for sql in statements:
                conn.execute(sql)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(giveaways)")}
            if "starts_at" not in columns:
                conn.execute("ALTER TABLE giveaways ADD COLUMN starts_at INTEGER NOT NULL DEFAULT 0")
            if "image_url" not in columns:
                conn.execute("ALTER TABLE giveaways ADD COLUMN image_url TEXT")
            if "created_at" not in columns:
                conn.execute("ALTER TABLE giveaways ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0")
            trade_columns = {row["name"] for row in conn.execute("PRAGMA table_info(trades)")}
            for name, definition in (
                ("category", "TEXT NOT NULL DEFAULT 'other'"),
                ("notes", "TEXT NOT NULL DEFAULT ''"),
                ("images_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("updated_at", "INTEGER NOT NULL DEFAULT 0"),
                ("source", "TEXT NOT NULL DEFAULT 'discord'"),
            ):
                if name not in trade_columns:
                    conn.execute(f"ALTER TABLE trades ADD COLUMN {name} {definition}")
            conn.commit()
        finally:
            conn.close()


def execute(sql: str, params: tuple = ()) -> None:
    if IS_POSTGRES:
        pool = _get_pg_pool()
        if not pool:
            return
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(_pg_sql(sql), params)
            conn.commit()
    else:
        conn = _sqlite_conn()
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()


def fetch_one(sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
    if IS_POSTGRES:
        pool = _get_pg_pool()
        if not pool:
            return None
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(_pg_sql(sql), params)
                row = cur.fetchone()
                return dict(row) if row else None
    else:
        conn = _sqlite_conn()
        try:
            cur = conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def fetch_all(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    if IS_POSTGRES:
        pool = _get_pg_pool()
        if not pool:
            return []
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(_pg_sql(sql), params)
                rows = cur.fetchall()
                return [dict(r) for r in rows]
    else:
        conn = _sqlite_conn()
        try:
            cur = conn.execute(sql, params)
            rows = cur.fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()
