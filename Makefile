PY ?= python3

.PHONY: install test

install:
	$(PY) -m pip install -r requirements.lock

test:
	$(PY) -m pytest
