"""Portable helpers for translated data operations. Standard library only."""
from datetime import datetime, timedelta
import json
import operator
from pathlib import Path
import re
import time
import os
import tempfile
from types import SimpleNamespace


def special_dir(ctx, name):
    if name in ctx.directories:
        path = Path(ctx.directories[name])
    elif name == "TEMP":
        path = Path(tempfile.gettempdir())
    elif name == "DesktopDirectory":
        path = Path.home() / "Desktop"
        if os.name == "nt":
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                    path = Path(os.path.expandvars(winreg.QueryValueEx(handle, "Desktop")[0]))
            except FileNotFoundError:
                pass
    else:
        raise ValueError("Unsupported special directory")
    if not path.is_dir():
        raise NotADirectoryError(path)
    return str(path.resolve())


def file_parts(path):
    p = Path(path)
    return SimpleNamespace(file_name=p.name, file_name_without_extension=p.stem,
                           file_extension=p.suffix, directory_name=str(p.parent))


def find_files(path, patterns, is_sort, sort_by, sort_way):
    folder = Path(path).resolve(strict=True)
    items = [p for p in folder.iterdir() if p.is_file() and
             (patterns in ("*", "*.*") or p.match(patterns))]
    if is_sort:
        def key(p):
            if sort_by == "name":
                return p.name.casefold(), p.name
            info = p.stat()
            created = getattr(info, "st_birthtime", None)
            if created is None and os.name != "nt":
                raise ValueError("Creation time unavailable on this filesystem")
            return (created if created is not None else info.st_ctime), p.name
        items.sort(key=key, reverse=sort_way == "decrease")
    return [str(p) for p in items]


def writable(ctx, path):
    root = ctx.file_root
    if root is None or not root.is_dir() or root == root.parent:
        raise PermissionError("Pass a dedicated file_root directory to enable file changes")
    source = Path(path)
    if source.is_symlink() or getattr(source, "is_junction", lambda: False)():
        raise PermissionError("Links cannot be changed")
    resolved = source.resolve(strict=True)
    if resolved == root or not resolved.is_relative_to(root):
        raise PermissionError("Path outside file_root")
    return resolved


def make_dir(ctx, parent, name):
    if not isinstance(name, str) or not name or name in (".", "..") or any(c in name for c in "/\\:"):
        raise ValueError("Expected a single folder name")
    folder = Path(parent).resolve(strict=True)
    root = ctx.file_root
    if root is None or root == root.parent or not folder.is_relative_to(root):
        raise PermissionError("Folder outside file_root")
    dest = folder / name
    dest.mkdir()
    return str(dest)


def remove_files(ctx, paths):
    items = paths if isinstance(paths, (list, tuple)) else [paths]
    files = [writable(ctx, item) for item in items]
    if any(not p.is_file() for p in files) or len(set(files)) != len(files):
        raise ValueError("Expected distinct regular files")
    for source in files:
        recovery = Path(tempfile.mkdtemp(prefix=".removed-", dir=source.parent))
        source.rename(recovery / source.name)


def variable(value, value_type="any"):
    if value_type == "any" or value is None:
        return value
    if value_type == "bool" and isinstance(value, str):
        if value.lower() not in ("true", "false"):
            raise ValueError("Unsupported Boolean spelling")
        return value.lower() == "true"
    kind = {"str": str, "int": int, "float": float, "list": list, "dict": dict, "bool": bool}[value_type]
    return value if isinstance(value, kind) else kind(value)


def test(operand1, operator, operand2=None, operator_options="{}"):
    a, b = operand1, operand2
    options = json.loads(operator_options) if isinstance(operator_options, str) else operator_options
    if operator in ("empty value", "not empty value"):
        flags = options.get("values", "None,Empty,Blank").split(",")
        empty = (a is None and "None" in flags or
                 isinstance(a, (str, list, tuple, set, dict)) and not a and "Empty" in flags or
                 isinstance(a, str) and a.isspace() and "Blank" in flags)
        return empty if operator == "empty value" else not empty
    if operator in ("is true", "is false", "is none"):
        return a is {"is true": True, "is false": False, "is none": None}[operator]
    if str(options.get("ignoreCase", False)).lower() == "true":
        if isinstance(a, str):
            a = a.casefold()
        if isinstance(b, str):
            b = b.casefold()
    if operator in ("in", "not in"):
        return (b in a) == (operator == "in")
    if operator == "starts with":
        return a.startswith(b)
    if type(a) in (int, float) and isinstance(b, str):
        try:
            b = int(b) if re.fullmatch(r"[+-]?\d+", b) else float(b)
        except ValueError:
            pass
    return COMPARISONS[operator](a, b)


COMPARISONS = {"==": operator.eq, "!=": operator.ne, "<": operator.lt,
               "<=": operator.le, ">": operator.gt, ">=": operator.ge}


def delimiter(delimiter_way, standard_delimiter="space", num_standard_delimiter=1, custom_delimiter=""):
    if delimiter_way == "no":
        return ""
    if delimiter_way == "custom":
        return custom_delimiter
    if delimiter_way != "standard":
        raise ValueError("Unknown delimiter")
    return {"new_line": "\n", "space": " "}[standard_delimiter] * int(num_standard_delimiter)


def split_text(text_to_split, is_regular_expression=False, remove_empty=False, **options):
    sep = delimiter(**options)
    parts = re.split(sep, text_to_split) if is_regular_expression else text_to_split.split(sep)
    return [p for p in parts if p] if remove_empty else parts


def join_text(list_to_join, **options):
    return delimiter(**options).join(map(str, list_to_join))


def date(value):
    return value if isinstance(value, datetime) else datetime.fromisoformat(value)


def timestamp(value, level):
    return int(date(value).timestamp() * {"second": 1, "millisecond": 1000}[level])


def from_timestamp(value, level, as_text):
    result = datetime.fromtimestamp(float(value) / {"second": 1, "millisecond": 1000}[level])
    return result, result.strftime("%Y-%m-%d %H:%M:%S") if as_text else None


def offset(value, direction, duration, unit, as_text):
    change = {"increase": 1, "decrease": -1}[direction] * float(duration)
    result = date(value) + timedelta(**{unit + "s": change})
    return result, result.strftime("%Y-%m-%d %H:%M:%S") if as_text else None


def set_item(container, key, value):
    container[key] = value


def read_text(path, encoding):
    return Path(path).read_text(encoding=encoding)


def parse_json(text):
    return json.loads(text)


def dump_json(value):
    return json.dumps(value, ensure_ascii=False)


def wait(seconds, ctx=None):
    if ctx is not None and ctx.monitors:
        next(iter(ctx.monitors)).wait_for_timeout(float(seconds) * 1000)
    else:
        time.sleep(float(seconds))


def extract_content(text, pattern, first, ignore_case):
    regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    index = 1 if regex.groups else 0
    values = (match.group(index) or "" for match in regex.finditer(text))
    return next(values, "") if first else list(values)


def range_iterator(start, stop, step, inclusive=True):
    def integer(raw):
        if type(raw) is int or isinstance(raw, str) and re.fullmatch(r"[+-]?\d+", raw.strip()):
            return int(raw)
        raise ValueError("Expected an integer loop argument")

    first, end, stride = map(integer, (start, stop, step))
    if not stride:
        raise ValueError("Loop step cannot be zero")
    if inclusive:
        end += 1 if stride > 0 else -1
    return range(first, end, stride)
