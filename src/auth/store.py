"""SQLite-backed user store, Argon2id hashing, HttpOnly session tokens, and login rate limiting."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from src import config

Role = Literal["owner", "network_manager", "manager", "staff"]
ALLOWED_ROLES: tuple[Role, ...] = ("owner", "network_manager", "manager", "staff")
VALID_OUTLETS: tuple[str, ...] = ("OUT01", "OUT02", "OUT03", "OUT04", "OUT05")

DEFAULT_AUTH_DB: Path = config.SIMULATED_DATA_DIR / "auth_v1.sqlite"
SESSION_COOKIE_NAME = "kitcheniq_session"
SESSION_TTL_HOURS = 12
RATE_LIMIT_WINDOW_MINUTES = 15
RATE_LIMIT_MAX_PER_USER_IP = 5
RATE_LIMIT_MAX_PER_IP = 15
MIN_PASSWORD_LENGTH = 8

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,40}$")
_HASHER = PasswordHasher()

AUTH_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('owner', 'network_manager', 'manager', 'staff')),
        outlets_json TEXT NOT NULL,
        is_active INTEGER NOT NULL DEFAULT 1,
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL,
        created_at_utc TEXT NOT NULL,
        expires_at_utc TEXT NOT NULL,
        revoked_at_utc TEXT,
        FOREIGN KEY (user_id) REFERENCES users (user_id)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS login_attempts (
        attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL COLLATE NOCASE,
        client_ip TEXT NOT NULL,
        succeeded INTEGER NOT NULL,
        attempted_at_utc TEXT NOT NULL
    );
    """,
    "CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions (user_id);",
    "CREATE INDEX IF NOT EXISTS idx_login_attempts_ip_user_time ON login_attempts (client_ip, username, attempted_at_utc);",
)


class AuthError(Exception):
    """Base authentication error."""


class RateLimitError(AuthError):
    """Raised when login rate limit is exceeded."""

    def __init__(self, message: str, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


@dataclass(frozen=True)
class AuthUser:
    user_id: int
    username: str
    display_name: str
    role: Role
    outlets: tuple[str, ...]
    is_active: bool

    def can_access_outlet(self, outlet_id: str) -> bool:
        if self.role in ("owner", "network_manager") or "*" in self.outlets:
            return True
        return str(outlet_id) in self.outlets

    def allowed_outlets_list(self) -> list[str]:
        if self.role in ("owner", "network_manager") or "*" in self.outlets:
            return list(VALID_OUTLETS)
        return list(self.outlets)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "outlets": self.allowed_outlets_list(),
        }


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def cookie_secure_flag() -> bool:
    return os.environ.get("KITCHENIQ_COOKIE_SECURE", "").strip() in ("1", "true", "TRUE", "yes")


class AuthStore:
    def __init__(self, sqlite_path: Path = DEFAULT_AUTH_DB) -> None:
        self.sqlite_path = Path(sqlite_path)
        self._init_db()

    def _init_db(self) -> None:
        self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.sqlite_path) as conn:
            for stmt in AUTH_DDL:
                conn.execute(stmt)
            conn.commit()
        self._migrate_role_check_if_needed()

    def _migrate_role_check_if_needed(self) -> Path | None:
        """Safely migrate legacy users CHECK constraint to include 'network_manager'.

        Backs up ``auth_v1.sqlite`` FIRST before modifying schema and preserves all
        existing users, password hashes, sessions, and login_attempts unchanged.
        """
        with sqlite3.connect(self.sqlite_path) as conn:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
            ).fetchone()
            ddl = str(row[0] or "") if row else ""
            if not ddl or "'network_manager'" in ddl:
                return None

        # Create verified backup file BEFORE any DDL change
        stamp = _now_utc().strftime("%Y%m%dT%H%M%SZ")
        backup_path = self.sqlite_path.with_name(f"{self.sqlite_path.name}.bak.{stamp}")
        shutil.copy2(self.sqlite_path, backup_path)

        with sqlite3.connect(self.sqlite_path) as conn:
            conn.execute("PRAGMA foreign_keys = OFF;")
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    CREATE TABLE users_new (
                        user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                        display_name TEXT NOT NULL,
                        password_hash TEXT NOT NULL,
                        role TEXT NOT NULL CHECK (role IN ('owner', 'network_manager', 'manager', 'staff')),
                        outlets_json TEXT NOT NULL,
                        is_active INTEGER NOT NULL DEFAULT 1,
                        created_at_utc TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    INSERT INTO users_new (
                        user_id, username, display_name, password_hash, role,
                        outlets_json, is_active, created_at_utc, updated_at_utc
                    )
                    SELECT
                        user_id, username, display_name, password_hash, role,
                        outlets_json, is_active, created_at_utc, updated_at_utc
                    FROM users;
                    """
                )
                conn.execute("DROP TABLE users;")
                conn.execute("ALTER TABLE users_new RENAME TO users;")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.execute("PRAGMA foreign_keys = ON;")
        return backup_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _row_to_user(self, row: sqlite3.Row) -> AuthUser:
        outlets = tuple(str(o) for o in json.loads(str(row["outlets_json"])))
        return AuthUser(
            user_id=int(row["user_id"]),
            username=str(row["username"]),
            display_name=str(row["display_name"]),
            role=str(row["role"]),  # type: ignore[arg-type]
            outlets=outlets,
            is_active=bool(row["is_active"]),
        )

    def has_owner(self) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM users WHERE role = 'owner' AND is_active = 1 LIMIT 1"
            ).fetchone()
        return row is not None

    def create_user(
        self,
        *,
        username: str,
        display_name: str,
        password: str,
        role: Role,
        outlets: list[str] | tuple[str, ...] | None = None,
        allow_multiple_owners: bool = False,
    ) -> AuthUser:
        uname = (username or "").strip()
        if not _USERNAME_RE.match(uname):
            raise ValueError("Username must be 3–40 chars (letters, numbers, '.', '_', '-').")
        dname = (display_name or "").strip() or uname
        if len(password or "") < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
        if role not in ALLOWED_ROLES:
            raise ValueError(f"Invalid role '{role}'. Must be one of: {', '.join(ALLOWED_ROLES)}.")

        if role == "owner":
            if not allow_multiple_owners and self.has_owner():
                raise ValueError("An owner account already exists. Use reset-password instead.")
            norm_outlets = ["*"]
        elif role == "network_manager":
            norm_outlets = ["*"]
        else:
            raw_outlets = [str(o).strip().upper() for o in (outlets or []) if str(o).strip()]
            if not raw_outlets:
                raise ValueError(f"At least one outlet is required for role '{role}'.")
            bad = [o for o in raw_outlets if o not in VALID_OUTLETS]
            if bad:
                raise ValueError(f"Unknown outlet(s): {', '.join(bad)}. Valid: {', '.join(VALID_OUTLETS)}.")
            norm_outlets = sorted(set(raw_outlets))

        pw_hash = _HASHER.hash(password)
        ts = _now_utc().isoformat()
        try:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, display_name, password_hash, role, outlets_json, is_active, created_at_utc, updated_at_utc)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (uname, dname, pw_hash, role, json.dumps(norm_outlets), ts, ts),
                )
                uid = int(cur.lastrowid)
                conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"Username '{uname}' already exists.") from exc

        return AuthUser(
            user_id=uid,
            username=uname,
            display_name=dname,
            role=role,
            outlets=tuple(norm_outlets),
            is_active=True,
        )

    def list_users(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT user_id, username, display_name, role, outlets_json, is_active, created_at_utc FROM users ORDER BY user_id"
            ).fetchall()
        return [
            {
                "user_id": int(r["user_id"]),
                "username": str(r["username"]),
                "display_name": str(r["display_name"]),
                "role": str(r["role"]),
                "outlets": json.loads(str(r["outlets_json"])),
                "is_active": bool(r["is_active"]),
                "created_at_utc": str(r["created_at_utc"]),
            }
            for r in rows
        ]

    def get_user_by_username(self, username: str) -> AuthUser | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? LIMIT 1",
                (username.strip(),),
            ).fetchone()
        return self._row_to_user(row) if row else None

    def reset_password(self, *, username: str, new_password: str) -> AuthUser:
        if len(new_password or "") < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
        pw_hash = _HASHER.hash(new_password)
        ts = _now_utc().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? LIMIT 1",
                (username.strip(),),
            ).fetchone()
            if row is None:
                raise ValueError(f"User '{username}' not found.")
            uid = int(row["user_id"])
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at_utc = ? WHERE user_id = ?",
                (pw_hash, ts, uid),
            )
            # Immediately revoke all active sessions for this user!
            conn.execute(
                "UPDATE sessions SET revoked_at_utc = ? WHERE user_id = ? AND revoked_at_utc IS NULL",
                (ts, uid),
            )
            conn.commit()
            return self._row_to_user(row)

    def _check_rate_limit(self, *, username: str, client_ip: str) -> None:
        cutoff = (_now_utc() - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)).isoformat()
        with self._connect() as conn:
            user_fails = conn.execute(
                """
                SELECT COUNT(*) AS cnt, MIN(attempted_at_utc) AS oldest
                FROM login_attempts
                WHERE client_ip = ? AND username = ? AND succeeded = 0 AND attempted_at_utc >= ?
                """,
                (client_ip, username.strip(), cutoff),
            ).fetchone()
            ip_fails = conn.execute(
                """
                SELECT COUNT(*) AS cnt, MIN(attempted_at_utc) AS oldest
                FROM login_attempts
                WHERE client_ip = ? AND succeeded = 0 AND attempted_at_utc >= ?
                """,
                (client_ip, cutoff),
            ).fetchone()

        def _retry_after(oldest_iso: str | None) -> int:
            if not oldest_iso:
                return RATE_LIMIT_WINDOW_MINUTES * 60
            try:
                oldest = datetime.fromisoformat(oldest_iso)
                until = oldest + timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
                return max(1, int((until - _now_utc()).total_seconds()))
            except ValueError:
                return RATE_LIMIT_WINDOW_MINUTES * 60

        if int(user_fails["cnt"]) >= RATE_LIMIT_MAX_PER_USER_IP:
            raise RateLimitError(
                "Too many failed login attempts. Please wait and try again.",
                retry_after_seconds=_retry_after(user_fails["oldest"]),
            )
        if int(ip_fails["cnt"]) >= RATE_LIMIT_MAX_PER_IP:
            raise RateLimitError(
                "Too many failed login attempts from this address. Please wait and try again.",
                retry_after_seconds=_retry_after(ip_fails["oldest"]),
            )

    def _record_attempt(self, *, username: str, client_ip: str, succeeded: bool) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO login_attempts (username, client_ip, succeeded, attempted_at_utc)
                VALUES (?, ?, ?, ?)
                """,
                (username.strip(), client_ip, 1 if succeeded else 0, _now_utc().isoformat()),
            )
            conn.commit()

    def authenticate(
        self,
        *,
        username: str,
        password: str,
        client_ip: str = "127.0.0.1",
    ) -> AuthUser:
        uname = (username or "").strip()
        self._check_rate_limit(username=uname, client_ip=client_ip)

        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ? LIMIT 1",
                (uname,),
            ).fetchone()

        if row is None or not bool(row["is_active"]):
            self._record_attempt(username=uname, client_ip=client_ip, succeeded=False)
            raise AuthError("Invalid username or password.")

        stored_hash = str(row["password_hash"])
        try:
            _HASHER.verify(stored_hash, password or "")
        except (VerifyMismatchError, VerificationError, InvalidHashError) as exc:
            self._record_attempt(username=uname, client_ip=client_ip, succeeded=False)
            raise AuthError("Invalid username or password.") from exc

        if _HASHER.check_needs_rehash(stored_hash):
            new_hash = _HASHER.hash(password)
            with self._connect() as conn:
                conn.execute(
                    "UPDATE users SET password_hash = ?, updated_at_utc = ? WHERE user_id = ?",
                    (new_hash, _now_utc().isoformat(), int(row["user_id"])),
                )
                conn.commit()

        self._record_attempt(username=uname, client_ip=client_ip, succeeded=True)
        return self._row_to_user(row)

    def create_session(self, *, user_id: int, ttl_hours: int = SESSION_TTL_HOURS) -> tuple[str, str]:
        raw_token = secrets.token_urlsafe(32)
        tok_hash = _hash_token(raw_token)
        now = _now_utc()
        exp = now + timedelta(hours=ttl_hours)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, created_at_utc, expires_at_utc, revoked_at_utc)
                VALUES (?, ?, ?, ?, NULL)
                """,
                (tok_hash, user_id, now.isoformat(), exp.isoformat()),
            )
            conn.commit()
        return raw_token, exp.isoformat()

    def get_user_for_token(self, raw_token: str | None) -> AuthUser | None:
        if not raw_token:
            return None
        tok_hash = _hash_token(raw_token)
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT s.expires_at_utc, s.revoked_at_utc, u.*
                FROM sessions s
                JOIN users u ON u.user_id = s.user_id
                WHERE s.token_hash = ?
                LIMIT 1
                """,
                (tok_hash,),
            ).fetchone()
        if row is None or row["revoked_at_utc"] is not None or not bool(row["is_active"]):
            return None
        try:
            exp = datetime.fromisoformat(str(row["expires_at_utc"]))
        except ValueError:
            return None
        if exp <= _now_utc():
            return None
        return self._row_to_user(row)

    def revoke_session(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        tok_hash = _hash_token(raw_token)
        with self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET revoked_at_utc = ? WHERE token_hash = ? AND revoked_at_utc IS NULL",
                (_now_utc().isoformat(), tok_hash),
            )
            conn.commit()
