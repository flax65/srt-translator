# SRT Translator EN→IT

Tool per tradurre automaticamente i sottotitoli inglesi dei video in italiano,
usando **llama.cpp** in locale (nessuna API cloud, gratuito).

## Caratteristiche

- **GUI Tkinter** con selezione cartella, lista episodi e log live
- **Selezione multipla** (Ctrl/Shift clic) per tradurre solo alcuni episodi o gruppi
- **Estrazione automatica** dei sottotitoli embedded dai video (`ffmpeg` + `ffprobe`)
- **Rilevamento sottotitoli inglesi** esistenti (`.eng.srt`, `.en.srt`, tagging)
- **Traduzione riga per riga** via `llama-server` (OpenAI-compatible `/v1/chat/completions`)
- **Convenzione Emby/Jellyfin**: salva `<video_base>.it.srt` così le librerie li riconoscono
- **Checkpoint incrementale** (`.part`) ogni 25 righe → ripresa automatica dopo interruzioni
- **Conferma sovrascrittura** se esistono già file `.it.srt`
- **Browser cartelle custom**: mostra solo Home + dischi esterni (`/mnt`, `/media`)

## Requisiti

- Python 3.9+ con `tkinter`
- `ffmpeg` + `ffprobe` nel PATH
- `llama.cpp` compilato (`llama-server`) con un modello GGUF (es. Qwen3.6-35B-A3B)
- Il server deve rispondere su `http://127.0.0.1:8080` (URL configurabile dalla GUI)

## Installazione

```bash
git clone https://github.com/flax65/srt-translator.git
cd srt-translator
chmod +x srt_translator_gui.py
```

Opzionale — lanciatore desktop:

```bash
mkdir -p ~/.local/share/icons
cp srt-translator.svg ~/.local/share/icons/
cat > ~/.local/share/applications/srt-translator.desktop <<EOF
[Desktop Entry]
Type=Application
Name=SRT Translator EN→IT
Comment=Traduce i sottotitoli inglesi in italiano
Exec=python3 $(pwd)/srt_translator_gui.py
Icon=$HOME/.local/share/icons/srt-translator.svg
Terminal=false
Categories=Utility;
EOF
chmod +x ~/.local/share/applications/srt-translator.desktop
```

## Uso

1. Avvia `llama-server` (es. `llm` se hai un alias configurato)
2. Lancia la GUI: `python3 srt_translator_gui.py`
3. Scegli la cartella con i video (Home o dischi esterni)
4. Doppio clic su una serie per entrare, oppure seleziona episodi con Ctrl/Shift clic
5. **▶ Avvia traduzione**
6. Emby/Jellyfin: fai "Scan library files" per rilevare i nuovi `.it.srt`

## File

| File | Descrizione |
|------|-------------|
| `srt_translator_gui.py` | GUI completa (Tkinter) |
| `translate_srt.py` | Versione CLI (batch su una cartella fissa) |
| `watch_and_restart.sh` | Watcher: attende la fine di un episodio, poi rilancia la v2 incrementale |
| `srt-translator.svg` | Icona desktop |

## Note

- La traduzione **non mantiene contesto** tra righe: ogni battuta è indipendente.
  Funziona bene per la maggior parte dei dialoghi; per coerenza assoluta serviranno
  batch di righe in un secondo momento.
- Il nome del file di output segue la convenzione Emby: stesso base del video + `.it.srt`.

## Licenza

MIT
