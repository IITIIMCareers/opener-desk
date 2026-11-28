#!/usr/bin/env bash
cd "$(dirname "$0")"
if [ ! -f .env ]; then cp env.example .env; echo "Created .env - paste your GEMINI_API_KEY into it, then run this again."; exit 1; fi
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
(sleep 2; (open http://127.0.0.1:8000 || xdg-open http://127.0.0.1:8000) >/dev/null 2>&1) &
uvicorn app:app
