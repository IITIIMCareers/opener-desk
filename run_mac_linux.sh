#!/usr/bin/env bash
cd "$(dirname "$0")"
if [ ! -f .env ]; then cp env.example .env; echo "Created .env (sample mode is on). Run this again to start."; exit 0; fi
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
(sleep 2; (open http://localhost:8000 || xdg-open http://localhost:8000) >/dev/null 2>&1) &
uvicorn app:app --port 8000
