"""Generate reviewed distribution names from Python imports, without importing user code."""
import ast
import json
from pathlib import Path
import sys

PACKAGES = {
    "arrow": "arrow", "chinese_calendar": "chinesecalendar",
    "openpyxl": "openpyxl>=3.1,<4", "playwright": "playwright>=1.40",
    "requests": "requests", "bs4": "beautifulsoup4", "dateutil": "python-dateutil",
    "PIL": "Pillow", "yaml": "PyYAML", "pandas": "pandas", "numpy": "numpy",
    "lxml": "lxml", "httpx": "httpx", "pymysql": "PyMySQL", "lark_oapi": "lark-oapi",
}


def collect(root, draft_files=()):
    required, review, optional = set(), set(), set()
    files = list(root.glob("*.py"))
    local = {p.stem for p in files}
    for path in files + list(draft_files):
        draft = path.suffix != ".py"
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                modules = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom) and not n.level:
                modules = [n.module or ""]
            else:
                continue
            for name in modules:
                base = name.split(".")[0]
                if base in local or base in sys.stdlib_module_names:
                    continue
                if base in PACKAGES:
                    (optional if draft else required).add(PACKAGES[base])
                else:
                    review.add(base)
    return required, optional, review


def write_requirements(root, status):
    required, optional, review = collect(root, (root / v["draft"] for v in status.values() if "draft" in v))
    for item in status.values():
        for op in item["translated"]:
            if op.startswith("web."):
                (optional if "draft" in item else required).add(PACKAGES["playwright"])
            elif op.startswith("excel."):
                (optional if "draft" in item else required).add(PACKAGES["openpyxl"])
    info = {"runtime": sorted(required), "draft_only": sorted(optional - required), "review": sorted(review)}
    (root / "dependencies.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (root / "requirements.txt").write_text("".join(d + "\n" for d in sorted(required)), encoding="utf-8")
