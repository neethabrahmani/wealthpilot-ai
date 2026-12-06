# WealthPilot - one-command entry points.
#   make run          full simulation: 50 clients x 504 trading days (system + baseline), < 3 minutes
#   make test         full automated test suite (needs: make install)
#   make docker-run   same as `make run`, inside the pinned Docker image
#   make dashboard    interactive dashboard (needs: make dashboard-install)
PY      ?= python3
OUT     ?= out
IMAGE   ?= wealthpilot:latest
SEEDS   ?=

.PHONY: help run verify install test test-fast docker-build docker-run docker-test test-docker \
        dashboard-install dashboard test-dashboard examples

help:
	@grep -E '^#   make' Makefile | sed 's/^#   //'

run:  ## stdlib only: no install step required
	PYTHONPATH=src $(PY) -m wealthpilot.run --out $(OUT) $(SEEDS)

verify:  ## re-verify the audit chains written by the last run
	PYTHONPATH=src $(PY) -c "import glob,sys; from wealthpilot.audit import AuditTrail; \
	fs=sorted(glob.glob('$(OUT)/audit_*.jsonl')) or sys.exit('no audit files in $(OUT)'); \
	[print(f, len(AuditTrail.from_jsonl(f)), 'events: chain verified') for f in fs]"

install:
	$(PY) -m pip install --require-hashes -r requirements.lock

test:
	$(PY) -m pytest

test-fast:  ## everything except the long end-to-end / docker tests
	$(PY) -m pytest -m "not e2e"

docker-build:
	docker build -t $(IMAGE) .

docker-run: docker-build
	mkdir -p $(OUT)
	docker run --rm --user "$$(id -u):$$(id -g)" -v "$(CURDIR)/$(OUT):/app/out" $(IMAGE)

docker-test: docker-build
	docker run --rm $(IMAGE) python -m pytest -m "not e2e"

test-docker:  ## end-to-end Docker test (builds the image; needs network access to PyPI)
	WEALTHPILOT_TEST_DOCKER=1 $(PY) -m pytest -m e2e -k docker

dashboard-install:  ## Streamlit + test tools, hash-pinned (a superset of requirements.lock)
	$(PY) -m pip install --require-hashes -r requirements-dashboard.lock

dashboard:  ## open http://localhost:8501
	PYTHONPATH=src $(PY) -m streamlit run dashboard/app.py --browser.gatherUsageStats false

test-dashboard:  ## dataset + dashboard tests (needs: make dashboard-install)
	$(PY) -m pytest tests/datasets tests/dashboard

examples:  ## regenerate examples/ (sample dataset + blank templates) from the generator
	PYTHONPATH=src $(PY) -m wealthpilot.datasets.templates --out examples
