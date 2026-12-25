"""Local Bitable subset for replay. No HTTP transport or credentials."""
from contextlib import closing
import json
import sqlite3
import uuid


class LocalTable:
    def __init__(self, path):
        if str(path) == ":memory:":
            raise ValueError("Use a dedicated SQLite file")
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS bitable_rows (
                base TEXT NOT NULL, row_id TEXT NOT NULL, fields TEXT NOT NULL,
                PRIMARY KEY(base, row_id))""")

    def __call__(self, path, query, payload):
        base, action = path.rsplit("/", 1)
        with closing(sqlite3.connect(self.path)) as db, db:
            if action == "search":
                items = []
                filters = payload.get("filter", {}).get("conditions", [])
                for rid, raw in db.execute("SELECT row_id,fields FROM bitable_rows WHERE base=? ORDER BY rowid", (base,)):
                    data = json.loads(raw)
                    if not all(str(data.get(c["field_name"], "")) == c["value"][0] for c in filters):
                        continue
                    if payload.get("field_names"):
                        data = {k: data[k] for k in payload["field_names"] if k in data}
                    items.append({"record_id": rid, "fields": data})
                start = int(query.get("page_token", "0"))
                end = start + query["page_size"]
                return {"items": items[start:end], "has_more": end < len(items), "page_token": str(end)}
            if action not in {"batch_create", "batch_update", "batch_delete"}:
                raise ValueError("Unsupported local operation")
            db.execute("BEGIN IMMEDIATE")
            results = []
            for item in payload["records"]:
                if action == "batch_create":
                    rid = "local_" + uuid.uuid4().hex
                    data = item["fields"]
                    db.execute("INSERT INTO bitable_rows VALUES(?,?,?)", (base, rid, json.dumps(data)))
                elif action == "batch_delete":
                    cursor = db.execute("DELETE FROM bitable_rows WHERE base=? AND row_id=?", (base, item))
                    if cursor.rowcount != 1:
                        raise KeyError("Missing row")
                    results.append({"record_id": item, "deleted": True})
                    continue
                else:
                    rid = item["record_id"]
                    row = db.execute("SELECT fields FROM bitable_rows WHERE base=? AND row_id=?", (base, rid)).fetchone()
                    if row is None:
                        raise KeyError("Missing row")
                    data = json.loads(row[0])
                    data.update(item["fields"])
                    db.execute("UPDATE bitable_rows SET fields=? WHERE base=? AND row_id=?",
                               (json.dumps(data), base, rid))
                results.append({"record_id": rid, "fields": data})
            return {"records": results}
