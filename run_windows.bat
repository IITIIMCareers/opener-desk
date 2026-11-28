@echo off
cd /d "%~dp0"
if not exist .env copy env.example .env >nul & echo Created .env - open it, paste your GEMINI_API_KEY, save, then run this file again. & notepad .env & exit /b
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -q -r requirements.txt
start "" http://127.0.0.1:8000
uvicorn app:app
