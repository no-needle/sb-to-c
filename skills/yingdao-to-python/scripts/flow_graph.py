"""Static flow graph + isolated Python project scaffold. Never imports source code."""
import argparse
import ast
import json
from pathlib import Path
import shutil
import warnings


def literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def qualify(name, namespace):
    if not name or not all(part.isidentifier() for part in name.split(".")):
        return None
    if name.startswith(("xbot_extensions.", "xbot_robot.")):
        return name
    return namespace + "." + name


def fields(node):
    if node is None:
        return []
    if isinstance(node, ast.Dict):
        items = node.keys
    elif isinstance(node, (ast.List, ast.Tuple)):
        items = node.elts
    else:
        return ["<dynamic>"]
    return [literal(item) or "<dynamic>" for item in items]


def analyze(source, namespace, adapter_for=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(source)
    aliases, calls, globals_used = {}, [], set()
    functions = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            aliases.update({a.asname: a.name for a in n.names if a.asname})
        elif isinstance(n, ast.ImportFrom):
            for a in n.names:
                aliases[a.asname or a.name] = ((n.module + ".") if n.module else "") + a.name
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == "glv":
            globals_used.add(literal(n.slice) or "<dynamic>")
        if not isinstance(n, ast.Call):
            continue
        func = ast.unparse(n.func)
        if func == "glv.get" and n.args:
            globals_used.add(literal(n.args[0]) or "<dynamic>")
        base, dot, rest = func.partition(".")
        func = aliases.get(base, base) + dot + rest
        if func not in {"xbot_visual.process.run", "xbot_visual.process.invoke_module"}:
            continue
        module = func.endswith("invoke_module")
        kwargs = {k.arg: k.value for k in n.keywords}
        name = literal(kwargs.get("module" if module else "process"))
        target = qualify(name, namespace)
        entry = literal(kwargs.get("function")) if module else "main"
        if not entry or not entry.isidentifier():
            entry = None
        adapter = None
        if adapter_for and target and target.startswith("xbot_extensions.activity_0c9bdbbc."):
            adapter = adapter_for(n, namespace)
        calls.append(dict(line=n.lineno, target=target, function=entry, adapter=adapter,
                          inputs=fields(kwargs.get("params" if module else "inputs")),
                          outputs=fields(kwargs.get("outputs"))))
    return dict(calls=sorted(calls, key=lambda c: c["line"]), globals=sorted(globals_used),
                functions=functions)


def graph(root, adapter_for=None):
    root = Path(root).resolve(strict=True)
    if root.name == "xbot_robot":
        root = root.parent
    manifest = root / "xbot_robot/package.json"
    if not manifest.resolve().is_relative_to(root):
        raise ValueError("Manifest outside application")
    package = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if package.get("encrypt_bot"):
        raise ValueError("Need authorized readable source")
    declared, issues, nodes, cycles = [], [], {}, []
    for flow in package.get("flows") or []:
        raw = flow.get("filename") if isinstance(flow, dict) else flow
        target = qualify(raw.removesuffix(".py"), "xbot_robot") if isinstance(raw, str) else None
        if target:
            declared.append(target)
        else:
            issues.append("unresolved manifest entry")
    active = set()

    def visit(name):
        if name in active:
            return
        if name in nodes:
            return
        path = root.joinpath(*name.split(".")).with_suffix(".py")
        if not path.resolve().is_relative_to(root):
            raise ValueError("Source outside application")
        try:
            info = analyze(path.read_bytes(), name.rpartition(".")[0], adapter_for)
        except (OSError, SyntaxError, ValueError, RecursionError) as exc:
            issues.append(f"{name} {type(exc).__name__}")
            nodes[name] = {"error": type(exc).__name__, "calls": [], "functions": []}
            return
        nodes[name] = info
        active.add(name)
        for call in info["calls"]:
            if call.get("adapter"):
                continue
            target = call["target"]
            at = f"{name}:{call['line']}"
            if not target or not call["function"]:
                issues.append(at + " dynamic call")
                continue
            if target in active:
                cycles.append([name, target])
            visit(target)
            if call["function"] not in nodes[target]["functions"]:
                issues.append(at + " missing entry " + target + "." + call["function"])
        active.remove(name)

    visit("xbot_robot.main")
    reachable = list(nodes)
    for name in declared:
        visit(name)
    return dict(declared=declared, reachable=reachable, nodes=nodes, cycles=cycles, issues=issues)


def scaffold(report, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/flow_context.py", output / "flow_context.py")
    (output / "graph.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    targets = {"xbot_robot.main:main"}
    for name, node in report["nodes"].items():
        if "main" in node["functions"]:
            targets.add(name + ":main")
        for call in node["calls"]:
            if call["target"] and call["function"] and not call.get("adapter"):
                targets.add(call["target"] + ":" + call["function"])
    rows = ["# Replace each explicit blocker with reviewed Python business logic.", "FUNCTIONS = {}", ""]
    for i, key in enumerate(sorted(targets)):
        rows.extend([f"def step_{i}(ctx, args):", f"    raise NotImplementedError({key!r})",
                     f"FUNCTIONS[{key!r}] = step_{i}", ""])
    (output / "flows.py").write_text("\n".join(rows), encoding="utf-8")
    (output / "main.py").write_text(
        'from flow_context import Context\nfrom flows import FUNCTIONS\n\n'
        'def main(inputs, *, page=None, variables=None, bitable=None, excel_output=None, inclusive_end=True, upload_files=(), config=None, directories=None, file_root=None, diagnostics_dir=None):\n'
        '    from pathlib import Path\n'
        '    ctx = Context(FUNCTIONS)\n    ctx.page = ctx.initial_page = page\n    ctx.bitable = bitable or {}\n'
        '    ctx.excel_output = excel_output\n    ctx.inclusive_end = inclusive_end\n'
        '    ctx.upload_files = {Path(p).resolve(strict=True) for p in upload_files}\n'
        '    ctx.config = dict(config or {})\n'
        '    ctx.diagnostics_dir = diagnostics_dir\n'
        '    ctx.directories = dict(directories or {})\n'
        '    ctx.file_root = Path(file_root).resolve(strict=True) if file_root is not None else None\n'
        '    ctx.variables().update(variables or {})\n    return ctx.call("xbot_robot.main:main", inputs)\n\n'
        'if __name__ == "__main__":\n    print(main({}))\n', encoding="utf-8")
    (output / "requirements.txt").write_text("# Add reviewed dependencies here\n", encoding="utf-8")
    (output / "conversion.md").write_text("# 待转换，尚不能运行\n\n" +
        "\n".join("- [ ] " + t for t in sorted(targets)) + "\n\n" +
        "\n".join("- " + issue for issue in report["issues"]), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--translate", action="store_true", help="Generate reviewable data-flow code")
    parser.add_argument("--locator-pages", type=Path, help="Validate selector hints against offline HTML fixtures")
    args = parser.parse_args()
    if args.locator_pages and not args.translate:
        parser.error("--locator-pages requires --translate")
    if args.output.resolve().is_relative_to(args.source.resolve()):
        parser.error("Choose an output outside the source")
    engine = {}
    if args.translate:
        import runpy
        engine = runpy.run_path(str(Path(__file__).with_name("translate.py")))
    report = graph(args.source, engine.get("adapter_for"))
    if args.translate:
        locators = runpy.run_path(str(Path(__file__).with_name("web_locators.py")))
        with locators["offline_review"](args.locator_pages) as verify:
            scaffold(report, args.output)
            status = engine["translate_project"](args.source, report, args.output, verify)
        count = sum(not item["blockers"] and not item["blocked_by"] for item in status.values())
        drafts = sum("draft" in item for item in status.values())
        print(f"Unblocked {count}/{len(status)} functions, {drafts} review drafts. Review translation.json before running.")
    else:
        scaffold(report, args.output)
        print("Scaffold only:", len(report["reachable"]), "reachable modules,", len(report["issues"]), "issues")
