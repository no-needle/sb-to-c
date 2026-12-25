"""Independent Feishu Bitable adapter. Requires a separately authorized token."""
import json
import os
import re
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def required(name):
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"Missing environment variable {name}")
    return value


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Invalid Bitable identifier")
    return value


def _request(path, query, payload=None):
    url = "https://open.feishu.cn/open-apis/bitable/v1/apps/" + path
    if query:
        url += "?" + urlencode(query)
    headers = {"Authorization": "Bearer " + required("FEISHU_ACCESS_TOKEN"),
               "Content-Type": "application/json; charset=utf-8"}
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
    with urlopen(Request(url, data=body, headers=headers), timeout=30) as response:
        result = json.load(response)
    if result.get("code") != 0:
        raise RuntimeError(f"Feishu error code {result.get('code')}")
    return result["data"]


def list_tables(app_token):
    path = identifier(app_token) + "/tables"
    return _pages(path)


def search_equal(app_token, table_id, field, value):
    path = identifier(app_token) + "/tables/" + identifier(table_id) + "/records/search"
    payload = {"filter": {"conjunction": "and", "conditions": [
        {"field_name": field, "operator": "is", "value": [value]}]}}
    return _pages(path, payload)[1]


def _pages(path, payload=None):
    query, items, seen = {"page_size": 100}, [], set()
    while True:
        page = _request(path, query, payload)
        items.extend(page.get("items") or [])
        if not page.get("has_more"):
            return len(items), items
        token = page.get("page_token")
        if not token or token in seen:
            raise RuntimeError("Missing or repeated pagination token")
        seen.add(token)
        query = {**query, "page_token": token}


def add_record(app_token, table_id, fields, user_id_type="", *, commit=False):
    path = identifier(app_token) + "/tables/" + identifier(table_id) + "/records"
    if not isinstance(fields, dict) or not fields:
        raise ValueError("Map field names to Feishu API values first")
    payload = {"fields": fields}
    if commit is not True:
        return {"preview": True, "payload": payload}
    query = {"user_id_type": user_id_type} if user_id_type else {}
    return _request(path, query, payload)["record"]


def _simple_field(value):
    if isinstance(value, dict):
        if "link_record_ids" in value:
            return value["link_record_ids"]
        if "value" in value:
            return _simple_field(value["value"])
        if "link" in value or "text" in value:
            return {"text": value.get("text", ""), "link": value.get("link", "")}
    if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
        if all("id" in v for v in value):
            return [{"id": v["id"], "name": v.get("name", "")} for v in value]
        if all("text" in v for v in value):
            return " ".join(v["text"] for v in value)
    return value


def _filter(expression):
    if expression is None or expression == "":
        return {}
    if not isinstance(expression, str):
        raise ValueError("Expected a single field = value condition")
    match = re.fullmatch(r"\s*([^!=<>|&\r\n]+?)\s*=\s*([^=|&\r\n]+?)\s*", expression)
    if not match or not all(v.strip() for v in match.groups()) or re.search(
            r"\b(?:and|or)\b|&&|\|\|", expression, re.I):
        raise ValueError("Only a single equality condition is supported")
    field, text = match.groups()
    return {"filter": {"conjunction": "and", "conditions": [
        {"field_name": field.strip(), "operator": "is", "value": [text.strip()]}]}}


class BatchFailure(RuntimeError):
    def __init__(self, confirmed, pending):
        super().__init__(f"{confirmed} confirmed, {pending} in uncertain batch. Reconcile before retrying.")
        self.confirmed = confirmed
        self.pending = pending


class Bitable:
    """Explicit opt-in. Transport is injectable for offline tests."""
    def __init__(self, *, request=None, commit=False, allow_delete=False, batch_size=100):
        if type(batch_size) is not int or not 1 <= batch_size <= 100:
            raise ValueError("Expected batch_size between 1 and 100")
        self.request = request if request is not None else _request
        self.commit = commit is True
        self.allow_delete = allow_delete is True
        self.batch_size = batch_size

    def search(self, path, args):
        body = _filter(args.get("筛选信息"))
        fields = args.get("返回字段名_list")
        if fields:
            if not isinstance(fields, list) or not all(isinstance(v, str) for v in fields):
                raise ValueError("Expected field name list")
            body["field_names"] = fields
        query = {"page_size": 100, "user_id_type": "user_id"}
        items, seen = [], set()
        while True:
            page = self.request(path + "/search", query, body)
            items.extend(page.get("items") or [])
            if not page.get("has_more"):
                return items
            token = page.get("page_token")
            if not token or token in seen:
                raise RuntimeError("Invalid pagination token")
            seen.add(token)
            query = {**query, "page_token": token}

    def write(self, path, action, records):
        if action not in {"batch_create", "batch_update", "batch_delete"}:
            raise ValueError("Unsupported write operation")
        if not self.commit or (action == "batch_delete" and not self.allow_delete):
            raise PermissionError("Write disabled. Review the request before enabling writes or deletes.")
        if not isinstance(records, list) or not records:
            raise ValueError("Expected nonempty record list")
        ids = set()
        for record in records:
            if action != "batch_delete":
                if not isinstance(record, dict) or not isinstance(record.get("fields"), dict) or not record["fields"]:
                    raise ValueError("Missing record fields")
            if action != "batch_create":
                rid = identifier(record if action == "batch_delete" else record["record_id"])
                if rid in ids:
                    raise ValueError("Duplicate record ID")
                ids.add(rid)
        json.dumps(records, allow_nan=False)
        result = []
        for offset in range(0, len(records), self.batch_size):
            batch = records[offset:offset + self.batch_size]
            try:
                query = {"user_id_type": "user_id"} if action == "batch_update" else {}
                response = self.request(path + "/" + action, query, {"records": batch})
                returned = response["records"]
                if not isinstance(returned, list) or len(returned) != len(batch):
                    raise ValueError("Response count mismatch")
                if not all(isinstance(r, dict) and r.get("record_id") for r in returned):
                    raise ValueError("Missing returned ID")
                if action != "batch_create" and {r["record_id"] for r in returned} != {
                        r if action == "batch_delete" else r["record_id"] for r in batch}:
                    raise ValueError("Returned record IDs differ")
                if action == "batch_delete" and not all(r.get("deleted") is True for r in returned):
                    raise ValueError("Deletion not confirmed")
                result.extend(returned)
            except Exception as exc:
                raise BatchFailure(len(result), len(batch)) from exc
        return result

    def run(self, operation, args):
        app = identifier(args["app"])
        table = identifier(args["table"])
        path = f"{app}/tables/{table}/records"
        if operation in {"raw", "simplified"}:
            records = self.search(path, args)
            if operation == "raw":
                return records
            rows = []
            for record in records:
                row = {k: _simple_field(v) for k, v in record["fields"].items()
                       if not args.get("返回字段名_list") or k in args["返回字段名_list"]}
                if args["输出记录ID"]:
                    row["记录id"] = record["record_id"]
                rows.append(row)
            return rows
        if operation == "create":
            if not isinstance(args["新增列表"], list):
                raise ValueError("Expected field dictionary list")
            records = self.write(path, "batch_create", [{"fields": v} for v in args["新增列表"]])
        elif operation == "delete":
            records = self.write(path, "batch_delete", args["待删除ID列表"])
        elif operation == "update":
            records = self.write(path, "batch_update", args["更新数据"])
        elif operation == "single":
            records = self.write(path, "batch_update", [
                {"record_id": args["记录ID"], "fields": args["更新数据"]}])
            return {"success": True, "code": 0, "data": {"record": records[0]}}
        else:
            raise ValueError("Unsupported Bitable operation")
        return {"success": True, "code": 0, "data": {"records": records}}


def dispatch(ctx, site, operation, args):
    config = getattr(ctx, "bitable", {}).get(site)
    if not config or config.get("operation") != operation:
        raise PermissionError("Configure an authorized Bitable adapter for " + site)
    for name in ("app", "table"):
        if args[name] is None:
            args[name] = config[name]
        elif name in config and config[name] != args[name]:
            raise PermissionError("Unexpected Bitable destination at " + site)
    return config["client"].run(operation, args)
