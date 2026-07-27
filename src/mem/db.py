"""Low-level sqlite connection helper shared by every mem database (index.db,
ops.db, ...): consistent pragmas, Row access by column name.
"""
import sqlite3
from pathlib import Path


def connect(path: Path | str) -> sqlite3.Connection:
    # check_same_thread=False: HTTP dispatches off another thread (writes
    # stay safe via MemService's single-writer lock).
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn
