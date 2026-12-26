#!/usr/bin/env python3
"""Tests the local speech server on WAV files: who speaks, what, in which language.

Audio is sent at the speed of real speech, as the glasses would send it, and all
files run at the same time. Standard library only. Usage: test.py PORT FILE.wav...
"""
import array, base64, collections, difflib, http.client, io, json, os, re, socket, struct, sys, threading, time, uuid, wave

HOST = "127.0.0.1"
LANG = {"de": "немецкий", "en": "английский", "tr": "турецкий", "ru": "русский", "fr": "французский", "es": "испанский", "it": "итальянский", "uk": "украинский", "pl": "польский", "ar": "арабский"}


class WebSocket:
    """The few parts of RFC 6455 this test needs."""

    def __init__(self, port, path):
        self.sock = socket.create_connection((HOST, port), timeout=60)
        self.file = self.sock.makefile("rb")
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {HOST}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        status = self.file.readline().decode().strip()
        while self.file.readline().strip():
            pass
        if " 101 " not in status + " ":
            raise RuntimeError(f"сервер не открыл живой канал: {status}")
        self.lock = threading.Lock()

    def _send(self, opcode, data):
        mask = os.urandom(4)
        size = len(data)
        head = bytes([0x80 | opcode]) + (bytes([0x80 | size]) if size < 126 else bytes([0x80 | 126]) + struct.pack(">H", size) if size < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", size))
        with self.lock:
            self.sock.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))

    def send_json(self, value):
        self._send(1, json.dumps(value).encode())

    def send_audio(self, data):
        self._send(2, data)

    def recv(self):
        """Next text message, or None when the connection is closed."""
        parts = b""
        while True:
            head = self.file.read(2)
            if len(head) < 2:
                return None
            opcode, size = head[0] & 15, head[1] & 127
            if size == 126:
                size = struct.unpack(">H", self.file.read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self.file.read(8))[0]
            data = self.file.read(size)
            if opcode == 8:
                return None
            if opcode == 9:
                self._send(10, data)
            elif opcode in (0, 1, 2):
                parts += data
                if head[0] & 0x80:
                    return json.loads(parts)


def read_wav(path):
    with wave.open(path, "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2:
            sys.exit(f"{path}: нужен моно WAV, 16 бит")
        return w.getframerate(), w.readframes(w.getnframes())


def post_wav(port, path, rate, pcm, **fields):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    mark = uuid.uuid4().hex
    body = b"".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields.items())
    body += f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode() + buf.getvalue() + f"\r\n--{mark}--\r\n".encode()
    conn = http.client.HTTPConnection(HOST, port, timeout=120)
    conn.request("POST", path, body, {"Content-Type": f"multipart/form-data; boundary={mark}"})
    reply = conn.getresponse()
    text = reply.read().decode()
    if reply.status != 200:
        raise RuntimeError(f"{path}: HTTP {reply.status} {text[:300]}")
    return json.loads(text)


def run_live(port, rate, pcm):
    """Streams the recording in real time. Returns finished phrases with their delay."""
    ws = WebSocket(port, "/v1/audio/transcriptions/realtime")
    ws.send_json({"type": "session.update", "session": {"sample_rate": rate, "language": "auto", "word_timestamps": True, "speaker_diarization": True}})
    step, started, errors = rate * 160 // 1000 * 2, [], []

    def sender():
        try:
            started.append(time.monotonic())
            for n, at in enumerate(range(0, len(pcm), step)):
                # A real microphone delivers a chunk only after it has been spoken.
                time.sleep(max(0, started[0] + (n + 1) * 0.16 - time.monotonic()))
                ws.send_audio(pcm[at:at + step])
            ws.send_json({"type": "input_audio_buffer.commit"})
        except OSError as e:
            errors.append(str(e))

    phrases, first_partial, thread = [], None, threading.Thread(target=sender, daemon=True)
    while True:
        event = ws.recv()
        now = time.monotonic()
        if event is None:
            raise RuntimeError(f"сервер закрыл соединение раньше времени {errors}")
        kind = event["type"]
        if kind == "session.updated":
            thread.start()
        elif kind == "error":
            raise RuntimeError(event["error"]["message"])
        elif kind.endswith("transcription.delta") and event.get("delta") and first_partial is None:
            first_partial = now - started[0]
        elif kind.endswith("transcription.completed") and event.get("words"):
            phrases.append({"words": event["words"], "delay": now - started[0] - event["words"][-1]["end"]})
        elif kind == "input_audio_buffer.committed":
            ws.sock.close()
            return phrases, first_partial


def tokens(text):
    return re.findall(r"\w+", text.lower())


def matched(reference, heard):
    blocks = difflib.SequenceMatcher(None, reference, heard, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks)


def voice_turns(words):
    turns = []
    for w in words:
        voice = w.get("speaker", 0)
        if turns and turns[-1]["voice"] == voice and w["start"] - turns[-1]["end"] < 1.5:
            turns[-1]["end"] = max(turns[-1]["end"], w["end"])
            turns[-1]["text"] += " " + w["word"]
        else:
            turns.append({"voice": voice, "start": w["start"], "end": w["end"], "text": w["word"]})
    return turns


def test(port, path, results):
    name = os.path.splitext(os.path.basename(path))[0]
    rate, pcm = read_wav(path)
    truth_path = os.path.splitext(path)[0] + ".json"
    truth = json.load(open(truth_path)) if os.path.exists(truth_path) else None
    phrases, first_partial = run_live(port, rate, pcm)
    words = [w for p in phrases for w in p["words"]]
    turns = voice_turns(words)

    # The live channel does not report a language, so each voice's turn is sent on its own.
    votes, asked = collections.defaultdict(collections.Counter), []
    for t in turns:
        if t["end"] - t["start"] < 0.8:
            continue
        a, b = max(0, int((t["start"] - 0.2) * rate)), int((t["end"] + 0.3) * rate)
        began = time.monotonic()
        reply = post_wav(port, "/v1/audio/transcriptions", rate, pcm[a * 2:b * 2], language="auto", response_format="verbose_json")
        asked.append(time.monotonic() - began)
        code = reply["language"].split("-")[0].lower()
        t["language"], t["alone"] = code if code in LANG or len(code) == 2 else "?", reply["text"]
        votes[t["voice"]][t["language"]] += t["end"] - t["start"]
    try:
        segments = post_wav(port, "/v1/audio/diarizations", rate, pcm)["segments"]
    except RuntimeError as e:
        segments = []
        print(f"(отдельная разметка голосов недоступна: {e})", file=sys.stderr)

    out = [f"\n===== {name}: {len(pcm) / 2 / rate:.0f} с ====="]
    for t in turns:
        who = f"Голос {t['voice']}" if t["voice"] else "Голос ?"
        out.append(f"{t['start']:6.1f}  {who} [{LANG.get(t.get('language'), t.get('language') or '-')}]  {t['text']}")
    voices = sorted(v for v in {w.get("speaker", 0) for w in words} if v)
    out.append(f"\nГолосов найдено: {len(voices)}" + (f", на самом деле: {len({t['speaker'] for t in truth['turns']})}" if truth else ""))
    delays = sorted(p["delay"] for p in phrases)
    if delays:
        out.append(f"Готовая фраза после последнего слова: обычно {delays[len(delays) // 2]:.1f} с, худший случай {delays[-1]:.1f} с")
    if asked:
        out.append(f"Определение языка одного куска: {sorted(asked)[len(asked) // 2] * 1000:.0f} мс")

    if truth:
        ok = n = 0
        for r in truth["turns"]:
            near = [t for t in turns if t.get("language") and min(t["end"], r["end"]) - max(t["start"], r["start"]) > 0.4 * (r["end"] - r["start"])]
            n += 1
            ok += any(t["language"] == r["language"] for t in near)
        out.append(f"Язык определён верно: {ok} из {n} реплик")
        everything = tokens(" ".join(r["text"] for r in truth["turns"]))
        out.append(f"Слов распознано всего: {matched(everything, tokens(' '.join(w['word'] for w in words)))} из {len(everything)}")
        if truth["target"]:
            mine = [r for r in truth["turns"] if r["speaker"] == truth["target"]]
            count = collections.Counter(w.get("speaker", 0) for w in words if any(r["start"] <= (w["start"] + w["end"]) / 2 <= r["end"] for r in mine))
            count.pop(0, None)
            if count:
                voice = count.most_common(1)[0][0]
                reference = tokens(" ".join(r["text"] for r in mine))
                heard = tokens(" ".join(w["word"] for w in words if w.get("speaker", 0) == voice))
                good = matched(reference, heard)
                out += [f"\nСОБЕСЕДНИК = Голос {voice}, выбрали только его:",
                        f"  его слов дошло:       {good} из {len(reference)} ({100 * good // len(reference)}%)",
                        f"  чужих и неверных:     {len(heard) - good}"]
                others = [r for r in truth["turns"] if r["speaker"] != truth["target"]]
                calm = [r for r in mine if not any(o["start"] < r["end"] and r["start"] < o["end"] for o in others)]
                for label, group in (("говорит один", calm), ("говорят разом", [r for r in mine if r not in calm])):
                    ref = tokens(" ".join(r["text"] for r in group))
                    got = tokens(" ".join(w["word"] for w in words if w.get("speaker", 0) == voice and any(r["start"] - 0.3 <= (w["start"] + w["end"]) / 2 <= r["end"] + 0.3 for r in group)))
                    if ref:
                        out.append(f"  {label}: {matched(ref, got)} из {len(ref)} слов")
            else:
                out.append("\nСОБЕСЕДНИК: ни одного слова не привязано к его голосу")
    results[name] = {"turns": turns, "phrases": phrases, "segments": segments, "first_partial": first_partial, "report": out}


def main():
    port, files = int(sys.argv[1]), sys.argv[2:]
    results, failed = {}, []

    def guarded(path):
        try:
            test(port, path, results)
        except Exception as e:
            failed.append(f"{path}: {type(e).__name__}: {e}")

    threads = [threading.Thread(target=guarded, args=(f,)) for f in files]
    print(f"Проигрываю в реальном времени: {', '.join(os.path.basename(f) for f in files)}...", flush=True)
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for r in results.values():
        print("\n".join(r["report"]))
    target = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work", "results.json")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    for line in failed:
        print("ОШИБКА", line)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
