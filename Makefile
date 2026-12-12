.PHONY: help test lint

help:
	@echo "make test  Run the test suite"
	@echo "make lint  Check formatting, lint, and types"

test:
	uv run pytest

lint:
	uv run black --check .
	uv run ruff check .
	uv run ty check model_bakery
