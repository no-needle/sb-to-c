"""Conservative source-to-source translation. Never import or run the source."""
import ast
import re
import collections
import json
from pathlib import Path
import shutil
import symtable
import warnings
import runpy
from xml.etree.ElementTree import ParseError


# Templates use only trusted code. Arguments are inserted as AST nodes, never strings.
RULES = {
    "workflow.range_iterator": "_ops.range_iterator(START, STOP, STEP, _ctx.inclusive_end)",
    "list.create": "[]",
    "dictionary.create": "{}",
    "dictionary.get_keys": "list(DICT.keys())",
    "dictionary.get_values": "list(DICT.values())",
    "dictionary.pop": "DICT.pop(KEY)",
    "dictionary.set": "_ops.set_item(DICT, KEY, VALUE)",
    "list.get_elem": "LST[int(INDEX)]",
    "list.set_elem": "_ops.set_item(LST, int(INDEX), ELEM)",
    "list.clear": "LST.clear()",
    "list.extend": "LST1.extend(LST2)",
    "list.get_index": "LST.index(ELEM)",
    "workflow.dict_iterator": "DICT.items()",
    "json.to_json": "_ops.parse_json(TEXT)",
    "json.to_text": "_ops.dump_json(JSON_OBJ)",
    "programing.log": "print(TEXT)",
    "programing.sleep": "_ops.wait(SECONDS, _ctx)",
    "file.read": "_ops.read_text(PATH, ENCODING)",
    "datetime.now": "_ops.datetime.now()",
    "datetime.to_string": "_ops.date(DATETIME).strftime(FORMAT)",
    "datetime.to_timestamp": "_ops.timestamp(DATETIME, TIMESTAMP_LEVEL)",
    "datetime.from_timestamp": "_ops.from_timestamp(TIMESTAMP, TIMESTAMP_LEVEL, OUTPUT_TEXT)",
    "datetime.add": "_ops.offset(DATETIME, TIMEWAY, DURATION, UNIT, OUTPUT_TEXT)",
}
HELPERS = {"programing.variable": "variable", "workflow.test": "test",
           "text.join_list_to_text": "join_text", "text.split_text_to_list": "split_text"}
SIGNATURES = {
    "variable": ("value", "value_type"),
    "test": ("operand1 operator", "operand2 operator_options"),
    "join_text": ("list_to_join delimiter_way", "standard_delimiter num_standard_delimiter custom_delimiter"),
    "split_text": ("text_to_split delimiter_way", "standard_delimiter num_standard_delimiter custom_delimiter is_regular_expression remove_empty"),
}
OPTIONS = {"programing.log": {"type"}, "programing.sleep": {"random_number", "start_number", "stop_number"},
           "list.append_or_insert": {"insert_way", "index"}, "file.read": {"read_way"},
           "workflow.list_iterator": {"loop_start_index", "loop_end_index", "output_with_index"}}
SAFE_GLOBALS = set("int str float bool dict list set tuple len range enumerate zip sorted min max sum abs round any all print isinstance Exception ValueError TypeError KeyError RuntimeError _ops _web".split())
MODULE_IMPORTS = {"math", "re", "json", "datetime", "decimal", "collections", "itertools", "statistics", "time"}
MODULE_IMPORTS.update({"bs4", "dateutil", "pandas", "numpy", "openpyxl", "PIL", "yaml", "lxml"})
MODULE_IMPORTS.update({"arrow", "chinese_calendar", "pymysql", "typing"})
EXTRA_BUILTINS = {"type", "filter", "map", "reversed", "next", "iter", "slice"}
BITABLE = {
    "process1": ("create", "app_id", "table_id", "新增列表", "调用结果"),
    "process3": ("delete", "app_token", "table_id", "待删除ID列表", "查询结果"),
    "process9": ("single", "app_token", "table_id", "记录ID 更新数据", "调用结果"),
    "process14": ("update", "app_token", "table_id", "更新数据", "更新结果"),
    "process13": ("raw", "多维表_ID", "数据表_ID", "", "数据表记录"),
    "process23": ("simplified", "多维表", "数据表", "筛选信息 输出记录ID 返回字段名_list", "查询结果_简化格式"),
}
WEB_ARGS = {
    "element.hover": "delay_after timeout",
    "element.upload": "file_name wait_dialog_appear_timeout",
    "browser.scroll_to": "location behavior search_up left top timeout",
    "element.get_element": "parent timeout",
    "element.get_all_elements": "parent operation timeout",
    "element.iter_all_elements": "operation timeout",
    "element.get_associated_elements": "associated_kind child_access_kind child_index sibling_direction timeout",
    "element.click": "button clicks delay_after timeout",
    "element.input": "text input_type click_before_input send_key_delay delay_after timeout",
    "element.get_details": "operation attribute_name timeout",
    "element.wait": "state timeout",
    "element.check": "mode delay_after timeout",
    "browser.element_display": "content_type",
}
WEB_DEFAULTS = {
    "anchor_type": ("center",), "sudoku_part": ("MiddleCenter", "middleCenter"),
    "offset_x": ("0", 0), "offset_y": ("0", 0), "simulate": (True,), "keys": ("null", None),
    "move_mouse": (False,), "append": (False,), "input_check": (False,), "driver_input": (False,),
    "save_to_clipboard": (False,), "contains_hotkey": (False,), "force_ime_ENG": (False,),
    "absolute_url": (False,), "iswait": (True,),
}


def value(node):
    return node.value if isinstance(node, ast.Constant) else None


class LocatorReview(ValueError):
    pass


class Translator(ast.NodeTransformer):
    def __init__(self, module, functions, catalog=None, review=None):
        self.review = review
        self.module = module
        self.functions = functions
        self.namespace = module.rpartition(".")[0]
        self.reasons = []
        self.counts = collections.Counter()
        self.unpack = set()
        self.dependencies = set()
        self.catalog = catalog or {}
        self.variable_keys = set()
        self.enumerated = set()

    def visit_Attribute(self, node):
        if node.attr == "variables" and isinstance(node.value, ast.Name) and node.value.id == "package":
            return ast.copy_location(ast.Name("glv", node.ctx), node)
        return self.generic_visit(node)

    def excel(self, name, kw):
        def option(field, values):
            if field in kw and (not isinstance(kw[field], ast.Constant) or value(kw[field]) not in values):
                raise ValueError

        def invoke(pattern, *args):
            return ast.Call(ast.parse(pattern, mode="eval").body, list(args), [])

        if name == "launch":
            if value(kw["launch_way"]) != "open":
                raise ValueError
            option("driver_way", ("openpyxl", "auto_check"))
            for field in ("password", "write_password", "save_filename"):
                option(field, (None, ""))
            for field in ("isvisible", "ignoreformula", "update_links"):
                option(field, (False,))
            if set(kw) - set("launch_way driver_way open_filename save_filename isvisible ignoreformula password write_password update_links".split()):
                raise ValueError
            return invoke("_excel.Workbook", ast.Name("_ctx", ast.Load()), self.resolve(kw["open_filename"]))
        if name in ("save", "close"):
            option("filename", (None, ""))
            obj = self.resolve(kw["excel_instance"])
            if name == "save":
                if value(kw["save_way"]) != "save" or set(kw) - set("excel_instance save_way filename overwrite_file is_close_after_save".split()):
                    raise ValueError
                return invoke("_excel.Workbook.save", obj, self.resolve(kw.get("is_close_after_save", ast.Constant(False))))
            if value(kw["operation"]) != "close_specified" or value(kw["close_way"]) not in ("save", "discard"):
                raise ValueError
            if set(kw) - set("operation excel_instance close_way filename overwrite_file close_process task_kill".split()):
                raise ValueError
            return invoke("_excel.finish", obj, ast.Constant(value(kw["close_way"]) == "save"))
        obj = self.resolve(kw["workbook"])
        sheet = self.resolve(kw.get("sheet_name", ast.Constant(None)))
        extra = set(kw) - {"workbook", "sheet_name"}
        if name == "get_row_count" and not extra:
            return invoke("_excel.Workbook.count", obj, sheet)
        if name == "read_data_from_workbook" and value(kw["read_way"]) == "used_range":
            for field in extra - {"read_way"}:
                option(field, (None, False, ""))
            return invoke("_excel.Workbook.read", obj, sheet)
        if name == "write_data_to_workbook" and value(kw["write_range"]) == "area" and value(kw["write_way"]) == "append":
            option("write_as_text_cols", (None, ""))
            option("write_column_way", ("override",))
            if extra - set("write_range write_way write_column_way row_num column_name begin_row_num begin_column_name content write_as_text_cols".split()):
                raise ValueError
            return invoke("_excel.Workbook.append", obj, sheet, self.resolve(kw["content"]))
        raise ValueError

    def browser(self, name, kw):
        if name == "browser.close":
            if set(kw) - {"operation", "browser", "web_type", "task_kill", "ignore_beforeunload"}:
                raise ValueError
            mode = value(kw["operation"])
            if value(kw["ignore_beforeunload"]) is not True or type(value(kw["task_kill"])) is not bool:
                raise ValueError
            if mode == "close_all":
                if (value(kw["web_type"]) != "chrome" or not isinstance(kw["browser"], ast.Constant)
                        or value(kw["browser"]) is not None):
                    raise ValueError
            elif mode != "close_specified" or value(kw["task_kill"]) or not isinstance(kw["browser"], (ast.Name, ast.Subscript)):
                raise ValueError
            return ast.Call(ast.parse("_web.close_pages", mode="eval").body,
                            [ast.Name("_ctx", ast.Load()), ast.Constant(mode), self.resolve(kw["browser"])], [])
        if name in {"browser.start_monitor_network", "browser.get_responses", "browser.stop_monitor_network"}:
            if set(kw) - {"browser", "url", "use_wildcard", "resource_type"}:
                raise ValueError
            if "resource_type" in kw and value(kw["resource_type"]) not in {"All", "Fetch|XHR"}:
                raise ValueError
            if name == "browser.start_monitor_network" and "url" not in kw:
                raise ValueError
            return ast.Call(ast.parse("_web.monitor", mode="eval").body,
                            [ast.Name("_ctx", ast.Load()), self.resolve(kw["browser"]),
                             ast.Constant(name.split(".")[1])],
                            [ast.keyword(k, self.resolve(v)) for k, v in kw.items() if k != "browser"])
        if name in ("create", "browser.navigate"):
            if name == "create":
                if value(kw["web_type"]) != "chrome" or any(value(kw.get(k)) for k in (
                        "chrome_file_name", "edge_file_name", "bro360_file_name", "firefox_file_name")):
                    raise ValueError
                if value(kw.get("arguments")) not in (None, "", "--start-maximized"):
                    raise ValueError
                browser = ast.Name("_ctx", ast.Load())
                mode = "create"
            else:
                mode = value(kw["mode"])
                if mode not in ("url", "reload") or value(kw.get("ignore_cache")):
                    raise ValueError
                browser = self.resolve(kw["browser"])
            url = self.resolve(kw["value" if mode == "create" else "url"]) if mode != "reload" else ast.Constant(None)
            return ast.Call(ast.parse("_web.navigate", mode="eval").body,
                            [browser, ast.Constant(mode), url, self.resolve(kw["load_timeout"]),
                             self.resolve(kw.get("wait_load_completed", ast.Constant(True)))], [])
        if name == "get":
            if value(kw["mode"]) != "activated" or value(kw["open_page"]) is not False:
                raise ValueError
            return ast.parse("_web.current(_ctx)", mode="eval").body
        keep = WEB_ARGS[name].split()
        page_scroll = False
        if name == "element.upload":
            kw = kw.copy()
            if "file_name" not in kw:
                raise ValueError
            for key, expected in {"simulate": False, "clipboard_input": False, "input_type": "automatic",
                                  "send_key_delay": "50", "focus_timeout": "1000"}.items():
                if key in kw and value(kw.pop(key)) != expected:
                    raise ValueError
        if name == "browser.scroll_to":
            kw = kw.copy()
            on_element = value(kw.pop("scroll_on_element"))
            if type(on_element) is not bool or value(kw["location"]) not in ("top", "bottom", "point"):
                raise ValueError
            if value(kw["behavior"]) not in ("smooth", "instant", "auto") or type(value(kw["search_up"])) is not bool:
                raise ValueError
            if value(kw["location"]) == "point" and not {"left","top"} <= kw.keys():
                raise ValueError
            page_scroll = not on_element
            if page_scroll and (not isinstance(kw["element"], ast.Constant) or value(kw["element"]) is not None or value(kw["search_up"])):
                raise ValueError
        if name in ("element.get_element", "element.get_all_elements", "element.iter_all_elements",
                    "element.get_associated_elements"):
            kw = kw.copy()
            def consume(key, choices):
                if key in kw:
                    item = kw.pop(key)
                    if not isinstance(item, ast.Constant) or value(item) not in choices:
                        raise ValueError
            if name in ("element.get_element", "element.get_all_elements"):
                consume("select_type", ("selector",))
                consume("css_selector", ("", None))
                consume("xpath_selector", ("", None))
                related = value(kw.get("is_related_parent", ast.Constant(False)))
                consume("is_related_parent", (True, False))
                if related:
                    if not isinstance(kw["parent"], ast.Name):
                        raise ValueError
                else:
                    consume("parent", (None,))
            if name in ("element.get_all_elements", "element.iter_all_elements"):
                if value(kw["operation"]) not in ("element", "text"):
                    raise ValueError
                consume("attribute_name", ("", None))
                if name == "element.iter_all_elements":
                    consume("loop_start_index", ("0", 0))
                    consume("loop_end_index", ("-1", -1))
                    # The original Python for statement supplies enumerate itself.
                    consume("output_with_index", (True, False))
                else:
                    consume("output_with_element_count", (False,))
            if name == "element.get_associated_elements":
                kind = value(kw["associated_kind"])
                if kind == "child":
                    if value(kw["child_access_kind"]) not in ("all", "index"):
                        raise ValueError
                    if value(kw["child_access_kind"]) == "index" and "child_index" not in kw:
                        raise ValueError
                elif kind == "sibling":
                    if value(kw["sibling_direction"]) not in ("next", "previous"):
                        raise ValueError
                elif kind != "parent":
                    raise ValueError
                if isinstance(kw["element"], ast.Lambda) and isinstance(kw["element"].body, ast.Name):
                    kw["element"] = self.resolve(kw["element"])
            else:
                kw["element"] = kw.pop("selector")
        ignored = {"check_value", "retry_times", "focus_timeout", "relative_to", "to96dpi"}
        for k, v in kw.items():
            if k in WEB_DEFAULTS:
                if not isinstance(v, ast.Constant) or value(v) not in WEB_DEFAULTS[k]:
                    raise ValueError
            elif k not in keep and k not in ignored and k not in {"browser", "element", "selector"}:
                raise ValueError
        for k, choices in {"operation": ("text", "html", "other"), "state": ("appear", "disappear"),
                           "content_type": ("display", "undisplay"), "clicks": ("click", "dbclick"),
                           "button": ("left", "middle", "right"), "input_type": ("simulate", "cdp")}.items():
            if k == "operation" and name in ("element.iter_all_elements", "element.get_all_elements"):
                continue
            if k in kw and value(kw[k]) not in choices:
                raise ValueError
        required = {"element.input": "text", "element.get_details": "operation",
                    "element.wait": "state", "element.check": "mode",
                    "browser.element_display": "content_type"}.get(name)
        if name == "element.check" and value(kw.get("mode")) not in ("check", "uncheck"):
            raise ValueError
        if required and required not in kw:
            raise ValueError
        if value(kw.get("operation")) == "other" and "attribute_name" not in kw:
            raise ValueError
        keys = set()
        el = kw["selector" if name == "browser.element_display" else "element"]
        if isinstance(el, ast.Call) and ast.unparse(el.func) == "package.selector":
            if len(el.args) != 1 or el.keywords:
                raise ValueError
            key = value(el.args[0])
            steps = self.catalog.get(key)
            if not steps:
                raise LocatorReview("缺失或无法解析")
            indexed = any(s.get("review_index") for s in steps)
            scope = key.partition(">")[0] if key.startswith("element_") and ">" in key else None
            duplicate = any(k != key and v == steps and
                   (k.partition(">")[0] if k.startswith("element_") and ">" in k else None) == scope
                   for k, v in self.catalog.items())
            if indexed or duplicate:
                reason = "序号待验证" if indexed else "多个名称对应相同定位"
                steps = self.review(key, steps, reason) if self.review else None
                if not steps:
                    raise LocatorReview(reason)
            el = ast.parse(repr(steps), mode="eval").body
            keys = {b[2] for step in steps for b in step.get("bindings", [])}
            if keys:
                if not keys <= self.variable_keys:
                    raise LocatorReview("变量来源未确认")
        elif not page_scroll and not isinstance(el, ast.Name):
            raise ValueError
        options = [ast.keyword(k, self.resolve(kw[k])) for k in keep if k in kw]
        if keys:
            options.append(ast.keyword("variables", ast.Name("glv", ast.Load())))
        if name == "element.upload":
            options.append(ast.keyword("approved", ast.parse("_ctx.upload_files", mode="eval").body))
        return ast.Call(ast.parse("_web.action", mode="eval").body,
                        [ast.Constant(name), self.resolve(kw["browser"]), el],
                        options)

    def visit_Assign(self, node):
        if isinstance(node.targets[0], (ast.List, ast.Tuple)):
            self.unpack.add(id(node.value))
        return self.generic_visit(node)

    def visit_Return(self, node):
        if node.value is None:
            return ast.copy_location(ast.Return(ast.Name("args", ast.Load())), node)
        return self.generic_visit(node)

    def visit_FunctionDef(self, node):
        try:
            clean_helper(node)
            if any(isinstance(x, ast.Name) and x.id in {"xbot_visual", "package", "xbot"}
                   for x in ast.walk(node)):
                raise ValueError
        except ValueError:
            return ast.copy_location(ast.Expr(self.reject(node, "nested function")), node)
        # Preserve local return values and closure bindings. Flow-level return
        # rewriting must not run inside ordinary Python helpers.
        return node

    def reject(self, node, label):
        position = f"{self.module}:{node.lineno} {label}"
        self.reasons.append(position)
        return ast.copy_location(ast.Call(ast.Name("_missing_step", ast.Load()),
                                          [ast.Constant(position)], []), node)

    def resolve(self, arg):
        if isinstance(arg, ast.Lambda):
            if arg.args.args or arg.args.posonlyargs or arg.args.kwonlyargs or arg.args.vararg or arg.args.kwarg:
                return self.reject(arg, "parameterized lambda")
            return self.visit(arg.body)
        return self.visit(arg)

    def visit_Call(self, node):
        full = ast.unparse(node.func)
        if full == "enumerate" and node.args:
            self.enumerated.add(id(node.args[0]))
        if full == "time.sleep" and len(node.args) == 1 and not node.keywords:
            return ast.Call(ast.parse("_ops.wait", mode="eval").body, [self.visit(node.args[0]), ast.Name("_ctx", ast.Load())], [])
        if not full.startswith("xbot_visual."):
            return self.generic_visit(node)
        name = full.removeprefix("xbot_visual.")
        kw = {k.arg: k.value for k in node.keywords if k.arg != "_block"}
        if (name == "web.element.iter_all_elements" and value(kw.get("output_with_index"))
                and id(node) not in self.enumerated):
            return self.reject(node, name + " index requires enumerate")
        if name == "sh_str" and len(node.args) == 1 and not kw:
            self.counts[name] += 1
            return ast.Call(ast.Name("str", ast.Load()), [self.resolve(node.args[0])], [])
        if node.args or None in kw:
            return self.reject(node, name)
        try:
            result = self.translate(name, kw, id(node) in self.unpack)
        except LocatorReview as exc:
            return self.reject(node, f"{name} [定位器{exc}]")
        except (KeyError, ValueError, TypeError, AttributeError):
            return self.reject(node, name)
        if isinstance(result, ast.Call) and ast.unparse(result.func) == "_web.action":
            result.keywords.extend([
                ast.keyword("site", ast.Constant(f"{self.module}:{node.lineno}")),
                ast.keyword("diagnostics_dir", ast.parse("_ctx.diagnostics_dir", mode="eval").body)])
        if name == "process.run" and isinstance(result, ast.Call) and ast.unparse(result.func) == "_feishu.dispatch":
            name = "bitable." + result.args[2].value
        self.counts[name] += 1
        return ast.copy_location(result, node)

    def bitable(self, spec, inputs, outputs):
        operation, app, table, extra, expected = spec
        data = {value(k): v for k, v in zip(inputs.keys, inputs.values)}
        if (len(data) != len(inputs.keys) or outputs != [expected] or
                set(data) != {app, table, "连接程序", *extra.split()}):
            raise ValueError
        if not isinstance(value(data["连接程序"]), str):
            raise ValueError
        site = f"{self.module}:{inputs.lineno}:{inputs.col_offset}"
        args = {}
        for slot, field in (("app", app), ("table", table)):
            expr = data[field]
            if isinstance(expr, ast.Lambda):
                expr = expr.body
            if isinstance(expr, ast.Constant):
                if not isinstance(expr.value, str) or not expr.value:
                    raise ValueError
                args[slot] = ast.Constant(None)
            else:
                args[slot] = self.resolve(data[field])
        for field in extra.split():
            args[field] = self.resolve(data[field])
        return ast.Call(ast.parse("_feishu.dispatch", mode="eval").body,
                        [ast.Name("_ctx", ast.Load()), ast.Constant(site), ast.Constant(operation),
                         ast.Dict([ast.Constant(k) for k in args], list(args.values()))], [])

    def translate(self, name, kw, unpack=False):
        if name in ("dir.get_special_dir", "dir.find_files", "dir.makedir", "file.get_file_parts", "file.remove"):
            context = ast.Name("_ctx", ast.Load())
            def call(helper, *args):
                return ast.Call(ast.parse("_ops." + helper, mode="eval").body, list(args), [])
            if name == "dir.get_special_dir" and set(kw) == {"special_dir_name"}:
                if value(kw["special_dir_name"]) in ("DesktopDirectory", "TEMP"):
                    return call("special_dir", context, kw["special_dir_name"])
            if name == "file.get_file_parts" and set(kw) == {"path"}:
                return call("file_parts", self.resolve(kw["path"]))
            if name == "dir.makedir" and set(kw) == {"parent", "name"}:
                return call("make_dir", context, self.resolve(kw["parent"]), self.resolve(kw["name"]))
            if name == "file.remove" and set(kw) == {"paths", "not_move_to_trash"} and value(kw["not_move_to_trash"]) is True:
                return call("remove_files", context, self.resolve(kw["paths"]))
            if name == "dir.find_files" and set(kw) == set("path patterns find_subdir skip_hidden_file is_sort sort_by sort_way".split()):
                pattern = value(kw["patterns"])
                if (isinstance(pattern, str) and re.fullmatch(r"\*(?:\.(?:\*|[\w-]+))?", pattern)
                        and value(kw["find_subdir"]) is False and value(kw["skip_hidden_file"]) is False
                        and type(value(kw["is_sort"])) is bool and value(kw["sort_by"]) in ("name", "create_time")
                        and value(kw["sort_way"]) in ("increase", "decrease")):
                    return call("find_files", self.resolve(kw["path"]), kw["patterns"], kw["is_sort"], kw["sort_by"], kw["sort_way"])
            raise ValueError
        if name == "text.extract_content_from_text":
            if set(kw) != {"text", "extract_way", "regular_pattern", "just_get_first", "ignore_case"}:
                raise ValueError
            way, pattern = value(kw["extract_way"]), value(kw["regular_pattern"])
            if not isinstance(pattern, str) or not pattern or way not in ("custom", "number"):
                raise ValueError
            if any(type(value(kw[k])) is not bool for k in ("just_get_first", "ignore_case")):
                raise ValueError
            try:
                regex = re.compile(pattern, re.IGNORECASE if value(kw["ignore_case"]) else 0)
            except (re.error, OverflowError) as exc:
                raise ValueError from exc
            if regex.groups > 1 and not (way == "number" and pattern == r"([\-\+]?\d+(\.\d+)?)"):
                raise ValueError
            return ast.Call(ast.parse("_ops.extract_content", mode="eval").body,
                            [self.resolve(kw[k]) for k in ("text", "regular_pattern", "just_get_first", "ignore_case")], [])
        if name.startswith("excel."):
            return self.excel(name[6:], kw)
        if name.startswith("web."):
            return self.browser(name[4:], kw)
        if name == "process.invoke_module":
            module = value(kw["module"])
            entry = value(kw["function"])
            if not module.startswith(("xbot_extensions.", "xbot_robot.")):
                module = self.namespace + "." + module
            key = module + ":" + entry
            params = kw["params"]
            if (entry == "main" or key not in self.functions or not isinstance(params, ast.Dict)
                    or set(kw) - {"module", "function", "package", "params"}
                    or not all(isinstance(value(k), str) for k in params.keys)):
                raise ValueError
            self.dependencies.add(key)
            args = ast.Dict(params.keys, [self.resolve(v) for v in params.values])
            return ast.Call(ast.parse("_ctx.call", mode="eval").body, [ast.Constant(key), args], [])
        if name == "workflow.multiconditional_judgment":
            if set(kw) != {"relation", "conditionals"} or not isinstance(kw["conditionals"], ast.List):
                raise ValueError
            op = {"and": ast.And, "or": ast.Or}[value(kw["relation"])]
            checks = []
            for item in kw["conditionals"].elts:
                check = {value(k): v for k, v in zip(item.keys, item.values)}
                checks.append(self.translate("workflow.test", check))
            if not checks:
                raise ValueError
            return checks[0] if len(checks) == 1 else ast.BoolOp(op(), checks)
        if name == "process.run":
            target = value(kw["process"])
            if not target.startswith(("xbot_extensions.", "xbot_robot.")):
                target = self.namespace + "." + target
            key = target + ":main"
            inputs = kw["inputs"]
            outputs = ast.literal_eval(kw["outputs"])
            if (not isinstance(inputs, ast.Dict) or
                not isinstance(outputs, list) or not all(isinstance(x, str) for x in outputs) or
                set(kw) - {"process", "package", "inputs", "outputs"} or
                not all(isinstance(value(k), str) for k in inputs.keys)):
                raise ValueError
            prefix, _, process = target.rpartition(".")
            if prefix == "xbot_extensions.activity_0c9bdbbc" and process in BITABLE:
                return self.bitable(BITABLE[process], inputs, outputs)
            if key not in self.functions:
                raise ValueError
            args = ast.Dict(inputs.keys, [self.resolve(v) for v in inputs.values])
            self.dependencies.add(key)
            result = ast.Call(ast.parse("_ctx.call", mode="eval").body, [ast.Constant(key), args, kw["outputs"]], [])
            if len(outputs) > 1:
                if not unpack or len(set(outputs)) != len(outputs):
                    raise ValueError
                return ast.Call(ast.Attribute(result, "values", ast.Load()), [], [])
            return result
        if name in HELPERS:
            required, optional = SIGNATURES[HELPERS[name]]
            if set(required.split()) - kw.keys() or kw.keys() - set((required + " " + optional).split()):
                raise ValueError
            if name == "programing.variable" and "value_type" in kw and value(kw["value_type"]) not in (
                    "str", "int", "float", "bool", "list", "dict", "any"):
                raise ValueError
            if name == "workflow.test" and value(kw["operator"]) not in (
                    "==", "!=", ">", ">=", "<", "<=", "in", "not in", "starts with",
                    "empty value", "not empty value", "is true", "is false", "is none"):
                raise ValueError
            return ast.Call(ast.parse("_ops." + HELPERS[name], mode="eval").body, [],
                            [ast.keyword(k, self.resolve(v)) for k, v in kw.items()])
        if name == "programing.sleep" and value(kw["random_number"]) is not False:
            raise ValueError
        if name == "file.read" and value(kw["read_way"]) != "all_text":
            raise ValueError
        if name == "datetime.add" and value(kw["unit"]) not in {"second", "minute", "hour", "day"}:
            raise ValueError
        if name in {"datetime.add", "datetime.from_timestamp"} and not unpack:
            raise ValueError
        if name == "list.append_or_insert":
            pattern = {"append": "LST.append(ELEM)", "insert": "LST.insert(int(INDEX), ELEM)"}[value(kw["insert_way"])]
        elif name == "workflow.list_iterator":
            if (str(value(kw["loop_start_index"])) != "0" or str(value(kw["loop_end_index"])) != "-1"
                    or value(kw["output_with_index"]) is not False):
                raise ValueError
            pattern = "LIST"
        else:
            pattern = RULES[name]
        tree = ast.parse(pattern, mode="eval").body
        keys = {n.id.lower() for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id.isupper()}
        if set(kw) - keys - OPTIONS.get(name, set()):
            raise ValueError
        replacements = {k.upper(): self.resolve(kw[k]) for k in keys}

        class Fill(ast.NodeTransformer):
            def visit_Name(self, n):
                return replacements.get(n.id, n)
        return Fill().visit(tree)


def adapter_for(call, namespace):
    if ast.unparse(call.func) != "xbot_visual.process.run":
        return None
    import copy
    translator = Translator(namespace + ".main", [])
    result = translator.visit(copy.deepcopy(call))
    if (not translator.reasons and isinstance(result, ast.Call)
            and ast.unparse(result.func) == "_feishu.dispatch"):
        return "bitable." + result.args[2].value
    return None


def unknown_globals(table):
    names = {s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced()}
    for child in table.get_children():
        names.update(unknown_globals(child))
    return names - SAFE_GLOBALS


def check_signature(fn):
    if fn.decorator_list or fn.args.posonlyargs or getattr(fn, "type_params", None):
        raise ValueError("unsupported function signature")
    for default in fn.args.defaults + fn.args.kw_defaults:
        if default is not None and not isinstance(default, ast.Constant):
            raise ValueError("dynamic default")
    fn.returns = None


def allowed_import(node):
    reserved = {"_ops", "_ctx", "_web", "_feishu", "_excel", "glv", "package", "xbot_visual"}
    if any((a.asname or a.name) in reserved or a.name == "*" for a in node.names):
        return False
    if isinstance(node, ast.Import):
        return all(a.name in MODULE_IMPORTS for a in node.names)
    return not node.level and node.module in MODULE_IMPORTS


def clean_helper(fn):
    for node in ast.walk(fn):
        if isinstance(node, ast.FunctionDef):
            check_signature(node)
        if isinstance(node, ast.arg):
            node.annotation = None
        if isinstance(node, (ast.Import, ast.ImportFrom)) and allowed_import(node):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Yield, ast.YieldFrom)):
            raise ValueError("manual module scope review")
        if isinstance(node, (ast.AsyncFunctionDef, ast.ClassDef)):
            raise ValueError("manual module scope review")


def clean_class(cls):
    if cls.bases or cls.keywords or cls.decorator_list or getattr(cls, "type_params", None):
        raise ValueError("manual module scope review")
    for node in cls.body:
        if isinstance(node, ast.FunctionDef):
            clean_helper(node)
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            if any(any(part in t.id.lower() for part in ("config", "password", "token", "secret", "api_key"))
                   for t in node.targets):
                raise ValueError("manual module scope review")
            expr = node.value
            if isinstance(expr, ast.Call) and ast.unparse(expr.func) == "re.compile" and not expr.keywords and len(expr.args) == 1:
                expr = expr.args[0]
            if any(isinstance(x, (ast.Call, ast.Name, ast.Attribute, ast.Starred)) for x in ast.walk(expr)):
                raise ValueError("manual module scope review")
            ast.literal_eval(expr)
        elif not (isinstance(node, ast.Pass) or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
            raise ValueError("manual module scope review")


def helper_scope(tree, entries, module):
    definitions = collections.defaultdict(list)
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            definitions[n.name].append(n)
    selected = {}
    pending = list(entries)
    while pending:
        name = pending.pop()
        if name in selected:
            continue
        if len(definitions[name]) != 1:
            raise ValueError("missing or duplicate function")
        fn = definitions[name][0]
        if isinstance(fn, ast.ClassDef):
            clean_class(fn)
        else:
            clean_helper(fn)
        selected[name] = fn
        # Resolve referenced module-level helpers only, respecting locally shadowed names.
        table = next(t for t in symtable.symtable(ast.unparse(fn), module, "exec").get_children()
                     if t.get_name() == fn.name and t.get_type() in ("function", "class"))
        needs = {s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced()}
        for child in table.get_children():
            needs.update(unknown_globals(child))
        pending.extend(sorted(needs.intersection(definitions)))
    imports = []
    used = {node.id for fn in selected.values() for node in ast.walk(fn) if isinstance(node, ast.Name)}
    for n in tree.body:
        if isinstance(n, ast.Import):
            for alias in n.names:
                if alias.name in MODULE_IMPORTS and (alias.asname or alias.name) in used:
                    imports.append(ast.Import([alias]))
        elif isinstance(n, ast.ImportFrom) and not n.level and n.module in MODULE_IMPORTS:
            names = [a for a in n.names if (a.asname or a.name) in used]
            if names:
                imports.append(ast.ImportFrom(n.module, names, 0))
    return imports, selected


def module_bindings(tree):
    names = collections.Counter()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names[n.name] += 1
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name.split(".")[0] for a in n.names)
        else:
            names.update(x.id for x in ast.walk(n) if isinstance(x, ast.Name) and isinstance(x.ctx, (ast.Store, ast.Del)))
    return names


def extra_builtins(tree):
    names = module_bindings(tree)
    return set() if "*" in names else EXTRA_BUILTINS - names.keys()


def bind_external(tree, fn, module, path, missing):
    counts = module_bindings(tree)
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name not in missing or counts[name] != 1 or not name.endswith("_CONFIG") or not name.isupper():
                continue
            if not isinstance(node.value, ast.Dict) or not node.value.keys:
                continue
            keys = [value(k) for k in node.value.keys]
            if not all(isinstance(k, str) and k.isidentifier() for k in keys) or len(set(keys)) != len(keys):
                continue
            if any(not isinstance(v, ast.Constant) for v in node.value.values):
                continue
            site = module + "." + name
            fn.body.insert(0, ast.parse(f"{name} = _ctx.require_config({site!r}, {keys!r})").body[0])
        if not (path and isinstance(node, ast.ImportFrom) and node.level == 1 and node.module
                and node.module.isidentifier() and node.module != Path(path).stem):
            continue
        for alias in node.names:
            local = alias.asname or alias.name
            if local not in missing or counts[local] != 1 or not local.isidentifier():
                continue
            sibling = Path(path).with_name(node.module + ".py")
            if not sibling.is_file() or sibling.resolve().parent != Path(path).resolve().parent:
                continue
            try:
                source = ast.parse(sibling.read_bytes())
                imports, selected = helper_scope(source, [alias.name], node.module)
                names = module_bindings(source)
                if any(names[k] != 1 for k in selected):
                    continue
                factory = ast.parse(f"def _load_{local}():\n    return {alias.name}").body[0]
                factory.body[:0] = imports + list(selected.values())
                code = ast.unparse(ast.fix_missing_locations(factory))
                if unknown_globals(symtable.symtable(code, module, "exec")) - extra_builtins(source):
                    continue
                if any(isinstance(x, ast.Name) and x.id == factory.name for x in ast.walk(fn)):
                    continue
                fn.body[:0] = [factory, ast.parse(f"{local} = {factory.name}()").body[0]]
            except (SyntaxError, ValueError, OSError, RecursionError):
                continue


def module_function(tree, entry, module, index, path=None):
    imports, selected = helper_scope(tree, [entry], module)
    wrapper = ast.parse(f"def step_{index}(_ctx, _params):\n    return {entry}(**_params)").body[0]
    wrapper.body[0:0] = imports + list(selected.values())
    code = ast.unparse(ast.fix_missing_locations(wrapper))
    missing = unknown_globals(symtable.symtable(code, module, "exec")) - extra_builtins(tree)
    if missing:
        bind_external(tree, wrapper, module, path, missing)
        code = ast.unparse(ast.fix_missing_locations(wrapper))
        missing = unknown_globals(symtable.symtable(code, module, "exec")) - extra_builtins(tree)
    if missing:
        return None, [f"{module}:{selected[entry].lineno} unresolved globals: " + ", ".join(sorted(missing))], {}, []
    return code, [], {}, []


def attach_helpers(tree, fn, module, missing, path=None):
    # Keep helper locals separate from the flow's variables and arguments.
    definitions = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n is not fn}
    entries = sorted(missing & definitions)
    try:
        imports, helpers = helper_scope(tree, entries, module)
    except ValueError:
        # Keep the translated flow draft and report unresolved names.
        return
    bindings = set(entries)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in MODULE_IMPORTS and (alias.asname or alias.name) in missing:
                    imports.append(ast.Import([alias]))
                    bindings.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module in MODULE_IMPORTS:
            for alias in node.names:
                if (alias.asname or alias.name) in missing:
                    imports.append(ast.ImportFrom(node.module, [alias], 0))
                    bindings.add(alias.asname or alias.name)
    if not bindings:
        return
    seen = set()
    unique = []
    for imp in imports:
        for alias in imp.names:
            key = (getattr(imp, "module", None), alias.name, alias.asname)
            if key not in seen:
                seen.add(key)
                unique.append(ast.Import([alias]) if isinstance(imp, ast.Import)
                              else ast.ImportFrom(imp.module, [alias], 0))
    imports = unique
    names = ", ".join(sorted(bindings))
    factory, assign = ast.parse(f"def _flow_helpers():\n    return {names}\n{names} = _flow_helpers()").body
    factory.body[:0] = imports + list(helpers.values())
    factory_code = ast.unparse(ast.fix_missing_locations(factory))
    counts = module_bindings(tree)
    bound = set(helpers) | {a.asname or a.name for imp in imports for a in imp.names}
    if any(counts[key] != 1 for key in bound):
        return
    required = unknown_globals(symtable.symtable(factory_code, module, "exec")) - extra_builtins(tree)
    if required:
        bind_external(tree, factory, module, path, required)
        factory_code = ast.unparse(ast.fix_missing_locations(factory))
    if unknown_globals(symtable.symtable(factory_code, module, "exec")) - extra_builtins(tree) - {"_ctx"}:
        return
    local = next(t for t in symtable.symtable(ast.unparse(fn), module, "exec").get_children()
                 if t.get_name() == fn.name and t.get_type() == "function")
    locals_used = {s.get_name() for s in local.get_symbols() if s.is_local()}
    if "_flow_helpers" in local.get_identifiers() or locals_used & (SAFE_GLOBALS | EXTRA_BUILTINS):
        return
    fn.body[:0] = [factory, assign]


def convert(path, module, functions, index, entry="main", catalog=None, review=None):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        tree = ast.parse(path.read_bytes())
    if entry != "main":
        return module_function(tree, entry, module, index, path)
    entries = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"]
    if len(entries) != 1 or entries[0].decorator_list or ast.unparse(entries[0].args) != "args":
        raise ValueError("unsupported signature")
    fn = entries[0]
    if any(isinstance(n, (ast.Import, ast.ImportFrom)) and not allowed_import(n)
           or isinstance(n, (ast.Global, ast.Nonlocal, ast.Yield, ast.YieldFrom))
           or isinstance(n, ast.Name) and n.id in {"_ops", "_ctx", "_web", "_feishu", "_excel"} for n in ast.walk(fn)):
        raise ValueError("manual scope review")
    transformer = Translator(module, functions, catalog, review)
    transformer.variable_keys = {
        n.slice.value for n in ast.walk(fn) if isinstance(n, ast.Subscript)
        and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str)
        and ast.unparse(n.value) in ("glv", "package.variables")
    }
    fn.body = [transformer.visit(stmt) for stmt in fn.body]
    fn.name = f"step_{index}"
    fn.args.args.insert(0, ast.arg(arg="_ctx"))
    fn.returns = None
    fn.body.insert(0, ast.parse(f"glv = _ctx.variables({transformer.namespace!r})").body[0])
    fn.body.append(ast.Return(ast.Name("args", ast.Load())))
    code = ast.unparse(ast.fix_missing_locations(fn))
    missing = unknown_globals(symtable.symtable(code, str(path), "exec")) - {"_missing_step", "_feishu", "_excel"}
    if missing:
        attach_helpers(tree, fn, module, missing, path)
        bind_external(tree, fn, module, path, missing)
        code = ast.unparse(ast.fix_missing_locations(fn))
        missing = unknown_globals(symtable.symtable(code, str(path), "exec")) - {"_missing_step", "_feishu", "_excel"}
        missing -= extra_builtins(tree)
    if missing:
        transformer.reasons.append(module + " unresolved globals: " + ", ".join(sorted(missing)))
    return code, transformer.reasons, dict(transformer.counts), sorted(transformer.dependencies)


def translate_project(source, graph, output, verify=None):
    root = Path(source).resolve()
    if root.name == "xbot_robot":
        root = root.parent
    output = Path(output)
    tree = ast.parse((output / "flows.py").read_text(encoding="utf-8"))
    keys = [ast.literal_eval(n.targets[0].slice) for n in tree.body if isinstance(n, ast.Assign)
            and isinstance(n.targets[0], ast.Subscript)]
    lines = ["import data_ops as _ops", "FUNCTIONS = {}", ""]
    bodies = {}
    status = {}
    catalogs = {}
    locator_tools = runpy.run_path(str(Path(__file__).with_name("web_locators.py")))
    shared_hints, local_hints, reviews, matches = {}, {}, {}, {}
    shared = locator_tools["libraries"](root, shared_hints)
    for i, key in enumerate(keys):
        module, entry = key.split(":")
        path = root.joinpath(*module.split(".")).with_suffix(".py")
        code, reasons, counts, deps = None, [], {}, []
        try:
            if not path.resolve().is_relative_to(root):
                raise ValueError
            xml = path.parent / "selectorsV2.xml"
            if xml not in catalogs:
                catalogs[xml] = shared["locators"].copy()
                local_hints[xml] = shared_hints.copy()
                if xml.is_file() and xml.resolve().is_relative_to(root):
                    try:
                        catalogs[xml].update(locator_tools["read_xml"](xml, hints=local_hints[xml])["locators"])
                    except (ParseError, OSError, ValueError):
                        pass
            def review(name, steps, reason):
                pair = (module, name)
                if pair not in matches:
                    hints = local_hints[xml].get(name, [])
                    selected, result = verify(module, name, steps, hints) if verify else (None, "待验证")
                    reviews.setdefault(module, {})[name] = dict(html="", expected="", reason=reason,
                        attributes=sorted({k for k, _ in hints}), result=result)
                    matches[pair] = selected
                return matches[pair]
            code, reasons, counts, deps = convert(path, module, keys, i, entry, catalogs[xml], review)
        except (ValueError, OSError, SyntaxError, RecursionError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and str(exc) in {
                "missing or duplicate function", "unsupported function signature", "dynamic default",
                "manual module scope review", "unsupported signature", "manual scope review"
            } else type(exc).__name__
            reasons = [module + " " + reason + " at " + str(getattr(exc, "lineno", "-"))]
        bodies[key] = code
        status[key] = dict(blockers=reasons, translated=counts, dependencies=deps,
                           partial=bool(code and reasons and counts))
    if reviews:
        (output / "locator-review.json").write_text(json.dumps(reviews, ensure_ascii=False, indent=2), encoding="utf-8")
    blocked = {key for key, info in status.items() if info["blockers"]}
    while True:
        more = {k for k, info in status.items() if blocked.intersection(info["dependencies"])} - blocked
        if not more:
            break
        blocked.update(more)
    drafts = output / "review"
    for i, (key, info) in enumerate(status.items()):
        info["blocked_by"] = sorted(blocked.intersection(info["dependencies"]))
        code = bodies[key]
        if key in blocked:
            if code and (info["partial"] or info["blocked_by"]):
                drafts.mkdir(exist_ok=True)
                path = drafts / f"step_{i}.py.txt"
                info["draft"] = path.relative_to(output).as_posix()
                path.write_text("# REVIEW ONLY: " + key + "\n" + code + "\n", encoding="utf-8")
            code = f"def step_{i}(_ctx, args):\n    raise NotImplementedError({key!r})"
        lines.extend([code, f"FUNCTIONS[{key!r}] = step_{i}", ""])
    if any(name.startswith("web.") for info in status.values() for name in info["translated"]):
        lines.insert(0, "import browser_ops as _web")
        shutil.copyfile(Path(__file__).with_name("web_locators.py"), output / "web_locators.py")
        shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/browser_ops.py", output / "browser_ops.py")
    if any(name.startswith("excel.") and "draft" not in info for info in status.values() for name in info["translated"]):
        lines.insert(0, "import excel_ops as _excel")
        shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/excel_ops.py", output / "excel_ops.py")
    if any(name.startswith("bitable.") for info in status.values() for name in info["translated"]):
        lines.insert(0, "import feishu as _feishu")
        shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/feishu.py", output / "feishu.py")
        shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/local_table.py", output / "local_table.py")
        sites = {}
        for key, code in bodies.items():
            if not code or not any(n.startswith("bitable.") for n in status[key]["translated"]):
                continue
            for call in ast.walk(ast.parse(code)):
                if isinstance(call, ast.Call) and ast.unparse(call.func) == "_feishu.dispatch":
                    site = value(call.args[1])
                    sites[site] = {"operation": value(call.args[2]), "draft": key in blocked,
                                   "configure": [value(k) for k, v in zip(call.args[3].keys, call.args[3].values)
                                                 if isinstance(v, ast.Constant) and v.value is None
                                                 and value(k) in {"app", "table"}]}
        (output / "bitable-sites.json").write_text(json.dumps(sites, ensure_ascii=False, indent=2), encoding="utf-8")
    result = "\n".join(lines)
    template = {}
    for body in bodies.values():
        if not body or "require_config" not in body:
            continue
        for call in ast.walk(ast.parse(body)):
            if (isinstance(call, ast.Call) and ast.unparse(call.func) == "_ctx.require_config"
                    and len(call.args) == 2 and isinstance(call.args[1], ast.List)):
                template[value(call.args[0])] = {value(k): None for k in call.args[1].elts}
    if template:
        (output / "config-template.json").write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
    compile(result, "flows.py", "exec")
    shutil.copyfile(Path(__file__).resolve().parents[1] / "examples/data_ops.py", output / "data_ops.py")
    (output / "flows.py").write_text(result, encoding="utf-8")
    (output / "translation.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    dependencies = runpy.run_path(str(Path(__file__).with_name("dependencies.py")))
    dependencies["write_requirements"](output, status)
    summary = ["# 自动翻译草稿，需审核和测试", "", *graph["issues"]]
    if any({"dir.makedir", "file.remove"} & info["translated"].keys() for info in status.values()):
        summary.append("目录创建和文件移除默认禁用。传入专用 file_root 后，移除操作会将文件移到同目录的 .removed- 随机子目录。")
    if any("web.browser.close" in info["translated"] for info in status.values()):
        summary.append("关闭页面只处理本次流程通过 web.create 创建的标签页。不会终止浏览器进程，指定外部页面会报错。")
    if any("text.extract_content_from_text" in info["translated"] for info in status.values()):
        summary.append("文本提取取首个捕获组，无分组取完整匹配。未匹配返回空字符串或空列表，需核对业务预期。")
    for key, info in status.items():
        state = " 部分翻译" if info["partial"] else (" 待补全" if info["blockers"] else (
            " 依赖受阻" if info["blocked_by"] else " 已生成，未验证"))
        summary.append("- " + key + state)
        if "draft" in info:
            summary.append("  - [查看草稿](" + info["draft"] + ")")
        summary.extend("  - " + dep for dep in info["blocked_by"])
        summary.extend("  - " + line for line in info["blockers"])
    (output / "conversion.md").write_text("\n".join(summary), encoding="utf-8")
    return status
