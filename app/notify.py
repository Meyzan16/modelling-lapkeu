"""Kirim ringkasan ke Telegram dan Gmail. Rahasia hanya dibaca dari berkas .env."""
import json
import os
import smtplib
import sys
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path

ENV = Path(__file__).parent.parent / ".env"


class NotifyError(RuntimeError):
    pass


def env(key):
    """Baca ulang .env setiap kali, supaya perubahan langsung berlaku."""
    if ENV.exists():
        for line in ENV.read_text(encoding="utf-8-sig").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == key and v.strip():
                return v.strip().strip('"')
    return os.environ.get(key, "")


def status():
    return {"telegram": bool(env("TELEGRAM_BOT_TOKEN") and env("TELEGRAM_CHAT_ID")),
            "gmail": bool(env("GMAIL_ADDRESS") and env("GMAIL_APP_PASSWORD")),
            "gmail_to": env("GMAIL_TO") or env("GMAIL_ADDRESS")}


def _telegram(method, payload):
    req = urllib.request.Request(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/{method}",
                                 json.dumps(payload).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            why = json.load(e).get("description", "")
        except ValueError:
            why = ""
        raise NotifyError(f"Telegram menolak: {why or e.code}") from None  # URL berisi token, jangan ikut dicetak
    except OSError:
        raise NotifyError("Telegram tidak bisa dihubungi. Periksa koneksi internet.") from None


def send_telegram(text):
    if not status()["telegram"]:
        raise NotifyError("Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID di berkas .env dulu.")
    _telegram("sendMessage", {"chat_id": env("TELEGRAM_CHAT_ID"), "text": text[:4096]})


def send_gmail(subject, text):
    s = status()
    if not s["gmail"]:
        raise NotifyError("Isi GMAIL_ADDRESS dan GMAIL_APP_PASSWORD di berkas .env dulu.")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = subject, env("GMAIL_ADDRESS"), s["gmail_to"]
    m.set_content(text)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=25) as smtp:
            smtp.login(env("GMAIL_ADDRESS"), env("GMAIL_APP_PASSWORD").replace(" ", ""))
            smtp.send_message(m)
    except smtplib.SMTPAuthenticationError:
        raise NotifyError("Gmail menolak login. Pakai App Password 16 huruf, bukan kata sandi biasa.") from None
    except (OSError, smtplib.SMTPException):
        raise NotifyError("Email gagal dikirim. Periksa koneksi dan alamat tujuan.") from None


if __name__ == "__main__" and "--chat-id" in sys.argv:
    chats = {u["message"]["chat"]["id"]: u["message"]["chat"].get("first_name") or u["message"]["chat"].get("title")
             for u in _telegram("getUpdates", {})["result"] if "message" in u}
    print("\n".join(f"TELEGRAM_CHAT_ID={k}   ({v})" for k, v in chats.items()) or "Belum ada pesan. Kirim 'halo' ke bot Anda, lalu ulangi.")
