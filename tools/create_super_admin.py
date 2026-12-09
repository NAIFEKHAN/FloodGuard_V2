"""Bootstrap or reset the initial FloodGuard Super Admin account."""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from backend.app import admin_store


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--email",
        default=os.environ.get("SUPER_ADMIN_EMAIL"),
        help="Super Admin email address (or set SUPER_ADMIN_EMAIL).",
    )
    parser.add_argument(
        "--name",
        default=os.environ.get("SUPER_ADMIN_NAME", "FloodGuard Super Admin"),
        help="Super Admin full name (or set SUPER_ADMIN_NAME).",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("SUPER_ADMIN_PASSWORD"),
        help="Super Admin password, >= 10 characters (or set SUPER_ADMIN_PASSWORD).",
    )
    parser.add_argument(
        "--reset-password",
        action="store_true",
        help="Update the password if the Super Admin email already exists.",
    )
    args = parser.parse_args()

    email = (args.email or input("Super Admin email: ")).strip()
    name = (args.name or "FloodGuard Super Admin").strip()
    password = args.password
    if not password:
        password = getpass.getpass("Super Admin password (>= 10 chars): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 2

    try:
        admin = admin_store.create_super_admin(
            email=email,
            full_name=name,
            password=password,
        )
        print(f"Created SUPER_ADMIN {admin['email']} ({admin['admin_id']}).")
        return 0
    except admin_store.DuplicateEmailError:
        if not args.reset_password:
            print(
                "Super Admin with that email already exists. Pass --reset-password to update it.",
                file=sys.stderr,
            )
            return 1
        admin = admin_store.update_super_admin_password(
            email=email,
            password=password,
        )
        print(f"Updated password for SUPER_ADMIN {admin['email']} ({admin['admin_id']}).")
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
