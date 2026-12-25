"""Measure translation coverage without running applications or retaining their source."""
import argparse
from collections import Counter
from pathlib import Path
import runpy
import re
import tempfile


def category(reason):
    if " unresolved globals:" in reason:
        return "未解析的全局依赖"
    for marker, label in (("manual module scope review", "自定义函数作用域"),
                          ("manual scope review", "流程作用域"),
                          ("dynamic default", "动态默认参数"),
                          ("unsupported signature", "入口签名")):
        if marker in reason:
            return label
    match = re.fullmatch(r"\S+:\d+ ([a-zA-Z_]\w*(?:\.\w+)*)", reason.split(" [定位器")[0], re.ASCII)
    return match[1] if match else "其他待审核项"


def audit(root):
    here = Path(__file__).resolve().parent
    graph = runpy.run_path(str(here / "flow_graph.py"))
    engine = runpy.run_path(str(here / "translate.py"))
    translate = engine["translate_project"]
    rows, errors, ready_ops, draft_ops = [], [], Counter(), Counter()
    causes, alone = Counter(), Counter()
    locators = Counter()
    for app in sorted(root.iterdir()):
        if (app.is_dir() and len(app.name) == 36 and
                not (app / "xbot_robot/package.json").is_file()):
            errors.append(f"{app.name[:8]} 缺少应用清单")
    for path in sorted(root.glob("*/xbot_robot/package.json")):
        app = path.parent.parent
        if any(marker in app.name.lower() for marker in ("backup", "release", "_blank_")):
            continue
        if not path.resolve().is_relative_to(root.resolve()):
            continue
        try:
            with tempfile.TemporaryDirectory() as temp:
                dest = Path(temp) / "preview"
                plan = graph["graph"](app, engine["adapter_for"])
                graph["scaffold"](plan, dest)
                results = translate(app, plan, dest)
        except (ValueError, SyntaxError, OSError, RecursionError) as exc:
            errors.append(f"{app.name[:8]} {type(exc).__name__}")
            continue
        counts = Counter()
        for info in results.values():
            kinds = {category(reason) for reason in info["blockers"]}
            for reason in info["blockers"]:
                if " [定位器" in reason and reason.endswith("]"):
                    locators[reason.rsplit(" [定位器", 1)[1][:-1]] += 1
            causes.update(kinds)
            if len(kinds) == 1 and not info["blocked_by"]:
                alone.update(kinds)
            if info["partial"]:
                counts["partial"] += 1
            elif info["blockers"]:
                counts["blocked"] += 1
            elif info["blocked_by"]:
                counts["deps"] += 1
            else:
                counts["ready"] += 1
            ops = draft_ops if info["blockers"] or info["blocked_by"] else ready_ops
            ops.update(info["translated"])
        rows.append([app.name[:8], len(results), counts["ready"], counts["deps"], counts["partial"],
                     counts["blocked"], int(counts["ready"] == len(results) and not plan["issues"])])
    if not rows:
        raise ValueError("No readable application manifests")
    rows.append(["合计", *[sum(row[i] for row in rows) for i in range(1, 7)]])
    lines = ["# 自动翻译覆盖报告", "",
             "静态分析，不执行应用。重复扩展按应用计数。已改用适配器的调用不再追踪原扩展。无已知阻塞不表示已实测。全量生成要求全部入口无已知阻塞且调用图无错误。",
             "部分翻译包含本函数仍需处理的指令，依赖受阻表示本函数已翻译但调用链未完成。两类均只输出草稿。",
             "", "|目录前缀|入口|无已知阻塞|依赖受阻|部分翻译|未生成|全量生成|",
             "|---|---:|---:|---:|---:|---:|---:|"]
    lines += ["| " + " | ".join(map(str, row)) + " |" for row in rows]
    lines += ["", "## 直接阻塞原因", "",
              "同一入口的同类原因只计一次。单类阻塞列仅统计没有受阻子流程的入口，同类中可能有多个问题。",
              "", "|原因|涉及入口|单类阻塞|", "|---|---:|---:|"]
    for key in sorted(causes, key=lambda k: (-causes[k], k)):
        lines.append(f"|{key}|{causes[key]}|{alone[key]}|")
    if locators:
        lines += ["", "## 网页定位器阻塞", "", "|原因|调用点|", "|---|---:|"]
        lines += [f"|{k}|{v}|" for k,v in locators.most_common()]
    lines += ["", "## 静态调用点", "", "|指令|无已知阻塞入口|草稿|", "|---|---:|---:|"]
    for key in sorted(ready_ops.keys() | draft_ops.keys()):
        lines.append(f"|{key}|{ready_ops[key]}|{draft_ops[key]}|")
    if errors:
        lines += ["", "## 未计入", *errors]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("apps", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(args.apps)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(result)
