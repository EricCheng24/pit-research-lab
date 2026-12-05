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

# Select the required physical behaviors explicitly, including both fault outcomes.
database_test = tests/integration/native_data/test_postgres.py
database_cases = \
	test_target_migration_roles_and_old_lineage_refusal \
	test_commit_both_profiles_typed_values_and_source_locators \
	test_idempotent_retry_distinct_occurrences_and_versions \
	test_concurrent_retry_commits_the_occurrence_once \
	test_rollback_and_constraint_checks \
	test_device_reconnect_after_acknowledgement_loss[True] \
	test_device_reconnect_after_acknowledgement_loss[False] \
	test_native_dump_restore_exact_values_and_retry
disclosure_database_test = tests/integration/native_data/test_disclosure_postgres.py
disclosure_database_cases = \
	test_disclosure_migration \
	test_disclosure_full_roundtrip_and_retry \
	test_disclosure_conflicts_and_content_reuse \
	test_disclosure_empty_grants_and_referential_integrity \
	test_disclosure_rollback_and_recovery \
	test_disclosure_concurrent_occurrence[False] \
	test_disclosure_concurrent_occurrence[True] \
	test_disclosure_acknowledgement_loss[False] \
	test_disclosure_acknowledgement_loss[True] \
	test_disclosure_backup_restore

test-database:
	@set -efu; report=$$(mktemp); trap 'rm -f "$$report"' EXIT; \
	set --; for name in $(database_cases); do set -- "$$@" "$(database_test)::$$name"; done; \
	for name in $(disclosure_database_cases); do set -- "$$@" "$(disclosure_database_test)::$$name"; done; \
	PYTEST_ADDOPTS='' PYTEST_PLUGINS='' PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 uv run --locked pytest -v --tb=no --show-capture=no "$$@" -m integration --junitxml "$$report"; \
	uv run --locked python -c 'import sys; from collections import Counter; from xml.etree.ElementTree import parse; cases = parse(sys.argv[1]).findall(".//testcase"); actual = Counter(case.get("name") for case in cases); expected = Counter(node.split("::")[-1] for node in sys.argv[2:]); sys.exit(0 if actual == expected and all(case.find(tag) is None for case in cases for tag in ("skipped", "failure", "error")) else "Required physical cases did not all pass")' "$$report" "$$@"

smoke: test

build:
	uv build

check: lock-check lint format-check typecheck test
