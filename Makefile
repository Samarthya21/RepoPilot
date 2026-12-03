PYTHON := .venv/Scripts/python.exe

.PHONY: dev api worker redis test eval

dev:
	powershell -ExecutionPolicy Bypass -File dev.ps1

api:
	$(PYTHON) -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

worker:
	$(PYTHON) run_worker.py

redis:
	docker compose up -d redis

test:
	$(PYTHON) -m pytest tests/ -v

eval:
	$(PYTHON) eval/eval_repo.py
