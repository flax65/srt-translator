#!/usr/bin/env python3
"""Tab GUI "Biografie attori" — versione semplificata (1 pulsante).

Flusso: 1) Connetti all'Orange (precompilato)  2) Scegli libreria  3) Avvia.
"""

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox, filedialog

import biografie_translator as bt
import biografie_paths as bpaths

DEFAULT_HOST = "100.101.106.87"
DEFAULT_USER = "orangepi"
ORANGE_LIB_DEFAULT = "/media/devmon/EXTERNAL_USB/emby/data/library.db"


class BiografiePanel(ttk.Frame):
    def __init__(self, parent, log=None, url_var=None, folder_var=None):
        super().__init__(parent)
        self._log = log or (lambda m: None)
        self.url_var = url_var
        self.folder_var = folder_var
        self.stop_event = threading.Event()
        self.worker = None
        self._items = []
        self._sftp = None
        self._remote = None
        self._queue = queue.Queue()
        self._build()
        self._poll()
        self._auto_scan()

    # ------------------------------------------------------------ layout
    def _build(self):
        # riga 1: connessione
        f1 = ttk.Frame(self, padding=(8, 8, 8, 2))
        f1.pack(fill="x")
        ttk.Label(f1, text="Orange Pi:").pack(side="left")
        self.host_var = tk.StringVar(value=DEFAULT_HOST)
        ttk.Entry(f1, textvariable=self.host_var, width=18).pack(side="left", padx=4)
        ttk.Label(f1, text="utente").pack(side="left")
        self.user_var = tk.StringVar(value=DEFAULT_USER)
        ttk.Entry(f1, textvariable=self.user_var, width=10).pack(side="left", padx=4)
        self.btn_conn = ttk.Button(f1, text="🔌 Connetti", command=self.connect)
        self.btn_conn.pack(side="left", padx=6)
        self.conn_lbl = ttk.Label(f1, text="● non connesso", foreground="#b00")
        self.conn_lbl.pack(side="left", padx=10)

        # riga 2: sorgente
        f2 = ttk.Frame(self, padding=(8, 2))
        f2.pack(fill="x")
        ttk.Label(f2, text="Sorgente:").pack(side="left")
        self.source_var = tk.StringVar(value="emby")
        ttk.Radiobutton(f2, text="DB Emby (library.db)", variable=self.source_var,
                        value="emby", command=self._on_source).pack(side="left", padx=6)
        ttk.Radiobutton(f2, text="File .nfo (cartella)", variable=self.source_var,
                        value="nfo", command=self._on_source).pack(side="left", padx=6)
        ttk.Button(f2, text="📁 Scegli cartella…", command=self.pick_dir).pack(side="left", padx=6)
        ttk.Button(f2, text="💾 Scegli library.db…", command=self.pick_db).pack(side="left", padx=6)

        # riga 3: percorso
        f3 = ttk.Frame(self, padding=(8, 2))
        f3.pack(fill="x")
        ttk.Label(f3, text="Percorso:").pack(side="left")
        self.path_var = tk.StringVar(value="")
        ttk.Entry(f3, textvariable=self.path_var).pack(side="left", fill="x", expand=True, padx=6)
        self.btn_scan = ttk.Button(f3, text="🔄 Scansiona", command=self.scan, state="disabled")
        self.btn_scan.pack(side="left", padx=4)
        self.btn_dl = ttk.Button(f3, text="⬇ Scarica bio da Emby", command=self.download_bios,
                                 state="disabled")
        self.btn_dl.pack(side="left", padx=4)
        self.auto_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(f3, text="auto", variable=self.auto_var).pack(side="left", padx=4)

        # nota guida: uso consigliato
        self.note_lbl = ttk.Label(
            self, foreground="#555", font=("sans", 8), justify="left",
            text=("Uso: 1) Connetti  2) Traduci biografie (traduce le biografie gia' presenti nel DB Emby). "
                  "\"Scarica bio da Emby\" serve SOLO se vuoi che Emby scarichi dal provider "
                  "altre biografie mancanti: impiega molto e va fatto raramente."))
        self.note_lbl.pack(anchor="w", padx=12, pady=(0, 2))

        # tabella
        cols = ("person", "lang", "text")
        self.tree = ttk.Treeview(self, columns=cols, show="headings", height=11,
                                 selectmode="extended")
        for c, w, t in zip(cols, (190, 90, 520), ("Persona", "Lingua", "Biografia")):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=8, pady=6)

        hint = ttk.Label(self, text="Nessuna selezione = tutte le EN · Ctrl/Shift clic = selezione multipla",
                         foreground="#888", font=("sans", 8))
        hint.pack(anchor="w", padx=12)

        # pulsanti
        f4 = ttk.Frame(self, padding=8)
        f4.pack(fill="x")
        self.btn_start = ttk.Button(f4, text="▶ Traduci biografie", command=self.start, state="disabled")
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(f4, text="■ Ferma", command=self.stop, state="disabled")
        self.btn_stop.pack(side="left", padx=6)
        self.progress = ttk.Progressbar(f4, mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True, padx=10)

        from tkinter.scrolledtext import ScrolledText
        log_frame = ttk.Frame(self)
        log_frame.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        log_frame.columnconfigure(0, weight=1, uniform="logs")
        log_frame.columnconfigure(1, weight=1, uniform="logs")
        log_frame.rowconfigure(0, weight=1)

        left = ttk.LabelFrame(log_frame, text="\U0001F50D Scan")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        self.scan_log = ScrolledText(left, height=9, state="disabled", font=("monospace", 9))
        self.scan_log.pack(fill="both", expand=True)

        right = ttk.LabelFrame(log_frame, text="\U0001F6E0 Traduzione")
        right.grid(row=0, column=1, sticky="nsew", padx=(4, 0))
        self.trad_log = ScrolledText(right, height=9, state="disabled", font=("monospace", 9))
        self.trad_log.pack(fill="both", expand=True)

        # compatibilita': log_txt punta al log di traduzione
        self.log_txt = self.trad_log

    # ------------------------------------------------------------ log/queue
    def log(self, msg, chan="scan"):
        self._queue.put(("log", (chan, msg)))

    def _poll(self):
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == "log":
                    chan, msg = payload if isinstance(payload, tuple) else ("scan", payload)
                    w = self.trad_log if chan == "trad" else self.scan_log
                    w.config(state="normal")
                    w.insert("end", msg + "\n")
                    w.see("end")
                    w.config(state="disabled")
                elif kind == "progress":
                    v, mx = payload
                    if mx:
                        self.progress.config(maximum=mx)
                    self.progress["value"] = v
                elif kind == "done":
                    self.btn_start.config(state="normal" if self._items else "disabled")
                    self.btn_stop.config(state="disabled")
                    self.trad_log.config(state="normal")
                    self.trad_log.insert("end", "\n✅✅ TRADUZIONE FINITA ✅✅\n")
                    self.trad_log.see("end")
                    self.trad_log.config(state="disabled")
                    try:
                        self.bell()
                    except Exception:
                        pass
                elif kind == "conn":
                    ok = payload
                    self.conn_lbl.config(text="● connesso" if ok else "● non connesso",
                                         foreground="#070" if ok else "#b00")
                    self.btn_scan.config(state="normal" if ok else "disabled")
                    self.btn_dl.config(state="normal" if ok else "disabled")
        except queue.Empty:
            pass
        self.after(200, self._poll)

    # ------------------------------------------------------------ connect
    def connect(self):
        host = self.host_var.get().strip()
        user = self.user_var.get().strip() or DEFAULT_USER
        self.log(f"🔌 connessione a {host}…")
        threading.Thread(target=self._connect_bg, args=(host, user), daemon=True).start()

    def _connect_bg(self, host, user):
        try:
            _, _, pw = bt._ssh_pw_from_config()
            c = bt.SftpClient(host, user=user, password=pw)
            self._sftp = c
            self._remote = host
            self._queue.put(("conn", True))
            self.log(f"✅ connesso a {host} come {user}")
            self.after(0, self._after_connect)
        except Exception as e:
            self._sftp = None
            self._queue.put(("conn", False))
            self.log(f"❌ connessione fallita: {e}")

    def _after_connect(self):
        # se il percorso è vuoto propone il library.db dell'Orange
        if not self.path_var.get().strip():
            self.path_var.set(ORANGE_LIB_DEFAULT)
        self.btn_scan.config(state="normal")
        self.scan()

    def _on_source(self):
        # ricarica l'ultimo percorso per quel tipo di sorgente
        d = bpaths.load_paths()
        for p in d.get("paths", []):
            if p.get("mode") == self.source_var.get() and p.get("host") == self._remote:
                self.path_var.set(p["path"])
                return

    def _remember(self):
        p = self.path_var.get().strip()
        if p:
            bpaths.remember_path(p, host=self._remote or "local",
                                 mode=self.source_var.get())

    # ------------------------------------------------------------ pick remote paths
    def pick_dir(self):
        if not self._sftp:
            messagebox.showinfo("Prima connetti", "Premi 🔌 Connetti per collegarti all'Orange.")
            return
        threading.Thread(target=self._pick_dir_bg, daemon=True).start()

    def _pick_dir_bg(self):
        # usa il browser SFTP esistente
        self.after(0, self._open_dir_dialog)

    def _open_dir_dialog(self):
        from biografie_sftp_browser import SftpBrowser
        b = SftpBrowser(self, self._on_dir_chosen, host=self._remote, user=self.user_var.get().strip() or DEFAULT_USER)
        if self._sftp:
            try:
                b.client = self._sftp
                b.cur = self._sftp.sftp.normalize(".")
                b.refresh()
            except Exception:
                pass

    def _on_dir_chosen(self, path):
        self.path_var.set(path)
        self._remember()
        self.scan()

    def pick_db(self):
        if not self._sftp:
            messagebox.showinfo("Prima connetti", "Premi 🔌 Connetti per collegarti all'Orange.")
            return
        d = "/media/devmon/EXTERNAL_USB/emby/data/library.db"
        self.source_var.set("emby")
        self.path_var.set(d)
        self._remember()
        self.scan()

    # ------------------------------------------------------------ scan
    def scan(self):
        path = self.path_var.get().strip()
        if not path:
            return
        if getattr(self, "_scanning", False):
            return                      # evita scansioni sovrapposte
        self._scanning = True
        self._remember()
        self.log(f"🔄 scansione {path}…")
        threading.Thread(target=self._scan_bg, args=(path,), daemon=True).start()

    def _scan_bg(self, path):
        try:
            self._scan_bg_inner(path)
        finally:
            self._scanning = False

    def _scan_bg_inner(self, path):
        mode = self.source_var.get()
        remote = bool(self._sftp) and not path.startswith("/home/flavio")
        try:
            if remote:
                if mode == "emby":
                    items = self._scan_emby_remote(path)
                else:
                    items = bt.scan_nfo_bios_sftp(self._sftp, path)
            else:
                items = bt.scan_emby_bios(path) if mode == "emby" else bt.scan_nfo_bios(path)
        except Exception as e:
            self.log(f"❌ scansione fallita: {e}")
            self.after(0, lambda: self._fill([]))
            return
        self.after(0, lambda: self._fill(items))

    def _scan_emby_remote(self, path):
        """Scansiona il DB Emby remoto in modo consistente.
        Prova: 1) copia db+wal+shm con verifica integrity; 2) se corrotta, usa sqlite3 .backup sul server."""
        import tempfile, os
        import biografie_translator as bt
        for attempt in (1, 2):
            tmp = Path("/tmp/_emby_library.db")
            for suf in ("", "-wal", "-shm"):
                try:
                    Path(str(tmp) + suf).unlink()
                except Exception:
                    pass
            try:
                with self._sftp.sftp.open(path, "rb") as rf:
                    Path(str(tmp)).write_bytes(rf.read())
                for suf in ("-wal", "-shm"):
                    try:
                        with self._sftp.sftp.open(path + suf, "rb") as rf:
                            Path(str(tmp) + suf).write_bytes(rf.read())
                    except Exception:
                        pass
                # verifica integrita'
                import sqlite3
                con = sqlite3.connect(str(tmp))
                ok = con.execute("pragma quick_check").fetchone()[0] == "ok"
                con.close()
                if ok:
                    return bt.scan_emby_bios(str(tmp))
            except Exception:
                pass
            # fallback: backup consistente sul server
            try:
                import subprocess
                remote = f"orangepi@{self._remote or '100.101.106.87'}"
                dst = "/tmp/_emby_backup.db"
                subprocess.run(["ssh", "-o", "BatchMode=yes", remote,
                                "sqlite3 '%s' \".backup '%s'\"" % (path, dst)], timeout=60, check=True)
                subprocess.run(["scp", "-q", f"{remote}:{dst}", str(tmp)], timeout=120, check=True)
                items = bt.scan_emby_bios(str(tmp))
                for suf in ("", "-wal", "-shm"):
                    try:
                        Path(str(tmp) + suf).unlink()
                    except Exception:
                        pass
                return items
            except Exception as e:
                self.log(f"⚠️ backup remoto fallito: {e}")
        return []

    def _auto_scan(self):
        """Riscansiona periodicamente (se connesso e 'auto' attivo)."""
        try:
            if (self.auto_var.get() and self._sftp and self.path_var.get().strip()
                    and not self.worker and not getattr(self, "_scanning", False)):
                self.scan()
        except Exception:
            pass
        self.after(60000, self._auto_scan)

    def _fill(self, items):
        self._items = items
        self.tree.delete(*self.tree.get_children())
        self._row_meta = {}
        for it in items:
            lang = "IT ✅" if it["italian"] else "EN"
            txt = it["text"].replace("\n", " ")[:200]
            iid = self.tree.insert("", "end", values=(it["person"], lang, txt))
            self._row_meta[iid] = it
        en = sum(1 for i in items if not i["italian"])
        self.btn_start.config(state="normal" if items else "disabled")
        self.log(f"📂 {len(items)} biografie trovate ({en} in inglese)")

    # ------------------------------------------------------------ run
    def start(self):
        url = self.url_var.get().strip() if self.url_var else bt.LLAMA_URL_DEFAULT
        if not bt.check_llama(url):
            messagebox.showerror("Errore", "llama-server non raggiungibile.\nAvvia: llm")
            return
        if not self._items:
            messagebox.showinfo("Info", "Scansiona prima una sorgente.")
            return
        sel = self.tree.selection()
        if sel:
            todo = [self._row_meta[i] for i in sel if i in self._row_meta]
        else:
            todo = [it for it in self._items if not it["italian"]]
        if not todo:
            messagebox.showinfo("Info", "Nessuna biografia in inglese da tradurre.")
            return
        self.stop_event.clear()
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.worker = threading.Thread(target=self._run, args=(todo, url), daemon=True)
        self.worker.start()

    def _run(self, items, url):
        total = len(items)
        self._queue.put(("progress", (0, total)))
        mode = self.source_var.get()
        path = self.path_var.get().strip()

        def save_cb(allitems):
            if self._sftp:
                bt.save_nfo_items_sftp(self._sftp, allitems)
            elif mode == "emby":
                bt.save_emby_items(allitems, path)
            else:
                bt.save_nfo_items(allitems)

        try:
            bt.translate_bio_items(list(items), url,
                                   log=lambda m: self._queue.put(("log", ("trad", m))),
                                   stop_event=self.stop_event,
                                   save_cb=save_cb,
                                   progress_cb=lambda d, t: self._queue.put(("progress", (d, t))),
                                   workers=4)
        except Exception as e:
            self._queue.put(("log", ("trad", f"❌ errore: {e}")))
        self._queue.put(("progress", (total, total)))
        self._queue.put(("done", None))

    def download_bios(self):
        """Fa scaricare a Emby le biografie mancanti (refresh delle persone)."""
        if not self._sftp:
            messagebox.showinfo("Prima connetti", "Premi 🔌 Connetti per collegarti all'Orange.")
            return
        token = self._emby_token()
        if not token:
            messagebox.showerror("Errore", "Token Emby non trovato (serve un login attivo).")
            return
        if not messagebox.askyesno(
                "Scarica biografie",
                "Emby fara' il refresh di TUTTE le persone senza biografia (~7000).\n"
                "Puo' richiedere molti minuti. Procedere?"):
            return
        self.stop_event.clear()
        self.btn_dl.config(state="disabled")
        threading.Thread(target=self._download_bios_bg, args=(token,), daemon=True).start()

    def _emby_token(self):
        try:
            self.log("🔑 cerco token Emby attivo…")
            with self._sftp.sftp.open("/media/devmon/EXTERNAL_USB/emby/data/authentication.db", "rb") as f:
                data = f.read()
            for suf in ("-wal", "-shm"):
                try:
                    with self._sftp.sftp.open("/media/devmon/EXTERNAL_USB/emby/data/authentication.db" + suf, "rb") as f:
                        extra = f.read()
                    open("/tmp/_auth.db" + suf, "wb").write(extra)
                except Exception:
                    pass
            import sqlite3, tempfile, os
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
            tmp.write(data); tmp.close()
            for suf in ("-wal", "-shm"):
                src = Path("/tmp/_auth.db" + suf)
                if src.exists():
                    Path(tmp.name + suf).write_bytes(src.read_bytes())
                    try:
                        src.unlink()
                    except Exception:
                        pass
            con = sqlite3.connect(tmp.name)
            row = con.execute("select AccessToken from Tokens_2 where IsActive=1 order by DateLastActivityInt desc limit 1").fetchone()
            con.close()
            try:
                os.unlink(tmp.name)
            except Exception:
                pass
            return row[0] if row else None
        except Exception as e:
            self.log(f"⚠️ token: {e}")
            return None

    def _download_bios_bg(self, token):
        try:
            import tempfile, os
            with self._sftp.sftp.open("/media/devmon/EXTERNAL_USB/emby/data/library.db", "rb") as f:
                data = f.read()
            tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
            tmp.write(data); tmp.close()
            n = bt.refresh_persons_emby(tmp.name, self._remote, token,
                                        log=lambda m: self._queue.put(("log", ("scan", m))),
                                        stop_event=self.stop_event)
            try:
                os.unlink(tmp.name)
            except Exception:
                pass
            self._queue.put(("log", ("scan", f"✅ refresh inviati: {n}. Riscansiono…")))
        except Exception as e:
            self._queue.put(("log", ("scan", f"❌ {e}")))
        self.after(0, lambda: self.btn_dl.config(state="normal"))
        self.after(0, self.scan)

    def stop(self):
        self.stop_event.set()
        self.log("⏹ richiesta stop…")

    def destroy(self):
        try:
            self.stop_event.set()
            if getattr(self, "_sftp", None):
                self._sftp.close()
                self._sftp = None
        except Exception:
            pass
        super().destroy()
