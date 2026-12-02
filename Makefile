.POSIX:

sync:
	uv sync --locked --python 3.12

lock-check:
	uv lock --check

lint:
	uv run --locked ruff check src tests

format-check:
	uv run --locked ruff format --check src tests

format:
	uv run --locked ruff format src tests

typecheck:
	uv run --locked mypy src/pit_research_lab

test:
	uv run --locked pytest -q -m "not integration"

test-all: test test-database

# Fail on no selected tests (pytest exit 5) or any skipped required case.
test-database:
	@set -eu; report=$$(mktemp); trap 'rm -f "$$report"' EXIT; \
	PYTEST_ADDOPTS='' uv run --locked pytest -q --tb=no --show-capture=no -m integration tests/integration/native_data --junitxml "$$report"; \
	uv run --locked python -c 'import sys; from xml.etree.ElementTree import parse; suites = parse(sys.argv[1]).findall(".//testsuite"); sys.exit(0 if suites and sum(int(s.get("tests", "0")) for s in suites) and all(not int(s.get(k, "0")) for s in suites for k in ("skipped", "errors", "failures")) else "Required physical cases were not all executed")' "$$report"

smoke: test

build:
	uv build

check: lock-check lint format-check typecheck test
