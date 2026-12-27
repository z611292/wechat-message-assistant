import json
import os
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from logic import SearchResult, keyword_related, normalize, parse_names
from wechat_driver import Control, SearchError, WeChatDriver, load_layout
from batch import run_batch
from review import BatchReview, release_previews

BASE = Path(__file__).resolve().parent
LAYOUT = BASE / "layout.json"
RECORDS = BASE / "records"


class Calibration(tk.Toplevel):
    prompts = [
        "点击微信顶部搜索框的中心",
        "点击搜索结果弹窗内部的左上角（稍微避开边框）",
        "点击搜索结果可能覆盖的最大区域的右下角（不要超出微信窗口）",
        "点击聊天标题区域的左上角",
        "点击聊天标题区域的右下角（仅包含标题，不含按钮）",
        "点击聊天输入框内靠左上角的空白处",
        "点击右下角的发送按钮中心（这里只是在截图上点击）",
    ]

    def __init__(self, parent, image, done):
        super().__init__(parent)
        from PIL import Image, ImageTk
        self.title("校准微信布局")
        self.done, self.points, self.image = done, [], image
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        w = min(1050, self.winfo_screenwidth()-100)
        h = min(620, self.winfo_screenheight()-190)
        self.scale = min(w/image.width, h/image.height, 1)
        size = (round(image.width*self.scale), round(image.height*self.scale))
        self.photo = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS))
        self.label = ttk.Label(self, font=("Microsoft YaHei UI", 11, "bold"))
        self.label.pack(padx=10, pady=8)
        self.canvas = tk.Canvas(self, width=size[0], height=size[1], highlightthickness=0)
        self.canvas.pack(padx=10)
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self.canvas.bind("<Button-1>", self.pick)
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Button(bar, text="撤销上一步", command=self.undo).pack(side="left")
        ttk.Button(bar, text="取消", command=self.destroy).pack(side="right")
        self.refresh()
        self.grab_set()

    def refresh(self):
        self.label.configure(text=f"{len(self.points)+1}/7  {self.prompts[len(self.points)]}"
                             if len(self.points) < 7 else "校准完成")

    def pick(self, event):
        if len(self.points) >= 7:
            return
        x, y = event.x/self.scale, event.y/self.scale
        if not (0 <= x < self.image.width and 0 <= y < self.image.height):
            return
        self.points.append([x/self.image.width, y/self.image.height])
        self.canvas.create_oval(event.x-5, event.y-5, event.x+5, event.y+5,
                                fill="#d32f2f", tags="mark")
        self.canvas.create_text(event.x+10, event.y-10, text=str(len(self.points)),
                                fill="#d32f2f", tags="mark")
        if len(self.points) == 7:
            p = self.points
            if not (p[2][0] > p[1][0] and p[2][1] > p[1][1] and
                    p[4][0] > p[3][0] and p[4][1] > p[3][1] and
                    p[6][0] > p[5][0] and p[6][1] > p[5][1]):
                messagebox.showwarning("校准", "区域方向不正确，请重新校准。", parent=self)
                self.points.clear()
                self.canvas.delete("mark")
            else:
                data = {"version": 1, "size": list(self.image.size), "points": p}
                try:
                    self.done(data)
                except Exception as exc:
                    messagebox.showerror("保存失败", str(exc), parent=self)
                self.destroy()
                return
        self.refresh()

    def undo(self):
        if not self.points:
            return
        self.points.pop()
        self.canvas.delete("mark")
        for i, (x, y) in enumerate(self.points, 1):
            x, y = x*self.image.width*self.scale, y*self.image.height*self.scale
            self.canvas.create_oval(x-5, y-5, x+5, y+5, fill="#d32f2f", tags="mark")
            self.canvas.create_text(x+10, y-10, text=str(i), fill="#d32f2f", tags="mark")
        self.refresh()


class App:
    def __init__(self, root):
        self.root = root
        root.title("微信消息助手")
        root.geometry("850x750")
        root.minsize(680, 600)
        self.events = queue.Queue()
        self.control = Control()
        self.images = []
        self.rows = {}
        self.preview_names = None
        self.busy = False
        self.last_review = None
        self.review_window = None
        self.status = tk.StringVar(value="首次使用请校准微信布局。请保持微信浅色主题。")
        self.order = tk.StringVar(value="文字 → 图片")
        self.use_uia = tk.BooleanVar(value=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        body = ttk.Frame(root, padding=14)
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(7, weight=1)
        ttk.Label(body, text="微信消息助手", font=("Microsoft YaHei UI", 17, "bold")).grid(sticky="w")
        ttk.Label(body, text="粘贴好友关键词，搜索后勾选需要发送的联系人。").grid(sticky="w", pady=(0, 8))
        inputs = ttk.Frame(body)
        inputs.grid(sticky="nsew")
        inputs.columnconfigure(0, weight=1)
        inputs.columnconfigure(1, weight=1)
        ttk.Label(inputs, text="好友关键词（每行一个）").grid(row=0, column=0, sticky="w")
        ttk.Label(inputs, text="发送文字（可留空）").grid(row=0, column=1, sticky="w", padx=(12, 0))
        self.names = tk.Text(inputs, height=6, width=28, wrap="word", undo=True)
        self.names.grid(row=1, column=0, sticky="nsew")
        self.message = tk.Text(inputs, height=6, width=28, wrap="word", undo=True)
        self.message.grid(row=1, column=1, sticky="nsew", padx=(12, 0))
        options = ttk.Frame(body)
        options.grid(sticky="ew", pady=8)
        ttk.Button(options, text="选择图片…", command=self.pick_images).pack(side="left")
        ttk.Button(options, text="清除图片", command=self.clear_images).pack(side="left", padx=4)
        ttk.Button(options, text="查看图片", command=self.view_images).pack(side="left")
        self.image_label = ttk.Label(options, text="未选择图片", width=23)
        self.image_label.pack(side="left", padx=4)
        ttk.Label(options, text="顺序").pack(side="left", padx=(8, 4))
        ttk.Combobox(options, textvariable=self.order, state="readonly",
                     values=["文字 → 图片", "图片 → 文字"], width=13).pack(side="left")
        methods = ttk.Frame(body)
        methods.grid(sticky="w")
        ttk.Checkbutton(methods, text="使用 Windows 辅助功能核对",
                        variable=self.use_uia).pack(side="left")
        actions = ttk.Frame(body)
        actions.grid(sticky="ew", pady=(0, 8))
        self.cal_btn = ttk.Button(actions, text="校准布局", command=self.calibrate)
        self.cal_btn.pack(side="left")
        self.search_btn = ttk.Button(actions, text="搜索预览", command=self.search)
        self.search_btn.pack(side="left", padx=6)
        self.send_btn = ttk.Button(actions, text="确认并发送", command=self.send, state="disabled")
        self.send_btn.pack(side="left")
        self.stop_btn = ttk.Button(actions, text="停止", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Button(actions, text="查看记录", command=self.open_records).pack(side="right")
        self.review_btn = ttk.Button(actions, text="批量确认", command=self.open_review, state="disabled")
        self.review_btn.pack(side="right", padx=6)
        ttk.Label(body, text="搜索结果  ·  多个匹配默认跳过，请勾选需要的联系人").grid(sticky="w")
        table = ttk.Frame(body)
        table.grid(sticky="nsew")
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("check", "query", "name", "state"),
                                 show="headings", height=8)
        for col, title, width in [("check", "勾选", 55), ("query", "输入关键词", 150),
                                  ("name", "识别到的联系人", 200), ("state", "状态", 180)]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, minwidth=45, stretch=col != "check")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Button-1>", self.toggle)
        ttk.Label(body, text="运行时可按 F8 暂停 / 继续，Esc 停止。发送期间请勿操作微信。").grid(sticky="w", pady=(8, 2))
        ttk.Label(body, textvariable=self.status, wraplength=780).grid(sticky="w")
        root.after(100, self.poll)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def close(self):
        if self.busy:
            self.control.stop.set()
            self.status.set("正在停止，请等待当前操作结束。")
        else:
            if self.last_review:
                release_previews(self.last_review[0])
            self.root.destroy()

    def open_review(self):
        if self.busy or not self.last_review:
            return
        if self.review_window and self.review_window.winfo_exists():
            self.review_window.lift()
            return
        issues, record, path, interruption, resolved = self.last_review
        self.review_window = BatchReview(self.root, issues, record, path, interruption, resolved)

    def pick_images(self):
        if self.busy:
            return
        files = filedialog.askopenfilenames(title="选择要发送的图片",
                 filetypes=[("图片", "*.png *.jpg *.jpeg *.bmp *.webp"), ("所有文件", "*.*")])
        if files:
            try:
                from PIL import Image
                for f in files:
                    with Image.open(f) as im:
                        im.verify()
                self.images = list(dict.fromkeys(files))
                self.image_label.configure(text=f"已选 {len(self.images)} 张图片")
            except Exception as exc:
                messagebox.showerror("图片无效", str(exc), parent=self.root)

    def clear_images(self):
        if not self.busy:
            self.images = []
            self.image_label.configure(text="未选择图片")

    def view_images(self):
        messagebox.showinfo("已选择的图片", "\n".join(self.images) or "尚未选择图片。", parent=self.root)

    def open_records(self):
        try:
            RECORDS.mkdir(exist_ok=True)
            os.startfile(str(RECORDS))
        except Exception as exc:
            messagebox.showerror("打开记录失败", str(exc), parent=self.root)

    def get_names(self):
        return parse_names(self.names.get("1.0", "end"))

    def begin(self, fn):
        if self.busy:
            return
        self.busy = True
        self.control = Control()
        self.cal_btn.configure(state="disabled")
        self.search_btn.configure(state="disabled")
        self.send_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.root.iconify()
        control = self.control
        def run():
            try:
                time.sleep(1.1)
                fn(control)
            except Exception as exc:
                self.events.put(("error", str(exc)))
            finally:
                self.events.put(("done", None))
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        self.control.stop.set()
        self.status.set("正在停止。")

    def calibrate(self):
        def task(control):
            driver = WeChatDriver(control)
            driver.activate()
            driver.pg.hotkey("ctrl", "f")
            control.wait(.8)
            self.events.put(("calibration", driver.capture()))
        self.begin(task)

    def save_layout(self, data):
        LAYOUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.status.set("布局已保存。现在可以粘贴名单并搜索预览。")

    def clear_table(self):
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()

    def search(self):
        if self.busy:
            return
        names = self.get_names()
        if not names:
            messagebox.showinfo("搜索预览", "请先粘贴好友关键词，每行一个。", parent=self.root)
            return
        try:
            layout = load_layout(LAYOUT)
        except Exception:
            messagebox.showinfo("首次使用", "请先点击“校准布局”。", parent=self.root)
            return
        self.clear_table()
        self.preview_names = None
        def task(control):
            driver = WeChatDriver(control)
            driver.activate()
            driver.configure(layout)
            results = []
            for i, name in enumerate(names, 1):
                self.events.put(("status", f"正在搜索 {i}/{len(names)}"))
                try:
                    result = driver.search(name)
                except SearchError as exc:
                    result = SearchResult([], False, str(exc))
                results.append((name, result))
            self.events.put(("results", (names, results)))
        self.begin(task)

    def show_results(self, names, results):
        self.clear_table()
        for query, result in results:
            counts = {}
            for box in result.candidates:
                key = normalize(box.text)
                counts[key] = counts.get(key, 0)+1
            if not result.candidates:
                self.add_row(query, "", result.reason, False, False)
                continue
            unique = (result.complete and len(result.candidates) == 1 and
                      keyword_related(query, result.candidates[0].text))
            for box in result.candidates:
                selectable = counts[normalize(box.text)] == 1
                recent = box.section in {"最近使用", "最常使用"}
                exact = normalize(query) == normalize(box.text)
                approximate = normalize(query) not in normalize(box.text)
                state = ("近似关键词，需勾选" if approximate else "最近使用，需勾选核实" if recent else
                         "唯一匹配" if unique else "精确匹配，待勾选" if exact else
                         "关键词匹配，待勾选") if selectable else "同名，需设置唯一备注"
                self.add_row(query, box.text, state, unique and selectable and not recent and not approximate,
                             selectable, unique)
        self.preview_names = list(names)
        self.status.set("搜索完成。多个匹配已跳过，请勾选需要的联系人；无法识别时请修改关键词后重新搜索。")

    def add_row(self, query, name, state, checked, selectable, unique=False):
        iid = self.tree.insert("", "end", values=("☑" if checked else "☐" if selectable else "—",
                                                  query, name or "—", state))
        self.rows[iid] = {"query": query, "name": name, "checked": checked, "selectable": selectable,
                          "unique": unique}

    def toggle(self, event):
        if self.busy or self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if iid not in self.rows or not self.rows[iid]["selectable"]:
            return
        row = self.rows[iid]
        row["checked"] = not row["checked"]
        self.tree.set(iid, "check", "☑" if row["checked"] else "☐")
        self.update_send()

    def update_send(self):
        enabled = not self.busy and any(r["checked"] for r in self.rows.values())
        self.send_btn.configure(state="normal" if enabled else "disabled")

    def send(self):
        if self.busy:
            return
        if self.preview_names != self.get_names():
            messagebox.showwarning("名单已变化", "请重新搜索预览。", parent=self.root)
            return
        targets, seen, search_queries, unique_queries = [], set(), {}, set()
        for row in self.rows.values():
            key = normalize(row["name"])
            if row["checked"] and row["selectable"] and key not in seen:
                seen.add(key)
                targets.append(row["name"])
                search_queries[key] = row["query"]
                if row["unique"]:
                    unique_queries.add(key)
        text = self.message.get("1.0", "end-1c").strip()
        images = list(self.images)
        use_uia = self.use_uia.get()
        if not targets or not (text or images):
            messagebox.showinfo("发送", "请选择联系人并填写文字或选择图片。", parent=self.root)
            return
        try:
            layout = load_layout(LAYOUT)
            from PIL import Image
            for f in images:
                with Image.open(f) as im:
                    im.verify()
        except Exception as exc:
            messagebox.showerror("检查失败", str(exc), parent=self.root)
            return
        summary = "、".join(targets[:8]) + (" 等" if len(targets) > 8 else "")
        if not messagebox.askyesno("确认真实发送",
             f"将向 {len(targets)} 位联系人发送消息。\n{summary}\n\n"
             f"文字 {len(text)} 字，图片 {len(images)} 张。\n顺序：{self.order.get()}\n\n"
             "发送会产生真实微信消息，是否开始？", parent=self.root):
            return
        kinds = ([("text", text)] if text else [])
        pics = [("image", f) for f in images]
        kinds = kinds+pics if self.order.get() == "文字 → 图片" else pics+kinds
        # Invalidate the preview immediately to discourage accidental repeat runs.
        self.preview_names = None
        def task(control):
            driver = WeChatDriver(control)
            driver.use_uia = use_uia
            driver.activate()
            driver.configure(layout)
            RECORDS.mkdir(exist_ok=True)
            run_id = uuid4().hex
            log_path = RECORDS / f"{time.strftime('%Y%m%d-%H%M%S')}-{run_id[:8]}.jsonl"
            def record(name, kind, status, detail="", issue_id=""):
                with log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "name": name, "kind": kind, "status": status,
                             "detail": detail, "issue_id": issue_id}, ensure_ascii=False)+"\n")
                    f.flush()
                    os.fsync(f.fileno())
            issues, interruption = [], ""
            try:
                run_batch(driver, targets, kinds, control, record,
                          lambda msg: self.events.put(("status", msg)), issues=issues,
                          search_queries=search_queries, unique_queries=unique_queries)
            except Exception as exc:
                if not issues:
                    raise
                interruption = str(exc)
            finally:
                if issues:
                    self.events.put(("batch-review", (issues, record, log_path, interruption)))
            self.events.put(("status", f"批次处理结束，待核实 {len(issues)} 项。记录 {log_path.name}"))
        self.begin(task)

    def poll(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "status":
                    self.status.set(data)
                elif kind == "results":
                    self.show_results(*data)
                elif kind == "error":
                    self.status.set("操作已停止，请检查状态和记录。")
                    self.root.deiconify()
                    messagebox.showwarning("操作已停止", data or "未知错误", parent=self.root)
                elif kind == "calibration":
                    self.root.deiconify()
                    Calibration(self.root, data, self.save_layout)
                elif kind == "batch-review":
                    self.pending_review = data
                elif kind == "done":
                    self.busy = False
                    self.root.deiconify()
                    self.cal_btn.configure(state="normal")
                    self.search_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    self.update_send()
                    pending = getattr(self, "pending_review", None)
                    if pending:
                        self.pending_review = None
                        self.last_review = (*pending, {})
                        self.review_btn.configure(state="normal")
                        self.open_review()
        except queue.Empty:
            pass
        self.root.after(100, self.poll)


if __name__ == "__main__":
    root = tk.Tk()
    try:
        ttk.Style(root).theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
