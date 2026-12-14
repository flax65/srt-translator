#!/usr/bin/env python3
"""
SRT Translator GUI — tool universale per sottotitoli
- Seleziona cartella con video
- Rileva sottotitoli inglesi esistenti o li estrae dai video (ffmpeg)
- Traduce in italiano con llama-server locale
- Salva con convenzione Emby/Jellyfin: <base_video>.it.srt
"""

import os
import re
import sys
import json
import time
import queue
import shutil
import threading
import subprocess
import posixpath
import urllib.request
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext

# === CONFIG ===
CONFIG_PATH = Path.home() / ".config" / "srt_translator_gui.json"
LLAMA_URL_DEFAULT = "http://127.0.0.1:8080"
VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm"}
SRT_EXT = ".srt"
SAVE_EVERY = 25

SYSTEM_PROMPT = (
    "Sei un traduttore professionista EN->IT per sottotitoli. "
    "Traduci solo il testo ricevuto, senza aggiungere commenti, spiegazioni o virgolette. "
    "Mantieni il ritmo e lo stile originale, adatta le espressioni idiomatiche all'italiano. "
    "Se il testo contiene nomi propri o sigle, lasciali invariati. "
    "Se il testo è già in italiano, restituiscilo identico."
)

FONT_TAG_RE = re.compile(r'</?font[^>]*>', re.IGNORECASE)
LANG_SUB_RE = re.compile(r'\.(eng|en|english)(\.|$)', re.IGNORECASE)
EPISODE_RE = re.compile(r'[Ss](\d{1,2})[Ee](\d{1,2})')


# ========================= HELPERS =========================

def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg):
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


def extract_tags(text):
    """Estrae tag HTML/ASS ai bordi. Ritorna (prefix, core, suffix)."""
    i, n = 0, len(text)
    while i < n:
        m = re.match(r'\s*(<[^>]+>|\{[^}]+\})', text[i:])
        if not m:
            break
        i += m.end()
    prefix, core = text[:i], text[i:]
    j = len(core)
    while j > 0:
        m = re.search(r'(<[^>]+>|\{[^}]+\})\s*$', core[:j])
        if not m:
            break
        j = m.start()
    return prefix, core[:j], core[j:]


def parse_srt(content):
    blocks = re.split(r'\n\n', content.strip())
    subs = []
    for block in blocks:
        lines = block.strip().split('\n')
        if len(lines) < 3:
            continue
        try:
            idx = lines[0].strip()
            m = re.search(r'(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})', lines[1])
            if not m:
                continue
            subs.append({
                "index": idx,
                "start": m.group(1),
                "end": m.group(2),
                "text": '\n'.join(lines[2:]),
            })
        except (IndexError, ValueError):
            continue
    return subs


def save_srt(subs, path, strip_font=True):
    with open(path, "w", encoding="utf-8") as f:
        for i, s in enumerate(subs):
            if i > 0:
                f.write('\n\n')
            text = FONT_TAG_RE.sub('', s['text']) if strip_font else s['text']
            f.write(f"{s['index']}\n{s['start']} --> {s['end']}\n{text}\n")


# ========================= CORE LOGIC =========================

def check_llama(url):
    try:
        with urllib.request.urlopen(f"{url}/v1/models", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def translate_text(text, url, max_retries=3):
    prefix, core, suffix = extract_tags(text)
    if not core.strip():
        return text
    payload = {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Traduci in italiano:\n{core}"},
        ],
        "temperature": 0.2,
        "top_p": 0.9,
        "max_tokens": 512,
        "stream": False,
    }
    for attempt in range(1, max_retries + 1):
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{url}/v1/chat/completions", data=data,
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=180) as r:
                res = json.loads(r.read().decode("utf-8"))
            if res.get("choices"):
                t = res["choices"][0]["message"]["content"].strip()
                t = re.sub(r'^["\']|["\']$', "", t).strip()
                return f"{prefix}{t}{suffix}"
            return text
        except Exception:
            if attempt < max_retries:
                time.sleep(2)
    return text


def video_exts_ok(p):
    return p.suffix.lower() in VIDEO_EXTS


def list_mount_roots():
    """Ritorna lista di (label, path) per Home + dischi esterni montati.
    Mostra solo mount utente rilevanti: /mnt/*, /media/*, /run/media/*.
    Esclude snap, boot, root, loop."""
    roots = [("🏠 Home", Path.home())]
    seen = {str(Path.home())}

    candidates = []
    # mount reali da lsblk
    try:
        out = subprocess.run(["lsblk", "-rno", "MOUNTPOINT"],
                             capture_output=True, text=True, timeout=5).stdout
        candidates += [l.strip() for l in out.splitlines() if l.strip()]
    except Exception:
        pass
    # esplode /mnt, /media, /run/media
    for base in ("/mnt", "/media", "/run/media"):
        bp = Path(base)
        if not bp.exists():
            continue
        for child in bp.iterdir():
            if child.is_dir():
                candidates.append(str(child))

    BLOCK = ("/snap", "/boot", "/proc", "/sys", "/dev", "/run/user", "/var",
             "/mnt/boot", "/media/root", "/media/cdrom")
    for c in candidates:
        c = c.strip()
        if not c or c == "/" or c in seen:
            continue
        if any(c.startswith(b) for b in BLOCK):
            continue
        if c.startswith("/mnt") is False and c.startswith("/media") is False and c.startswith("/run/media") is False:
            if c != str(Path.home()):
                continue
        p = Path(c)
        if not p.exists() or not p.is_dir():
            continue
        if c == str(Path.home()):
            continue
        seen.add(c)
        # nome leggibile: se è dentro /mnt o /media usa solo l'ultima parte se è UUID-ish
        parts = p.parts
        if len(parts) >= 3 and parts[1] in ("mnt",) and ("wwn-" in parts[2] or parts[2].startswith("wwn")):
            continue  # salta mount per UUID/wwn
        roots.append((f"💾 {c}", p))
    return roots


def find_videos(folder):
    vids = []
    for root, _, files in os.walk(folder):
        for f in files:
            p = Path(root) / f
            if p.suffix.lower() in VIDEO_EXTS:
                vids.append(p)
    return sorted(vids)


def subtitle_lang_from_name(name):
    """Ritorna codice lingua dal nome file srt, o None."""
    low = name.lower()
    m = re.search(r'\.([a-z]{2,3})(?:\.srt)?$', low)
    if m and m.group(1) not in ('srt',):
        return m.group(1)
    return None


def find_existing_english_srt(video):
    """Cerca un .srt inglese accanto al video. Ritorna Path o None."""
    base = video.stem
    d = video.parent
    # 1) stesso nome base .eng.srt / .en.srt
    for cand in [
        d / f"{base}.eng.srt", d / f"{base}.en.srt",
        d / f"{base}.english.srt", d / f"{base}.srt",
    ]:
        if cand.exists():
            return cand
    # 2) file che contengono SxxExx + .eng/.en
    m = EPISODE_RE.search(base)
    if m:
        se = m.group(0).lower()
        for p in d.glob("*.srt"):
            if se in p.name.lower() and re.search(r'\.(eng|en|english)\.', p.name.lower()):
                return p
    return None


def probe_subtitle_streams(video):
    """Ritorna lista di (index, lang) per stream sottotitolo embedded."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "s",
             "-show_entries", "stream=index:stream_tags=language",
             "-of", "json", str(video)],
            capture_output=True, text=True, timeout=30)
        data = json.loads(out.stdout or "{}")
        res = []
        for s in data.get("streams", []):
            lang = (s.get("tags", {}) or {}).get("language", "")
            res.append((s.get("index"), lang))
        return res
    except Exception:
        return []


def extract_embedded_srt(video):
    """Estrae il primo stream sottotitolo in <base>.eng.srt. Ritorna Path o None."""
    streams = probe_subtitle_streams(video)
    if not streams:
        return None
    # preferisci eng
    chosen = None
    for idx, lang in streams:
        if lang.lower().startswith("en"):
            chosen = idx
            break
    if chosen is None:
        chosen = streams[0][0]
    out = video.parent / f"{video.stem}.eng.srt"
    try:
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(video),
             "-map", f"0:{chosen}", str(out)],
            capture_output=True, text=True, timeout=300)
        if out.exists() and out.stat().st_size > 0:
            return out
    except Exception:
        pass
    return None


def output_it_path(video):
    return video.parent / f"{video.stem}.it.srt"


def process_episode(video, llama_url, log, stop_event, overwrite=False):
    """Pipeline: trova/estrai srt EN -> traduci -> salva .it.srt."""
    name = video.name
    final = output_it_path(video)

    if final.exists() and not overwrite:
        log(f"⏩ {name}: già tradotto → {final.name}")
        return "skip"
    if final.exists() and overwrite:
        log(f"♻️ {name}: sovrascrivo {final.name}")

    log(f"\n▶ {name}")
    en = find_existing_english_srt(video)
    if en:
        log(f"   📄 srt EN trovato: {en.name}")
    else:
        log("   🔍 nessun srt EN, provo estrazione embedded...")
        en = extract_embedded_srt(video)
        if not en:
            log(f"   ❌ nessun sottotitolo disponibile per {name}")
            return "error"
        log(f"   📥 estratto: {en.name}")

    try:
        subs = parse_srt(en.read_text(encoding="utf-8", errors="replace"))
    except Exception as e:
        log(f"   ❌ errore lettura: {e}")
        return "error"
    total = len(subs)
    if total == 0:
        log("   ⚠️ srt vuoto")
        return "error"

    part = final.with_suffix(".part")
    done = 0
    if part.exists():
        try:
            done_subs = parse_srt(part.read_text(encoding="utf-8", errors="replace"))
            done = len(done_subs)
            if 0 < done <= total:
                for k in range(done):
                    subs[k]["text"] = done_subs[k]["text"]
                log(f"   🔁 riprendo da {done}/{total}")
            else:
                done = 0
        except Exception:
            done = 0

    t0 = time.time()
    translated = 0
    for i, s in enumerate(subs, 1):
        if stop_event.is_set():
            save_srt(subs[:i-1], part)
            log(f"   ⏸ interrotto (salvato {i-1}/{total} in .part)")
            return "stopped"
        if i <= done:
            continue
        s["text"] = translate_text(s["text"], llama_url)
        translated += 1
        if translated % SAVE_EVERY == 0:
            save_srt(subs[:i], part)
        if i % 10 == 0 or i == total:
            pct = i * 100 // total
            log(f"   [{i}/{total}] {pct}%")

    save_srt(subs, final)
    try:
        part.unlink()
    except FileNotFoundError:
        pass
    el = time.time() - t0
    rate = translated / el if el else 0
    log(f"   ✅ completato {translated} righe in {el:.0f}s ({rate:.1f}/s) → {final.name}")
    return "ok"


# ========================= GUI =========================

class FolderBrowser(tk.Toplevel):
    """Finestra di selezione cartella: Home + dischi esterni, navigabile."""

    def __init__(self, parent, current, on_choose):
        super().__init__(parent)
        self.title("Seleziona cartella video")
        self.geometry("640x520")
        self.transient(parent)
        self.grab_set()
        self.on_choose = on_choose
        self.cur = Path(current) if current and Path(current).exists() else Path.home()

        # barra radici
        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        for label, path in list_mount_roots():
            ttk.Button(top, text=label,
                       command=lambda p=path: self._go(p)).pack(side="left", padx=2)

        # percorso corrente
        self.path_lbl = ttk.Label(self, text="", padding=(8, 2), font=("monospace", 9))
        self.path_lbl.pack(fill="x")

        # lista cartelle
        mid = ttk.Frame(self, padding=6)
        mid.pack(fill="both", expand=True)
        self.lb = tk.Listbox(mid, font=("monospace", 10))
        self.lb.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.lb.yview)
        sb.pack(side="right", fill="y")
        self.lb.config(yscrollcommand=sb.set)
        self.lb.bind("<Double-Button-1>", lambda e: self._enter())

        # footer
        bot = ttk.Frame(self, padding=6)
        bot.pack(fill="x")
        ttk.Button(bot, text="⬆ Su", command=self._up).pack(side="left")
        ttk.Button(bot, text="Annulla", command=self.destroy).pack(side="right", padx=4)
        ttk.Button(bot, text="✓ Seleziona questa cartella", command=self._choose).pack(side="right")

        self._refresh()

    def _go(self, path):
        self.cur = Path(path)
        self._refresh()

    def _up(self):
        parent = self.cur.parent
        if parent != self.cur and str(parent) != str(self.cur):
            self.cur = parent
            self._refresh()

    def _enter(self):
        sel = self.lb.curselection()
        if not sel:
            return
        name = self.lb.get(sel[0])
        target = self.cur / name
        if target.is_dir():
            self.cur = target
            self._refresh()

    def _refresh(self):
        self.path_lbl.config(text=str(self.cur))
        self.lb.delete(0, "end")
        try:
            dirs = sorted([p for p in self.cur.iterdir() if p.is_dir() and not p.name.startswith(".")],
                          key=lambda p: p.name.lower())
            for d in dirs:
                vids = sum(1 for f in d.iterdir() if f.is_file() and video_exts_ok(f)) if os.access(d, os.R_OK) else 0
                tag = f"  🎬 {vids}" if vids else ""
                self.lb.insert("end", f"▸ {d.name}{tag}")
            self._names = [d.name for d in dirs]
        except PermissionError:
            self._names = []
            self.lb.insert("end", "⛔ accesso negato")

    def _choose(self):
        self.on_choose(str(self.cur))
        self.destroy()


class App:
    def __init__(self, root):
        self.root = root
        root.title("SRT Translator — EN→IT (llama.cpp locale)")
        root.geometry("860x640")

        self.cfg = load_config()
        self.queue = queue.Queue()
        self.worker = None
        self.stop_event = threading.Event()
        self._sftp = None        # connessione SFTP attiva (se remoto)
        self._remote_host = None

        # --- notebook: Sottotitoli | Biografie attori ---
        self.notebook = ttk.Notebook(root)
        self.notebook.pack(fill="both", expand=True)
        self.tab_subs = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_subs, text="Sottotitoli")
        try:
            self.tab_bios = ttk.Frame(self.notebook)
            self.notebook.add(self.tab_bios, text="Biografie attori")
            from biografie_tab import BiografiePanel
            self.bio_panel = BiografiePanel(self.tab_bios)
            self.bio_panel.pack(fill="both", expand=True)
        except Exception as _e:
            self.bio_panel = None
            print("BiografiePanel non disponibile:", _e)
        _host = self.tab_subs

        # --- connessione remota (Orange Pi) ---
        frm0 = ttk.Frame(_host, padding=(8, 8, 8, 2))
        frm0.pack(fill="x")
        ttk.Label(frm0, text="Orange Pi:").pack(side="left")
        self.ssh_host = tk.StringVar(value=self.cfg.get("ssh_host", "100.101.106.87"))
        ttk.Entry(frm0, textvariable=self.ssh_host, width=18).pack(side="left", padx=4)
        ttk.Label(frm0, text="utente").pack(side="left")
        self.ssh_user = tk.StringVar(value=self.cfg.get("ssh_user", "orangepi"))
        ttk.Entry(frm0, textvariable=self.ssh_user, width=10).pack(side="left", padx=4)
        ttk.Button(frm0, text="🔌 Connetti", command=self.connect_remote).pack(side="left", padx=6)
        self.remote_lbl = ttk.Label(frm0, text="● non connesso", foreground="#b00")
        self.remote_lbl.pack(side="left", padx=8)
        ttk.Button(frm0, text="🌐 Sfoglia SFTP…", command=self.browse_remote).pack(side="left", padx=4)

        # --- cartella ---
        frm = ttk.Frame(_host, padding=8)
        frm.pack(fill="x")
        ttk.Label(frm, text="Cartella video:").pack(side="left")
        self.folder_var = tk.StringVar(value=self.cfg.get("folder", ""))
        ttk.Entry(frm, textvariable=self.folder_var).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(frm, text="Sfoglia…", command=self.browse).pack(side="left")
        ttk.Button(frm, text="Scansiona", command=self.scan).pack(side="left", padx=4)
        ttk.Button(frm, text="⬆ Su", command=self.tree_up).pack(side="left")

        # --- server url ---
        frm2 = ttk.Frame(_host, padding=(8, 0))
        frm2.pack(fill="x")
        ttk.Label(frm2, text="llama-server URL:").pack(side="left")
        self.url_var = tk.StringVar(value=self.cfg.get("url", LLAMA_URL_DEFAULT))
        ttk.Entry(frm2, textvariable=self.url_var, width=30).pack(side="left", padx=6)
        self.status_lbl = ttk.Label(frm2, text="● verifica…")
        self.status_lbl.pack(side="left", padx=10)

        # --- lista episodi ---
        cols = ("video", "srt_en", "output")
        self.tree = ttk.Treeview(_host, columns=cols, show="headings", height=10,
                                 selectmode="extended")
        for c, w, t in zip(cols, (340, 220, 220), ("Video", "SRT inglese", "Output IT")):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, padx=8, pady=6)
        self.tree.bind("<Double-Button-1>", self.tree_double_click)
        hint = ttk.Label(_host, text="Selezione: Ctrl+clic = multipla · Shift+clic = intervallo · nessuna selezione = tutti",
                         foreground="#888", font=("sans", 8))
        hint.pack(anchor="w", padx=12)

        # --- pulsanti ---
        frm3 = ttk.Frame(_host, padding=8)
        frm3.pack(fill="x")
        self.btn_start = ttk.Button(frm3, text="▶ Avvia traduzione", command=self.start)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(frm3, text="■ Ferma", command=self.stop, state="disabled")
        self.btn_stop.pack(side="left", padx=6)
        self.progress = ttk.Progressbar(frm3, mode="determinate")
        self.progress.pack(side="left", fill="x", expand=True, padx=10)

        # --- log ---
        self.log_txt = scrolledtext.ScrolledText(_host, height=14, state="disabled",
                                                 font=("monospace", 9))
        self.log_txt.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        if self.bio_panel is not None:
            self.bio_panel.url_var = self.url_var
            self.bio_panel.folder_var = self.folder_var

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(200, self.poll_queue)
        # NON blocco la UI: scan e check server in thread separati
        self.root.after(100, lambda: threading.Thread(target=self.check_server, daemon=True).start())
        self.root.after(300, lambda: threading.Thread(target=self.scan_bg, daemon=True).start())

    # ------- utils -------
    def log(self, msg):
        self.queue.put(("log", msg))

    def set_progress(self, val, maximum=None):
        self.queue.put(("progress", (val, maximum)))

    def poll_queue(self):
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "log":
                    self.log_txt.config(state="normal")
                    self.log_txt.insert("end", payload + "\n")
                    self.log_txt.see("end")
                    self.log_txt.config(state="disabled")
                elif kind == "progress":
                    v, mx = payload
                    if mx:
                        self.progress.config(maximum=mx)
                    self.progress["value"] = v
                elif kind == "done":
                    self.btn_start.config(state="normal")
                    self.btn_stop.config(state="disabled")
                    self.progress["value"] = 0
                elif kind == "status":
                    self.status_lbl.config(text=payload)
        except queue.Empty:
            pass
        self.root.after(200, self.poll_queue)

    # ------- remoto (SFTP) -------
    def connect_remote(self):
        host = self.ssh_host.get().strip()
        user = self.ssh_user.get().strip() or "orangepi"
        if not host:
            messagebox.showerror("Errore", "Inserisci l'host")
            return
        self.log(f"🔌 connessione a {host}…")
        threading.Thread(target=self._connect_remote_bg, args=(host, user), daemon=True).start()

    def _connect_remote_bg(self, host, user):
        try:
            import biografie_translator as bt
            import json as _json
            pw = None
            try:
                pw = _json.loads((Path.home() / ".config" / "srt_translator_gui.json").read_text()).get("ssh_pass")
            except Exception:
                pass
            c = bt.SftpClient(host, user=user, password=pw)
            self._sftp = c
            self._remote_host = host
            self.cfg["ssh_host"] = host
            self.cfg["ssh_user"] = user
            save_config(self.cfg)
            self.root.after(0, lambda: self.remote_lbl.config(text="● connesso", foreground="#070"))
            self.log(f"✅ connesso a {host} come {user}")
            self.root.after(0, self.scan)
        except Exception as e:
            self._sftp = None
            self.root.after(300, lambda: self.remote_lbl.config(text="● non connesso", foreground="#b00"))
            self.log(f"❌ connessione fallita: {e}")

    def browse_remote(self):
        if not self._sftp:
            messagebox.showinfo("Prima connetti", "Premi 🔌 Connetti per collegarti all'Orange.")
            return
        from biografie_sftp_browser import SftpBrowser
        b = SftpBrowser(self.root, self._on_remote_dir, host=self._remote_host or self.ssh_host.get().strip(),
                        user=self.ssh_user.get().strip() or "orangepi")
        try:
            b.client = self._sftp
            b.cur = self._sftp.sftp.normalize(".")
            b.refresh()
        except Exception:
            pass

    def _on_remote_dir(self, path):
        self.folder_var.set(path)
        self.scan()

    def browse(self):
        """Browser cartella custom: mostra solo Home e dischi montati esterni."""
        FolderBrowser(self.root, self.folder_var.get(), self._on_folder_chosen)

    def _on_folder_chosen(self, path):
        self.folder_var.set(path)
        self.scan()

    def check_server(self):
        url = self.url_var.get().strip()
        ok = check_llama(url)
        color = "green" if ok else "red"
        text = "● llama-server OK" if ok else "● server non raggiungibile"
        self.root.after(0, lambda: self.status_lbl.config(text=text, foreground=color))

    def scan_bg(self):
        """Legge la cartella corrente. Mostra:
        - righe 📁 serie (sottocartelle)
        - righe 🎬 video presenti direttamente nella cartella
        """
        folder = Path(self.folder_var.get().strip())
        if not folder.exists():
            return
        rows = []
        try:
            entries = sorted(folder.iterdir(), key=lambda p: p.name.lower())
        except PermissionError:
            self.root.after(0, lambda: self._fill_tree(folder, []))
            return

        for p in entries:
            if p.is_dir() and not p.name.startswith("."):
                # conta video ricorsivi
                vids = sum(1 for _ in p.rglob("*") if _.is_file() and video_exts_ok(_))
                if vids:
                    rows.append({
                        "kind": "series",
                        "path": str(p),
                        "video": f"📁 {p.name}/",
                        "srt_en": f"{vids} video",
                        "output": "",
                    })

        # video direttamente in questa cartella
        direct_vids = [p for p in entries if p.is_file() and video_exts_ok(p)]
        for v in direct_vids:
            en = find_existing_english_srt(v)
            out = output_it_path(v)
            rows.append({
                "kind": "video",
                "path": str(v),
                "video": f"🎬 {v.name}",
                "srt_en": en.name if en else "— (da estrarre)",
                "output": out.name + (" ✅" if out.exists() else ""),
            })
        self.root.after(0, lambda: self._fill_tree(folder, rows))

    def _fill_tree(self, folder, rows, remote=False):
        self.tree.delete(*self.tree.get_children())
        self._row_meta = {}
        for r in rows:
            iid = self.tree.insert("", "end", values=(r["video"], r["srt_en"], r["output"]))
            self._row_meta[iid] = r
        n_series = sum(1 for r in rows if r["kind"] == "series")
        n_videos = sum(1 for r in rows if r["kind"] == "video")
        loc = "SFTP" if remote else "locale"
        self.log(f"📂 [{loc}] {folder} — {n_series} serie, {n_videos} video diretti")
        if remote or (hasattr(folder, "exists") and folder.exists()):
            self.cfg["folder"] = str(folder)
            self.cfg["url"] = self.url_var.get().strip()
            save_config(self.cfg)

    def tree_double_click(self, event):
        """Doppio clic su una serie → ci entra (aggiorna folder_var e riscansiona)."""
        sel = self.tree.focus()
        meta = getattr(self, "_row_meta", {}).get(sel)
        if meta and meta["kind"] == "series":
            self.folder_var.set(meta["path"])
            self.scan()

    def tree_up(self):
        p = self.folder_var.get().strip()
        if self._remote_path():
            parent = posixpath.dirname(p.rstrip("/")) or "/"
            self.folder_var.set(parent)
            self.scan()
            return
        cur = Path(p)
        parent = cur.parent
        if parent != cur:
            self.folder_var.set(str(parent))
            self.scan()

    def _is_remote(self):
        return bool(self._sftp) and self.folder_var.get().strip().startswith("/") is False or (
            bool(self._sftp) and self._remote_path())

    def _remote_path(self):
        """True se il percorso corrente va letto via SFTP."""
        p = self.folder_var.get().strip()
        if not self._sftp or not p:
            return False
        if p.startswith("/home/flavio") or p.startswith("/mnt/") or p.startswith("/media/"):
            # percorso locale del G10: esiste in locale? allora locale
            return not Path(p).exists()
        return True

    def scan(self):
        if self._remote_path():
            if getattr(self, "_scanning", False):
                return
            self._scanning = True
            threading.Thread(target=self.scan_remote_bg, daemon=True).start()
            return
        threading.Thread(target=self.scan_bg, daemon=True).start()

    def scan_remote_bg(self):
        import sottotitoli_remote as sr
        folder = self.folder_var.get().strip()
        client = self._sftp
        rows = []
        try:
            for p, name, n in sr.list_dirs_remote(client, folder):
                rows.append({"kind": "series", "path": p,
                             "video": f"📁 {name}/", "srt_en": f"{n} video", "output": ""})
            for v in sr.list_videos_remote(client, folder, recursive=False):
                en = sr.find_existing_english_srt_remote(client, v)
                out = sr.output_it_path_remote(v)
                rows.append({"kind": "video", "path": v,
                             "video": "🎬 " + posixpath.basename(v),
                             "srt_en": posixpath.basename(en) if en else "— (da estrarre)",
                             "output": posixpath.basename(out) + (" ✅" if sr.exists_remote(client, out) else "")})
        except Exception as e:
            self.log(f"❌ scansione remota fallita: {e}")
        self._scanning = False
        self.root.after(0, lambda: self._fill_tree(Path(folder), rows, remote=True))

    def start(self):
        if self._remote_path():
            self.start_remote()
            return
        folder = Path(self.folder_var.get().strip())
        if not folder.exists():
            messagebox.showerror("Errore", "Cartella non valida")
            return
        url = self.url_var.get().strip()
        if not check_llama(url):
            messagebox.showerror("Errore", "llama-server non raggiungibile.\nAvvia: llm")
            return
        cfg = load_config()
        cfg["folder"] = str(folder)
        cfg["url"] = url
        save_config(cfg)

        # rendo ricorsivo ma con conferma se trovo molti video (evita di tradurre tutto per sbaglio)
        vids = find_videos(folder)
        if not vids:
            messagebox.showinfo("Info", "Nessun video trovato in questa cartella (né nelle sottocartelle).")
            return

        # ---- selezione multipla dalla tabella ----
        selected = self.tree.selection()
        meta = getattr(self, "_row_meta", {})
        if selected:
            sel_videos = [Path(meta[i]["path"]) for i in selected
                          if i in meta and meta[i]["kind"] == "video"]
            sel_series = [Path(meta[i]["path"]) for i in selected
                          if i in meta and meta[i]["kind"] == "series"]
            if sel_videos or sel_series:
                vids_sel = list(sel_videos)
                for s in sel_series:
                    vids_sel += [v for v in find_videos(s)]
                # dedup mantenendo ordine
                seen = set()
                vids = [v for v in vids_sel if not (v in seen or seen.add(v))]
                self.log(f"🎯 Selezione manuale: {len(selected)} righe → {len(vids)} video")
            else:
                self.log("ℹ️ Nessuna selezione valida → uso tutti i video")
        else:
            # nessuna selezione: comportamento vecchio (tutti), con conferma ricorsiva
            sub_with_videos = [d for d in folder.iterdir() if d.is_dir() and any(video_exts_ok(f) for f in d.rglob("*") if f.is_file())]
            if sub_with_videos and not messagebox.askyesno(
                "Conferma",
                f"Nessuna riga selezionata.\n"
                f"In '{folder.name}' ci sono {len(sub_with_videos)} sottocartelle con video e {len(vids)} video totali.\n"
                f"Tradurre TUTTI ricorsivamente?\n\n"
                f"(Annulla → seleziona episodi con Ctrl/Shift clic nella tabella)"):
                return

        self.stop_event.clear()

        # ---- controllo file .it.srt già esistenti ----
        overwrite = False
        existing = [v for v in vids if output_it_path(v).exists()]
        if existing:
            preview = "\n".join(f"  • {output_it_path(v).name}" for v in existing[:15])
            more = f"\n  … e altri {len(existing)-15}" if len(existing) > 15 else ""
            if not messagebox.askyesno(
                "Sottotitoli IT già presenti",
                f"Trovati {len(existing)} sottotitoli italiani già esistenti:\n\n"
                f"{preview}{more}\n\n"
                f"Vuoi SOVRASCRIVERLI?\n\n"
                f"(Sì = ritraduce tutto, No = li salta)"):
                # li escludo dalla coda
                vids = [v for v in vids if not output_it_path(v).exists()]
                self.log(f"↩️ {len(existing)} episodi con .it.srt saranno saltati")
                if not vids:
                    messagebox.showinfo("Info", "Nessun video da tradurre: tutti hanno già il .it.srt")
                    return
            else:
                overwrite = True
                self.log(f"♻️ Sovrascrittura attiva per {len(existing)} file già tradotti")

        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.worker = threading.Thread(target=self.run_batch, args=(vids, url, overwrite), daemon=True)
        self.worker.start()

    def start_remote(self):
        """Traduzione sottotitoli su cartella remota (SFTP)."""
        import sottotitoli_remote as sr
        folder = self.folder_var.get().strip()
        url = self.url_var.get().strip()
        if not check_llama(url):
            messagebox.showerror("Errore", "llama-server non raggiungibile.\nAvvia: llm")
            return
        client = self._sftp
        self.log(f"🔍 scansione remota {folder}…")
        try:
            vids_all = sr.list_videos_remote(client, folder, recursive=True)
        except Exception as e:
            messagebox.showerror("Errore", f"Scansione remota fallita: {e}")
            return
        if not vids_all:
            messagebox.showinfo("Info", "Nessun video trovato nella cartella remota.")
            return

        # selezione dalla tabella
        selected = self.tree.selection()
        meta = getattr(self, "_row_meta", {})
        if selected:
            vids = []
            for i in selected:
                m = meta.get(i)
                if not m:
                    continue
                if m["kind"] == "video":
                    vids.append(m["path"])
                else:
                    vids += sr.list_videos_remote(client, m["path"], recursive=True)
            seen = set()
            vids = [v for v in vids if not (v in seen or seen.add(v))]
            self.log(f"🎯 Selezione manuale: {len(selected)} righe → {len(vids)} video")
            if not vids:
                return
        else:
            if not messagebox.askyesno(
                    "Conferma",
                    f"Nessuna riga selezionata.\nNella cartella remota ci sono {len(vids_all)} video.\n"
                    f"Tradurre TUTTI ricorsivamente?\n\n(Annulla → seleziona con Ctrl/Shift clic)"):
                return
            vids = vids_all

        self.stop_event.clear()
        # .it.srt gia' presenti?
        overwrite = False
        existing = [v for v in vids if sr.exists_remote(client, sr.output_it_path_remote(v))]
        if existing:
            preview = "\n".join("  • " + posixpath.basename(sr.output_it_path_remote(v)) for v in existing[:15])
            more = f"\n  … e altri {len(existing)-15}" if len(existing) > 15 else ""
            if not messagebox.askyesno(
                    "Sottotitoli IT già presenti",
                    f"Trovati {len(existing)} sottotitoli italiani già esistenti:\n\n{preview}{more}\n\n"
                    f"Vuoi SOVRASCRIVERLI?\n\n(Sì = ritraduce tutto, No = li salta)"):
                vids = [v for v in vids if not sr.exists_remote(client, sr.output_it_path_remote(v))]
                self.log(f"↩️ {len(existing)} episodi con .it.srt saranno saltati")
                if not vids:
                    messagebox.showinfo("Info", "Nessun video da tradurre: tutti hanno già il .it.srt")
                    return
            else:
                overwrite = True

        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")
        self.worker = threading.Thread(target=self.run_batch_remote,
                                       args=(vids, url, overwrite), daemon=True)
        self.worker.start()

    def run_batch_remote(self, vids, url, overwrite=False):
        import sottotitoli_remote as sr
        client = self._sftp
        total = len(vids)
        ok = err = skip = 0
        for i, v in enumerate(vids, 1):
            if self.stop_event.is_set():
                self.log("⏸ Batch fermato dall'utente")
                break
            self.set_progress(i - 1, total)
            res = sr.translate_episode_remote(client, v, url, self.log, self.stop_event,
                                              parse_srt, save_srt, translate_text,
                                              overwrite=overwrite)
            if res == "ok":
                ok += 1
            elif res == "skip":
                skip += 1
            elif res == "error":
                err += 1
            self.set_progress(i, total)
        self.log(f"\n🏁 Fine: ok={ok}  saltati={skip}  errori={err}")
        self.queue.put(("done", None))

    def run_batch(self, vids, url, overwrite=False):
        total = len(vids)
        ok = err = skip = 0
        for i, v in enumerate(vids, 1):
            if self.stop_event.is_set():
                self.log("⏸ Batch fermato dall'utente")
                break
            self.set_progress(i - 1, total)
            _vn = posixpath.basename(v) if isinstance(v, str) else v.name
            self.log(f"\n{'='*50}\n[{i}/{total}] {_vn}\n{'='*50}")
            res = process_episode(v, url, self.log, self.stop_event, overwrite)
            if res == "ok":
                ok += 1
            elif res == "skip":
                skip += 1
            elif res == "error":
                err += 1
            self.set_progress(i, total)
        self.log(f"\n🏁 Fine: ok={ok}  saltati={skip}  errori={err}")
        self.queue.put(("done", None))

    def stop(self):
        self.stop_event.set()
        self.log("⏹ richiesta stop… (attendo fine riga corrente)")

    def on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("Uscita", "Traduzione in corso. Uscire comunque?"):
                return
            self.stop_event.set()
        # chiudi in modo pulito il pannello biografie (ferma thread + chiude SFTP)
        try:
            if getattr(self, "bio_panel", None) is not None:
                self.bio_panel.destroy()
        except Exception:
            pass
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
