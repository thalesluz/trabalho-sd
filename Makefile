PY ?= python3

.PHONY: install test demo demo-pause bench server docker

install:
	$(PY) -m pip install -e ".[dev]"

test:
	$(PY) -m pytest -v

demo:
	$(PY) scripts/demo.py

demo-pause:
	$(PY) scripts/demo.py --pause

bench:
	$(PY) scripts/benchmark.py

server:
	$(PY) -m sdfs server --root ./server-data

docker:
	docker compose up --build
