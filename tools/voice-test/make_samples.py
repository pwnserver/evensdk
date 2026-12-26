#!/usr/bin/env python3
"""Builds the synthetic test recordings with macOS voices (`say`) and ffmpeg.

Only needed to change the samples: the finished WAV files are in samples/.
Each WAV gets a JSON file saying who speaks when, which test.py scores against.
"""
import array, json, math, os, random, subprocess, tempfile, wave

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "samples")
RATE = 16000
VOICES = {
    "partner": ("Anna", "de"),
    "english": ("Daniel", "en"),
    "turkish": ("Yelda", "tr"),
    "german2": ("Reed (German (Germany))", "de"),
    "me": ("Milena", "ru"),
}
# (start second, who, loudness in dB, text). The partner is the person to follow.
CROWD = [
    (0.5, "partner", 0, "Guten Tag, schön, dass Sie da sind. Haben Sie gut hergefunden?"),
    (6.0, "me", -2, "Здравствуйте! Да, спасибо, всё было просто."),
    (10.5, "english", -8, "Excuse me, do you know where the coffee bar is?"),
    (14.5, "partner", 0, "Unser Stand ist heute sehr voll, aber wir finden bestimmt einen ruhigen Platz."),
    (20.5, "turkish", -8, "Toplantı saat üçte başlıyor, lütfen geç kalmayın."),
    (25.5, "partner", 0, "Der Liefertermin ist der fünfzehnte Januar, und der Preis bleibt gleich."),
    # From here people talk at the same time.
    (31.5, "partner", 0, "Wenn Sie möchten, schicke ich Ihnen das Angebot noch heute Abend."),
    (33.0, "english", -6, "We should book the train tickets before they sell out."),
    (38.5, "partner", 0, "Die Garantie gilt zwei Jahre und umfasst alle Ersatzteile."),
    (40.0, "turkish", -6, "Akşam yemeği için güzel bir lokanta biliyorum."),
    # A second person speaking the same language as the partner.
    (45.5, "german2", -4, "Hast du die Schlüssel für das Auto gesehen?"),
    (49.5, "partner", 0, "Rufen Sie mich einfach an, wenn Sie noch Fragen haben."),
    (54.5, "german2", -4, "Ich glaube, sie liegen im Büro auf dem Tisch."),
    (59.0, "partner", 0, "Vielen Dank für das Gespräch und eine gute Heimreise."),
]
# Telephone sound (8 kHz, G.711), callers one after another.
PHONE = [
    (0.5, "partner", 0, "Guten Tag, ich möchte gerne einen Termin für nächste Woche vereinbaren."),
    (8.0, "english", 0, "Hello, I am calling about my order. It has not arrived yet."),
    (15.0, "turkish", 0, "Merhaba, faturam hakkında bir sorum var."),
    (21.0, "me", 0, "Здравствуйте, подскажите, пожалуйста, до скольки вы сегодня работаете?"),
]


def speak(voice, text, tmp):
    aiff, raw = os.path.join(tmp, "a.aiff"), os.path.join(tmp, "a.raw")
    subprocess.run(["say", "-v", voice, "-o", aiff, text], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", aiff, "-ac", "1", "-ar", str(RATE), "-f", "s16le", raw], check=True)
    pcm = array.array("h")
    with open(raw, "rb") as f:
        pcm.frombytes(f.read())
    loud = [i for i, s in enumerate(pcm) if abs(s) > 200]
    pcm = pcm[loud[0]:loud[-1] + 1]
    rms = math.sqrt(sum(s * s for s in pcm) / len(pcm))
    return [s * 3000 / rms for s in pcm]  # same loudness for every voice before the dB offset


def build(name, script, noise, phone=False):
    rng, truth, clips = random.Random(7), [], []
    with tempfile.TemporaryDirectory() as tmp:
        for start, who, db, text in script:
            clips.append((start, 10 ** (db / 20), speak(VOICES[who][0], text, tmp)))
            truth.append({"speaker": who, "language": VOICES[who][1], "start": start,
                          "end": round(start + len(clips[-1][2]) / RATE, 2), "text": text})
        mix = [rng.gauss(0, noise) for _ in range(int((max(t["end"] for t in truth) + 2) * RATE))]
        for start, gain, clip in clips:
            at = int(start * RATE)
            for i, s in enumerate(clip):
                mix[at + i] += s * gain
        pcm = array.array("h", (max(-32768, min(32767, round(s))) for s in mix))
        path = os.path.join(OUT, name + ".wav")
        src = os.path.join(tmp, "mix.wav")
        with wave.open(src, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm.tobytes())
        if phone:
            ulaw = os.path.join(tmp, "p.wav")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-af", "highpass=f=300,lowpass=f=3400", "-ar", "8000", "-c:a", "pcm_mulaw", ulaw], check=True)
            src = ulaw
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-map_metadata", "-1", "-fflags", "+bitexact", "-c:a", "pcm_s16le", path], check=True)
    with open(os.path.join(OUT, name + ".json"), "w") as f:
        json.dump({"target": None if phone else "partner", "turns": truth}, f, ensure_ascii=False, indent=1)
    for a in truth:
        print(f"{name} {a['start']:5.1f}-{a['end']:5.1f} {a['speaker']:8} {a['text']}")


os.makedirs(OUT, exist_ok=True)
build("crowd", CROWD, noise=60)
build("phone", PHONE, noise=20, phone=True)
