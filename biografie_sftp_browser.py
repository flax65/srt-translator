#!/usr/bin/env python3
"""Browser SFTP per la tab Biografie: naviga il disco remoto come Dolphin."""

import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox, simpledialog

import biografie_translator as bt


class SftpBrowser(tk.Toplevel):
    def __init__(self, parent, on_choose, host=None, user="orangepi", port=22):
        super().__init__(parent)
        self.title("SFTP — disco remoto")
        self.geometry("720x560")
        self.transient(parent)
        self.on_choose = on_choose
        self.host = host or "100.101.106.87"
        self.user = user
        self.port = port
        self.client = None
        self.cur = "/"

        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text="Host:").pack(side="left")
        self.host_var = tk.StringVar(value=self.host)
        ttk.Entry(top, textvariable=self.host_var, width=22).pack(side="left", padx=4)
        ttk.Label(top, text="User:").pack(side="left")
        self.user_var = tk.StringVar(value=self.user)
        ttk.Entry(top, textvariable=self.user_var, width=12).pack(side="left", padx=4)
        ttk.Label(top, text="Porta:").pack(side="left")
        self.port_var = tk.StringVar(value=str(self.port))
        ttk.Entry(top, textvariable=self.port_var, width=6).pack(side="left", padx=4)
        ttk.Button(top, text="Connetti", command=self.connect).pack(side="left", padx=4)

        self.path_lbl = ttk.Label(self, text="(non connesso)", padding=(8, 2), font=("monospace", 9))
        self.path_lbl.pack(fill="x")

        mid = ttk.Frame(self, padding=6)
        mid.pack(fill="both", expand=True)
        self.lb = tk.Listbox(mid, font=("monospace", 10))
        self.lb.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.lb.yview)
        sb.pack(side="right", fill="y")
        self.lb.config(yscrollcommand=sb.set)
        self.lb.bind("<Double-Button-1>", lambda e: self.enter())

        bot = ttk.Frame(self, padding=6)
        bot.pack(fill="x")
        ttk.Button(bot, text="⬆ Su", command=self.up).pack(side="left")
        ttk.Button(bot, text="Annulla", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(bot, text="✓ Seleziona questa cartella", command=self.choose).pack(side="right")

    def connect(self):
        h = self.host_var.get().strip()
        u = self.user_var.get().strip()
        try:
            p = int(self.port_var.get())
        except ValueError:
            p = 22
        if not h:
            messagebox.showerror("Errore", "Inserisci host")
            return
        _, _, pw = bt._ssh_pw_from_config()
        try:
            self.client = bt.SftpClient(h, user=u, port=p, password=pw)
        except Exception as e:
            messagebox.showerror("Errore connessione", str(e))
            return
        # start dir: home dell'utente
        try:
            home = self.client.sftp.normalize(".")
            self.cur = home
        except Exception:
            self.cur = "/"
        self.refresh()

    def up(self):
        if not self.client:
            return
        if self.cur == "/":
            return
        self.cur = self.cur.rsplit("/", 1)[0] or "/"
        self.refresh()

    def enter(self):
        if not self.client:
            return
        sel = self.lb.curselection()
        if not sel:
            return
        name = self._names[sel[0]]
        self.cur = (self.cur.rstrip("/") + "/" + name)
        self.refresh()

    def refresh(self):
        self.path_lbl.config(text=self.cur)
        self.lb.delete(0, "end")
        self._names = []
        import stat as _stat
        try:
            entries = self.client.listdir(self.cur)
        except Exception as e:
            self.lb.insert("end", f"⛔ {e}")
            return
        dirs = []
        for e in entries:
            if e.filename.startswith("."):
                continue
            if e.st_mode is not None and _stat.S_ISDIR(e.st_mode):
                dirs.append(e.filename)
        self._names = sorted(dirs, key=str.lower)
        for d in self._names:
            self.lb.insert("end", f"▸ {d}")

    def choose(self):
        if not self.client:
            return
        self.on_choose(self.cur)
        self.destroy()


def open_browser(parent, on_choose, host=None):
    return SftpBrowser(parent, on_choose, host=host)
