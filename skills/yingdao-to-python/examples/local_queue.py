"""Local queue only. Every worker opens a separate database connection."""
import json
import sqlite3
import uuid
from contextlib import closing


class LocalQueue:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id INTEGER PRIMARY KEY, queue TEXT NOT NULL, payload TEXT NOT NULL,
            state TEXT DEFAULT 'pending', receipt TEXT, result TEXT)""")

    def enqueue(self, queue, payload):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("INSERT INTO jobs(queue,payload) VALUES (?,?)",
                              (queue, json.dumps(payload))).lastrowid

    def dequeue(self, queue):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,payload FROM jobs WHERE queue=? AND state='pending' ORDER BY id LIMIT 1",
                             (queue,)).fetchone()
            if row is None:
                return None
            receipt = uuid.uuid4().hex
            db.execute("UPDATE jobs SET state='running',receipt=? WHERE id=?", (receipt, row[0]))
            return {"id": row[0], "payload": json.loads(row[1]), "receipt": receipt}

    def update_item(self, item, state, result=None):
        if state not in {"done", "failed"}:
            raise ValueError("Expected done or failed")
        with closing(sqlite3.connect(self.path)) as db, db:
            changed = db.execute("""UPDATE jobs SET state=?,result=?,receipt=NULL
              WHERE id=? AND receipt=? AND state='running'""",
              (state, json.dumps(result), item["id"], item["receipt"]))
            if not changed.rowcount:
                raise ValueError("No matching running item")
