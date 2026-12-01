@echo off
cd /d "%~dp0"
if not exist .env (copy env.example .env >nul & echo Created .env with sample mode on. Run this file again to start. & pause & exit /b)
if not exist .venv python -m venv .venv
call .venv\Scripts\activate
pip install -q -r requirements.txt
start "" http://localhost:8000
uvicorn app:app --port 8000
