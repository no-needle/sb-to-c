"""Read-only AST audit. Reports call names and sites, never argument values."""
import ast
import argparse
import collections
import json
import os
import re
from functools import lru_cache
from pathlib import Path
import warnings


def category(name):
    if ".workqueue." in name:
        return "工作队列，单机可用 SQLite"
    if ".email." in name or ".ocr." in name:
        return "邮件或识别，核对服务依赖"
    if ".ipaas." in name:
        return "iPaaS 连接器"
    if ".decrypt" in name:
        return "改用新环境变量"
    if ".get_app_params" in name:
        return "应用参数"
    if ".web_service." in name:
        return "外部网络服务"
    if any(x in name for x in (".win32.", ".image.", ".dialog.", ".system.", ".image_selector")):
        return "桌面相关，需核对"
    if ".web." in name or name == "package.selector":
        return "浏览器与元素库"
    if ".process." in name:
        return "流程或扩展调度"
    return "运行时或待核对"


@lru_cache(maxsize=256)
def scan(data):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(data)
    aliases = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                if isinstance(n, ast.ImportFrom):
                    aliases[a.asname or a.name] = ((n.module + ".") if n.module else "") + a.name
                elif a.asname:
                    aliases[a.asname] = a.name
    calls = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f, chain = n.func, []
        while isinstance(f, ast.Attribute):
            chain.append(f.attr)
            f = f.value
        if not isinstance(f, ast.Name):
            continue
        base = aliases.get(f.id, f.id)
        if base.split(".")[0] not in {"xbot", "xbot_visual", "xbot_extensions", "package", "xbot_robot"}:
            continue
        name = ".".join([base, *reversed(chain)])
        if name.endswith(".ipaas.run"):
            block = next((k.value for k in n.keywords if k.arg == "_block"), None)
            label = getattr(block.elts[-1], "value", None) if isinstance(block, (ast.Tuple, ast.List)) and block.elts else None
            name += " / " + (label if isinstance(label, str) and label.isidentifier() else "待核实")
        calls.append((name, n.lineno))
    return calls


def sources(app):
    for folder, dirs, files in os.walk(app):
        dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules", "site-packages"}
                   and not re.fullmatch(r"\.?venv[\d.]*", d, re.I)]
        if Path(folder) == app and (app / "xbot_robot").is_dir():
            dirs[:] = [d for d in dirs if d in {"xbot_robot", "xbot_extensions"}]
        for name in sorted(files):
            if name.endswith(".py"):
                yield Path(folder) / name


def report(root):
    root = Path(root).resolve(strict=True)
    if root.name == "xbot_robot":
        root = root.parent
    apps = [root] if (root / "xbot_robot").is_dir() else sorted(p.parent.parent for p in root.glob("*/xbot_robot/package.json")
            if not any(s in p.parent.parent.name.lower() for s in ("backup", "release", "_blank_")))
    if not apps:
        apps = [root]
    counts = collections.defaultdict(collections.Counter)
    sites, errors = [], []
    total = files = 0
    for app in apps:
        pkg = app / "xbot_robot/package.json"
        if pkg.is_file():
            try:
                data = json.loads(pkg.read_text(encoding="utf-8-sig"))
                if data.get("encrypt_bot"):
                    errors.append(f"{app.name} 加密，跳过")
                    continue
                total += len(data.get("flows") or [])
            except (ValueError, OSError):
                errors.append(f"{app.name} 清单无法读取")
                continue
        for p in sources(app):
            rel = p.relative_to(root)
            if {"venv", ".venv", "__pycache__", ".git", "node_modules"}.intersection(rel.parts):
                continue
            if not p.resolve().is_relative_to(root):
                continue
            group = "扩展" if "xbot_extensions" in rel.parts else "应用"
            try:
                calls = scan(p.read_bytes())
                files += 1
            except (SyntaxError, ValueError, OSError, RecursionError) as exc:
                errors.append(f"{rel}:{getattr(exc, 'lineno', '-')} {type(exc).__name__}")
                continue
            for name, line in calls:
                counts[name][group] += 1
                if any(part in name for part in (".ipaas.", ".web_service.", ".get_app_params", ".workqueue.", ".email.", ".ocr.")):
                    sites.append(f"- {name} · {rel}:{line}")
    lines = ["# 影刀调用盘点", "", f"{len(apps)} 个目录，声明 {total} 个流程，解析 {files} 个 Python 文件，{len(counts)} 类调用，{len(errors)} 项需检查。",
             "静态调用点含重复扩展、未执行分支。别名为文件级估计，动态调用和解析失败文件需人工核实。", "",
             "| 方法或动作 | 分类 | 应用 | 扩展 |", "|---|---|---:|---:|"]
    for name, count in sorted(counts.items()):
        lines.append(f"| {name} | {category(name)} | {count['应用']} | {count['扩展']} |")
    return "\n".join(lines + ["", "## 连接器、网络与参数位置", *sites, "", "## 未覆盖文件", *("- " + e for e in errors)]) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = report(args.root)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(result)
