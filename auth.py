#!/usr/bin/env python3
"""SQLite + Argon2id authentication, scoped session, and audit-log module for HA.

CLI usage (inside ~/ha with venv active):
  python auth.py init
  python auth.py create-admin
  python auth.py list-users
  python auth.py reset-password <username>
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import ipaddress
import os
import secrets
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "ha.db"
MIN_PASSWORD_LENGTH = 10
PUBLIC_USER_FIELDS = (
    "id", "username", "display_name", "email", "role",
    "is_active", "is_local_only", "created_at", "updated_at", "last_login_at",
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    email         TEXT,
    password_hash TEXT,
    role          TEXT NOT NULL CHECK (role IN ('admin', 'user', 'local')),
    is_active     INTEGER NOT NULL DEFAULT 1,
    is_local_only INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash  TEXT NOT NULL UNIQUE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scope       TEXT NOT NULL CHECK (scope IN ('lan', 'ext')),
    created_ip  TEXT,
    user_agent  TEXT,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS password_resets (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash  TEXT NOT NULL UNIQUE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at  TEXT NOT NULL,
    used_at     TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc    TEXT NOT NULL,
    actor     TEXT NOT NULL,
    source    TEXT NOT NULL,
    action    TEXT NOT NULL,
    target    TEXT,
    detail    TEXT,
    client_ip TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_resets_user ON password_resets(user_id);
CREATE INDEX IF NOT EXISTS idx_activity_ts ON activity_log(ts_utc DESC);
"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _public_user(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = {field: row[field] for field in PUBLIC_USER_FIELDS}
    data["is_active"] = bool(data["is_active"])
    data["is_local_only"] = bool(data["is_local_only"])
    return data


def _validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")


def is_ip_in_lan(ip_str: str | None, lan_cidr: str) -> bool:
    """Return True only when ip_str falls inside lan_cidr."""
    if not ip_str:
        return False
    try:
        addr = ipaddress.ip_address(ip_str.strip())
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        network = ipaddress.ip_network(lan_cidr.strip(), strict=False)
    except ValueError:
        return False
    return addr.version == network.version and addr in network


def resolve_db_path() -> Path:
    raw = os.getenv("HA_DB_PATH", "").strip()
    if not raw:
        return DEFAULT_DB_PATH
    path = Path(raw)
    return path if path.is_absolute() else PROJECT_ROOT / path


class AuthDB:
    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._ph = PasswordHasher()  # Uses Argon2id by default

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self, local_username: str = "local") -> None:
        """Create missing tables, set chmod 600 on the DB, and seed 'local'."""
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass
        self.ensure_local_user(username=local_username)

    def ensure_local_user(self, username: str = "local", display_name: str = "Bar Tablet (Local)") -> dict[str, Any]:
        clean = username.strip().lower()
        now = _iso_now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (clean,)).fetchone()
            if row is not None:
                if not row["is_local_only"] or row["role"] != "local" or row["password_hash"] is not None:
                    raise ValueError(f"Existing user '{clean}' conflicts with local-only account rules.")
                return _public_user(row)  # type: ignore[return-value]
            conn.execute(
                """INSERT INTO users
                   (username, display_name, email, password_hash, role, is_active, is_local_only, created_at, updated_at)
                   VALUES (?, ?, NULL, NULL, 'local', 1, 1, ?, ?)""",
                (clean, display_name.strip(), now, now),
            )
            return _public_user(conn.execute("SELECT * FROM users WHERE username = ?", (clean,)).fetchone())  # type: ignore[return-value]

    def _count_active_admins(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND is_local_only = 0"
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def create_user(
        self, username: str, display_name: str, password: str,
        role: str = "user", email: str = "", actor: str = "system", source: str = "cli",
    ) -> dict[str, Any]:
        clean_user = username.strip()
        clean_name = (display_name or clean_user).strip()
        clean_email = email.strip().lower() or None
        if not clean_user or any(ch.isspace() for ch in clean_user):
            raise ValueError("Username cannot be blank or contain spaces.")
        if clean_user.lower() == "local":
            raise ValueError("Username 'local' is reserved for passwordless LAN tablet access.")
        if role not in ("admin", "user"):
            raise ValueError("Role must be 'admin' or 'user'.")
        _validate_password(password)

        now = _iso_now()
        with self._connect() as conn:
            try:
                cur = conn.execute(
                    """INSERT INTO users
                       (username, display_name, email, password_hash, role, is_active, is_local_only, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 1, 0, ?, ?)""",
                    (clean_user, clean_name, clean_email, self._ph.hash(password), role, now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"User '{clean_user}' already exists.") from exc
            conn.execute(
                "INSERT INTO activity_log (ts_utc, actor, source, action, target, detail) VALUES (?, ?, ?, ?, ?, ?)",
                (now, actor, source, "user.create", clean_user, f"role={role}"),
            )
            return _public_user(conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone())  # type: ignore[return-value]

    def list_users(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY is_local_only ASC, role ASC, username ASC").fetchall()
            return [_public_user(r) for r in rows if r is not None]  # type: ignore[misc]

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            return _public_user(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            return _public_user(conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone())

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        clean = email.strip().lower()
        if not clean:
            return None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE LOWER(email) = ? AND is_local_only = 0", (clean,)).fetchone()
            return _public_user(row)

    def set_user_active(self, user_id: int, active: bool) -> None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("User not found.")
            if not active and row["role"] == "admin" and row["is_active"] and self._count_active_admins(conn) <= 1:
                raise ValueError("Cannot disable the last active admin account.")
            conn.execute("UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?", (int(active), _iso_now(), user_id))
            if not active:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def set_user_role(self, user_id: int, role: str) -> None:
        if role not in ("admin", "user"):
            raise ValueError("Role must be 'admin' or 'user'.")
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("User not found.")
            if row["is_local_only"]:
                raise ValueError("Cannot change the role of the local-only tablet account.")
            if row["role"] == "admin" and role != "admin" and row["is_active"] and self._count_active_admins(conn) <= 1:
                raise ValueError("Cannot demote the last active admin account.")
            conn.execute("UPDATE users SET role = ?, updated_at = ? WHERE id = ?", (role, _iso_now(), user_id))

    def update_email(self, user_id: int, email: str) -> None:
        clean = email.strip().lower() or None
        with self._connect() as conn:
            conn.execute("UPDATE users SET email = ?, updated_at = ? WHERE id = ? AND is_local_only = 0", (clean, _iso_now(), user_id))

    def update_profile(self, user_id: int, display_name: str, email: str) -> None:
        """Update display name and (for named accounts) email address."""
        clean_name = display_name.strip()
        if not clean_name:
            raise ValueError("Display name cannot be blank.")
        clean_email = email.strip().lower() or None
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("User not found.")
            if row["is_local_only"]:
                clean_email = None
            conn.execute(
                "UPDATE users SET display_name = ?, email = ?, updated_at = ? WHERE id = ?",
                (clean_name, clean_email, _iso_now(), user_id),
            )

    def set_password(self, user_id: int, new_password: str, revoke_sessions: bool = True) -> None:
        _validate_password(new_password)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None:
                raise ValueError("User not found.")
            if row["is_local_only"]:
                raise ValueError("The local-only tablet account cannot have a password.")
            conn.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (self._ph.hash(new_password), _iso_now(), user_id))
            if revoke_sessions:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def authenticate_password(self, username: str, password: str) -> dict[str, Any] | None:
        """Verify credentials for an active named (non-local) account."""
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
            if row is None or not row["is_active"] or row["is_local_only"] or row["role"] == "local" or not row["password_hash"]:
                return None
            try:
                self._ph.verify(row["password_hash"], password)
            except (VerifyMismatchError, InvalidHashError, VerificationError):
                return None
            now = _iso_now()
            if self._ph.check_needs_rehash(row["password_hash"]):
                conn.execute("UPDATE users SET password_hash = ?, updated_at = ?, last_login_at = ? WHERE id = ?", (self._ph.hash(password), now, now, row["id"]))
            else:
                conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
            return _public_user(conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone())

    def authenticate_local(self, client_ip: str | None, lan_cidr: str, username: str = "local") -> dict[str, Any] | None:
        """Allow passwordless sign-in strictly for the active local user inside lan_cidr."""
        if not is_ip_in_lan(client_ip, lan_cidr):
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? AND is_active = 1 AND is_local_only = 1 AND role = 'local'",
                (username.strip().lower(),),
            ).fetchone()
            if row is None:
                return None
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_iso_now(), row["id"]))
            return _public_user(conn.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone())

    def create_session(self, user_id: int, scope: str, days: int = 30, client_ip: str = "", user_agent: str = "") -> str:
        """Mint a session cookie token locked to either 'lan' or 'ext'."""
        if scope not in ("lan", "ext"):
            raise ValueError("Session scope must be 'lan' or 'ext'.")
        now = _utc_now()
        expires = now + timedelta(days=max(1, int(days)))
        raw_token = secrets.token_urlsafe(32)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None or not row["is_active"]:
                raise PermissionError("Account is missing or disabled.")
            if scope == "ext" and (row["is_local_only"] or row["role"] == "local"):
                raise PermissionError("Local-only accounts cannot open external sessions.")
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now.isoformat(),))
            conn.execute(
                """INSERT INTO sessions (token_hash, user_id, scope, created_ip, user_agent, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (_sha256(raw_token), user_id, scope, client_ip[:64], user_agent[:200], now.isoformat(), expires.isoformat()),
            )
        return raw_token

    def get_session_user(self, raw_token: str | None, required_scope: str) -> dict[str, Any] | None:
        """Return the active user only if the token matches required_scope ('lan' or 'ext')."""
        if not raw_token or required_scope not in ("lan", "ext"):
            return None
        with self._connect() as conn:
            row = conn.execute(
                """SELECT u.*, s.scope AS session_scope, s.expires_at AS session_expires
                   FROM sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash = ?""",
                (_sha256(raw_token),),
            ).fetchone()
            if row is None or not row["is_active"] or row["session_expires"] <= _iso_now():
                return None
            if row["session_scope"] != required_scope:
                return None
            if required_scope == "ext" and (row["is_local_only"] or row["role"] == "local"):
                return None
            return _public_user(row)

    def delete_session(self, raw_token: str | None) -> None:
        if raw_token:
            with self._connect() as conn:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha256(raw_token),))

    def delete_user_sessions(self, user_id: int) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    def list_active_sessions(self, current_raw_token: str | None = None) -> list[dict[str, Any]]:
        """List non-expired sessions for active users without exposing token hashes."""
        current_hash = _sha256(current_raw_token) if current_raw_token else ""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT s.id, s.token_hash, s.user_id, u.username, u.display_name, u.role,
                          s.scope, s.created_ip, s.user_agent, s.created_at, s.expires_at
                   FROM sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.expires_at > ? AND u.is_active = 1
                   ORDER BY s.created_at DESC, s.id DESC""",
                (_iso_now(),),
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            tok_hash = item.pop("token_hash")
            item["is_current"] = bool(current_hash and secrets.compare_digest(tok_hash, current_hash))
            items.append(item)
        return items

    def delete_session_by_id(self, session_id: int) -> dict[str, Any] | None:
        """Revoke one session by row ID and return basic metadata if it existed."""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT s.id, s.user_id, u.username, s.scope
                   FROM sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.id = ?""",
                (int(session_id),),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM sessions WHERE id = ?", (int(session_id),))
            return dict(row)

    def create_reset_token(self, user_id: int, minutes: int = 30) -> str:
        """Issue a single-use password-reset token and invalidate prior unused tokens."""
        now = _utc_now()
        expires = now + timedelta(minutes=max(5, int(minutes)))
        raw_token = secrets.token_urlsafe(32)
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if row is None or not row["is_active"] or row["is_local_only"]:
                raise PermissionError("Password reset is not available for this account.")
            conn.execute("UPDATE password_resets SET used_at = ? WHERE user_id = ? AND used_at IS NULL", (now.isoformat(), user_id))
            conn.execute(
                "INSERT INTO password_resets (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (_sha256(raw_token), user_id, expires.isoformat(), now.isoformat()),
            )
        return raw_token

    def consume_reset_token(self, raw_token: str, new_password: str) -> dict[str, Any] | None:
        """Verify a single-use reset token, save the new password, and revoke sessions."""
        if not raw_token:
            return None
        _validate_password(new_password)
        now = _iso_now()
        with self._connect() as conn:
            row = conn.execute(
                """SELECT r.id AS reset_id, r.user_id AS reset_user_id,
                          r.expires_at AS reset_expires, r.used_at AS reset_used, u.*
                   FROM password_resets r JOIN users u ON u.id = r.user_id
                   WHERE r.token_hash = ?""",
                (_sha256(raw_token),),
            ).fetchone()
            if row is None or row["reset_used"] is not None or row["reset_expires"] <= now:
                return None
            if not row["is_active"] or row["is_local_only"]:
                return None
            cur = conn.execute("UPDATE password_resets SET used_at = ? WHERE id = ? AND used_at IS NULL", (now, row["reset_id"]))
            if cur.rowcount != 1:
                return None
            conn.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (self._ph.hash(new_password), now, row["reset_user_id"]))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (row["reset_user_id"],))
            return _public_user(conn.execute("SELECT * FROM users WHERE id = ?", (row["reset_user_id"],)).fetchone())

    def log_event(self, actor: str, source: str, action: str, target: str = "", detail: str = "", client_ip: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO activity_log (ts_utc, actor, source, action, target, detail, client_ip) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_iso_now(), actor, source, action, target or None, detail or None, client_ip or None),
            )

    def recent_events(self, limit: int = 100, action_prefix: str = "") -> list[dict[str, Any]]:
        """Return newest activity log entries, optionally filtered by leading action prefix."""
        capped = max(1, min(500, int(limit)))
        prefix = action_prefix.strip().lower()
        with self._connect() as conn:
            if prefix:
                rows = conn.execute(
                    "SELECT * FROM activity_log WHERE instr(LOWER(action), ?) = 1 ORDER BY id DESC LIMIT ?",
                    (prefix, capped),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM activity_log ORDER BY id DESC LIMIT ?",
                    (capped,),
                ).fetchall()
            return [dict(r) for r in rows]


def _prompt_password() -> str:
    while True:
        pw1 = getpass.getpass(f"Password (at least {MIN_PASSWORD_LENGTH} chars): ")
        if len(pw1) < MIN_PASSWORD_LENGTH:
            print(f"Too short — enter at least {MIN_PASSWORD_LENGTH} characters.")
            continue
        if pw1 != getpass.getpass("Confirm password: "):
            print("Passwords did not match. Try again.")
            continue
        return pw1


def main() -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Manage HA SQLite users and database.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="Create tables and seed the passwordless 'local' account.")
    sub.add_parser("create-admin", help="Interactively create an overriding admin account.")
    sub.add_parser("list-users", help="List all accounts (never prints password hashes).")
    rp = sub.add_parser("reset-password", help="Emergency password reset for a named account.")
    rp.add_argument("username", help="Username to update.")
    args = parser.parse_args()

    db = AuthDB(resolve_db_path())
    db.init_db()

    if args.cmd == "init":
        print(f"Database ready at {db.db_path} (tables created and 'local' account verified).")
    elif args.cmd == "create-admin":
        username = input("Admin username [dave]: ").strip() or "dave"
        display = input(f"Display name [{username.capitalize()}]: ").strip() or username.capitalize()
        email = input("Email address (for password resets, optional): ").strip()
        try:
            user = db.create_user(username, display, _prompt_password(), role="admin", email=email, actor="cli", source="cli")
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Created admin user '{user['username']}' (id={user['id']}).")
    elif args.cmd == "list-users":
        print(f"{'ID':<4} {'USERNAME':<14} {'ROLE':<7} {'ACTIVE':<7} {'LOCAL_ONLY':<11} EMAIL")
        print("-" * 64)
        for u in db.list_users():
            print(f"{u['id']:<4} {u['username']:<14} {u['role']:<7} {str(u['is_active']):<7} {str(u['is_local_only']):<11} {u['email'] or '-'}")
    elif args.cmd == "reset-password":
        user = db.get_user_by_username(args.username)
        if user is None:
            print(f"ERROR: User '{args.username}' not found.")
            return 1
        try:
            db.set_password(user["id"], _prompt_password(), revoke_sessions=True)
            db.log_event("cli", "cli", "user.password_reset", target=user["username"])
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Password updated for '{user['username']}' and old sessions cleared.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
