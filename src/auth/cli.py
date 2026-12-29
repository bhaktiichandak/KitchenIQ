"""CLI for creating owner/manager/staff accounts and resetting passwords (no default passwords).

Usage:
  python -m src.auth.cli has-owner
  python -m src.auth.cli create-owner
  python -m src.auth.cli create-network-manager --username regionlead
  python -m src.auth.cli create-user --username alice --role manager --outlets OUT01,OUT02
  python -m src.auth.cli reset-password --username alice
  python -m src.auth.cli list-users
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from src.auth.store import ALLOWED_ROLES, DEFAULT_AUTH_DB, MIN_PASSWORD_LENGTH, AuthStore

# Common demo/default passwords checked ONLY locally against stored Argon2id hashes (never printed).
COMMON_DEMO_PASSWORDS: tuple[str, ...] = (
    "password", "password1", "password123", "Password123!",
    "demo1234", "demo12345", "Demo1234!", "DemoPassword123!",
    "admin123", "admin1234", "Admin1234!", "owner1234", "Owner1234!",
    "kitcheniq", "kitcheniq123", "KitchenIQ123!", "12345678", "123456789", "qwerty123",
)


def _prompt_password() -> str:
    while True:
        pw1 = getpass.getpass(f"Password (min {MIN_PASSWORD_LENGTH} chars): ")
        if len(pw1) < MIN_PASSWORD_LENGTH:
            print(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
            continue
        pw2 = getpass.getpass("Confirm password: ")
        if pw1 != pw2:
            print("Passwords did not match. Try again.")
            continue
        return pw1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="KitchenIQ account management CLI")
    parser.add_argument("--db", type=Path, default=DEFAULT_AUTH_DB, help="Path to auth SQLite DB")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("has-owner", help="Exit 0 if an active owner account exists, else 1")
    sub.add_parser("list-users", help="List all accounts (without password hashes)")
    sub.add_parser(
        "check-default-passwords",
        help="Exit 0 if no active account uses a common/default demo password; exit 2 otherwise (never prints secrets)",
    )

    p_owner = sub.add_parser("create-owner", help="Create the owner account interactively")
    p_owner.add_argument("--username", help="Owner username (prompted if omitted)")
    p_owner.add_argument("--display-name", help="Display name (prompted if omitted)")

    p_net = sub.add_parser("create-network-manager", help="Create a read-only network_manager account (all 5 outlets)")
    p_net.add_argument("--username", required=True)
    p_net.add_argument("--display-name", default="")

    p_user = sub.add_parser("create-user", help="Create a manager, staff, or network_manager account")
    p_user.add_argument("--username", required=True)
    p_user.add_argument("--display-name", default="")
    p_user.add_argument("--role", required=True, choices=ALLOWED_ROLES)
    p_user.add_argument("--outlets", default="", help="Comma-separated outlet IDs (e.g. OUT01,OUT02)")

    p_reset = sub.add_parser("reset-password", help="Reset a user's password and revoke active sessions")
    p_reset.add_argument("--username", required=True)

    args = parser.parse_args(argv)
    store = AuthStore(args.db)

    if args.cmd == "has-owner":
        return 0 if store.has_owner() else 1

    if args.cmd == "check-default-passwords":
        hasher = PasswordHasher()
        flagged: list[str] = []
        with store._connect() as conn:
            rows = conn.execute("SELECT username, password_hash FROM users WHERE is_active = 1").fetchall()
        for r in rows:
            pw_hash = str(r["password_hash"])
            for cand in COMMON_DEMO_PASSWORDS:
                try:
                    if hasher.verify(pw_hash, cand):
                        flagged.append(str(r["username"]))
                        break
                except (VerifyMismatchError, InvalidHashError, VerificationError):
                    continue
        if flagged:
            print(f"WEAK_OR_DEFAULT_PASSWORD_DETECTED: {', '.join(flagged)}")
            return 2
        print("OK: No active account uses a known default/common demo password.")
        return 0

    if args.cmd == "list-users":
        users = store.list_users()
        if not users:
            print("No accounts found. Run: python -m src.auth.cli create-owner")
            return 0
        for u in users:
            outlets = ", ".join(u["outlets"])
            state = "active" if u["is_active"] else "disabled"
            print(f"  {u['username']:16s} | {u['role']:15s} | outlets={outlets:18s} | {u['display_name']} ({state})")
        return 0

    if args.cmd == "create-owner":
        if store.has_owner():
            print("An owner account already exists. Use 'reset-password' if needed.")
            return 1
        print("\n=== Create KitchenIQ Owner Account ===")
        username = (args.username or input("Owner username: ")).strip()
        display_name = (args.display_name or input("Display name (optional): ")).strip() or username
        password = _prompt_password()
        try:
            user = store.create_user(
                username=username,
                display_name=display_name,
                password=password,
                role="owner",
            )
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Owner account created: {user.username} ({user.display_name}).")
        return 0

    if args.cmd == "create-network-manager":
        password = _prompt_password()
        try:
            user = store.create_user(
                username=args.username,
                display_name=args.display_name or args.username,
                password=password,
                role="network_manager",
            )
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Read-only network_manager account created: {user.username} (all outlets: {','.join(user.allowed_outlets_list())}).")
        return 0

    if args.cmd == "create-user":
        outlets = [o.strip() for o in args.outlets.split(",") if o.strip()]
        password = _prompt_password()
        try:
            user = store.create_user(
                username=args.username,
                display_name=args.display_name or args.username,
                password=password,
                role=args.role,
                outlets=outlets,
            )
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Account created: {user.username} (role={user.role}, outlets={','.join(user.allowed_outlets_list())}).")
        return 0

    if args.cmd == "reset-password":
        if store.get_user_by_username(args.username) is None:
            print(f"ERROR: User '{args.username}' not found.")
            return 1
        print(f"\n=== Reset Password for '{args.username}' ===")
        password = _prompt_password()
        try:
            store.reset_password(username=args.username, new_password=password)
        except ValueError as exc:
            print(f"ERROR: {exc}")
            return 1
        print(f"Password reset for '{args.username}'. All previous sessions have been revoked.")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
