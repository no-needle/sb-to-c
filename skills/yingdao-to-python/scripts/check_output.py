import ast
from pathlib import Path
import sys

BLOCKED = {"xbot", "xbot_visual", "xbot_robot", "xbot_extensions", "shadowbot", "pyautogui",
           "pywinauto", "win32gui", "win32com", "uiautomation", "keyboard"}


def check(root):
    errors = []
    if not (root / "main.py").is_file():
        errors.append("missing main.py")
    for path in root.rglob("*.py"):
        if {"venv", ".venv"}.intersection(path.relative_to(root).parts):
            continue
        try:
            source = path.read_text(encoding="utf-8-sig")
            compile(source, str(path), "exec")
            tree = ast.parse(source)
        except (SyntaxError, ValueError, OSError) as error:
            errors.append(f"{path}: {error}")
            continue
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            elif isinstance(node, ast.Name) and node.id in {"NotImplementedError", "_missing_step"}:
                errors.append(f"{path}:{node.lineno} unresolved step")
            for name in names:
                if name.lower().split(".")[0] in BLOCKED:
                    errors.append(f"{path}:{node.lineno} unsupported import {name}")
    return errors


if __name__ == "__main__":
    issues = check(Path(sys.argv[1]))
    print("\n".join(issues) or "Static checks passed")
    sys.exit(bool(issues))
