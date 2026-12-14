#!/usr/bin/env python3
"""
Biografie attori — traduzione EN->IT (stessa logica di srt_translator_gui.py)

Funge da libreria e da modulo GUI (tab "Biografie attori" dentro srt_translator_gui).
- Si sceglie una cartella: vengono listate le persone trovate nei file .nfo
  (tag <biography> / <outline> / <plot>), oppure gli attori nel DB Emby se la
  cartella e' un Emby /config (o via percorso DB esplicito).
- Le biografie gia' in italiano vengono saltate.
- Traduzione con llama-server locale (stessa API di translate_text).
"""

import os
import re
import json
import time
import queue
import threading
import urllib.request
from pathlib import Path

LLAMA_URL_DEFAULT = "http://127.0.0.1:8080"
SAVE_EVERY = 10

NFO_BIO_TAGS = ("biography", "outline", "plot")
NFO_PLOT_TAGS = ("plot", "outline")

BIO_SYSTEM_PROMPT = (
    "Sei un traduttore professionista EN->IT di biografie di attori/registi. "
    "Traduci il testo ricevuto in italiano, mantenendo nomi propri, titoli di film "
    "e sigle invariati. Non aggiungere commenti o virgolette. "
    "Se il testo e' gia' in italiano, restituiscilo identico."
)


# ---------------------------------------------------------------- utilities

def is_italian(text):
    """Euristico: ritorna True se il testo sembra gia' italiano."""
    if not text:
        return False
    low = " " + text.lower() + " "
    it_words = (" che ", " non ", " per ", " con ", " una ", " sono ", " negli ",
                " nella ", " dei ", " delle ", " gli ", " della ", " questo ",
                " come ", " anche ", " dopo ", " suo ", " sua ", " era ",
                " ha ", " stato ", " sono ", " ma ", " piu ", " più ")
    en_words = (" the ", " and ", " was ", " with ", " for ", " from ", " that ",
                " is ", " his ", " her ", " are ", " has ", " been ", " born ",
                " an ", " of ", " in ", " who ", " which ", " he ", " she ")
    it = sum(low.count(w) for w in it_words)
    en = sum(low.count(w) for w in en_words)
    return it > en


def translate_text(text, url, system_prompt=None, max_retries=3, max_tokens=1024):
    """Traduce un testo via llama-server (OpenAI-compatible)."""
    prompt = system_prompt or BIO_SYSTEM_PROMPT
    if not (text or "").strip():
        return text
    payload = {
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Traduci in italiano:\n{text}"},
        ],
        "temperature": 0.2,
        "top_p": 0.9,
        "max_tokens": max_tokens,
        "stream": False,
    }
    last = text
    for attempt in range(1, max_retries + 1):
        try:
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                f"{url}/v1/chat/completions", data=data,
                headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=600) as r:
                res = json.loads(r.read().decode("utf-8"))
            if res.get("choices"):
                t = res["choices"][0]["message"]["content"].strip()
                t = re.sub(r'^["\']+|["\']+$', "", t).strip()
                return t or text
        except Exception as e:
            last = text
            if attempt < max_retries:
                time.sleep(2)
    return last


def check_llama(url):
    try:
        with urllib.request.urlopen(f"{url}/v1/models", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


# ---------------------------------------------------------------- NFO scan

RE_TAG = re.compile(r"<(?P<tag>biography|outline|plot)>(?P<val>.*?)</(?P=tag)>", re.I | re.S)


def _clean(val):
    val = re.sub(r"<[^>]+>", "", val or "")
    return val.strip()


def person_name_from_nfo(path):
    """Prova a capire il nome della persona dal .nfo (tag <title> o <name>)."""
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return path.stem
    for tag in ("title", "name"):
        m = re.search(rf"<{tag}>(.*?)</{tag}>", txt, re.I | re.S)
        if m:
            v = _clean(m.group(1))
            if v:
                return v
    return path.stem


def scan_nfo_bios(folder):
    """Trova .nfo con <biography> (o <plot>/<outline>) e ritorna lista dict:
    {'person': nome, 'file': path, 'tag': tag, 'text': testo, 'italian': bool}."""
    folder = Path(folder)
    items = []
    for root, _, files in os.walk(folder):
        for f in files:
            if not f.lower().endswith(".nfo"):
                continue
            p = Path(root) / f
            try:
                txt = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            found = None
            for m in RE_TAG.finditer(txt):
                found = m.group("val")
                break
            if not found:
                continue
            bio = _clean(found)
            if not bio:
                continue
            items.append({
                "person": person_name_from_nfo(p),
                "file": str(p),
                "tag": "biography",
                "text": bio,
                "italian": is_italian(bio),
            })
    return items


def scan_emby_bios(db_path):
    """Legge le biografie delle persone (Type=23) dal DB Emby (library.db)."""
    import sqlite3
    items = []
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "select Id, Name, Overview, PreferredMetadataLanguage "
            "from MediaItems where Type=23 and Overview is not null "
            "and trim(Overview) <> ''"
        ).fetchall()
        for pid, name, ov, lang in rows:
            items.append({
                "person": name,
                "file": f"emby:{pid}",
                "tag": "overview",
                "text": ov,
                "italian": is_italian(ov),
                "item_id": pid,
            })
    finally:
        con.close()
    return items


# ---------------------------------------------------------------- translate batch

def translate_bio_items(items, url, log, stop_event, overwrite=False,
                        save_cb=None, save_every=SAVE_EVERY, progress_cb=None,
                        workers=4):
    """Traduce una lista di items da scan_nfo_bios / scan_emby_bios.
    save_cb(items) viene chiamato periodicamente per salvataggio."""
    todo = [it for it in items if (not it["italian"]) or overwrite]
    skipped = len(items) - len(todo)
    if skipped:
        log(f"⏩ {skipped} biografie gia' in italiano (saltate)")
    total = len(todo)
    if total == 0:
        log("🏁 niente da tradurre")
        return {"ok": 0, "skip": skipped, "error": 0}

    import threading as _th
    done = 0
    ok = err = 0
    t0 = time.time()
    lock = _th.Lock()
    counter = {"i": 0}

    def worker_one(it):
        nonlocal done, ok, err
        if stop_event.is_set():
            return
        with lock:
            counter["i"] += 1
            idx = counter["i"]
        name = it["person"]
        log(f"[{idx}/{total}] {name} ...")
        new = translate_text(it["text"], url)
        good = bool(new and new.strip() and new.strip().lower() != it["text"].strip().lower())
        with lock:
            if good:
                it["text"] = new.strip()
                it["italian"] = True
                ok += 1
                log(f"   ✅ tradotta ({len(new)} caratteri)")
            else:
                err += 1
                log("   ❌ traduzione non valida")
            done += 1
            if progress_cb:
                try:
                    progress_cb(done, total)
                except Exception:
                    pass
            if save_cb and (done % save_every == 0):
                try:
                    save_cb(items)
                    log(f"   💾 salvataggio intermedio ({done}/{total})")
                except Exception as e:
                    log(f"   ⚠️ salvataggio fallito: {e}")

    # pool semplice: N thread che consumano la lista
    q = list(todo)
    nw = max(1, min(int(workers or 1), len(q)))
    buckets = [q[i::nw] for i in range(nw)]
    threads = [_th.Thread(target=lambda b=b: [worker_one(it) for it in b if not stop_event.is_set()], daemon=True)
               for b in buckets]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if save_cb:
        try:
            save_cb(items)
        except Exception:
            pass
    el = time.time() - t0
    log(f"🏁 Fine biografie: ok={ok} saltati={skipped} errori={err} in {el:.0f}s")
    return {"ok": ok, "skip": skipped, "error": err}


# ---------------------------------------------------------------- savers

RE_TAG_INLINE = re.compile(r"(<(?P<tag>biography|outline|plot)>)(.*?)(</(?P=tag)>)", re.I | re.S)


def save_nfo_items(items):
    """Riscrive il testo tradotto nel rispettivo .nfo (prima occorrenza del tag)."""
    by_file = {}
    for it in items:
        by_file.setdefault(it["file"], []).append(it)
    for f, group in by_file.items():
        p = Path(f)
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for it in group:
            if not it.get("italian"):
                continue
            def repl(m):
                if _clean(m.group(3)) == it["text"] or True:
                    return f"{m.group(1)}{it['text']}{m.group(4)}"
                return m.group(0)
            txt = RE_TAG_INLINE.sub(repl, txt, count=1)
        tmp = p.with_suffix(p.suffix + ".tmp")
        try:
            tmp.write_text(txt, encoding="utf-8")
            tmp.replace(p)
        except Exception:
            pass


def save_emby_items(items, db_path):
    """Scrive Overview nel DB Emby (backup fatto a parte)."""
    import sqlite3
    con = sqlite3.connect(db_path)
    try:
        for it in items:
            if not it.get("italian") or "item_id" not in it:
                continue
            con.execute("update MediaItems set Overview=? where Id=?",
                        (it["text"], it["item_id"]))
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------- CLI (test)

def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="Traduci biografie attori EN->IT")
    ap.add_argument("folder", help="cartella con .nfo (o file library.db Emby)")
    ap.add_argument("--url", default=LLAMA_URL_DEFAULT)
    ap.add_argument("--emby", action="store_true", help="cartella = library.db Emby")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    log = lambda m: print(m, flush=True)
    if args.emby:
        items = scan_emby_bios(args.folder)
    else:
        items = scan_nfo_bios(args.folder)
    log(f"trovate {len(items)} biografie, "
        f"{sum(1 for i in items if i['italian'])} gia' in italiano")
    if args.dry_run:
        for i in items[:20]:
            log(f"  {i['person']} [{i['italian']}] {i['text'][:60]}")
        return
    if not check_llama(args.url):
        log("llama-server non raggiungibile")
        return
    cb = None
    if args.emby:
        cb = lambda its: save_emby_items(its, args.folder)
    else:
        cb = save_nfo_items
    translate_bio_items(items, args.url, log, threading.Event(), save_cb=cb)


if __name__ == "__main__":
    _cli()


# ---------------------------------------------------------------- SFTP remoto

def _ssh_pw_from_config():
    """Legge (host, user, password) eventualmente salvati in ~/.config/srt_translator_gui.json
    (chiavi: ssh_host, ssh_user, ssh_pass)."""
    try:
        import json as _json
        cfg = _json.loads((Path.home() / ".config" / "srt_translator_gui.json").read_text())
        return cfg.get("ssh_host"), cfg.get("ssh_user"), cfg.get("ssh_pass")
    except Exception:
        return None, None, None


class SftpClient:
    """Client SFTP minimale (paramiko) per leggere/scansionare file su un host remoto."""

    def __init__(self, host, user="orangepi", port=22, password=None, keyfile=None, timeout=15):
        import paramiko
        self.host = host
        self.user = user
        self.port = port
        self._cli = paramiko.SSHClient()
        self._cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        kwargs = dict(username=user, port=port, timeout=timeout, look_for_keys=True)
        if password:
            kwargs["password"] = password
        if keyfile:
            kwargs["key_filename"] = keyfile
        self._cli.connect(host, **kwargs)
        self.sftp = self._cli.open_sftp()

    def listdir(self, path):
        return self.sftp.listdir_attr(path)

    def read_text(self, path):
        with self.sftp.open(path, "r") as f:
            return f.read().decode("utf-8", errors="replace")

    def stat(self, path):
        return self.sftp.stat(path)

    def write_text(self, path, text):
        with self.sftp.open(path, "w") as f:
            f.write(text.encode("utf-8"))

    def close(self):
        try:
            self.sftp.close()
        except Exception:
            pass
        try:
            self._cli.close()
        except Exception:
            pass


def scan_nfo_bios_sftp(client, folder):
    """Come scan_nfo_bios ma su host remoto via SFTP."""
    folder = folder.rstrip("/") or "/"
    items = []
    stack = [folder]
    while stack:
        cur = stack.pop()
        try:
            entries = client.listdir(cur)
        except Exception:
            continue
        for e in entries:
            name = e.filename
            if name in (".", ".."):
                continue
            p = f"{cur}/{name}"
            try:
                isdir = (e.st_mode is not None and (e.st_mode & 0o040000) == 0o040000) or e.st_mode is None and e.filename and False
            except Exception:
                isdir = False
            # paramiko S_ISDIR
            import stat as _stat
            isdir = _stat.S_ISDIR(e.st_mode) if e.st_mode is not None else False
            if isdir:
                if not name.startswith("."):
                    stack.append(p)
                continue
            if not name.lower().endswith(".nfo"):
                continue
            try:
                txt = client.read_text(p)
            except Exception:
                continue
            found = None
            for m in RE_TAG.finditer(txt):
                found = m.group("val")
                break
            if not found:
                continue
            bio = _clean(found)
            if not bio:
                continue
            items.append({
                "person": person_name_from_nfo_text(txt, name),
                "file": p,
                "tag": "biography",
                "text": bio,
                "italian": is_italian(bio),
            })
    return items


def person_name_from_nfo_text(txt, stem):
    for tag in ("title", "name"):
        m = re.search(rf"<{tag}>(.*?)</{tag}>", txt, re.I | re.S)
        if m:
            v = _clean(m.group(1))
            if v:
                return v
    return stem


def save_nfo_items_sftp(client, items):
    """Riscrive i tag nel .nfo remoto via SFTP."""
    by_file = {}
    for it in items:
        by_file.setdefault(it["file"], []).append(it)
    for f, group in by_file.items():
        try:
            txt = client.read_text(f)
        except Exception:
            continue
        for it in group:
            if not it.get("italian"):
                continue
            def repl(m):
                return f"{m.group(1)}{it['text']}{m.group(4)}"
            txt = RE_TAG_INLINE.sub(repl, txt, count=1)
        try:
            client.write_text(f, txt)
        except Exception:
            pass


# ---------------------------------------------------------------- Emby refresh bio

def emby_api(host_or_url, path, token, method="GET", timeout=30):
    """Chiama l'API Emby. host_or_url puo' essere un URL o solo host (8096 default)."""
    import urllib.request as _u
    base = host_or_url.rstrip("/")
    if not base.startswith("http"):
        base = "http://" + base
    if ":" not in base.split("//", 1)[1]:
        base += ":8096"
    url = f"{base}{path}"
    sep = "&" if "?" in url else "?"
    url += f"{sep}X-Emby-Token={token}"
    req = _u.Request(url, method=method)
    with _u.urlopen(req, timeout=timeout) as r:
        return r.status


def list_persons_without_bio(db_path):
    """Ritorna lista (Id, Name) delle persone (Type=23) senza Overview nel DB."""
    import sqlite3
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "select Id, Name from MediaItems where Type=23 "
            "and (Overview is null or trim(Overview) = '')"
        ).fetchall()
        return rows
    finally:
        con.close()


def refresh_persons_emby(db_path, api_host, token, log, stop_event, limit=None):
    """Fa refresh della persona su Emby: popola le biografie dal provider.
    Ritorna quanti refresh avviati."""
    todo = list_persons_without_bio(db_path)
    if limit:
        todo = todo[:limit]
    log(f"🔄 {len(todo)} persone senza biografia da refreshare via Emby")
    ok = 0
    for i, (pid, name) in enumerate(todo, 1):
        if stop_event.is_set():
            log("⏸ interrotto")
            break
        try:
            emby_api(api_host,
                     f"/emby/Items/{pid}/Refresh?MetadataRefreshMode=FullRefresh&ReplaceAllMetadata=true",
                     token, method="POST")
            ok += 1
        except Exception as e:
            log(f"   ⚠️ {name}: {e}")
        if i % 25 == 0:
            log(f"   [{i}/{len(todo)}] refresh inviati")
    log(f"🏁 refresh inviati: {ok}/{len(todo)}")
    return ok
