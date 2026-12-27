"""Local, deferred batch review. This window never sends messages."""
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk


def release_previews(issues):
    """Discard in-memory screenshots when their review window closes."""
    for issue in issues:
        image, issue.preview = issue.preview, None
        if image is not None:
            image.close()


class PreviewWindow(tk.Toplevel):
    def __init__(self, parent, issue):
        super().__init__(parent)
        self.issue = issue
        self.photo = None
        self.title(f"核对详情 · {issue.name}")
        self.transient(parent)
        content = (str(issue.content) if issue.kind == "text" else
                   str(Path(issue.content)) if issue.kind == "image" else "联系人搜索")
        ttk.Label(self, text=f"{issue.name}　{issue.status}\n{issue.reason}",
                  padding=10, wraplength=750).pack(anchor="w")
        ttk.Label(self, text="本次内容", padding=(10, 2)).pack(anchor="w")
        text = tk.Text(self, height=4, width=80, wrap="word")
        text.insert("1.0", content)
        text.configure(state="disabled")
        text.pack(fill="x", padx=10)
        if issue.preview is not None:
            from PIL import ImageTk
            ttk.Label(self, text="微信截图仅在内存中显示，关闭详情或批次窗口后释放。", padding=(10, 5)).pack(anchor="w")
            frame = ttk.Frame(self)
            frame.pack(fill="both", expand=True, padx=10)
            image = issue.preview
            canvas = tk.Canvas(frame, width=min(850, image.width), height=min(360, image.height))
            xs = ttk.Scrollbar(frame, orient="horizontal", command=canvas.xview)
            ys = ttk.Scrollbar(frame, orient="vertical", command=canvas.yview)
            canvas.configure(xscrollcommand=xs.set, yscrollcommand=ys.set,
                             scrollregion=(0, 0, image.width, image.height))
            canvas.grid(row=0, column=0, sticky="nsew")
            ys.grid(row=0, column=1, sticky="ns")
            xs.grid(row=1, column=0, sticky="ew")
            frame.columnconfigure(0, weight=1)
            frame.rowconfigure(0, weight=1)
            self.photo = ImageTk.PhotoImage(image, master=self)
            canvas.create_image(0, 0, anchor="nw", image=self.photo)
        else:
            ttk.Label(self, text="无截图，或截图已释放。", padding=(10, 5)).pack(anchor="w")
        ttk.Button(self, text="关闭", command=self.destroy).pack(anchor="e", padx=10, pady=10)

    def destroy(self):
        release_previews([self.issue])
        self.photo = None
        super().destroy()


class BatchReview(tk.Toplevel):
    def __init__(self, parent, issues, record, log_path, interruption="", resolved=None):
        super().__init__(parent)
        self.title("批次问题确认")
        self.transient(parent)
        self.issues = {issue.id: issue for issue in issues}
        self.record = record
        self.checked = set()
        self.resolved = resolved if resolved is not None else {}
        self.summary = tk.StringVar()
        ttk.Label(self, text="批次问题确认", font=("Microsoft YaHei UI", 14, "bold"),
                  padding=(12, 8)).pack(anchor="w")
        hint = "勾选多行后统一标记。状态不明的消息请先在微信核实。此窗口不会发送消息。"
        if interruption:
            hint += f"\n批次提前停止，原因 {interruption}"
        ttk.Label(self, text=hint, padding=(12, 2), wraplength=850).pack(anchor="w")
        frame = ttk.Frame(self, padding=(12, 8))
        frame.pack(fill="both", expand=True)
        columns = ("check", "name", "kind", "status", "reason")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", height=12, selectmode="browse")
        for col, label, width in zip(columns, ("勾选", "联系人", "类型", "状态", "原因"),
                                     (55, 125, 65, 150, 380)):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=width, minwidth=45, stretch=col == "reason")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.tree.bind("<Button-1>", self.toggle)
        self.tree.bind("<Double-1>", lambda event: self.details())
        for issue in issues:
            self.tree.insert("", "end", iid=issue.id, values=("☐", issue.name,
                             {"text": "文字", "image": "图片", "contact": "联系人"}.get(issue.kind, issue.kind),
                             self.resolved.get(issue.id, issue.status), issue.reason))
        tools = ttk.Frame(self, padding=(12, 4))
        tools.pack(fill="x")
        ttk.Button(tools, text="勾选全部未处理", command=self.select_all).pack(side="left")
        ttk.Button(tools, text="取消勾选", command=self.clear).pack(side="left", padx=5)
        ttk.Button(tools, text="查看所选行详情", command=self.details).pack(side="left")
        actions = ttk.Frame(self, padding=12)
        actions.pack(fill="x")
        ttk.Button(actions, text="选中项确认已发送", command=lambda: self.mark("人工确认已发送")).pack(side="left")
        ttk.Button(actions, text="选中项确认未发送", command=lambda: self.mark("人工确认未发送")).pack(side="left", padx=5)
        ttk.Button(actions, text="选中项保留待核实", command=lambda: self.mark("保留待核实")).pack(side="left")
        ttk.Button(actions, text="关闭窗口", command=self.destroy).pack(side="right")
        ttk.Label(self, textvariable=self.summary, padding=(12, 4)).pack(anchor="w")
        ttk.Label(self, text=f"记录文件 {log_path.name}", padding=(12, 4)).pack(anchor="w")
        self.update_summary()
        self.grab_set()

    def destroy(self):
        release_previews(self.issues.values())
        super().destroy()

    def update_summary(self):
        self.summary.set(f"共 {len(self.issues)} 项，已标记 {len(self.resolved)} 项，已勾选 {len(self.checked)} 项")

    def refresh_check(self, iid):
        self.tree.set(iid, "check", "☑" if iid in self.checked else "☐")

    def toggle(self, event):
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid in self.checked:
            self.checked.remove(iid)
        else:
            self.checked.add(iid)
        self.refresh_check(iid)
        self.update_summary()
        return "break"

    def select_all(self):
        self.checked = {iid for iid in self.issues if iid not in self.resolved}
        for iid in self.issues:
            self.refresh_check(iid)
        self.update_summary()

    def clear(self):
        self.checked.clear()
        for iid in self.issues:
            self.refresh_check(iid)
        self.update_summary()

    def details(self):
        selected = self.tree.selection()
        if selected:
            PreviewWindow(self, self.issues[selected[0]])

    def mark(self, status):
        if not self.checked:
            messagebox.showinfo("批量确认", "请先勾选要标记的行。", parent=self)
            return
        if status == "人工确认已发送" and any(not self.issues[i].attempted for i in self.checked):
            messagebox.showwarning("批量确认", "所选项包含未点击发送的项目。请只勾选已尝试发送且已在微信核实的项目。", parent=self)
            return
        for iid in list(self.checked):
            issue = self.issues[iid]
            try:
                self.record(issue.name, issue.kind, status, issue.reason, iid)
            except OSError as exc:
                messagebox.showerror("记录失败", str(exc), parent=self)
                break
            if status == "保留待核实":
                self.resolved.pop(iid, None)
            else:
                self.resolved[iid] = status
            self.tree.set(iid, "status", status)
            self.checked.remove(iid)
            self.refresh_check(iid)
        self.update_summary()
