# OPSMESH Makefile — works on macOS/Linux. On Windows PowerShell, use the
# equivalent python -m commands documented in README.md §Quick Start.

.PHONY: demo test eval lint ci db-reset db-seed db-migrate

# One-command demo (course OPS-1: < 5 min from clean checkout).
# The API starts with the in-process worker (no separate process needed).
demo:
	python -m venv .venv
	.venv/bin/pip install -r requirements.txt
	.venv/bin/python -m opsmesh.scripts.seed
	.venv/bin/python -m uvicorn opsmesh.api.app:create_app --factory --host 0.0.0.0 --port 8000

# Run all tests
test:
	pytest tests/ --cov=opsmesh --cov-fail-under=80

# Run eval suite (32 scenarios; mock providers, no API keys needed).
# Exit code 0 = all pass, 1 = any fail. Use in CI to gate merges.
eval:
	OPSMESH_LLM_PROVIDER=mock OPSMESH_CRM_PROVIDER=mock OPSMESH_EMAIL_PROVIDER=mock \
	python -m opsmesh.eval.runner --scenarios=all --output=eval_results.jsonl

# Eval + unit tests together (CI gate)
ci: test eval
	@echo "CI gate passed."

# Lint
lint:
	ruff check opsmesh/ tests/

# Database
db-reset:
	python -m opsmesh.scripts.db_reset --yes

db-seed:
	python -m opsmesh.scripts.seed

db-migrate:
	alembic upgrade head
