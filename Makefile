.PHONY: check test validate

check: test validate

test:
	uv run pytest -q

validate:
	claude plugin validate .
