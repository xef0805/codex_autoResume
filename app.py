"""Windows companion UI. No monitor runs until a chat is selected and Start is clicked."""
import argparse
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from bridge import call
from core import resume_prompt, Monitor, StopMonitoring, quota_description

ROOT = Path(__file__).resolve().parent


class App:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.stopped = threading.Event()
        self.stopped.set()
        self.worker = None
        self.chats = []
        self.files = []
        root.title("Codex 续跑助手")
        root.iconbitmap(str(ROOT / "robot-blue.ico"))
        root.configure(bg="white")
        root.option_add("*Font", "{Microsoft YaHei UI} 10")
        ink, muted, green = "#182522", "#596964", "#00785f"
        style = ttk.Style()
        style.theme_use("vista")
        style.configure("TFrame", background="white")
        style.configure("TLabel", background="white", foreground=ink)
        style.configure("Muted.TLabel", foreground=muted)
        frame = ttk.Frame(root, padding=(24, 18))
        frame.pack(fill="both", expand=True)

        def row(top=0):
            line = ttk.Frame(frame)
            line.pack(fill="x", pady=(top, 0))
            return line

        def action(parent, text, command, primary=False):
            return tk.Button(parent, text=text, command=command, relief="flat", bd=0,
                             cursor="hand2", padx=14, pady=6, highlightthickness=0,
                             fg="white" if primary else ink, bg=green if primary else "#eff4f2",
                             activebackground="#dceee7", disabledforeground="#a9bfba")

        header = row()
        self.logo = tk.PhotoImage(file=str(ROOT / "robot-blue.png"))
        ttk.Label(header, image=self.logo).pack(side="left", padx=(0, 10))
        ttk.Label(header, text="Codex 续跑助手", font=("Microsoft YaHei UI", 15, "bold")).pack(side="left")
        self.quota = tk.StringVar(value="正在连接 Codex…")
        ttk.Label(header, textvariable=self.quota, foreground=green).pack(side="right")
        ttk.Label(row(16), text="中断的聊天").pack(side="left")
        line = row(6)
        self.refresh_button = action(line, "刷新", self.refresh)
        self.refresh_button.pack(side="right", padx=(10, 0))
        self.choice = ttk.Combobox(line, state="readonly", width=45)
        self.choice.pack(side="left", fill="x", expand=True, ipady=4)
        line = row(14)
        ttk.Label(line, text="续跑消息").pack(side="left")
        ttk.Label(line, text="留空发送「继续」", style="Muted.TLabel").pack(side="right")
        self.message = tk.Text(frame, height=3, width=50, wrap="char", undo=True,
                               bg="#f5f8f7", fg=ink, relief="flat", padx=10, pady=8)
        self.message.pack(fill="x", pady=(6, 8))
        line = row()
        self.add_button = action(line, "＋ 图片或文件", self.add_files)
        self.add_button.pack(side="left")
        self.remove_button = action(line, "移除选中", self.remove_files)
        self.remove_button.pack(side="right")
        self.remove_button.configure(state="disabled")
        ttk.Label(line, text="发送本机路径，保留原文件", style="Muted.TLabel").pack(side="left", padx=10)
        self.file_box = tk.Listbox(frame, height=3, width=45, selectmode="extended", exportselection=False,
                                   relief="flat", bg="#f5f8f7", fg=ink, selectbackground=green)
        self.controls = row(16)
        self.start_button = action(self.controls, "开启监控", self.start, True)
        self.start_button.pack(side="left")
        self.stop_button = action(self.controls, "停止监控", self.stop)
        self.stop_button.pack(side="left", padx=8)
        self.test_button = action(self.controls, "模拟验证", self.simulate)
        self.test_button.pack(side="right")
        self.status = tk.StringVar(value="请选择聊天，设置消息后开启监控")
        ttk.Label(row(14), textvariable=self.status, wraplength=550, foreground=green).pack(anchor="w")
        ttk.Label(frame, text="每 60 秒检查一次。请保持电脑唤醒，关闭窗口会停止监控。", style="Muted.TLabel").pack(side="bottom", anchor="w", pady=(12, 0))
        self.log = tk.Text(frame, height=4, width=45, wrap="char", relief="flat", bg="#f5f8f7",
                           fg=muted, padx=10, pady=6, state="disabled")
        self.log.pack(fill="both", expand=True, pady=(8, 0))
        self.set_running(False)
        root.update_idletasks()
        root.minsize(max(600, root.winfo_reqwidth()), root.winfo_reqheight())
        root.geometry(f"{max(640, root.winfo_reqwidth())}x{root.winfo_reqheight()+70}")
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.drain)
        self.refresh()

    def add_files(self):
        for name in filedialog.askopenfilenames(title="选择图片或文件"):
            path = Path(name)
            if path not in self.files:
                self.files.append(path)
        self.show_files()

    def remove_files(self):
        for index in reversed(self.file_box.curselection()):
            del self.files[index]
        self.show_files()

    def show_files(self):
        self.file_box.delete(0, "end")
        for path in self.files:
            self.file_box.insert("end", f"{path.name}    ·    {path.parent}")
        if self.files:
            self.file_box.configure(height=min(3, len(self.files)))
            self.file_box.pack(before=self.controls, fill="x", pady=(6, 0))
        else:
            self.file_box.pack_forget()
        self.remove_button.configure(state="normal" if self.files else "disabled")

    def background(self, task):
        threading.Thread(target=task, daemon=True).start()

    def refresh(self):
        self.refresh_button.configure(state="disabled")
        self.start_button.configure(state="disabled")
        def load():
            try:
                data = call("list_threads", {"limit": 50})
                usage = call("get_usage_limits", {})
                chats = data.get("pinnedThreads", []) + data.get("threads", [])
                chats = [chat for chat in chats if chat.get("kind") == "codex" and chat.get("hostId") == "local"]
                self.events.put(("loaded", (chats, quota_description(usage))))
            except Exception as error:
                self.events.put(("load_error", str(error)))
        self.background(load)

    def start(self):
        index = self.choice.current()
        if index < 0:
            messagebox.showinfo("选择聊天", "请先选择要监控的聊天。")
            return
        target = self.chats[index]
        message = self.message.get("1.0", "end-1c")
        files = tuple(self.files)
        try:
            resume_prompt(message, files)
        except StopMonitoring as error:
            messagebox.showwarning("无法开启监控", str(error))
            return
        self.stopped.clear()
        self.set_running(True)
        self.status.set("正在开启监控…")
        def watch():
            try:
                monitor = Monitor(ROOT / "state.json", call, self.stopped, message, files)
                quota = monitor.bind(target["id"])
                self.events.put(("quota", quota))
                self.events.put(("status", "已开启监控：" + target["title"]))
                while not self.stopped.is_set():
                    try:
                        status = monitor.tick()
                    except StopMonitoring:
                        raise
                    except Exception as error:
                        status = "连接暂时不可用，下次重试：" + str(error)
                    if monitor.current_usage is not None:
                        self.events.put(("quota", quota_description(monitor.current_usage)))
                    self.events.put(("status", status))
                    if self.stopped.wait(60):
                        break
            except Exception as error:
                self.events.put(("status", str(error)))
            finally:
                self.stopped.set()
                self.events.put(("stopped", None))
        self.worker = threading.Thread(target=watch, daemon=True)
        self.worker.start()

    def stop(self):
        self.stopped.set()
        self.stop_button.configure(state="disabled")
        self.status.set("正在停止；如有请求已发出，其结果会写入记录")

    def set_running(self, running):
        self.start_button.configure(state="disabled" if running or not self.chats else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        self.refresh_button.configure(state="disabled" if running else "normal")
        for widget in (self.message, self.add_button, self.file_box):
            widget.configure(state="disabled" if running else "normal")
        self.remove_button.configure(state="normal" if self.files and not running else "disabled")
        self.choice.configure(state="disabled" if running else "readonly")
        self.test_button.configure(state="disabled" if running else "normal")

    def record(self, text):
        if getattr(self, "last_log", None) == text:
            return
        self.last_log = text
        self.log.configure(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S") + "  " + text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def drain(self):
        while not self.events.empty():
            event, value = self.events.get()
            if event == "loaded":
                index = self.choice.current()
                previous = self.chats[index]["id"] if index >= 0 else None
                self.chats, quota = value
                self.choice.configure(values=[chat["title"] + "  [" + chat["id"][-6:] + "]" for chat in self.chats])
                self.choice.set("")
                for i, chat in enumerate(self.chats):
                    if chat["id"] == previous:
                        self.choice.current(i)
                        break
                self.quota.set(quota)
                self.set_running(False)
                self.record("连接成功；请选择聊天后开启监控。")
            elif event == "load_error":
                self.quota.set("连接失败，请确认 Codex 已打开后刷新")
                self.refresh_button.configure(state="normal")
                self.record(value)
            elif event == "quota":
                self.quota.set(value + "（" + time.strftime("%H:%M:%S") + " 查询）")
            elif event == "stopped":
                self.set_running(False)
                if self.status.get().startswith("正在停止"):
                    self.status.set("监控已停止")
                self.record("监控已停止。")
            elif event == "test_done":
                self.test_button.configure(state="normal")
            else:
                self.status.set(value)
                self.record(value)
        self.root.after(100, self.drain)

    def simulate(self):
        self.test_button.configure(state="disabled")
        def test():
            result = subprocess.run([sys.executable, str(ROOT / "test_monitor.py")],
                                    capture_output=True, text=True, encoding="utf-8",
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.events.put(("status", "模拟验证通过，未向任何聊天发送消息。" if result.returncode == 0
                             else "模拟验证失败：" + result.stdout + result.stderr))
            self.events.put(("test_done", None))
        self.background(test)

    def close(self):
        self.stopped.set()
        if self.worker and self.worker.is_alive():
            self.status.set("正在关闭：等待当前检查或发送结束…")
            self.root.after(200, self.close)
            return
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Read-only desktop connection check")
    args = parser.parse_args()
    if args.check:
        usage = call("get_usage_limits", {})
        data = call("list_threads", {"limit": 5})
        print(json.dumps({"connected": True, "quota": quota_description(usage),
                          "ordinaryUsageAllowed": usage.get("ordinaryUsageAllowed"),
                          "recentThreads": len(data.get("threads", [])), "sentMessages": 0}, ensure_ascii=True))
        return
    root = tk.Tk()
    # Prevent two copies from independently sending the same continuation.
    import msvcrt
    lock = (ROOT / "app.lock").open("a+b")
    lock.seek(0)
    if not lock.read(1):
        lock.write(b"0")
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        messagebox.showinfo("已运行", "续跑助手已经打开，请使用已有窗口。")
        root.destroy()
        lock.close()
        return
    App(root)
    root.mainloop()
    lock.close()


if __name__ == "__main__":
    main()
