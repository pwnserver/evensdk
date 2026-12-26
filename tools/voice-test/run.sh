#!/usr/bin/env bash
# Voice separation test for gx10. Everything it downloads (about 1.5 GB) stays in ./work;
# to remove the test, delete that folder. No sudo, no system changes, no Docker.
# Usage: ./run.sh [my-recording.wav ...]
set -euo pipefail
cd "$(dirname "$0")"
WORK=$PWD/work
PORT=${PORT:-18090}
VERSION=0.4.0
INSTALLER_SHA=c364c26ba45fb61b772dc75e9d9d2cb7373cddcda20d6f4a3a1347823c31fc9b
export NEMO_SPEECH_MODEL_DIR=$WORK/models
BIN=$WORK/nemo-speech/bin/nemo-speech
mkdir -p "$WORK/home" "$NEMO_SPEECH_MODEL_DIR"

if [ ! -x "$BIN" ]; then
    echo "== 1/3 Программа NVIDIA NeMo-Speech.cpp $VERSION (632 МБ)"
    curl -fsSL "https://raw.githubusercontent.com/NVIDIA/NeMo-Speech.cpp/v$VERSION/scripts/install.sh" -o "$WORK/install.sh"
    echo "$INSTALLER_SHA  $WORK/install.sh" | sha256sum --check --quiet
    # HOME points into ./work so the installer cannot touch ~/.local or ~/.bashrc.
    HOME=$WORK/home sh "$WORK/install.sh" --version "$VERSION" --backend cuda --binary-only \
        --prefix "$WORK/nemo-speech" --no-modify-path
fi

echo "== 2/3 Модели (849 МБ, при первом запуске)"
"$BIN" pull nemotron-3.5
"$BIN" pull nemotron-3-diarization

echo "== 3/3 Тест, около минуты"
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
    echo "Порт $PORT занят. Запусти с другим: PORT=18091 ./run.sh"; exit 1
fi
"$BIN" serve --host 127.0.0.1 --port "$PORT" --gpu 0 --no-ui \
    --asr-model nemotron-3.5 --diar-model nemotron-3-diarization \
    --asr.endpointing.enable=true >"$WORK/server.log" 2>&1 &
SERVER=$!
trap 'kill $SERVER 2>/dev/null; wait $SERVER 2>/dev/null || true' EXIT
for _ in $(seq 120); do
    curl -fs "http://127.0.0.1:$PORT/ready" >/dev/null 2>&1 && break
    kill -0 $SERVER 2>/dev/null || { echo "Сервер не запустился:"; tail -30 "$WORK/server.log"; exit 1; }
    sleep 1
done
curl -fsS "http://127.0.0.1:$PORT/ready"; echo

if [ $# -gt 0 ]; then FILES=("$@"); else FILES=(samples/crowd.wav samples/phone.wav); fi
STATUS=0
python3 test.py "$PORT" "${FILES[@]}" || STATUS=$?
echo; echo "Память видеокарты:"
nvidia-smi --query-compute-apps=pid,name,used_memory --format=csv,noheader || true
[ $STATUS -eq 0 ] || { echo; echo "Лог сервера:"; tail -30 "$WORK/server.log"; }
exit $STATUS
