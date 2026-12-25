"""Compile selectorsV2.xml into reviewable Playwright locator steps without executing input."""
import argparse
import json
from pathlib import Path
import re
from contextlib import contextmanager
import xml.etree.ElementTree as ET

CORE = "{rpa://selector/core}"
OP = "{rpa://selector/operator/"
OPS = {"equal": "=", "contains": "*=", "startsWith": "^=", "endsWith": "$="}


def css_string(value):
    return '"' + re.sub(r'[\x00-\x1f"\\]', lambda m: "\\" + format(ord(m[0]), "x") + " ", value) + '"'


def compile_one(element):
    if element.get("framework") not in {"chrome", "edge", "chromium", "cef"} or element.get("type") != "simple":
        raise ValueError("unsupported framework or selector type")
    steps = []
    for node in element.findall("web"):
        tag = node.get(CORE + "name", "")
        if node.get(CORE + "selected", "true").lower() == "false":
            if tag in {"iframe", "frame"}:
                raise ValueError("unselected frame boundary")
            continue
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*", tag):
            raise ValueError("dynamic or unknown tag")
        step = {"css": tag}
        for key, value in node.attrib.items():
            if key in {CORE + "name", CORE + "selected"}:
                continue
            op = "equal"
            if key.startswith(OP):
                op, key = key[len(OP):].split("}", 1)
            if op not in OPS or not re.fullmatch("[a-zA-Z_][a-zA-Z0-9_-]*", key):
                raise ValueError("unsupported attribute or operator")
            if key == "innerText" and ("text" in step or any(b[0] == key for b in step.get("bindings", []))):
                raise ValueError("multiple text constraints")
            if any(marker in value for marker in ("{{", "${", "#{")):
                match = re.fullmatch(r"\{\{(\w+)\}\}", value)
                if (not match or not match[1].isidentifier() or key.startswith("xbox-")
                        or key in {"index", "index-of-type"}):
                    raise ValueError("unsupported dynamic attribute")
                step.setdefault("bindings", []).append([key, op, match[1]])
                continue
            if key == "innerText":
                step["text"] = [op, value]
            elif key in {"index", "index-of-type"}:
                if op != "equal" or not value.isdecimal():
                    raise ValueError("invalid index")
                pseudo = "nth-child" if key == "index" else "nth-of-type"
                step["css"] += f":{pseudo}({int(value)+1})"
                step["review_index"] = True
            elif key.startswith("xbox-"):
                raise ValueError("runtime attribute")
            else:
                step["css"] += "[" + key + OPS[op] + css_string(value) + "]"
        if tag in {"iframe", "frame"}:
            if "text" in step or any(b[0] == "innerText" for b in step.get("bindings", [])):
                raise ValueError("frame text")
            step["frame"] = True
        steps.append(step)
    if not steps or steps[-1].get("frame"):
        raise ValueError("missing target")
    return steps


LIBRARY = re.compile(r"element_[a-zA-Z0-9_-]+")


def read_xml(path, library=None, hints=None):
    raw = path.read_bytes()
    if b"<!DOCTYPE" in raw.replace(b"\x00", b"").upper():
        raise ValueError("DTD not supported")
    result = {"locators": {}, "issues": {}}
    for i, node in enumerate(ET.fromstring(raw).iter("selector")):
        name = node.get("name") or f"unnamed-{i}"
        if library:
            identifier = node.get("id")
            if not identifier or ">" in identifier:
                result["issues"][f"{library}>?{i}"] = "invalid selector id"
                continue
            name = f"{library}>{identifier}"
        elif ">" in name and LIBRARY.fullmatch(name.split(">", 1)[0]):
            # A qualified reference must never fall back to a local display name.
            continue
        if name in result["locators"] or name in result["issues"]:
            result["locators"].pop(name, None)
            result["issues"][name] = "duplicate id" if library else "duplicate name"
            continue
        try:
            result["locators"][name] = compile_one(node)
            if hints is not None:
                target = [x for x in node.findall("web") if x.get(CORE+"selected", "true").lower() != "false"][-1]
                allowed = ("data-testid", "id", "aria-label", "placeholder", "title", "innerText", "name", "role", "type", "class")
                hints[name] = [(k, opt.get(k)) for k in allowed for opt in target.findall("optional")
                               if opt.get(k, "").strip() and len(opt.get(k)) <= 120
                               and not any(mark in opt.get(k) for mark in ("{{", "${", "#{"))]
        except ValueError as exc:
            result["issues"][name] = str(exc)
    return result


def libraries(root, hints=None):
    root = Path(root).resolve()
    base = root / "xbot_selectors"
    result = {"locators": {}, "issues": {}}
    if not base.is_dir() or base.resolve() != base:
        return result
    for directory in sorted(base.iterdir()):
        if not LIBRARY.fullmatch(directory.name):
            continue
        xml = directory / "selectorsV2.xml"
        try:
            if not xml.is_file() or xml.resolve() != xml:
                raise ValueError("missing or linked library")
            catalog = read_xml(xml, directory.name, hints)
        except (OSError, ValueError, ET.ParseError, RuntimeError) as exc:
            result["issues"][directory.name + ">"] = type(exc).__name__
            continue
        for section in result:
            result[section].update(catalog[section])
    return result


def convert(path):
    path = Path(path)
    if not path.is_dir():
        return read_xml(path)
    if path.name == "xbot_robot":
        path = path.parent
    if not (path / "xbot_robot").is_dir():
        return read_xml(path / "selectorsV2.xml")
    result = libraries(path)
    local = path / "xbot_robot" / "selectorsV2.xml"
    if local.is_file() and local.resolve().is_relative_to(path.resolve()):
        catalog = read_xml(local)
        for section in result:
            result[section].update(catalog[section])
    return result


def bind(steps, variables):
    result = []
    for raw in steps:
        step = raw.copy()
        for key, op, name in step.pop("bindings", []):
            value = variables.get(name)
            if type(value) not in (str, int, float) or not str(value).strip() or "\x00" in str(value):
                raise ValueError(f"Missing or invalid selector variable: {name}")
            if key == "innerText":
                step["text"] = [op, str(value)]
            else:
                step["css"] += "[" + key + OPS[op] + css_string(str(value)) + "]"
        result.append(step)
    return result


def locate(page, catalog, name, variables=None):
    if name not in catalog["locators"]:
        raise ValueError(f"{name}: " + catalog["issues"].get(name, "missing selector"))
    target = page
    for step in bind(catalog["locators"][name], variables or {}):
        if step.get("frame"):
            target = target.frame_locator(step["css"])
            continue
        target = target.locator(step["css"])
        if "text" in step:
            op, text = step["text"]
            start = r"^\s*" if op in ("equal", "startsWith") else ""
            end = r"\s*$" if op in ("equal", "endsWith") else ""
            pattern = r"\s+".join(map(re.escape, text.split()))
            target = target.filter(has_text=re.compile(start + pattern + end))
    return target


@contextmanager
def offline_review(path):
    if not path:
        yield None
        return
    import os
    from playwright.sync_api import sync_playwright, Error
    path = Path(path).resolve(strict=True)
    samples = json.loads(path.read_text(encoding="utf-8-sig"))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=os.getenv("PW_CHANNEL") or None)
        def verify(module, key, steps, hints):
            sample = samples.get(module, {}).get(key, {})
            if not sample.get("html") or not sample.get("expected"):
                return None, "未提供样本或预期目标"
            source = (path.parent / sample["html"]).resolve()
            if not source.is_relative_to(path.parent) or source.suffix.lower() not in (".html", ".htm"):
                return None, "样本路径无效"
            if any(s.get("bindings") or s.get("frame") for s in steps):
                return None, "动态变量或框架需单独验证"
            ctx = browser.new_context(java_script_enabled=False, offline=True, service_workers="block")
            try:
                ctx.route("**/*", lambda route: route.abort())
                page = ctx.new_page()
                page.set_default_timeout(2000)
                page.set_content(source.read_text(encoding="utf-8-sig"), wait_until="domcontentloaded")
                expected = page.locator("css=" + sample["expected"])
                if expected.count() != 1 or not expected.is_visible():
                    return None, "预期目标不唯一或不可见"
                handle = expected.element_handle()
                for attr, value in hints:
                    candidate = [dict(step) for step in steps]
                    last = candidate[-1]
                    if attr == "innerText":
                        if "text" in last:
                            continue
                        last["text"] = ["equal", value]
                    else:
                        last["css"] += "[" + attr + "=" + css_string(value) + "]"
                    match = locate(page, {"locators": {key: candidate}}, key)
                    if match.count() == 1 and match.evaluate("(node, expected) => node === expected", handle):
                        return candidate, "样本验证通过 " + attr
                return None, "没有唯一命中预期目标的候选属性"
            except (Error, OSError, UnicodeError):
                return None, "样本读取或验证失败"
            finally:
                ctx.close()
        try:
            yield verify
        finally:
            browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    catalog = convert(args.source)
    with args.output.open("x", encoding="utf-8") as out:
        json.dump(catalog, out, indent=2, ensure_ascii=False)
    print("candidates", len(catalog["locators"]), "issues", len(catalog["issues"]))
