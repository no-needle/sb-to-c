from __future__ import annotations

import os
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Dict, List, Optional

from . import __version__
from .core import (
    AppInfo,
    UserInfo,
    default_users_root,
    describe_app,
    find_running_shadowbot,
    is_valid_app_dir,
    load_app_info,
    migrate_app,
    normalize_app_dir,
    open_in_explorer,
    scan_users,
)


APP_TITLE = "影刀应用迁移助手"
ACCENT = "#1F6FEB"
BG = "#F5F7FA"
CARD = "#FFFFFF"
MUTED = "#5B6472"
OK = "#1A7F37"
WARN = "#9A6700"
ERR = "#CF222E"

OPTION_HELPS = {
    "name": (
        "目标应用名称\n\n"
        "迁移完成后，个人侧应用显示的名字。\n"
        "若勾选「使用源应用原名」，将自动使用企业侧原名称，"
        "此输入框会禁用。"
    ),
    "keep_source_name": (
        "使用源应用原名\n\n"
        "勾选后：目标应用名称 = 源应用名称（如「达人建联任务自动邀约」）。\n"
        "不勾选：可在左侧输入框自定义名称，或保留个人空白应用当前名称。\n\n"
        "推荐：勾选，方便识别。"
    ),
    "force": (
        "影刀运行中强制继续\n\n"
        "默认会检测影刀进程；若正在运行则拒绝迁移，避免文件被占用或云同步把结果覆盖回去。\n\n"
        "勾选后：即使影刀还在运行也强制迁移。\n"
        "风险：可能复制不完整、保存失败，或打开影刀后被旧云端内容覆盖。\n\n"
        "推荐：不勾选；先完全退出影刀再迁移。"
    ),
    "skip_backup": (
        "跳过备份\n\n"
        "默认会在覆盖前备份目标应用"
        "（同级生成 *_backup_时间戳；为避免 Windows 路径过长，备份会排除 venv）。\n\n"
        "勾选后：不备份，迁移更快，但目标内容被覆盖后无法一键找回。\n\n"
        "推荐：不勾选。"
    ),
    "copy_venv": (
        "迁移 venv（扩展 Python 库）\n\n"
        "扩展/自定义指令除了指令代码，还可能依赖 Python 库"
        "（如 lark-oapi、requests、PyMySQL）。这些库在应用的 venv 目录里。\n\n"
        "勾选后：一并复制 venv，个人侧打开后扩展更不容易缺库。\n"
        "不勾选：只迁流程和扩展指令文件，体积更小、更快；"
        "缺库时需在影刀里打开应用触发自动安装。\n\n"
        "说明：会跳过 __pycache__，并用长路径方式复制，"
        "避免 Windows 路径过长报错。\n\n"
        "推荐：勾选。"
    ),
}


class ToolTip:
    """鼠标悬停弹出说明。"""

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 350) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: Optional[str] = None
        self._tip: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after_id = self.widget.after(self.delay_ms, self._show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            self.widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self) -> None:
        if self._tip is not None:
            return
        x = self.widget.winfo_rootx() + 18
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        tip.wm_geometry(f"+{x}+{y}")
        tip.attributes("-topmost", True)
        frame = tk.Frame(tip, background="#1F2328", padx=1, pady=1)
        frame.pack()
        label = tk.Label(
            frame,
            text=self.text,
            justify=tk.LEFT,
            background="#FFFFFF",
            foreground="#24292F",
            relief=tk.FLAT,
            font=("Microsoft YaHei UI", 9),
            padx=10,
            pady=8,
            wraplength=360,
        )
        label.pack()
        self._tip = tip

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None


def make_help_label(parent: tk.Widget, help_key: str) -> tk.Label:
    """创建可悬停的蓝色问号。"""
    label = tk.Label(
        parent,
        text="?",
        fg="#FFFFFF",
        bg=ACCENT,
        font=("Microsoft YaHei UI", 8, "bold"),
        width=2,
        cursor="question_arrow",
    )
    ToolTip(label, OPTION_HELPS[help_key])
    return label


class AppPanel(ttk.LabelFrame):
    """账号 + 应用树表面板（源或目标）。"""

    def __init__(self, master, title: str, on_select) -> None:
        super().__init__(master, text=title, padding=8)
        self.on_select = on_select
        self.users: List[UserInfo] = []
        self.app_by_iid: Dict[str, AppInfo] = {}
        self.filter_var = tk.StringVar()
        self.user_var = tk.StringVar()

        bar = ttk.Frame(self)
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="账号").pack(side=tk.LEFT)
        self.user_combo = ttk.Combobox(bar, textvariable=self.user_var, state="readonly")
        self.user_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.user_combo.bind("<<ComboboxSelected>>", lambda e: self.reload_tree())

        search = ttk.Frame(self)
        search.pack(fill=tk.X, pady=(8, 4))
        ttk.Label(search, text="搜索").pack(side=tk.LEFT)
        entry = ttk.Entry(search, textvariable=self.filter_var)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        entry.bind("<KeyRelease>", lambda e: self.reload_tree())

        cols = ("name", "flows", "exts", "flags", "uuid")
        self.tree = ttk.Treeview(
            self,
            columns=cols,
            show="headings",
            selectmode="browse",
            height=12,
        )
        self.tree.heading("name", text="应用名称")
        self.tree.heading("flows", text="流程")
        self.tree.heading("exts", text="扩展")
        self.tree.heading("flags", text="标记")
        self.tree.heading("uuid", text="UUID")
        self.tree.column("name", width=160, anchor=tk.W)
        self.tree.column("flows", width=44, anchor=tk.CENTER)
        self.tree.column("exts", width=44, anchor=tk.CENTER)
        self.tree.column("flags", width=80, anchor=tk.W)
        self.tree.column("uuid", width=150, anchor=tk.W)

        scroll = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, pady=(4, 0))
        scroll.pack(side=tk.RIGHT, fill=tk.Y, pady=(4, 0))
        self.tree.bind("<<TreeviewSelect>>", self._emit_select)
        self.tree.bind("<Double-1>", lambda e: self._open_folder())

        btns = ttk.Frame(self)
        btns.pack(fill=tk.X, pady=(6, 0))
        ttk.Button(btns, text="打开目录", command=self._open_folder).pack(side=tk.LEFT)
        ttk.Button(btns, text="手动选文件夹", command=self._pick_folder).pack(
            side=tk.LEFT, padx=6
        )

        self.manual_app: Optional[AppInfo] = None

    def set_users(self, users: List[UserInfo], prefer: str = "") -> None:
        self.users = users
        labels = [u.label for u in users]
        self.user_combo["values"] = labels
        if not users:
            self.user_combo.set("")
            self.reload_tree()
            return
        idx = 0
        if prefer == "enterprise":
            idx = next((i for i, u in enumerate(users) if u.user_id.isdigit()), 0)
        elif prefer == "personal":
            idx = next((i for i, u in enumerate(users) if u.kind_hint == "疑似个人"), 0)
        self.user_combo.current(idx)
        self.manual_app = None
        self.reload_tree()

    def current_user(self) -> Optional[UserInfo]:
        idx = self.user_combo.current()
        if idx < 0 or idx >= len(self.users):
            return None
        return self.users[idx]

    def reload_tree(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self.app_by_iid.clear()

        keyword = self.filter_var.get().strip().lower()
        apps: List[AppInfo] = []
        if self.manual_app:
            apps = [self.manual_app]
        else:
            user = self.current_user()
            if user:
                apps = list(user.apps)

        for app in apps:
            blob = f"{app.name} {app.app_id}".lower()
            if keyword and keyword not in blob:
                continue
            flags = []
            if app.encrypt_bot:
                flags.append("加密")
            if app.is_release:
                flags.append("Release")
            iid = str(app.path)
            self.app_by_iid[iid] = app
            self.tree.insert(
                "",
                tk.END,
                iid=iid,
                values=(
                    app.name,
                    app.flow_count,
                    app.extension_count,
                    " ".join(flags) or "-",
                    app.app_id,
                ),
            )

    def selected_app(self) -> Optional[AppInfo]:
        sel = self.tree.selection()
        if not sel:
            return None
        return self.app_by_iid.get(sel[0])

    def _emit_select(self, _event=None) -> None:
        self.on_select(self.selected_app())

    def _open_folder(self) -> None:
        app = self.selected_app()
        if not app:
            messagebox.showinfo("提示", "请先选择一个应用")
            return
        try:
            open_in_explorer(app.path)
        except OSError as exc:
            messagebox.showerror("打开失败", str(exc))

    def _pick_folder(self) -> None:
        path = filedialog.askdirectory(title="选择影刀应用目录（含 xbot_robot）")
        if not path:
            return
        app_dir = normalize_app_dir(Path(path))
        if not is_valid_app_dir(app_dir):
            messagebox.showerror("无效目录", "该目录不是有效的影刀应用（缺少 xbot_robot/package.json）")
            return
        info = load_app_info(app_dir.parent.parent.name if app_dir.parent.name == "apps" else "manual", app_dir)
        if not info:
            messagebox.showerror("读取失败", "无法解析 package.json")
            return
        self.manual_app = info
        self.reload_tree()
        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children[0])
            self._emit_select()


class MigrateGUI(tk.Tk):
    def __init__(self, users_root: Optional[Path] = None) -> None:
        super().__init__()
        self.title(f"{APP_TITLE}  v{__version__}")
        self.geometry("1100x720")
        self.minsize(960, 640)
        self.configure(bg=BG)

        self.users_root = Path(users_root or default_users_root())
        self.users: List[UserInfo] = []
        self._busy = False
        self._src_app: Optional[AppInfo] = None
        self._dst_app: Optional[AppInfo] = None

        self.root_var = tk.StringVar(value=str(self.users_root))
        self.name_var = tk.StringVar()
        self.keep_source_name = tk.BooleanVar(value=True)
        self.force_var = tk.BooleanVar(value=False)
        self.skip_backup_var = tk.BooleanVar(value=False)
        self.copy_venv_var = tk.BooleanVar(value=True)
        self.process_var = tk.StringVar(value="进程: 检测中…")
        self.status_var = tk.StringVar(value="就绪")

        self._setup_style()
        self._build()
        self.after(100, self.refresh)
        self.after(200, self._refresh_process_status)

    def _setup_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("TLabelframe", background=BG)
        style.configure("TLabelframe.Label", background=BG, font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TLabel", background=BG, font=("Microsoft YaHei UI", 9))
        style.configure("Header.TLabel", font=("Microsoft YaHei UI", 16, "bold"), foreground="#0D1117")
        style.configure("Sub.TLabel", foreground=MUTED, font=("Microsoft YaHei UI", 9))
        style.configure("Status.TLabel", font=("Microsoft YaHei UI", 9))
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Treeview", font=("Microsoft YaHei UI", 9), rowheight=26)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

    def _build(self) -> None:
        header = ttk.Frame(self, padding=(16, 12, 16, 4))
        header.pack(fill=tk.X)
        ttk.Label(header, text=APP_TITLE, style="Header.TLabel").pack(anchor=tk.W)
        ttk.Label(
            header,
            text="通用本地迁移：企业账号应用 → 个人账号空白应用（也可账号互换 / 手动选目录）",
            style="Sub.TLabel",
        ).pack(anchor=tk.W, pady=(2, 0))

        toolbar = ttk.Frame(self, padding=(16, 8))
        toolbar.pack(fill=tk.X)
        ttk.Label(toolbar, text="ShadowBot users").pack(side=tk.LEFT)
        ttk.Entry(toolbar, textvariable=self.root_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=8
        )
        ttk.Button(toolbar, text="浏览…", command=self._browse_root).pack(side=tk.LEFT)
        ttk.Button(toolbar, text="刷新", command=self.refresh).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(toolbar, text="检查进程", command=self._check_process).pack(
            side=tk.LEFT, padx=(6, 0)
        )
        self.process_label = ttk.Label(toolbar, textvariable=self.process_var, style="Status.TLabel")
        self.process_label.pack(side=tk.RIGHT)

        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 8))

        migrate_tab = ttk.Frame(notebook, padding=8)
        help_tab = ttk.Frame(notebook, padding=12)
        notebook.add(migrate_tab, text="  迁移  ")
        notebook.add(help_tab, text="  使用说明  ")
        self._build_migrate_tab(migrate_tab)
        self._build_help_tab(help_tab)

        footer = ttk.Frame(self, padding=(16, 0, 16, 12))
        footer.pack(fill=tk.X)
        self.progress = ttk.Progressbar(footer, mode="indeterminate")
        self.progress.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(footer, textvariable=self.status_var, style="Status.TLabel").pack(side=tk.LEFT)
        ttk.Label(footer, text=f"v{__version__}", style="Sub.TLabel").pack(side=tk.RIGHT)

    def _build_migrate_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=0)
        parent.columnconfigure(2, weight=1)
        parent.rowconfigure(0, weight=3)
        parent.rowconfigure(1, weight=2)

        self.src_panel = AppPanel(parent, "源应用（通常为企业）", self._on_src_selected)
        self.src_panel.grid(row=0, column=0, sticky=tk.NSEW, padx=(0, 4))

        mid = ttk.Frame(parent)
        mid.grid(row=0, column=1, sticky=tk.NS, padx=4)
        ttk.Button(mid, text="⟶", width=4, command=self._focus_migrate).pack(pady=(80, 8))
        ttk.Button(mid, text="⇄", width=4, command=self._swap_panels).pack()

        self.dst_panel = AppPanel(parent, "目标应用（通常为个人空白应用）", self._on_dst_selected)
        self.dst_panel.grid(row=0, column=2, sticky=tk.NSEW, padx=(4, 0))

        bottom = ttk.Frame(parent)
        bottom.grid(row=1, column=0, columnspan=3, sticky=tk.NSEW, pady=(10, 0))
        bottom.columnconfigure(0, weight=1)
        bottom.columnconfigure(1, weight=1)
        bottom.rowconfigure(1, weight=1)

        opts = ttk.LabelFrame(bottom, text="迁移选项", padding=10)
        opts.grid(row=0, column=0, columnspan=2, sticky=tk.EW, pady=(0, 8))

        # 第 1 行：名称
        name_row = ttk.Frame(opts)
        name_row.grid(row=0, column=0, columnspan=4, sticky=tk.EW)
        ttk.Label(name_row, text="目标应用名称").pack(side=tk.LEFT)
        make_help_label(name_row, "name").pack(side=tk.LEFT, padx=(4, 8))
        self.name_entry = ttk.Entry(name_row, textvariable=self.name_var, width=36)
        self.name_entry.pack(side=tk.LEFT)
        keep_row = ttk.Frame(name_row)
        keep_row.pack(side=tk.LEFT, padx=(12, 0))
        ttk.Checkbutton(
            keep_row,
            text="使用源应用原名",
            variable=self.keep_source_name,
            command=self._sync_name_state,
        ).pack(side=tk.LEFT)
        make_help_label(keep_row, "keep_source_name").pack(side=tk.LEFT, padx=(4, 0))

        # 第 2 行：三个开关
        flags = ttk.Frame(opts)
        flags.grid(row=1, column=0, columnspan=4, sticky=tk.W, pady=(10, 0))

        force_row = ttk.Frame(flags)
        force_row.pack(side=tk.LEFT, padx=(0, 18))
        ttk.Checkbutton(
            force_row, text="影刀运行中强制继续", variable=self.force_var
        ).pack(side=tk.LEFT)
        make_help_label(force_row, "force").pack(side=tk.LEFT, padx=(4, 0))

        backup_row = ttk.Frame(flags)
        backup_row.pack(side=tk.LEFT, padx=(0, 18))
        ttk.Checkbutton(
            backup_row, text="跳过备份", variable=self.skip_backup_var
        ).pack(side=tk.LEFT)
        make_help_label(backup_row, "skip_backup").pack(side=tk.LEFT, padx=(4, 0))

        venv_row = ttk.Frame(flags)
        venv_row.pack(side=tk.LEFT)
        ttk.Checkbutton(
            venv_row,
            text="迁移 venv（扩展 Python 库，推荐勾选）",
            variable=self.copy_venv_var,
        ).pack(side=tk.LEFT)
        make_help_label(venv_row, "copy_venv").pack(side=tk.LEFT, padx=(4, 0))

        self.migrate_btn = ttk.Button(
            opts, text="开始迁移", style="Accent.TButton", command=self._start_migrate
        )
        self.migrate_btn.grid(row=0, column=4, rowspan=2, sticky=tk.E, padx=(12, 0))
        opts.columnconfigure(0, weight=1)

        detail = ttk.LabelFrame(bottom, text="应用详情", padding=8)
        detail.grid(row=1, column=0, sticky=tk.NSEW, padx=(0, 6))
        self.detail_text = tk.Text(detail, height=10, wrap=tk.WORD, font=("Consolas", 9))
        self.detail_text.pack(fill=tk.BOTH, expand=True)
        self.detail_text.configure(state=tk.DISABLED)

        log_box = ttk.LabelFrame(bottom, text="运行日志", padding=8)
        log_box.grid(row=1, column=1, sticky=tk.NSEW, padx=(6, 0))
        self.log_text = tk.Text(log_box, height=10, wrap=tk.WORD, font=("Consolas", 9))
        self.log_text.pack(fill=tk.BOTH, expand=True)
        self.log_text.configure(state=tk.DISABLED)

        self._sync_name_state()

    def _build_help_tab(self, parent: ttk.Frame) -> None:
        text = tk.Text(parent, wrap=tk.WORD, font=("Microsoft YaHei UI", 10), relief=tk.FLAT)
        text.pack(fill=tk.BOTH, expand=True)
        content = (
            f"{APP_TITLE}\n"
            "════════════════════════════════\n\n"
            "适用场景\n"
            "  • 企业账号席位紧张，把自有应用迁到个人账号分流\n"
            "  • 同机多账号之间复制可编辑应用\n"
            "  • 手动指定任意两个应用目录进行迁移\n\n"
            "标准步骤\n"
            "  1. 在目标账号（通常是个人）创建空白应用，并点一次保存\n"
            "  2. 完全退出影刀客户端后再迁移\n"
            "  3. 本工具左侧选源应用，右侧选目标空白应用并开始迁移\n"
            "  4. 建议断网后打开影刀个人账号\n"
            "  5. 打开目标应用，确认流程在，立刻点保存\n"
            "  6. 若提示拉云端备份/文件损坏，选「否」；保存后再联网\n\n"
            "常见问题：未同步 + 应用文件已损坏\n"
            "  • 「未同步」：工具故意标记，想让本地优先\n"
            "  • 「已损坏」：影刀 5.23+ 的 package.sigstore 签名校验失败\n"
            "    （本地改 uuid/拷文件后，签名与内容不一致）\n"
            "  • 日志关键词：package sigstore check failed\n"
            "  • 此时点「是」会拉云端空白副本；点「否」也往往打不开编辑器\n"
            "  • 推荐改用官方路径（可过签名）：\n"
            "      企业账号：发布 → 导出应用（.dpa）\n"
            "      个人账号：应用市场 → 导入应用\n"
            "  • 文件目录迁移适合旧版客户端；你当前 6.3.x 受签名保护限制\n\n"
            "工具行为\n"
            "  • 自动备份目标目录\n"
            "  • 完整覆盖 xbot_robot（含 magic_activities 自定义指令）\n"
            "  • 完整覆盖 xbot_extensions（含扩展指令与传递依赖）\n"
            "  • 默认迁移 venv，保证扩展的 pip 依赖可用\n"
            "  • 合并写入 requirements.txt，并校验扩展文件完整性\n"
            "  • 改写 package.json 的 uuid / name 以匹配目标\n\n"
            "注意\n"
            "  • 仅用于你拥有权限的自有应用\n"
            "  • 加密应用（encrypt_bot=true）可能无法编辑\n"
            "  • Release 包多为运行包，优先迁移开发目录\n"
            "  • iPaaS 连接器依赖账号权限，无法纯本地复制\n"
            "  • 官方不支持企业→个人，本工具为本地目录迁移方案\n"
        )
        text.insert("1.0", content)
        text.configure(state=tk.DISABLED)

    def _sync_name_state(self) -> None:
        if self.keep_source_name.get():
            self.name_entry.configure(state=tk.DISABLED)
            if self._src_app:
                self.name_var.set(self._src_app.name)
        else:
            self.name_entry.configure(state=tk.NORMAL)

    def _log(self, msg: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, msg + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def _set_detail(self, content: str) -> None:
        self.detail_text.configure(state=tk.NORMAL)
        self.detail_text.delete("1.0", tk.END)
        self.detail_text.insert("1.0", content)
        self.detail_text.configure(state=tk.DISABLED)

    def _browse_root(self) -> None:
        path = filedialog.askdirectory(initialdir=self.root_var.get())
        if path:
            self.root_var.set(path)
            self.refresh()

    def refresh(self) -> None:
        self.users_root = Path(self.root_var.get())
        self.users = scan_users(self.users_root)
        self.src_panel.set_users(self.users, prefer="enterprise")
        self.dst_panel.set_users(self.users, prefer="personal")
        total_apps = sum(len(u.apps) for u in self.users)
        self.status_var.set(f"已扫描 {len(self.users)} 个账号 / {total_apps} 个应用")
        self._log(f"扫描: {self.users_root}  →  {len(self.users)} 账号, {total_apps} 应用")
        self._refresh_process_status()

    def _refresh_process_status(self) -> None:
        running = find_running_shadowbot()
        if running:
            self.process_var.set(f"进程: 影刀运行中（{len(running)}）")
            self.process_label.configure(foreground=WARN)
        else:
            self.process_var.set("进程: 未运行（可迁移）")
            self.process_label.configure(foreground=OK)

    def _on_src_selected(self, app: Optional[AppInfo]) -> None:
        self._src_app = app
        if app:
            self._set_detail(describe_app(app))
            if self.keep_source_name.get():
                self.name_var.set(app.name)
            elif not self.name_var.get().strip():
                self.name_var.set(app.name)

    def _on_dst_selected(self, app: Optional[AppInfo]) -> None:
        self._dst_app = app
        if app and not self._src_app:
            self._set_detail(describe_app(app))

    def _swap_panels(self) -> None:
        src_idx = self.src_panel.user_combo.current()
        dst_idx = self.dst_panel.user_combo.current()
        if src_idx >= 0 and dst_idx >= 0:
            self.src_panel.user_combo.current(dst_idx)
            self.dst_panel.user_combo.current(src_idx)
            self.src_panel.manual_app = None
            self.dst_panel.manual_app = None
            self.src_panel.reload_tree()
            self.dst_panel.reload_tree()
            self._log("已交换源/目标账号面板")

    def _focus_migrate(self) -> None:
        self._start_migrate()

    def _check_process(self) -> None:
        self._refresh_process_status()
        running = find_running_shadowbot()
        if not running:
            messagebox.showinfo("进程检查", "未检测到影刀进程，可以迁移。")
            self._log("进程检查: 未运行")
            return
        messagebox.showwarning(
            "进程检查",
            "影刀仍在运行:\n" + "\n".join(running) + "\n\n建议先完全退出再迁移。",
        )
        self._log("进程检查: " + ", ".join(running))

    def _start_migrate(self) -> None:
        if self._busy:
            return
        src = self.src_panel.selected_app()
        dst = self.dst_panel.selected_app()
        if not src:
            messagebox.showerror("缺少选择", "请在左侧选择源应用")
            return
        if not dst:
            messagebox.showerror("缺少选择", "请在右侧选择目标应用（建议先建空白应用）")
            return
        if src.path.resolve() == dst.path.resolve():
            messagebox.showerror("路径错误", "源与目标不能是同一目录")
            return
        if dst.is_release:
            if not messagebox.askyesno("注意", "目标是 Release 目录，通常应迁到开发应用。仍要继续吗？"):
                return
        if src.encrypt_bot:
            if not messagebox.askyesno("加密应用", "源应用已加密，个人侧可能无法编辑。仍要继续吗？"):
                return

        keep = self.keep_source_name.get()
        name = None if keep else (self.name_var.get().strip() or None)
        force = self.force_var.get()
        skip_backup = self.skip_backup_var.get()
        copy_venv = self.copy_venv_var.get()

        confirm = messagebox.askyesno(
            "确认迁移",
            (
                f"源：{src.name}\n{src.path}\n\n"
                f"目标：{dst.name}\n{dst.path}\n\n"
                f"名称：{'源应用原名' if keep else (name or '保留目标现名')}\n"
                f"扩展指令：{src.extension_count} 个  |  魔法指令：{src.magic_count}\n"
                f"pip 依赖：{src.pip_dep_count}  |  迁移 venv：{'是' if copy_venv else '否'}\n"
                f"备份：{'否' if skip_backup else '是'}\n\n"
                "确定开始迁移？"
            ),
        )
        if not confirm:
            return

        self._busy = True
        self.migrate_btn.configure(state=tk.DISABLED)
        self.status_var.set("迁移中…")
        self.progress.start(12)
        self._log("======== 开始迁移 ========")
        self._log(f"源: {src.path}")
        self._log(f"目标: {dst.path}")
        self._log(
            f"扩展={src.extension_count}, 魔法指令={src.magic_count}, "
            f"pip={src.pip_dep_count}, venv={'是' if copy_venv else '否'}"
        )

        def worker() -> None:
            def log(msg: str) -> None:
                self.after(0, lambda m=msg: self._log(m))

            result = migrate_app(
                src.path,
                dst.path,
                target_name=name,
                keep_source_name=keep,
                force_if_running=force,
                skip_backup=skip_backup,
                copy_venv=copy_venv,
                log=log,
            )

            def done() -> None:
                self._busy = False
                self.progress.stop()
                self.migrate_btn.configure(state=tk.NORMAL)
                self.status_var.set("迁移成功" if result.ok else "迁移失败")
                self._refresh_process_status()
                self._log(result.message)
                if result.backup_path:
                    self._log(f"备份: {result.backup_path}")
                if result.ok:
                    messagebox.showinfo("迁移成功", result.message)
                    # 保留当前账号选择，仅刷新应用列表
                    src_user = self.src_panel.user_combo.current()
                    dst_user = self.dst_panel.user_combo.current()
                    self.users = scan_users(self.users_root)
                    self.src_panel.users = self.users
                    self.dst_panel.users = self.users
                    self.src_panel.user_combo["values"] = [u.label for u in self.users]
                    self.dst_panel.user_combo["values"] = [u.label for u in self.users]
                    if 0 <= src_user < len(self.users):
                        self.src_panel.user_combo.current(src_user)
                    if 0 <= dst_user < len(self.users):
                        self.dst_panel.user_combo.current(dst_user)
                    self.src_panel.manual_app = None
                    self.dst_panel.manual_app = None
                    self.src_panel.reload_tree()
                    self.dst_panel.reload_tree()
                else:
                    messagebox.showerror("迁移失败", result.message)

            self.after(0, done)

        threading.Thread(target=worker, daemon=True).start()


def run_gui(users_root: Optional[Path] = None) -> None:
    # 高 DPI 感知（Windows）
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass
    app = MigrateGUI(users_root=users_root)
    app.mainloop()
