"""Join a local failure report to readable source and emit offline locator probes."""
import argparse
import ast
from copy import deepcopy
import json
from pathlib import Path
import runpy
import shutil
import xml.etree.ElementTree as ET

TOOLS = Path(__file__).with_name("web_locators.py")
WEB = runpy.run_path(str(TOOLS))
CORE = WEB["CORE"]


def source_key(root, report):
    module, _, line = report["site"].rpartition(":")
    parts = module.split(".")
    if (parts[0] not in ("xbot_robot", "xbot_extensions") or not line.isdecimal()
            or not all(p.isidentifier() for p in parts)):
        raise ValueError("Invalid module or source line")
    path = root.joinpath(*parts).with_suffix(".py")
    if path.resolve() != path:
        raise ValueError("Linked source not supported")
    matches = [n for n in ast.walk(ast.parse(path.read_bytes())) if isinstance(n, ast.Call)
               and n.lineno == int(line) and ast.unparse(n.func) == "xbot_visual.web." + report["operation"]]
    if len(matches) != 1:
        raise ValueError("No unique operation at source line. Check the original project version.")
    refs = [k.value for k in matches[0].keywords if k.arg in ("selector", "element")
            and isinstance(k.value, ast.Call) and ast.unparse(k.value.func) == "package.selector"]
    if len(refs) != 1 or len(refs[0].args) != 1 or refs[0].keywords:
        raise ValueError("Operation has no single static package.selector reference")
    key = ast.literal_eval(refs[0].args[0])
    if not isinstance(key, str):
        raise ValueError("Expected a selector name")
    return path, key


def selector(root, path, key):
    library, sep, identifier = key.partition(">")
    if sep and WEB["LIBRARY"].fullmatch(library):
        xml = root / "xbot_selectors" / library / "selectorsV2.xml"
        field, lookup = "id", identifier
    else:
        library = None
        xml = path.with_name("selectorsV2.xml")
        field, lookup = "name", key
    if xml.resolve() != xml:
        raise ValueError("Linked repository not supported")
    hints = {}
    catalog = WEB["read_xml"](xml, library, hints)
    if key not in catalog["locators"]:
        raise ValueError(catalog["issues"].get(key, "Selector missing"))
    nodes = [n for n in ET.parse(xml).iter("selector") if n.get(field) == lookup]
    if len(nodes) != 1:
        raise ValueError("Ambiguous XML selector")
    return xml, nodes[0], hints[key]


def target(node):
    return [n for n in node.findall("web") if n.get(CORE+"selected", "true").lower() != "false"][-1]


def proposals(report, node, hints):
    original = WEB["compile_one"](node)
    reason = report["reason"]
    if reason not in ("no_match", "multiple_matches"):
        return [], "先检查动态变量、页面状态和前置操作，暂不改写定位。"
    if any(step.get("frame") for step in original):
        return [], "需在目标框架内单独核对。"
    if reason == "no_match" and report.get("failed_step") != len(original):
        return [], "父级定位已失败，先核对父容器。"
    if reason == "multiple_matches" and len(report.get("steps", [])) != len(original):
        return [], "报告层级与 XML 不一致，请核对工程版本。"
    candidates = report.get("candidates", [])
    field = "distinct_in_matches" if reason == "multiple_matches" else "attributes"
    observed = {a for item in candidates for a in item.get(field, [])}
    attrs = target(node).attrib
    def short(key):
        return key.rsplit("}", 1)[-1]
    existing = {short(k) for k in attrs}
    drop = [None] if reason == "multiple_matches" else [
        k for k in attrs if not k.startswith(CORE) and short(k) not in ("index", "index-of-type")]
    result = []
    for attr, val in hints:
        if attr not in observed or attr in existing:
            continue
        for old in drop:
            copy = deepcopy(node)
            last = target(copy)
            if old:
                del last.attrib[old]
            last.set(attr, val)
            steps = WEB["compile_one"](copy)
            item = dict(remove=short(old) if old else None, add=attr, steps=steps)
            if item not in result:
                result.append(item)
    if not result:
        return [], "没有可交叉验证的候选属性。请核对 XML、页面样本与变量。"
    return result, "逐项核对目标和属性稳定性。替换动态条件可能丢失业务含义，需跨多条数据复测。"


PROBE = """
import argparse
import json
import os
from pathlib import Path
from web_locators import locate


def check(page, expected, variables=None):
    reference = page.locator("css=" + expected)
    if reference.count() != 1 or not reference.is_visible():
        raise ValueError("Expected one visible reference element")
    handle = reference.element_handle()
    results = []
    for i, item in enumerate(CANDIDATES, 1):
        try:
            match = locate(page, {"locators":{"probe":item["steps"]}}, "probe", variables)
            count = match.count()
            same = count == 1 and match.evaluate("(node, ref) => node === ref", handle)
            results.append(dict(candidate=i, matches=count, verified=same))
        except ValueError:
            results.append(dict(candidate=i, verified=False, reason="missing or invalid variable"))
    return results


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    parser = argparse.ArgumentParser()
    parser.add_argument("html", type=Path)
    parser.add_argument("--expected", required=True)
    parser.add_argument("--variables", type=Path)
    args = parser.parse_args()
    variables = json.loads(args.variables.read_text(encoding="utf-8-sig")) if args.variables else {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PW_CHANNEL") or None)
        ctx = browser.new_context(java_script_enabled=False, offline=True, service_workers="block")
        ctx.route("**/*", lambda route: route.abort())
        page = ctx.new_page()
        page.set_default_timeout(3000)
        page.set_content(args.html.read_text(encoding="utf-8-sig"), wait_until="domcontentloaded")
        results = check(page, args.expected, variables)
        browser.close()
    print(json.dumps(results, indent=2))
    raise SystemExit(0 if any(r["verified"] for r in results) else 1)
"""


def generate(source, report_file, output):
    root = source.resolve(strict=True)
    if root.name == "xbot_robot":
        root = root.parent
    if output.resolve().is_relative_to(root):
        raise ValueError("Choose a fresh output outside the source project")
    report = json.loads(report_file.read_text(encoding="utf-8-sig"))
    path, key = source_key(root, report)
    xml, node, hints = selector(root, path, key)
    items, advice = proposals(report, node, hints)
    output.mkdir(parents=True, exist_ok=False)
    lines = ["# 定位修复建议（未验证）", "", "原工程应与生成诊断的版本一致。",
             "源码 " + report["site"], "操作 " + report["operation"],
             "元素库 " + xml.relative_to(root).as_posix(), "元素键 " + key, "", advice, ""]
    for idx, item in enumerate(items, 1):
        action = "替换 " + item["remove"] + " 为 " if item["remove"] else "增加 "
        lines.append(f"{idx}. {action}{item['add']}")
    if items:
        lines.extend(["", "运行前检查候选代码中的 XML 属性值，使用脱敏样本和独立确认的 CSS。",
                      '在本目录运行 python candidates.py page.html --expected "#target"。',
                      "需要保留的动态变量可通过 --variables variables.json 提供。只验证样本，不执行页面操作。"])
        (output/"candidates.py").write_text("CANDIDATES = " + repr(items) + "\n" + PROBE, encoding="utf-8")
        shutil.copyfile(TOOLS, output/"web_locators.py")
    (output/"repair.md").write_text("\n\n".join(lines), encoding="utf-8")
    return len(items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("source", "report", "output"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    print("Unverified candidates:", generate(args.source, args.report, args.output))
