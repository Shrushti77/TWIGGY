.PHONY: seed api test eval
seed:
	python scripts/seed.py
api:
	uvicorn app.main:app --reload --port 8000
test:
	pytest
eval:
	python scripts/evaluate.py --limit 25
