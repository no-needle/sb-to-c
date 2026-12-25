"""Static inventory only. Never import application code."""
import ast
import json
import re
from pathlib import Path
import sys

SKIP = {"venv", ".venv", "__pycache__", ".git", "node_modules"}
DESKTOP = {"win32gui", "pyautogui", "pywinauto", "win32com", "uiautomation", "keyboard"}


def inspect_file(path):
    source = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".json":
        data = json.loads(source)
        if path.name == "package.json" and isinstance(data, dict):
            flows = data.get("flows") or []
            return {"flows": [{k: f[k] for k in ("name", "filename", "id") if k in f}
                              if isinstance(f, dict) else str(f) for f in flows],
                    "encrypted": bool(data.get("encrypt_bot"))}
        return {"keys": list(data)[:30]} if isinstance(data, dict) else {"type": type(data).__name__}
    tree = ast.parse(source)
    functions, calls, imports = [], {}, set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node.name)
        if isinstance(node, ast.Import):
            imports.update(a.name for a in node.names)
        if isinstance(node, ast.ImportFrom):
            imports.add(node.module or ".")
        if isinstance(node, ast.Call):
            parts = []
            fn = node.func
            while isinstance(fn, ast.Attribute):
                parts.append(fn.attr)
                fn = fn.value
            if isinstance(fn, ast.Name):
                parts.append(fn.id)
                calls.setdefault(".".join(reversed(parts)), []).append(node.lineno)
    return dict(functions=functions, imports=sorted(imports), calls=calls,
                desktop_review=sorted(i for i in imports if i.split(".")[0] in DESKTOP))


def inventory(root):
    root = Path(root).resolve(strict=True)
    files = [root] if root.is_file() else root.rglob("*")
    result = {}
    base = root.parent if root.is_file() else root
    for path in files:
        rel = path.relative_to(base)
        if SKIP.intersection(rel.parts) or any(re.fullmatch(r"\.?venv[\d.]*", d, re.I) for d in rel.parts) or not path.is_file() or not path.resolve().is_relative_to(base):
            continue
        if path.suffix.lower() != ".py" and not (path.name == "package.json" or
                path.name.endswith(".flow.json") or (root.is_file() and path.suffix == ".json")):
            continue
        try:
            result[str(rel)] = inspect_file(path)
        except (ValueError, SyntaxError, OSError, RecursionError) as error:
            result[str(rel)] = {"error": type(error).__name__, "line": getattr(error, "lineno", None)}
    return result


if __name__ == "__main__":
    print(json.dumps(inventory(sys.argv[1]), ensure_ascii=True, indent=2))
