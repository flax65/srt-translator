#!/usr/bin/env python3
"""
Traduttore SRT italiano - usa llama-server locale (Qwen3.6-35B-A3B)
Legge file .srt da /mnt/disco/Telefilm/Counterpart/Stagione 2
e genera versioni in italiano con nome _IT.srt
"""

import os
import sys
import re
import json
import time
import urllib.request
from pathlib import Path

# === CONFIGURAZIONE ===
SRT_DIR = Path("/mnt/disco/Telefilm/Counterpart/Stagione 2")
LLAMA_SERVER_URL = "http://127.0.0.1:8080"

SYSTEM_PROMPT = (
    "Sei un traduttore professionista EN->IT per sottotitoli. "
    "Traduci solo il testo ricevuto, senza aggiungere commenti, spiegazioni o virgolette. "
    "Mantieni il ritmo e lo stile originale, adatta le espressioni idiomatiche all'italiano. "
    "Se il testo contiene nomi propri o sigle, lasciali invariati. "
    "Se il testo è già in italiano, restituiscilo identico."
)

# Tag HTML/ASS da preservare
FONT_TAG_RE = re.compile(r'(</?font[^>]*>|<i>|</i>|<b>|</b>|<u>|</u>|\{\\[^}]*\})')

def extract_tags(text):
    """Estrae i tag HTML/ASS che circondano il testo.
    Ritorna (prefix, core, suffix) dove core è la parte tradotta."""
    i = 0
    n = len(text)
    # prefisso: tag iniziali
    while i < n:
        m = re.match(r'\s*(<[^>]+>|\{[^}]+\})', text[i:])
        if not m:
            break
        i += m.end()
    prefix = text[:i]
    core = text[i:]

    # suffisso: tag finali nel core
    j = len(core)
    while j > 0:
        m = re.search(r'(<[^>]+>|\{[^}]+\})\s*$', core[:j])
        if not m:
            break
        j = m.start()
    suffix = core[j:]
    core = core[:j]

    return prefix, core, suffix


def translate_text(text, max_retries=3):
    """Traduci testo usando llama-server (/v1/chat/completions)."""
    prefix, core, suffix = extract_tags(text)

    if not core.strip():
        return text  # solo tag, niente da tradurre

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
                f"{LLAMA_SERVER_URL}/v1/chat/completions",
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=180) as response:
                result = json.loads(response.read().decode("utf-8"))

            if "choices" in result and len(result["choices"]) > 0:
                translated = result["choices"][0]["message"]["content"].strip()
                # rimuove eventuali virgolette di wrapping
                translated = re.sub(r'^["\']|["\']$', "", translated).strip()
                return f"{prefix}{translated}{suffix}"
            else:
                print(f"\n⚠️ Risposta inattesa: {str(result)[:200]}")
                return text

        except Exception as e:
            if attempt < max_retries:
                print(f"\n⚠️ Errore (tentativo {attempt}/{max_retries}): {e} — ripeto...")
                time.sleep(3)
            else:
                print(f"\n❌ ERRORE definitivo: {e}")
                return text

    return text


# === FUNZIONI SRT ===

def parse_srt(srt_content):
    """Parser file .srt → lista di sottotitoli."""
    subtitle_blocks = re.split(r'\n\n', srt_content.strip())
    subtitles = []
    for block in subtitle_blocks:
        lines = block.strip().split('\n')
        if len(lines) < 3:
            continue
        try:
            index = lines[0].strip()
            time_pattern = r'(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})'
            match = re.search(time_pattern, lines[1])
            if not match:
                continue
            subtitles.append({
                'index': index,
                'start': match.group(1),
                'end': match.group(2),
                'text': '\n'.join(lines[2:]),
            })
        except (IndexError, ValueError):
            continue
    return subtitles


FONT_TAG_CLEAN = re.compile(r'</?font[^>]*>', re.IGNORECASE)


def save_srt(subtitles, output_path, strip_font=True):
    """Salva sottotitoli in formato .srt (rimuove i tag <font> per compatibilità Emby)."""
    with open(output_path, 'w', encoding='utf-8') as f:
        for i, sub in enumerate(subtitles):
            if i > 0:
                f.write('\n\n')
            text = FONT_TAG_CLEAN.sub('', sub['text']) if strip_font else sub['text']
            f.write(f"{sub['index']}\n")
            f.write(f"{sub['start']} --> {sub['end']}\n")
            f.write(f"{text}\n")


EPISODE_RE = re.compile(r'[Ss](\d{1,2})[Ee](\d{1,2})')


def output_path_for(srt_path):
    """Deriva il nome file di output con convenzione Emby: '<VideoBase>.it.srt'.
    Es: Counterpart S02E01.mp4 -> Counterpart S02E01.it.srt
    """
    m = EPISODE_RE.search(srt_path.name)
    if m:
        se = f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}"
        video = srt_path.parent / f"Counterpart {se}.mp4"
        base = video.stem if video.exists() else f"Counterpart {se}"
        return srt_path.parent / f"{base}.it.srt"
    return srt_path.parent / (srt_path.stem + ".it.srt")


def check_llama_server():
    """Controlla se llama-server è attivo."""
    try:
        req = urllib.request.Request(f"{LLAMA_SERVER_URL}/v1/models", method="GET")
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status == 200
    except Exception:
        return False


SAVE_EVERY = 25  # salva checkpoint ogni N sottotitoli tradotti


def process_srt_file(srt_path):
    """Processa un singolo file .srt con salvataggio incrementale."""
    print(f"\n{'='*60}")
    print(f"📂 File: {srt_path.name}")
    print(f"{'='*60}")

    with open(srt_path, 'r', encoding='utf-8') as f:
        content = f.read()

    subtitles = parse_srt(content)
    total = len(subtitles)

    if total == 0:
        print("⚠️ Nessun sottotitolo trovato, salto")
        return

    output_path = output_path_for(srt_path)
    part_path = output_path.with_suffix(".it.part")

    # ---- Ripresa da checkpoint se esiste _IT.part ----
    done = 0
    if part_path.exists():
        try:
            with open(part_path, 'r', encoding='utf-8') as f:
                done_subs = parse_srt(f.read())
            done = len(done_subs)
            if 0 < done <= total:
                for k in range(done):
                    subtitles[k]['text'] = done_subs[k]['text']
                print(f"🔁 Ripresa da checkpoint: {done}/{total} già tradotti")
            else:
                done = 0
        except Exception as e:
            print(f"⚠️ Checkpoint illeggibile ({e}), ricomincio da capo")
            done = 0

    print(f"📊 Trovati {total} sottotitoli (da tradurre: {total - done})")
    t_start = time.time()
    translated_now = 0

    for i, sub in enumerate(subtitles, 1):
        if i <= done:
            continue
        preview = sub['text'][:60].replace('\n', ' ')
        print(f"\r[{i}/{total}] ({i*100//total}%) {preview}...", end='', flush=True)
        sub['text'] = translate_text(sub['text'])
        translated_now += 1

        # checkpoint periodico
        if translated_now % SAVE_EVERY == 0:
            save_srt(subtitles[:i], part_path)

    elapsed = time.time() - t_start
    rate = translated_now / elapsed if elapsed > 0 else 0
    print(f"\n✅ Completato {translated_now} nuovi sottotitoli in {elapsed:.1f}s ({rate:.1f} sub/s)")

    save_srt(subtitles, output_path)
    # rimuove il checkpoint: episodio completato
    try:
        part_path.unlink()
    except FileNotFoundError:
        pass
    print(f"📁 Output: {output_path}")


def find_srt_files(directory):
    """Trova tutti i file .srt nella directory (esclude _IT)."""
    srt_files = []
    for root, dirs, files in os.walk(directory):
        for file in files:
            if file.endswith('.srt') and not file.endswith('_IT.srt'):
                srt_files.append(Path(root) / file)
    return sorted(srt_files)


def main():
    print("🚀 Traduttore SRT - Counterpart Stagione 2")
    print("=" * 60)

    if not SRT_DIR.exists():
        print(f"❌ Directory non trovata: {SRT_DIR}")
        sys.exit(1)

    srt_files = find_srt_files(SRT_DIR)
    if not srt_files:
        print(f"❌ Nessun file .srt trovato in: {SRT_DIR}")
        sys.exit(1)

    print(f"📂 File trovati: {len(srt_files)}")
    for f in srt_files:
        print(f"   - {f.name}")

    if not check_llama_server():
        print("❌ llama-server non attivo su http://127.0.0.1:8080")
        sys.exit(1)
    print("🟢 llama-server attivo")

    for i, srt_path in enumerate(srt_files, 1):
        # salta se esiste già il file finale nella convenzione Emby
        out = output_path_for(srt_path)
        if out.exists():
            print(f"\n⏩ Salto {srt_path.name} (già tradotto: {out.name})")
            continue

        print(f"\n{'#'*60}")
        print(f"# File {i}/{len(srt_files)}")
        print(f"{'#'*60}")
        try:
            process_srt_file(srt_path)
        except KeyboardInterrupt:
            print("\n\n⚠️ Interruzione utente")
            sys.exit(0)
        except Exception as e:
            print(f"\n❌ ERRORE con {srt_path.name}: {e}")
            continue

    print("\n🎉 TRADUZIONE COMPLETATA!")
    print(f"📂 File generati in: {SRT_DIR}")


if __name__ == "__main__":
    main()
