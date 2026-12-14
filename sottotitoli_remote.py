#!/usr/bin/env python3
"""Helper SFTP per la tab Sottotitoli (stessa connessione di biografie_tab)."""

import posixpath
import re
from pathlib import Path

import biografie_translator as bt

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".webm", ".mpg", ".mpeg", ".ts", ".m2ts"}
EPISODE_RE = re.compile(r"[Ss](\d{1,2})[Ee](\d{1,2})")


def listdir(client, path):
    import stat as _stat
    try:
        return client.sftp.listdir_attr(path)
    except Exception:
        return []


def is_video(name):
    return name.lower().rsplit(".", 1)[-1:] and ("." + name.lower().rsplit(".", 1)[-1]) in VIDEO_EXTS


def list_videos_remote(client, folder, recursive=True):
    """Video presenti (direttamente o ricorsivamente) sul disco remoto."""
    out = []
    stack = [folder.rstrip("/") or "/"]
    while stack:
        cur = stack.pop()
        for e in listdir(client, cur):
            if e.filename in (".", ".."):
                continue
            p = posixpath.join(cur, e.filename)
            import stat as _stat
            if e.st_mode is not None and _stat.S_ISDIR(e.st_mode):
                if recursive and not e.filename.startswith("."):
                    stack.append(p)
            elif is_video(e.filename):
                out.append(p)
    return sorted(out)


def list_dirs_remote(client, folder):
    """Sottocartelle che contengono video, per la tabella (come le 'serie')."""
    import stat as _stat
    res = []
    for e in listdir(client, folder):
        p = posixpath.join(folder.rstrip("/") or "/", e.filename)
        if e.st_mode is not None and _stat.S_ISDIR(e.st_mode) and not e.filename.startswith("."):
            vids = list_videos_remote(client, p, recursive=True)
            if vids:
                res.append((p, e.filename, len(vids)))
    return res


def find_existing_english_srt_remote(client, video):
    """Cerca un .srt inglese accanto a un video remoto."""
    d = posixpath.dirname(video)
    base = posixpath.splitext(posixpath.basename(video))[0]
    names = {e.filename for e in listdir(client, d)}
    for cand in (f"{base}.eng.srt", f"{base}.en.srt", f"{base}.english.srt", f"{base}.srt"):
        if cand in names:
            return posixpath.join(d, cand)
    return None


def output_it_path_remote(video):
    d = posixpath.dirname(video)
    base = posixpath.splitext(posixpath.basename(video))[0]
    return posixpath.join(d, base + ".it.srt")


def read_text_remote(client, path):
    with client.sftp.open(path, "r") as f:
        return f.read().decode("utf-8", errors="replace")


def write_text_remote(client, path, text):
    with client.sftp.open(path, "w") as f:
        f.write(text.encode("utf-8"))


def exists_remote(client, path):
    import stat as _stat
    try:
        return _stat.S_ISREG(client.stat(path).st_mode)
    except Exception:
        return False


def translate_episode_remote(client, video, llama_url, log, stop_event,
                             parse_srt, save_srt, translate_text, overwrite=False):
    """Equivalente di process_episode ma su file remoti via SFTP."""
    final = output_it_path_remote(video)
    name = posixpath.basename(video)

    if exists_remote(client, final) and not overwrite:
        log(f"⏩ {name}: già tradotto → {posixpath.basename(final)}")
        return "skip"

    log(f"\n▶ {name}")
    en = find_existing_english_srt_remote(client, video)
    if not en:
        log("   🔍 nessun srt EN trovato")
        return "error"
    log(f"   📄 srt EN trovato: {posixpath.basename(en)}")

    try:
        subs = parse_srt(read_text_remote(client, en))
    except Exception as e:
        log(f"   ❌ errore lettura: {e}")
        return "error"
    total = len(subs)
    if total == 0:
        log("   ⚠️ srt vuoto")
        return "error"

    part = final + ".part"
    done = 0
    if exists_remote(client, part):
        try:
            done_subs = parse_srt(read_text_remote(client, part))
            done = len(done_subs)
            if 0 < done <= total:
                for k in range(done):
                    subs[k]["text"] = done_subs[k]["text"]
                log(f"   🔁 riprendo da {done}/{total}")
            else:
                done = 0
        except Exception:
            done = 0

    t0 = __import__("time").time()
    translated = 0
    import tempfile, os
    for i, s in enumerate(subs, 1):
        if stop_event.is_set():
            # salva il parziale remoto
            with tempfile.NamedTemporaryFile(delete=False, suffix=".srt", mode="w", encoding="utf-8") as tf:
                save_srt(subs[:i-1], tf.name)
            write_text_remote(client, part, Path(tf.name).read_text(encoding="utf-8"))
            os.unlink(tf.name)
            log(f"   ⏸ interrotto (salvato {i-1}/{total} in .part)")
            return "stopped"
        if i <= done:
            continue
        s["text"] = translate_text(s["text"], llama_url)
        translated += 1
        if i % 10 == 0 or i == total:
            pct = i * 100 // total
            log(f"   [{i}/{total}] {pct}%")

    with tempfile.NamedTemporaryFile(delete=False, suffix=".srt", mode="w", encoding="utf-8") as tf:
        save_srt(subs, tf.name)
    write_text_remote(client, final, Path(tf.name).read_text(encoding="utf-8"))
    os.unlink(tf.name)
    el = __import__("time").time() - t0
    log(f"   ✅ completato {translated} righe in {el:.0f}s → {posixpath.basename(final)}")
    return "ok"
