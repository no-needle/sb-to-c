import io
import json
import runpy
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from zipfile import ZipFile

from sb_migrate import web


class SkillTest(unittest.TestCase):
    def test_download(self):
        with web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                with urllib.request.urlopen(url + "/", timeout=5) as response:
                    self.assertIn(b'/yingdao-to-python.zip', response.read())
                with urllib.request.urlopen(url + "/yingdao-to-python.zip", timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(), "application/zip")
                    with ZipFile(io.BytesIO(response.read())) as archive:
                        self.assertIsNone(archive.testzip())
                        self.assertEqual(set(archive.namelist()),
                                         {"yingdao-to-python/" + n for n in web.SKILL_FILES})
                        for name in web.SKILL_FILES:
                            self.assertEqual(archive.read("yingdao-to-python/" + name),
                                             (web.SKILL / name).read_bytes())
            finally:
                server.shutdown()
                thread.join()

    def test_inventory_and_check(self):
        inventory = runpy.run_path(str(web.SKILL / "scripts/inspect_flow.py"))["inventory"]
        check = runpy.run_path(str(web.SKILL / "scripts/check_output.py"))["check"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "package.json").write_text(json.dumps({"flows": ["main", "sub"]}))
            (root / "main.py").write_text("import xbot\nraise RuntimeError()")
            (root / "sub.py").write_text("import pyautogui")
            result = inventory(root)
            self.assertEqual(len(result["package.json"]["flows"]), 2)
            self.assertTrue(result["sub.py"]["desktop_review"])
            self.assertEqual(len(check(root)), 2)
            (root / "main.py").write_text("from sub import run\nrun()")
            (root / "sub.py").write_text("def run(): return 1")
            self.assertFalse(check(root))

    def test_data(self):
        convert = runpy.run_path(str(web.SKILL / "examples/data.py"))["main"]
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "in.csv", Path(tmp) / "out.json"
            src.write_text("id,status\n001,ready\n002,skip\n", encoding="utf-8-sig")
            convert(src, dst)
            self.assertEqual(json.loads(dst.read_text()), ["001"])
            with self.assertRaises(FileExistsError):
                convert(src, dst)

    def test_cloud_report(self):
        audit = runpy.run_path(str(web.SKILL / "scripts/audit.py"))["report"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "main.py").write_text("import xbot_visual as v\nv.ipaas.run(auth_id='private', _block=('topic',1,'list_tables'))")
            (root / "broken.py").write_text("def (")
            doc = audit(root)
            self.assertIn("xbot_visual.ipaas.run / list_tables", doc)
            self.assertIn("main.py:2", doc)
            self.assertNotIn("private", doc)
            self.assertIn("SyntaxError", doc)

    def test_feishu(self):
        from unittest.mock import Mock
        api = runpy.run_path(str(web.SKILL / "examples/feishu.py"))
        request = Mock(side_effect=[
            dict(items=[1], has_more=True, page_token="next"),
            dict(items=[2], has_more=False),
            dict(record={"record_id": "test"}),
        ])
        api["list_tables"].__globals__["_request"] = request
        self.assertEqual(api["list_tables"]("app"), (2, [1, 2]))
        self.assertEqual(request.call_args.args[1]["page_token"], "next")
        add = api["add_record"]
        self.assertTrue(add("app", "table", {"name": "test"})["preview"])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(add("app", "table", {"name": "test"}, commit=True)["record_id"], "test")
        self.assertEqual(request.call_args.args[0], "app/tables/table/records")
        request.side_effect = [dict(has_more=True, page_token="a")] * 2
        with self.assertRaises(RuntimeError):
            api["list_tables"]("app")

    def test_queue(self):
        queue_type = runpy.run_path(str(web.SKILL / "examples/local_queue.py"))["LocalQueue"]
        with tempfile.TemporaryDirectory() as tmp:
            q = queue_type(Path(tmp) / "q.db")
            q.enqueue("q", {"id": "001"})
            item = q.dequeue("q")
            self.assertEqual(item["payload"]["id"], "001")
            self.assertIsNone(q.dequeue("q"))
            q.update_item(item, "done")
            with self.assertRaises(ValueError):
                q.update_item(item, "failed")

    def test_network(self):
        api = runpy.run_path(str(web.SKILL / "examples/network.py"))
        for name in ("feishu", "wxwork"):
            self.assertTrue(api["notify_text"](name, "test")["preview"])
        with self.assertRaises(PermissionError):
            api["rest_request"]("https://example.invalid", "POST")

    def test_flow_graph(self):
        tools = runpy.run_path(str(web.SKILL / "scripts/flow_graph.py"))
        check = runpy.run_path(str(web.SKILL / "scripts/check_output.py"))["check"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "src"
            app = root / "xbot_robot"
            extension = root / "xbot_extensions" / "demo"
            extension.mkdir(parents=True)
            app.mkdir()
            (app / "package.json").write_text('{"flows":[{"filename":"main"}]}')
            (app / "main.py").write_text('import xbot_visual as v\ndef main(args):\n v.process.run(process="xbot_extensions.demo.start", inputs={"a":"private-value"}, outputs=["x"])')
            (extension / "start.py").write_text('def main(args):\n xbot_visual.process.run(process="next")')
            (extension / "next.py").write_text('def main(args):\n glv["flag"]=1\n xbot_visual.process.run(process="start")\n xbot_visual.process.run(process=args["key"])')
            graph = tools["graph"](root)
            self.assertEqual(len(graph["reachable"]), 3)
            self.assertEqual(len(graph["cycles"]), 1)
            self.assertEqual(graph["nodes"]["xbot_extensions.demo.next"]["globals"], ["flag"])
            self.assertIn("dynamic call", graph["issues"][0])
            self.assertNotIn("private-value", json.dumps(graph))
            out = Path(temp) / "dest"
            tools["scaffold"](graph, out)
            self.assertTrue(any("unresolved step" in error for error in check(out)))
            with self.assertRaises(FileExistsError):
                tools["scaffold"](graph, out)

    def test_flow_context(self):
        Context = runpy.run_path(str(web.SKILL / "examples/flow_context.py"))["Context"]

        def step(ctx, args):
            ctx.variables()["n"] = 2
            args["items"].append("ok")
            return {"a": 1, "b": 3}

        ctx = Context({"step": step, "loop": lambda c, a: c.call("loop")}, max_depth=3)
        items = []
        self.assertEqual(ctx.call("step", {"items": items}, ["a"]), 1)
        self.assertEqual(items, ["ok"])
        self.assertEqual(ctx.call("step", {"items": []}, ["a", "b"]), {"a": 1, "b": 3})
        self.assertEqual(ctx.variables("ext"), {})
        self.assertEqual(Context({}).variables(), {})
        with self.assertRaises(RecursionError):
            ctx.call("loop")
        self.assertEqual(ctx.stack, [])

    def test_translated_project_from_zip(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = root / "yingdao-to-python/scripts/flow_graph.py"
            src = root / "app/xbot_robot"
            src.mkdir(parents=True)
            (src / "package.json").write_text('{"flows":[{"filename":"main"},{"filename":"child"}]}')
            (src / "main.py").write_text("""import xbot_visual
def main(args):
    glv['threshold'] = 2
    a, b = xbot_visual.process.run(process='child', package=__name__, inputs={'text':lambda:'[1,2,3]'}, outputs=['a','b'])
    args['answer'] = [a,b]
""")
            (src / "child.py").write_text("""import xbot_visual
def main(args):
    items = xbot_visual.json.to_json(text=lambda:args['text'])
    out = xbot_visual.list.create()
    try:
        for i in xbot_visual.workflow.list_iterator(list=items, loop_start_index='0', loop_end_index='-1', output_with_index=False):
            if xbot_visual.workflow.multiconditional_judgment(relation='and',conditionals=[{'operand1':lambda:i,'operator':'>=','operand2':lambda:glv['threshold']},{'operand1':i,'operator':'!=','operand2':'3'}]):
                xbot_visual.list.append_or_insert(lst=out,insert_way='append',elem=lambda:i)
        return
    finally:
        args['a'] = out
        args['b'] = xbot_visual.text.join_list_to_text(list_to_join=items,delimiter_way='custom',custom_delimiter='-')
""")
            def generate(dest):
                subprocess.run([sys.executable, "-I", str(script), str(src.parent), str(dest), "--translate"], check=True)
                return json.loads((dest / "translation.json").read_text(encoding="utf-8"))
            dest = root / "out"
            status = generate(dest)
            self.assertFalse(status["xbot_robot.main:main"]["blocked_by"])
            result = subprocess.check_output([sys.executable, "-S", "-c",
                "import main,json;print(json.dumps(main.main({})))"], cwd=dest)
            self.assertEqual(json.loads(result)["answer"], [[2], "1-2-3"])
            (src / "child.py").write_text("def main(args):\n xbot_visual.web.element.click(element='private-value')")
            blocked = generate(root / "blocked")
            self.assertEqual(blocked["xbot_robot.main:main"]["blocked_by"], ["xbot_robot.child:main"])
            self.assertIn(":2 web.element.click", blocked["xbot_robot.child:main"]["blockers"][0])
            self.assertNotIn("private-value", (root / "blocked/flows.py").read_text())

    def test_web_module_translation(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            src = root / "app/xbot_robot"
            src.mkdir(parents=True)
            (src / "package.json").write_text('{"flows":[{"filename":"main"}]}')
            (src / "selectorsV2.xml").write_text("""<repository xmlns:x="rpa://selector/core">
              <selector name="field" type="simple" framework="chrome"><web x:name="input" type="text"/></selector>
              <selector name="checkbox" type="simple" framework="chrome"><web x:name="input" type="checkbox"/></selector>
              <selector name="button" type="simple" framework="chrome"><web x:name="button" innerText="Run"/></selector>
              <selector name="result" type="simple" framework="chrome"><web x:name="output"/></selector>
            </repository>""")
            (src / "helper.py").write_text("""import re
raise RuntimeError('never execute top-level code')
def clean(text: str, suffix='!'):
    return re.sub(' +', ' ', text.strip()) + suffix
""")
            (src / "main.py").write_text("""def main(args):
    text = xbot_visual.process.invoke_module(module='helper', function='clean', params={'text':lambda:args['text']}, package=__name__)
    page = xbot_visual.web.create(web_type='chrome', value='https://fixture.invalid/', load_timeout='5', wait_load_completed=True, arguments=None)
    package.variables['page'] = page
    xbot_visual.web.element.input(browser=package.variables['page'], element=package.selector('field'), text=lambda:text, append=False, input_type='simulate')
    xbot_visual.web.element.check(browser=page, element=package.selector('checkbox'), mode='check')
    xbot_visual.web.element.click(browser=page, element=package.selector('button'), anchor_type='center',offset_x='0',offset_y='0',clicks='click')
    xbot_visual.web.element.wait(browser=page, element=package.selector('result'), state='appear', iswait=True, timeout=3)
    args['visible'] = xbot_visual.web.browser.element_display(browser=page,selector=package.selector('result'),content_type='display')
    args['answer'] = xbot_visual.web.element.get_details(browser=page,element=package.selector('result'),operation='text')
""")
            script = root / "yingdao-to-python/scripts/flow_graph.py"
            def build(name):
                dest = root / name
                subprocess.run([sys.executable, "-I", str(script), str(src.parent), str(dest), "--translate"], check=True)
                return json.loads((dest / "translation.json").read_text(encoding="utf-8"))
            status = build("out")
            self.assertFalse(status["xbot_robot.main:main"]["blockers"])
            self.assertFalse(status["xbot_robot.main:main"]["blocked_by"])
            subprocess.run([sys.executable, "-S", "-c",
                "from flows import FUNCTIONS;assert FUNCTIONS['xbot_robot.helper:clean'](None,{'text':' a  b '})=='a b!'"], cwd=root/"out", check=True)
            if __import__("os").getenv("PW_CHANNEL"):
                subprocess.run([sys.executable, "-c", """
import os,main
from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser=pw.chromium.launch(channel=os.environ["PW_CHANNEL"])
    ctx=browser.new_context(service_workers='block')
    html='''<input type=text id=field><input type=checkbox id=ck>
    <button onclick="if(ck.checked) result.innerText=field.value">Run</button><output id=result></output>'''
    ctx.route('**/*',lambda r:r.fulfill(content_type='text/html',body=html))
    answer=main.main({'text':' a   b '},page=ctx.new_page())
    assert answer['visible'] and answer['answer']=='a b!',answer
    browser.close()
"""], cwd=root/"out", check=True)
            (src / "helper.py").write_text("def clean(text): return PRIVATE_GLOBAL + text")
            status = build("blocked")
            self.assertTrue(status["xbot_robot.main:main"]["blocked_by"])
            xml = src / "selectorsV2.xml"
            xml.write_text(xml.read_text().replace("</repository>",'<selector name="other" type="simple" framework="chrome"><web x:name="button" innerText="Run"/></selector></repository>'))
            self.assertTrue(build("ambiguous")["xbot_robot.main:main"]["blockers"])

    def test_partial_generation(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "app/xbot_robot"
            src.mkdir(parents=True)
            (src / "package.json").write_text('{"flows":[{"filename":"main"}]}')
            (src / "main.py").write_text("""def main(args):
    print("should never run")
    xbot_visual.process.run(process="child", inputs={}, outputs=[])
""")
            (src / "child.py").write_text("""def main(args):
    a = xbot_visual.list.create()
    xbot_visual.unavailable(secret='sensitive-placeholder')
    args['out'] = xbot_visual.json.to_text(json_obj=a)
""")
            out = root / "out"
            subprocess.run([sys.executable, "-I", str(web.SKILL / "scripts/flow_graph.py"), str(src), str(out), "--translate"], check=True)
            status = json.loads((out / "translation.json").read_text(encoding="utf-8"))
            info = status["xbot_robot.child:main"]
            self.assertTrue(info["partial"])
            draft = (out / info["draft"]).read_text(encoding="utf-8")
            self.assertIn("a = []", draft)
            self.assertIn("_ops.dump_json(a)", draft)
            self.assertIn("_missing_step(", draft)
            self.assertNotIn("sensitive-placeholder", draft)
            result = subprocess.run([sys.executable, "-S", "main.py"], cwd=out, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"NotImplementedError", result.stderr)

    def test_monitor_and_nested_helpers(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "app/xbot_robot"
            src.mkdir(parents=True)
            (src / "package.json").write_text('{"flows":[{"filename":"main"}]}')
            (src / "helper.py").write_text("""import re
def unused(x): return UNKNOWN
def normalize(text): return cleanup(text)
def cleanup(value): return strip_spaces(value).lower()
def strip_spaces(value): return re.sub(" +", " ", value.strip())
""")
            (src / "main.py").write_text("""def main(args):
    p = args['page']
    xbot_visual.web.browser.start_monitor_network(browser=p,url='https://fixture.invalid/api?x=*',use_wildcard=True,resource_type='Fetch|XHR')
    xbot_visual.programing.sleep(random_number=False, seconds='0.1')
    rows = xbot_visual.web.browser.get_responses(browser=p,url='',use_wildcard=False,resource_type='All')
    if args.get('fail'): raise ValueError("expected")
    xbot_visual.web.browser.stop_monitor_network(browser=p)
    payload = xbot_visual.json.to_json(text=rows[0]['body'])
    args['out'] = xbot_visual.process.invoke_module(module="helper",function="normalize",params={"text":lambda:payload["message"]})
""")
            out = root / "out"
            subprocess.run([sys.executable, "-I", str(web.SKILL / "scripts/flow_graph.py"), str(src), str(out), "--translate"], check=True)
            self.assertNotIn("UNKNOWN", (out / "flows.py").read_text(encoding="utf-8"))
            subprocess.run([sys.executable, "-S", "-c", """
from types import SimpleNamespace as NS
from main import main
class Fake:
    def on(self,event,callback): self.callback=callback
    def remove_listener(self,event,callback):
        assert self.callback is callback
        self.callback=None
    def wait_for_timeout(self,ms):
        for path in ['apiXx=1','api?x=1']:
            body='{}' if '?' not in path else '{"message":" A  B "}'
            self.callback(NS(request=NS(resource_type="fetch"),url="https://fixture.invalid/"+path,status=200,text=lambda b=body:b))
p=Fake()
assert main({'page':p})['out']=='a b' and p.callback is None
try: main({'page':p,'fail':True})
except ValueError: assert p.callback is None
else: raise AssertionError
"""],cwd=out,check=True)

    def test_bitable_permissions_and_batches(self):
        from unittest.mock import Mock
        api = runpy.run_path(str(web.SKILL / "examples/feishu.py"))
        Client = api["Bitable"]
        send = Mock()
        with self.assertRaises(PermissionError):
            Client(request=send).write("rows", "batch_create", [{"fields":{"x":1}}])
        with self.assertRaises(PermissionError):
            Client(request=send, commit=True).write("rows", "batch_delete", ["r1"])
        admin = Client(request=send, commit=True, allow_delete=True, batch_size=1)
        with self.assertRaises(ValueError):
            admin.write("rows", "batch_delete", ["r1", "r1"])
        for condition in ["x = 1 and y = 2", "status != bad", {}, False]:
            with self.assertRaises(ValueError):
                admin.search("rows", {"筛选信息":condition})
        send.assert_not_called()
        send.side_effect = [{"records":[{"record_id":"r1","deleted":True}]}, TimeoutError()]
        with self.assertRaises(api["BatchFailure"]) as caught:
            admin.write("rows", "batch_delete", ["r1","r2","r3"])
        self.assertEqual(caught.exception.confirmed, 1)
        self.assertEqual(caught.exception.pending, 1)
        self.assertEqual(send.call_count, 2)

    def test_bitable_sqlite_pagination_and_rollback(self):
        api = runpy.run_path(str(web.SKILL / "examples/feishu.py"))
        Local = runpy.run_path(str(web.SKILL / "examples/local_table.py"))["LocalTable"]
        with tempfile.TemporaryDirectory() as tmp:
            client = api["Bitable"](request=Local(Path(tmp)/"test.db"), commit=True, allow_delete=True)
            keys = {"app":"sample","table":"rows"}
            rows = client.run("create",dict(keys, 新增列表=[{"n":i} for i in range(101)]))["data"]["records"]
            self.assertEqual(len(client.run("raw",keys)),101)
            self.assertEqual(client.run("raw",dict(keys,table="other")),[])
            with self.assertRaises(api["BatchFailure"]):
                client.run("delete",dict(keys,待删除ID列表=[rows[0]["record_id"],"missing"]))
            self.assertEqual(len(client.run("raw",keys)),101)
            result = client.run("simplified",dict(keys,输出记录ID=True,筛选信息="n = 100"))
            self.assertEqual(result,[{"n":100,"记录id":rows[-1]["record_id"]}])

    def test_bitable_skill_zip(self):
        import subprocess
        import sys
        sample = web.SKILL.parents[1] / "converted/bitable-demo"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = root / "yingdao-to-python/scripts/flow_graph.py"
            out = root / "result"
            subprocess.run([sys.executable, "-I", str(script), str(sample/"input"), str(out), "--translate"], check=True)
            self.assertNotIn("source_app",(out/"flows.py").read_text(encoding="utf-8"))
            self.assertEqual(len(json.loads((out/"bitable-sites.json").read_text(encoding="utf-8"))),6)
            (out / "demo.py").write_bytes((sample/"offline/demo.py").read_bytes())
            subprocess.run([sys.executable, "-S", "demo.py"],cwd=out,check=True)
            subprocess.run([sys.executable, "-S", "-c", """
import main
try:
    main.main({'rows':[]})
except PermissionError:
    pass
else:
    raise AssertionError('missing binding should block execution')
"""],cwd=out,check=True)

    def test_loop_and_packages(self):
        scripts = Path("skills/yingdao-to-python/scripts")
        loop = runpy.run_path(str(scripts.parent/"examples/data_ops.py"))["range_iterator"]
        self.assertEqual(list(loop("5","1","-2")), [5,3,1])
        self.assertEqual(list(loop("5","1","-2",False)), [5,3])
        with self.assertRaises(ValueError):
            loop(1,3,0)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"main.py").write_text("from bs4 import BeautifulSoup\nimport os, unknown_package")
            (root/"draft.txt").write_text("from PIL import Image")
            runpy.run_path(str(scripts/"dependencies.py"))["write_requirements"](root, {"f":{"draft":"draft.txt","translated":{}}})
            self.assertEqual(json.loads((root/"dependencies.json").read_text()),dict(runtime=["beautifulsoup4"],draft_only=["Pillow"],review=["unknown_package"]))

    def test_excel_zip(self):
        import subprocess, sys, shutil, importlib.util
        sample = Path("converted/excel-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            src = root/"input"
            shutil.copytree(sample/"input",src)
            def generate(name):
                out = root/name
                subprocess.run([sys.executable,"-I",str(script),str(src),str(out),"--translate"],check=True)
                return out
            out = generate("good")
            self.assertEqual((out/"requirements.txt").read_text().strip(),"openpyxl>=3.1,<4")
            path = src/"xbot_robot/main.py"
            path.write_text(path.read_text(encoding="utf-8-sig").replace("launch_way=", "password=args['secret'],launch_way="),encoding="utf-8")
            blocked = generate("blocked")
            self.assertTrue(next(iter(json.loads((blocked/"translation.json").read_text(encoding="utf-8")).values()))["blockers"])
            self.assertFalse((blocked/"requirements.txt").read_text().strip())
            if not importlib.util.find_spec("openpyxl"):
                self.skipTest("openpyxl missing")
            shutil.copy(sample/"generated/demo.py",out)
            subprocess.run([sys.executable,"demo.py"],cwd=out,check=True)

    def test_dynamic_selector_zip(self):
        import os, shutil, subprocess, sys
        sample = Path("converted/dynamic-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            src = root/"input"
            shutil.copytree(sample/"input", src)
            def build(name):
                out = root/name
                subprocess.run([sys.executable, "-I", str(script), str(src), str(out), "--translate"], check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertFalse(build("good"))
            out = root/"good"
            if os.getenv("PW_CHANNEL"):
                shutil.copy(sample/"generated/demo.py",out)
                subprocess.run([sys.executable,"demo.py"],cwd=out,check=True)
            xml = src/"xbot_robot/selectorsV2.xml"
            original = xml.read_text(encoding="utf-8-sig")
            for case, replacement in enumerate(("{{unknown}}", "pre{{title}}", "{{title.upper()}}")):
                xml.write_text(original.replace("{{title}}",replacement),encoding="utf-8")
                self.assertTrue(build("bad"+str(case)))

    def test_collection_zip(self):
        import os, shutil, subprocess, sys
        sample = Path("converted/collection-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as z:
                z.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            src = root/"input"
            shutil.copytree(sample/"input", src)
            def build(name):
                out = root/name
                subprocess.run([sys.executable,"-I",str(script),str(src),str(out),"--translate"],check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertFalse(build("good"))
            if os.getenv("PW_CHANNEL"):
                shutil.copy(sample/"generated/demo.py",root/"good")
                subprocess.run([sys.executable,"demo.py"],cwd=root/"good",check=True)
            source = src/"xbot_robot/main.py"
            original = source.read_text(encoding="utf-8-sig")
            for i, (old,new) in enumerate([('loop_end_index="-1"', 'loop_end_index="2"'),
                                           ('output_with_element_count=False','output_with_element_count=True'),
                                           ('enumerate(', 'list(')]):
                source.write_text(original.replace(old,new),encoding="utf-8")
                self.assertTrue(build(str(i)))

    def test_interaction_zip(self):
        import os, shutil, subprocess, sys
        sample = Path("converted/interaction-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as z:
                z.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            src = root/"input"
            shutil.copytree(sample/"input", src)
            def build(name):
                out = root/name
                subprocess.run([sys.executable,"-I",str(script),str(src),str(out),"--translate"],check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertFalse(build("good"))
            if os.getenv("PW_CHANNEL"):
                shutil.copy(sample/"generated/demo.py",root/"good")
                subprocess.run([sys.executable,"demo.py"],cwd=root/"good",check=True)
            source = src/"xbot_robot/main.py"
            original = source.read_text(encoding="utf-8-sig")
            for i, (old,new) in enumerate([('simulate=False','simulate=True'),('location="point"','location="other"'),
                                           ('anchor_type="center"','anchor_type="custom"')]):
                source.write_text(original.replace(old,new),encoding="utf-8")
                self.assertTrue(build(str(i)))

    def test_function_local_imports(self):
        import ast
        convert = runpy.run_path("skills/yingdao-to-python/scripts/translate.py")["module_function"]
        tree=ast.parse("def clean(text):\n    import re\n    from json import loads\n    return re.sub(' +',' ',loads(text))")
        code, blockers, _, _ = convert(tree,"clean","helper",0)
        self.assertFalse(blockers)
        scope={}
        exec(code,scope)
        self.assertEqual(scope["step_0"](None,{"text":'"a    b"'}),"a b")
        with self.assertRaises(ValueError):
            convert(ast.parse("def clean():\n    import xbot"),"clean","helper",0)

    def test_flow_helper_zip(self):
        import shutil, subprocess, sys, importlib.util
        sample = Path("converted/helper-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            src = root/"input"
            shutil.copytree(sample/"input",src)
            def build(name):
                out = root/name
                subprocess.run([sys.executable,"-I",str(script),str(src),str(out),"--translate"],check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertFalse(build("good"))
            out=root/"good"
            self.assertEqual((out/"requirements.txt").read_text().splitlines(),["arrow","chinesecalendar"])
            self.assertNotIn("Module initialization",(out/"flows.py").read_text())
            source=src/"xbot_robot/main.py"
            original=source.read_text(encoding="utf-8-sig")
            for i, extra in enumerate(["filter = None","parse_day = None","arrow = None"]):
                source.write_text(original+"\n"+extra,encoding="utf-8")
                self.assertTrue(build(str(i)))
            if all(importlib.util.find_spec(n) for n in ("arrow","chinese_calendar")):
                shutil.copy(sample/"generated/demo.py",out)
                subprocess.run([sys.executable,"demo.py"],cwd=out,check=True)

    def test_blocker_summary(self):
        category=runpy.run_path("skills/yingdao-to-python/scripts/coverage_report.py")["category"]
        self.assertEqual(category("module:24 web.element.click"),"web.element.click")
        self.assertNotIn("PRIVATE",category("module:24 unresolved globals: PRIVATE"))

    def test_config_and_relative_class(self):
        import subprocess, shutil, sys
        sample=Path("converted/config-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as z:
                z.extractall(root)
            script=next(root.rglob("flow_graph.py"))
            src=root/"input"
            shutil.copytree(sample/"input",src)
            def build(name):
                out=root/name
                subprocess.run([sys.executable,"-I",str(script),str(src),str(out),"--translate"],check=True)
                for f in out.rglob("*"):
                    if f.is_file():
                        self.assertNotIn(b"SYNTHETIC_PRIVATE_VALUE",f.read_bytes())
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.labels:render"]["blockers"]
            self.assertFalse(build("good"))
            shutil.copy(sample/"generated/demo.py",root/"good")
            subprocess.run([sys.executable,"-S","demo.py"],cwd=root/"good",check=True)
            target=src/"xbot_robot/normalize.py"
            original=target.read_text(encoding="utf-8-sig")
            for i,expr in enumerate(["dangerous()", "re.compile(load_settings())"]):
                target.write_text(original.replace('re.compile(" +")',expr),encoding="utf-8")
                self.assertTrue(build("blocked"+str(i)))
            target.write_text(original.replace("class Normalizer:", "class Normalizer(Base):"),encoding="utf-8")
            self.assertTrue(build("inheritance"))
            target.unlink()
            self.assertTrue(build("missing"))

    def test_scope_demo_zip(self):
        import os, subprocess, shutil, sys
        sample = Path("converted/scope-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            src = root/"input"
            shutil.copytree(sample/"input",src)
            def build(name):
                out = root/name
                subprocess.run([sys.executable,"-I",str(script),str(src),str(out),"--translate"],check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertFalse(build("good"))
            out = root/"good"
            if os.getenv("PW_CHANNEL"):
                shutil.copy(sample/"generated/demo.py",out)
                subprocess.run([sys.executable,"demo.py"],cwd=out,check=True)
            subprocess.run([sys.executable,"-S","-c","""
from browser_ops import close_pages
from flow_context import Context
from data_ops import extract_content
assert extract_content("tea tea", "tea", False, False) == ["tea", "tea"]
assert extract_content("x","y",False,False) == []
try:
    close_pages(Context({}),"close_specified",object())
except PermissionError:
    pass
else:
    raise AssertionError("unowned page accepted")
"""],cwd=out,check=True)
            path=src/"xbot_robot/main.py"
            source=path.read_text(encoding="utf-8-sig")
            for i,(old,new) in enumerate([("import json","import json as _ctx"),
                                          ("ignore_beforeunload=True","ignore_beforeunload=False"),
                                          ("id=([a-z]+)","(id)=([a-z]+)"),
                                          ("id=([a-z]+)","["),
                                          ("if not items:", "if xbot_visual.unknown():")]):
                path.write_text(source.replace(old,new),encoding="utf-8")
                self.assertTrue(build(str(i)))

    def test_files_demo_zip(self):
        import shutil, subprocess, sys
        sample = Path("converted/files-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            out=root/"out"
            subprocess.run([sys.executable,"-I",str(script),str(sample/"input"),str(out),"--translate"],check=True)
            shutil.copy(sample/"generated/demo.py",out)
            subprocess.run([sys.executable,"-S","demo.py"],cwd=out,check=True)
            ops=runpy.run_path(str(out/"data_ops.py"))
            from types import SimpleNamespace
            ctx=SimpleNamespace(file_root=out.resolve())
            inside=out/"sample.csv"
            outside=root/"outside.csv"
            for item in (inside,outside):
                item.write_text("keep")
            with self.assertRaises(PermissionError):
                ops["remove_files"](ctx,[inside,outside])
            with self.assertRaises(ValueError):
                ops["remove_files"](ctx,[inside,inside])
            self.assertEqual(inside.read_text(),"keep")
            self.assertEqual(outside.read_text(),"keep")
            self.assertEqual(ops["find_files"](out,"*.csv",True,"name","decrease"),[str(inside.resolve())])
            self.assertFalse(list(out.glob(".removed-*")))

    def test_locator_review_reason(self):
        import ast
        s=Path("skills/yingdao-to-python/scripts")
        translator=runpy.run_path(str(s/"translate.py"))["Translator"]
        category=runpy.run_path(str(s/"coverage_report.py"))["category"]
        for catalog,label in [({}, "缺失或无法解析"), ({"a":[{"css":"div","review_index":True}]},"序号待验证"),
                              ({"a":[{"css":"div"}],"b":[{"css":"div"}]},"多个名称对应相同定位")]:
            obj=translator("xbot_robot.main",{},catalog)
            obj.visit(ast.parse("xbot_visual.web.element.click(browser=p,element=package.selector('a'))"))
            self.assertIn(label,obj.reasons[0])
            self.assertEqual(category(obj.reasons[0]),"web.element.click")

    def test_shared_selector_library(self):
        import os, subprocess, shutil, sys
        sample = Path("converted/library-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as archive:
                archive.extractall(root)
            script = next(root.rglob("flow_graph.py"))
            source = root/"input"
            shutil.copytree(sample/"input",source)
            convert = runpy.run_path(str(script.with_name("web_locators.py")))["convert"]
            key = "element_22222222>01234567-1234-4321-9876-012345678901"
            def build(name):
                out = root/name
                subprocess.run([sys.executable,"-I",str(script),str(source/"xbot_robot"),str(out),"--translate"],check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertFalse(build("good"))
            self.assertIn("right",convert(source)["locators"][key][0]["css"])
            self.assertNotIn("wrong",(root/"good/flows.py").read_text(encoding="utf-8"))
            if os.getenv("PW_CHANNEL"):
                shutil.copy(sample/"generated/demo.py",root/"good")
                subprocess.run([sys.executable,"demo.py"],cwd=root/"good",check=True)
            xml=source/"xbot_selectors/element_22222222/selectorsV2.xml"
            original=xml.read_text(encoding="utf-8-sig")
            node=original[original.index("<selector "):original.index("</selector>")+11]
            xml.write_text(original.replace("</group>",node+"</group>"),encoding="utf-8")
            self.assertEqual(convert(source)["issues"][key],"duplicate id")
            self.assertTrue(build("duplicate"))
            xml.unlink()
            self.assertTrue(build("missing"))
            self.assertNotIn(key,convert(source)["locators"])

    def test_locator_sample_review(self):
        import os, subprocess, sys, shutil
        sample=Path("converted/locator-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as z:
                z.extractall(root)
            script=next(root.rglob("flow_graph.py"))
            for name in ["pages.json","page.html"]:
                shutil.copy(sample/name, root/name)
            def build(name, verify=True):
                out=root/name
                args=[sys.executable,str(script),str(sample/"input"),str(out),"--translate"]
                if verify:
                    args.extend(["--locator-pages",str(root/"pages.json")])
                subprocess.run(args,check=True)
                return json.loads((out/"translation.json").read_text(encoding="utf-8"))["xbot_robot.main:main"]["blockers"]
            self.assertEqual(len(build("pending",False)),2)
            if not os.getenv("PW_CHANNEL"):
                self.skipTest("no browser channel")
            self.assertFalse(build("good"))
            shutil.copy(sample/"generated/demo.py",root/"good")
            subprocess.run([sys.executable,"demo.py"],cwd=root/"good",check=True)
            page=root/"page.html"
            original=page.read_text(encoding="utf-8-sig")
            page.write_text('<input>'+original+'<button data-testid="go">Other</button>',encoding="utf-8")
            self.assertEqual(len(build("ambiguous")),2)
            page.write_text(original.replace('id="run"', 'id="wrong"')+'<button id="run">Other</button>',encoding="utf-8")
            self.assertEqual(len(build("wrong")),1)

    def test_runtime_diagnostics_zip(self):
        import os, subprocess, sys, shutil
        sample=Path("converted/diagnostics-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as z:
                z.extractall(root)
            script=next(root.rglob("flow_graph.py"))
            out=root/"generated"
            subprocess.run([sys.executable,"-I",str(script),str(sample/"input"),str(out),"--translate"],check=True)
            subprocess.run([sys.executable,"-S","-c","""
from pathlib import Path
import browser_ops
class Target:
    def click(self, **kw):
        raise RuntimeError("PRIVATE")
    def count(self):
        raise AssertionError("inspection failed")
for directory in (None, "logs"):
    try:
        browser_ops.action("element.click", None, Target(), diagnostics_dir=directory)
    except RuntimeError as exc:
        assert str(exc)=="PRIVATE"
    else:
        raise AssertionError()
    if directory is None:
        assert not list(Path().rglob("*.json.tmp")) and not list(Path().rglob("locator-*.json"))
log, = Path("logs").glob("*.json")
text=log.read_text(encoding="utf-8")
assert "PRIVATE" not in text and "inspection_failed" in text and "advice" in text
"""],cwd=out,check=True)
            if os.getenv("PW_CHANNEL"):
                shutil.copy(sample/"generated/demo.py",out)
                subprocess.run([sys.executable,"demo.py"],cwd=out,check=True)

    def test_repair_zip(self):
        import os, subprocess, sys, shutil
        sample=Path("converted/repair-demo")
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with ZipFile(io.BytesIO(web.skill_zip())) as z:
                z.extractall(root)
            script=next(root.rglob("repair_locators.py"))
            repair=runpy.run_path(str(script))
            out=root/"review"
            src=root/"input"
            shutil.copytree(sample/"input",src)
            report=sample/"failure.json"
            subprocess.run([sys.executable,"-I",str(script),str(src),str(report),str(out)],check=True)
            self.assertEqual((out/"candidates.py").read_bytes(),(sample/"repair/candidates.py").read_bytes())
            with self.assertRaises(FileExistsError):
                repair["generate"](src,report,out)
            xml=src/"xbot_robot/selectorsV2.xml"
            self.assertEqual(xml.read_bytes(),(sample/"input/xbot_robot/selectorsV2.xml").read_bytes())
            if os.getenv("PW_CHANNEL"):
                result=subprocess.check_output([sys.executable,str(out/"candidates.py"),str(sample/"page.html"),"--expected","#new-target"])
                self.assertEqual([(v["matches"],v["verified"]) for v in json.loads(result)],[(1,True),(1,False)])
            data=json.loads(report.read_text(encoding="utf-8"))
            changed=root/"report.json"
            data["reason"]="multiple_matches"
            changed.write_text(json.dumps(data))
            self.assertEqual(repair["generate"](src,changed,root/"many"),2)
            self.assertIn('title=',(root/"many/candidates.py").read_text())
            data["reason"]="no_match"
            data["failed_step"]=1
            changed.write_text(json.dumps(data))
            self.assertEqual(repair["generate"](src,changed,root/"parent"),0)
            self.assertFalse((root/"parent/candidates.py").exists())
            data["site"]="xbot_robot.main:3"
            changed.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                repair["generate"](src,changed,root/"wrong")
            data["site"]="../wrong:3"
            changed.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                repair["generate"](src,changed,root/"bad")
