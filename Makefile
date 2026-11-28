# Side Project Tracker: the everyday commands. Python 3.12; everything else is in requirements.txt.
PYTHON ?= python3.12
VENV   := .venv
PY     := $(VENV)/bin/python
HOST   ?= 127.0.0.1
PORT   ?= 8765

.PHONY: help install demo run test clean-demo

help:
	@echo "make install    create .venv and install requirements"
	@echo "make demo       build a demo database of made-up projects and start the app on it ($(HOST):$(PORT))"
	@echo "make run        start the app on your own data (data/sideprojects.db, seed/)"
	@echo "make test       run the test suite (no network)"
	@echo "make clean-demo delete the demo database"

$(PY):
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install -q -r requirements.txt

install: $(PY)

demo: $(PY)
	$(PY) demo/load.py
	SP_DB=data/demo.db SP_SEED_DIR=data/demo-seed SP_COLLECT=0 \
	  $(PY) -m uvicorn app.main:app --host $(HOST) --port $(PORT)

run: $(PY)
	$(PY) -m uvicorn app.main:app --host $(HOST) --port $(PORT)

test: $(PY)
	$(PY) -m pytest -q tests agent/tests

clean-demo:
	rm -f data/demo.db data/demo.db-wal data/demo.db-shm
	rm -rf data/demo-seed
