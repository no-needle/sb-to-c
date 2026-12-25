"""Browser operations for generated projects. An active page must be supplied by the caller."""
from web_locators import bind, locate
from urllib.parse import urlsplit
from pathlib import Path
import math
import json
import re
import tempfile


def _upload(page, target, file_name, approved, timeout):
    files = file_name if isinstance(file_name, (list, tuple)) else [file_name]
    if not approved or not files:
        raise PermissionError("Pass approved paths in main(upload_files=[...])")
    paths = [Path(item).resolve(strict=True) for item in files]
    if any(p not in approved or not p.is_file() for p in paths):
        raise PermissionError("File outside the approved upload list")
    if target.evaluate("node => node.matches('input[type=file]')", timeout=timeout):
        target.set_input_files(paths, timeout=timeout)
    else:
        with page.expect_file_chooser(timeout=timeout) as event:
            target.click(timeout=timeout)
        event.value.set_files(paths, timeout=timeout)


def _scroll(page, target, timeout, location, behavior, search_up, left=0, top=0):
    coords = [float(left), float(top)] if location == "point" else [0, 0]
    if not all(map(math.isfinite, coords)):
        raise ValueError("Invalid scroll coordinates")
    options = [location, behavior, search_up, *coords, timeout]
    script = """async (node, [location, behavior, up, left, top, timeout]) => {
        let box = node;
        while (up && box && (box.scrollHeight <= box.clientHeight ||
               !/^(auto|scroll|overlay)$/.test(getComputedStyle(box).overflowY))) {
            box = box.parentElement;
        }
        box = box || document.scrollingElement;
        const maxY = Math.max(0, box.scrollHeight - box.clientHeight);
        const y = location === 'bottom' ? maxY : Math.min(maxY, Math.max(0, top));
        const x = location === 'point' ? Math.max(0, Math.min(left, box.scrollWidth - box.clientWidth)) : box.scrollLeft;
        box.scrollTo({left:x, top:y, behavior});
        const end = performance.now() + timeout;
        while (Math.abs(box.scrollTop-y)>1 || Math.abs(box.scrollLeft-x)>1) {
            if (performance.now() >= end) throw Error('Scroll timed out');
            await new Promise(done => setTimeout(done, 16));
        }
    }"""
    if target is None:
        page.evaluate("opts => (" + script + ")(null, opts)", options)
    else:
        target.evaluate(script, options, timeout=timeout)


def current(ctx):
    page = getattr(ctx, "page", None)
    if page is None or page.is_closed():
        raise RuntimeError("Pass an open Playwright Page to main(inputs, page=page)")
    return page


def navigate(browser, mode, url, seconds, wait):
    timeout = float(seconds) * 1000
    if timeout <= 0:
        raise ValueError("Positive timeout required")
    if mode == "reload":
        browser.reload(timeout=timeout)
        return browser
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("HTTP URL required")
    if mode == "create":
        ctx = browser
        browser = current(ctx).context.new_page()
        ctx.created_pages.append(browser)
        ctx.page = browser
    browser.goto(url, timeout=timeout, wait_until="load" if wait else "commit")
    return browser


def close_pages(ctx, operation, target):
    if operation == "close_specified":
        if target is None or target not in ctx.created_pages:
            raise PermissionError("Only pages created by this flow can be closed")
        pages = [target]
    elif operation == "close_all":
        pages = list(reversed(ctx.created_pages))
    else:
        raise ValueError("Unknown close operation")
    for page in pages:
        monitor = ctx.monitors.pop(page, None)
        if monitor is not None:
            monitor.close()
        if not page.is_closed():
            page.close(run_before_unload=False)
        ctx.created_pages.remove(page)
    if ctx.page is None or ctx.page.is_closed():
        ctx.page = next((p for p in reversed(ctx.created_pages) if not p.is_closed()), ctx.initial_page)


class Element:
    def __init__(self, locator, timeout):
        self._locator = locator
        self._timeout = timeout

    def get_text(self, *, strip=False):
        text = self._locator.inner_text(timeout=self._timeout)
        return text.strip() if strip else text

    def __getattr__(self, name):
        return getattr(self._locator, name)


def _single(target, timeout):
    target.wait_for(state="attached", timeout=timeout)
    return target if isinstance(target, Element) else Element(target, timeout)


def _many(target, timeout):
    # Only use first to wait for the collection, never to select a unique result.
    target.first.wait_for(state="attached", timeout=timeout)
    return [Element(item, timeout) for item in target.all()]


def _associated(target, timeout, associated_kind, child_access_kind=None,
                child_index=None, sibling_direction=None):
    _single(target, timeout)
    if associated_kind == "parent":
        return _single(target.locator("xpath=.."), timeout)
    if associated_kind == "sibling":
        axis = {"next": "following", "previous": "preceding"}[sibling_direction]
        return _single(target.locator(f"xpath={axis}-sibling::*[1]"), timeout)
    if associated_kind == "child":
        children = target.locator("xpath=./*")
        if child_access_kind == "all":
            return _many(children, timeout)
        if child_access_kind == "index" and str(child_index).isascii() and str(child_index).isdigit():
            return _single(children.nth(int(child_index)), timeout)
    raise ValueError("Unsupported element relation or invalid child index")


def _summarize(locator):
    return locator.evaluate_all("""nodes => {
        const attrs = ['data-testid','aria-label','id','placeholder','title','role','name','class','type'];
        return nodes.slice(0, 5).map((node, index) => {
            const tag = node.localName;
            const rect = node.getBoundingClientRect();
            const present = attrs.filter(a => node.hasAttribute(a));
            const unique = present.filter(a => node.getAttribute(a) &&
                !nodes.some(other => other !== node && other.getAttribute(a) === node.getAttribute(a)));
            return {ordinal:index+1,
                tag:['button','input','a','span','select','div','textarea','iframe','label','li','td'].includes(tag) ? tag : 'other',
                visible_box:rect.width>0 && rect.height>0 && getComputedStyle(node).visibility==='visible',
                disabled:node.matches(':disabled,[aria-disabled=true]'),
                attributes:present, distinct_in_matches:unique};
        });
    }""")


def _inspect(report, scope, element):
    target = element
    if isinstance(element, list):
        target = scope
        for index, step in enumerate(element, 1):
            parent = target
            target = locate(parent, {"locators":{"step":[step]}}, "step")
            matches = parent.locator(step["css"]) if step.get("frame") else target
            count = matches.count()
            report["steps"].append({"step":index, "matches":count})
            if not count:
                report.update(reason="no_match", failed_step=index, candidates_from="same_tag")
                tag = re.match(r"[A-Za-z][A-Za-z0-9_-]*", step["css"])
                if tag:
                    nearby = parent.locator(tag[0])
                    report["candidate_count"] = nearby.count()
                    report["candidates"] = _summarize(nearby)
                return
            if step.get("frame") and count > 1:
                report.update(reason="ambiguous_frame", failed_step=index)
                return
    if target is None:
        return
    count = target.count()
    report.update(candidate_count=count, candidates_from="exact")
    if not count:
        report["reason"] = "no_match"
    elif count > 1 and report["operation"] not in ("element.iter_all_elements","element.get_all_elements"):
        report["reason"] = "multiple_matches"
    report["candidates"] = _summarize(target)
    if count == 1 and report["candidates"]:
        item = report["candidates"][0]
        if not item["visible_box"]:
            report["reason"] = "hidden_or_empty"
        elif item["disabled"]:
            report["reason"] = "disabled"


_ADVICE = {
    "binding_failed": "检查动态变量是否已赋值，核对作用域、类型和空值。",
    "no_match": "从 failed_step 对应层级核对父容器、页面加载和属性变化。同标签候选仅供参考。",
    "multiple_matches": "检查父级范围和 distinct_in_matches 属性，在样本中核实目标后再调整定位。",
    "ambiguous_frame": "核对框架层级和 iframe 唯一属性。",
    "hidden_or_empty": "核对元素是否已展开、尺寸是否为零，以及是否存在隐藏副本。",
    "disabled": "检查表单必填项与前置操作，确认控件何时启用。",
    "action_failed": "检查原始异常和页面状态，先确认操作是否已生效，再决定是否重试。",
}


def action(kind, browser, element, *, site=None, diagnostics_dir=None, variables=None, **kw):
    binding = variables is not None
    try:
        if binding:
            element = bind(element, variables)
            binding = False
        return _perform(kind, browser, element, **kw)
    except Exception as exc:
        if diagnostics_dir is not None:
            report = dict(site=site, operation=kind, error=type(exc).__name__,
                          reason="binding_failed" if binding else "action_failed", steps=[], candidates=[])
            try:
                if not binding:
                    _inspect(report, kw.get("parent", browser), element)
            except Exception:
                report["inspection_failed"] = True
            report["advice"] = _ADVICE[report["reason"]]
            try:
                folder = Path(diagnostics_dir)
                folder.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder,
                                                 prefix="locator-", suffix=".json", delete=False) as out:
                    json.dump(report, out, ensure_ascii=False, indent=2)
            except Exception:
                if hasattr(exc, "add_note"):
                    exc.add_note("Unable to write locator diagnostics")
        raise


def _perform(kind, browser, element, **kw):
    timeout = float(kw.pop("timeout", kw.pop("wait_dialog_appear_timeout", 20))) * 1000
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Positive timeout required")
    scope = browser
    if "parent" in kw:
        scope = _single(kw["parent"], timeout)
    target = locate(scope, {"locators": {"target": element}}, "target") if isinstance(element, list) else element
    if kind == "element.upload":
        return _upload(browser, target, kw["file_name"], kw["approved"], timeout)
    if kind == "browser.scroll_to":
        return _scroll(browser, target, timeout, **kw)
    if kind == "element.get_element":
        return _single(target, timeout)
    if kind in ("element.get_all_elements", "element.iter_all_elements"):
        items = _many(target, timeout)
        if kw["operation"] == "text":
            return [item.inner_text(timeout=timeout) for item in items]
        return items
    if kind == "element.get_associated_elements":
        return _associated(target, timeout, **kw)
    if kind == "browser.element_display":
        return target.is_visible() == (kw["content_type"] == "display")
    if kind == "element.wait":
        target.wait_for(state={"appear": "visible", "disappear": "hidden"}[kw["state"]], timeout=timeout)
        return True
    if kind == "element.get_details":
        if kw["operation"] == "text":
            return target.inner_text(timeout=timeout)
        if kw["operation"] == "html":
            return target.inner_html(timeout=timeout)
        return target.get_attribute(kw["attribute_name"], timeout=timeout)
    if kind == "element.hover":
        target.hover(timeout=timeout)
    elif kind == "element.check":
        target.set_checked(kw["mode"] == "check", timeout=timeout)
    elif kind == "element.click":
        target.click(button=kw.get("button", "left"), click_count=2 if kw.get("clicks") == "dbclick" else 1,
                     timeout=timeout)
    elif kind == "element.input":
        if kw.get("click_before_input", True):
            target.click(timeout=timeout)
        text = str(kw["text"])
        if kw.get("input_type", "simulate") == "simulate":
            target.fill("", timeout=timeout)
            target.press_sequentially(text, delay=float(kw.get("send_key_delay", 0)), timeout=timeout)
        else:
            target.fill(text, timeout=timeout)
    else:
        raise ValueError("Unsupported browser operation")
    delay = float(kw.get("delay_after", 0))
    if delay > 0:
        browser.wait_for_timeout(delay * 1000)


def _matches(url, pattern, wildcard):
    if not pattern:
        return True
    if not wildcard:
        return url == pattern
    # Only * is special; URL query delimiters must remain literal.
    from fnmatch import fnmatchcase
    return fnmatchcase(url, pattern.replace("[", "[[]").replace("?", "[?]"))


class ResponseMonitor:
    """Collect matching response objects until read. Do not persist headers."""
    def __init__(self, page, pattern, wildcard, types):
        if not isinstance(pattern, str) or not pattern.strip("* "):
            raise ValueError("Specify a nonempty URL filter")
        self.page = page
        self.pending = []
        self.overflow = False

        def capture(response):
            if types == "Fetch|XHR" and response.request.resource_type not in {"fetch", "xhr"}:
                return
            if _matches(response.url, pattern, wildcard):
                if len(self.pending) >= 50:
                    self.overflow = True
                else:
                    self.pending.append(response)

        self.capture = capture
        page.on("response", capture)

    def read(self, pattern, wildcard, types):
        if self.overflow:
            raise RuntimeError("More than 50 pending responses; narrow the URL filter")
        pending, self.pending = self.pending, []
        rows = []
        for response in pending:
            if types == "Fetch|XHR" and response.request.resource_type not in {"fetch", "xhr"}:
                continue
            if not _matches(response.url, pattern, wildcard):
                continue
            text = "" if response.status in (204, 304) else response.text()
            rows.append({"url": response.url, "status": response.status, "body": text})
        return rows

    def close(self):
        self.page.remove_listener("response", self.capture)
        self.pending.clear()


def monitor(ctx, page, operation, url="", use_wildcard=False, resource_type="All"):
    if operation == "start_monitor_network":
        if page in ctx.monitors:
            raise RuntimeError("Page already monitored")
        ctx.monitors[page] = ResponseMonitor(page, url, use_wildcard, resource_type)
    elif operation == "get_responses":
        return ctx.monitors[page].read(url, use_wildcard, resource_type)
    elif operation == "stop_monitor_network":
        if page in ctx.monitors:
            ctx.monitors.pop(page).close()
    else:
        raise ValueError("Unknown monitor operation")
