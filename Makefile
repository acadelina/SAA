VENV ?= .venv
ifeq ($(OS),Windows_NT)
PYTHON ?= python
BIN := $(VENV)/Scripts
else
PYTHON ?= python3
BIN := $(VENV)/bin
endif

.PHONY: install test test-integration lint up down db-init backtest

install:
	$(PYTHON) -m venv $(VENV)
	$(BIN)/python -m pip install --upgrade pip
	$(BIN)/python -m pip install -e ".[dev]"

test:
	$(BIN)/pytest -m "not integration"

test-integration:
	$(BIN)/pytest -m integration

backtest:
	$(BIN)/python -I scripts/backtest/run.py report --work work --cutoff 2024-05-31

lint:
	$(BIN)/ruff check .
	$(BIN)/mypy

up:
	docker compose up -d

down:
	docker compose down

db-init:
	docker compose exec -T postgres sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"' < sql/001_init.sql
