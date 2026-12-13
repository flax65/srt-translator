#!/usr/bin/env bash
# Aspetta la fine di S02E01_IT.srt, poi ferma il traduttore vecchio
# e rilancia la nuova versione incrementale (include E10).
set -u
DIR="/mnt/disco/Telefilm/Counterpart/Stagione 2"
TARGET="$DIR/Sottotitoli_EN_S02E01.eng_IT.srt"

echo "⏳ Attendo la creazione di: $TARGET"
while [ ! -f "$TARGET" ]; do
  sleep 10
done
echo "✅ E01 completato, fermo il processo vecchio..."
sleep 3   # lascia finire la scrittura del file

# uccide i processi del traduttore vecchio
pkill -f "translate_srt.py" 2>/dev/null
sleep 2
pkill -9 -f "translate_srt.py" 2>/dev/null

echo "🚀 Rilancio la nuova versione incrementale in un terminale visibile..."
gnome-terminal --title="Traduzione SRT Counterpart S2 (v2 incrementale)" -- bash -c \
  "cd /home/flavio && python3 -u translate_srt.py; echo; echo '--- PREMI INVIO PER CHIUDERE ---'; read"
