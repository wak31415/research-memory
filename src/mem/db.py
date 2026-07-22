"""Low-level sqlite connection helper shared by every mem database (index.db,
ops.db, ...): consistent pragmas, Row access by column name.
"""
import sqlite3
from pathlib import Path


def connect(path: Path | str) -> sqlite3.Connection:
    # check_same_thread=False: the connection is opened on one thread and used on
    # another (the event loop). Reads are safe WITHOUT a lock only because ALL HTTP
    # handlers are `async def`, so every access runs on the one event-loop thread;
    # the single-writer lock covers writes alone. Any future sync (`def`) route or
    # threadpool-executed caller must add a read lock / per-thread connections first.
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn
