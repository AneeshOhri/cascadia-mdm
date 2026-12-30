.PHONY: install ingest run test docker-build
install:
	python -m pip install -r requirements.txt
ingest:
	python -m app.ingest --data-dir ./data --tenant cascadia-demo
run:
	uvicorn app.main:app --reload
test:
	python -m pytest -q
docker-build:
	docker build -t cascadia-mdm .
