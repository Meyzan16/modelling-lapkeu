"""Pintu masuk Vercel."""
import os
import tempfile
import time

os.environ.setdefault("XDG_CACHE_HOME", tempfile.gettempdir())  # yfinance menyimpan cookie; di Vercel hanya folder sementara yang bisa ditulis
os.environ["TZ"] = "Asia/Jakarta"
if hasattr(time, "tzset"):
    time.tzset()

import yfinance.data  # noqa: E402,F401  dimuat sebelum ada thread, agar impor tidak saling mendahului

from app import autopilot  # noqa: E402
from app.server import app  # noqa: E402,F401

autopilot.start()  # memperbarui harga, laba, dan suku bunga selama server hidup; agen AI tidak dijalankan
