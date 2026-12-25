"""Build an independent runtime ZIP from a completed translation without executing it."""
import argparse
import ast
import json
from pathlib import Path
import re
import runpy
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
FORBIDDEN = re.compile(r"xbot|shadowbot|影刀|yingdao|selectorsV2|_missing_step|NotImplementedError|rpa://selector", re.I)
RUNTIME = {"main", "flows", "flow_context", "data_ops", "browser_ops", "web_locators",
           "excel_ops", "feishu", "local_table", "local_queue", "network"}


def neutral(name):
    if name == "xbot_robot":
        return "app"
    if name.startswith("xbot_robot."):
        return "app." + name.split(".", 1)[1]
    if name.startswith("xbot_extensions."):
        return "plugins." + name.split(".", 1)[1]
    return name


def mapped(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        node.value = neutral(node.value)


def runtime_source(name, source):
    tree = ast.parse(source)
    if name == "web_locators":
        tree.body = [ast.Import([ast.alias("re")])] + [
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("bind","locate","css_string")
            or isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == "OPS"]
    if name == "main":
        tree.body = [n for n in tree.body if not (isinstance(n,ast.If) and ast.unparse(n.test) == "__name__ == '__main__'")]
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "FUNCTIONS":
            mapped(n.slice)
        if name == "flow_context" and isinstance(n,ast.FunctionDef) and n.name == "variables":
            for d in n.args.defaults:
                mapped(d)
        if isinstance(n, ast.Call):
            func = ast.unparse(n.func)
            if func in ("ctx.call","_ctx.call","_ctx.variables","_ctx.require_config") and n.args:
                mapped(n.args[0])
            if func == "_feishu.dispatch":
                mapped(n.args[1])
            if func == "_web.action":
                for kw in n.keywords:
                    if kw.arg == "site":
                        mapped(kw.value)
    return ast.unparse(ast.fix_missing_locations(tree)) + "\n"


CLI = """
def run():
    import argparse
    import json
    from pathlib import Path
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, help="JSON object")
    parser.add_argument("--config", type=Path, help="JSON configuration")
    parser.add_argument("--output", type=Path, help="New result file")
    parser.add_argument("--file-root", type=Path)
    parser.add_argument("--excel-output", type=Path)
    parser.add_argument("--diagnostics-dir", type=Path)
    parser.add_argument("--upload-file", type=Path, action="append", default=[])
    BROWSER_ARGS
    args = parser.parse_args()
    def load(path):
        value = json.loads(path.read_text(encoding="utf-8-sig")) if path else {}
        if not isinstance(value, dict):
            parser.error("Expected a JSON object")
        return value
    inputs = load(args.input)
    options = dict(config=load(args.config), file_root=args.file_root, excel_output=args.excel_output,
                   diagnostics_dir=args.diagnostics_dir, upload_files=args.upload_file)
    if args.output and args.output.exists():
        parser.error("Choose a new output file")
    EXECUTE
    def encode(value):
        if isinstance(value, Path):
            return str(value)
        raise TypeError("Return JSON-compatible business data via main()")
    text = json.dumps(result, ensure_ascii=False, indent=2, default=encode)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(text)
    else:
        print(text)


if __name__ == "__main__":
    run()
"""
BROWSER_ARGS = '''parser.add_argument("--channel")
    parser.add_argument("--headed", action="store_true")
    start = parser.add_mutually_exclusive_group()
    start.add_argument("--html", type=Path)
    start.add_argument("--url")'''
BROWSER_RUN = '''from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, headless=not args.headed)
        try:
            ctx = browser.new_context(offline=bool(args.html), service_workers="block")
            page = ctx.new_page()
            if args.html:
                ctx.route("**/*", lambda route: route.abort())
                page.set_content(args.html.read_text(encoding="utf-8-sig"))
            elif args.url:
                page.goto(args.url)
            result = main(inputs, page=page, **options)
        finally:
            browser.close()'''


def read(project, name):
    path = project / name
    if path.resolve() != path:
        raise ValueError("Linked project file: " + name)
    return path.read_text(encoding="utf-8-sig")


def build(project, output):
    project = project.resolve(strict=True)
    if output.resolve().is_relative_to(project) or output.suffix.lower() != ".zip":
        raise ValueError("Choose a new ZIP outside the project")
    status = json.loads(read(project, "translation.json"))
    graph = json.loads(read(project, "graph.json"))
    entries = {"xbot_robot.main:main"} | {name+":main" for name in graph["declared"]}
    for module, node in graph["nodes"].items():
        if "main" in node["functions"]:
            entries.add(module+":main")
        for call in node["calls"]:
            if call.get("target") and call.get("function") and not call.get("adapter"):
                entries.add(call["target"]+":"+call["function"])
    if graph["issues"] or entries - status.keys() or any(
            info["blockers"] or info["blocked_by"] or info["partial"] or "draft" in info
            for info in status.values()):
        raise ValueError("Incomplete project. Resolve all entries in conversion.md before packaging.")
    files = {}
    pending = ["main"]
    while pending:
        name = pending.pop()
        filename = name + ".py"
        if filename in files:
            continue
        source = runtime_source(name, read(project,filename))
        files[filename] = source
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                pending.extend(a.name for a in node.names if a.name in RUNTIME)
            elif isinstance(node, ast.ImportFrom) and node.module in RUNTIME:
                pending.append(node.module)
    flows = ast.parse(files["flows.py"])
    registered = {n.slice.value for n in ast.walk(flows) if isinstance(n,ast.Subscript)
                  and isinstance(n.value,ast.Name) and n.value.id == "FUNCTIONS"
                  and isinstance(n.ctx,ast.Store) and isinstance(n.slice,ast.Constant)}
    if registered != {neutral(k) for k in status}:
        raise ValueError("Function registry and translation status disagree")
    browser = "browser_ops.py" in files
    files["main.py"] += CLI.replace("BROWSER_ARGS", BROWSER_ARGS if browser else "").replace(
        "EXECUTE", BROWSER_RUN if browser else "result = main(inputs, **options)")
    for name in ("config-template.json", "bitable-sites.json"):
        if (project/name).is_file():
            raw = json.loads(read(project,name))
            files[name] = json.dumps({neutral(k):v for k,v in raw.items()},ensure_ascii=False,indent=2)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, text in files.items():
            if FORBIDDEN.search(text):
                raise ValueError("Unresolved platform reference or placeholder in " + name)
            (root/name).write_text(text,encoding="utf-8")
        errors = runpy.run_path(str(HERE/"check_output.py"))["check"](root)
        required, _, unknown = runpy.run_path(str(HERE/"dependencies.py"))["collect"](root)
        if errors or unknown:
            raise ValueError("Runtime checks failed: " + str(errors + sorted(unknown)))
    files["requirements.txt"] = "".join(pkg+"\n" for pkg in sorted(required))
    guide = ["# Python 应用", "", "使用 Python 3.10 及以上版本。在解压目录创建并激活虚拟环境。"]
    if required:
        guide.append("安装依赖 `python -m pip install -r requirements.txt`。")
    else:
        guide.append("此应用仅使用 Python 标准库。")
    if browser:
        guide.append("安装浏览器 `python -m playwright install chromium`。已安装 Edge 可用 --channel msedge。使用 --url 指定启动网址或 --html 指定本地测试页面，--headed 显示浏览器。")
    guide.append("执行 `python main.py --input input.json --output result.json`。输入为业务 JSON 对象，无需输入时省略 --input。结果文件必须不存在。运行 `python main.py --help` 查看参数。")
    if "config-template.json" in files:
        guide.append("根据 config-template.json 单独创建配置文件，用 --config 传入。不要分发含密钥的配置。")
    if "bitable-sites.json" in files:
        guide.append("表格集成需由 Python 调用方通过 main(inputs, bitable=bindings) 显式绑定客户端，请先配置和测试。")
    guide.append("运行前核对输入、外部服务和文件操作。业务数据可能包含敏感内容，请保护输出。")
    files["README.md"] = "\n\n".join(guide)+"\n"
    with zipfile.ZipFile(output,"x",compression=zipfile.ZIP_DEFLATED) as archive:
        for name,text in files.items():
            archive.writestr(name,text)
    return len(files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print("Packaged runtime files:",build(args.project,args.output))
