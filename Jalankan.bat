@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv || (echo Python 3.12 belum terpasang & pause & exit /b 1)
  .venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
echo Telaah Bank berjalan di http://localhost:8765
echo Tutup jendela ini untuk berhenti.
.venv\Scripts\python -m app.server
pause
