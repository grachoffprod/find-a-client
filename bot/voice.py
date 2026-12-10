"""Распознаёт голосовые сообщения из очереди бота и отправляет текст в tg-bot."""
import json
import os
import subprocess
import tempfile
import wave

import httpx
from vosk import KaldiRecognizer, Model, SetLogLevel

SB_URL = os.environ["SB_URL"]
SB_KEY = os.environ["SB_KEY"]
TOKEN = os.environ["DASH_TOKEN"]
BOT = os.environ["TELEGRAM_BOT_TOKEN"]
MODEL = os.path.expanduser("~/vosk-model")


def transcribe(model, path):
    with tempfile.TemporaryDirectory() as d:
        wav = os.path.join(d, "a.wav")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", path, "-ar", "16000", "-ac", "1", "-f", "wav", wav], check=True)
        rec = KaldiRecognizer(model, 16000)
        parts = []
        with wave.open(wav, "rb") as w:
            while True:
                data = w.readframes(4000)
                if not data:
                    break
                if rec.AcceptWaveform(data):
                    parts.append(json.loads(rec.Result()).get("text", ""))
        parts.append(json.loads(rec.FinalResult()).get("text", ""))
        return " ".join(p for p in parts if p).strip()


def main():
    SetLogLevel(-1)
    h = {"apikey": SB_KEY, "Content-Type": "application/json"}
    with httpx.Client(timeout=60) as c:
        items = c.post(f"{SB_URL}/rest/v1/rpc/bot_voice_pending", headers=h, json={"p_token": TOKEN}).json() or []
        if not items:
            return
        model = Model(MODEL)
        for it in items:
            text = ""
            try:
                f = c.get(f"https://api.telegram.org/bot{BOT}/getFile", params={"file_id": it["file_id"]}).json()
                fp = f["result"]["file_path"]
                audio = c.get(f"https://api.telegram.org/file/bot{BOT}/{fp}").content
                with tempfile.NamedTemporaryFile(suffix=".oga", delete=False) as t:
                    t.write(audio)
                text = transcribe(model, t.name)
            except Exception as e:  # noqa: BLE001
                print("voice error:", type(e).__name__)
            r = c.post(f"{SB_URL}/functions/v1/tg-bot/voice", json={"token": TOKEN, "id": it["id"], "text": text})
            print("voice", it["id"], "->", r.status_code, len(text), "chars")


if __name__ == "__main__":
    main()
