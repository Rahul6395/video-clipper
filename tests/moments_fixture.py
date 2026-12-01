"""
The Auto Clips test video: 6 minutes, 320x180, made with ffmpeg + numpy (+ the Windows voice).

  - quiet pink-ish background noise the whole time (about -46 dBFS)
  - 3 LOUD bursts of 3 s at BURSTS = 1:00, 3:10 and 5:00
  - spoken hype words just before the burst at 3:10 ("Oh my god! No way bro! What was that?")
    and a few calm sentences elsewhere, made with Windows SAPI (System.Speech)

Without the Windows voice (other systems) the video has no speech: has_speech = False, and the
tests that need speech are skipped with a reason.
"""

from __future__ import annotations

import platform
import subprocess
import wave
from pathlib import Path

import numpy as np

DURATION = 360.0
RATE = 16000
BURSTS = (60.0, 190.0, 300.0)
BURST_LEN = 3.0
HYPE_AT = 184.0          # the hype sentence starts here (ends before the 3:10 burst)
HYPE_TEXT = "Oh my god! No way bro! What was that?"
CALM = [(20.0, "This is a normal part of the stream. Nothing special happens here."),
        (125.0, "Let me check the map and then we keep going."),
        (245.0, "Okay, I am back. We are looking for the next area now.")]


def say(text: str, wav: Path) -> bool:
    """Windows voice -> 16 kHz mono 16-bit WAV. False when it is not available."""
    if platform.system() != "Windows":
        return False
    ps = ("Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
          "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono); "
          f"$s.SetOutputToWaveFile('{wav}', $f); $s.Rate = 1; $s.Speak('{text}'); $s.Dispose()")
    r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=120)
    return r.returncode == 0 and wav.exists() and wav.stat().st_size > 1000


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0


def make(folder: Path) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / "stream6min.mp4"
    rng = np.random.default_rng(7)
    n = int(DURATION * RATE)
    audio = rng.normal(0, 0.005, n).astype(np.float32)              # quiet background noise
    t = np.arange(int(BURST_LEN * RATE)) / RATE
    for b in BURSTS:                                                   # loud bursts (noise + a tone)
        i = int(b * RATE)
        audio[i:i + len(t)] += 0.35 * rng.normal(0, 1, len(t)).clip(-3, 3) / 3 + 0.3 * np.sin(2 * np.pi * 330 * t)

    speech = []
    for start, text in [(HYPE_AT, HYPE_TEXT)] + CALM:
        wav = folder / f"say_{int(start)}.wav"
        if not say(text, wav):
            break
        s = read_wav(wav)
        i = int(start * RATE)
        audio[i:i + len(s)] += 0.8 * s[: n - i]
        speech.append((start, start + len(s) / RATE, text))
    has_speech = len(speech) == 1 + len(CALM)

    pcm = folder / "audio.wav"
    with wave.open(str(pcm), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=10:d={DURATION:g}", "-i", str(pcm),
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "50",
                    "-c:a", "aac", "-b:a", "64k", "-shortest", str(out)], check=True)
    return {"path": out, "has_speech": has_speech, "speech": speech, "bursts": BURSTS}
