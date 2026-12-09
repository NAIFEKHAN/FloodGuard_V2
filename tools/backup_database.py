"""Create a consistent online backup of the FloodGuard SQLite database."""

from __future__ import annotations

import argparse
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from backend.app import admin_store


def create_backup(source: Path, destination_dir: Path) -> Path:
    if not source.is_file():
        raise FileNotFoundError(f"Database file not found: {source}")
    destination_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = destination_dir / f"{source.stem}-{stamp}{source.suffix or '.sqlite3'}"
    with sqlite3.connect(source, timeout=15) as src_conn:
        with sqlite3.connect(backup_path) as dst_conn:
            src_conn.backup(dst_conn)
    return backup_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        default=admin_store.database_path(),
        help="Path to the source SQLite database.",
    )
    parser.add_argument(
        "--dest-dir",
        type=Path,
        default=Path("data/backups"),
        help="Directory where the backup file will be written.",
    )
    args = parser.parse_args()
    backup_file = create_backup(args.source, args.dest_dir)
    print(f"Created SQLite backup: {backup_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
