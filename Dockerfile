# WealthPilot - reproducible container for the full 50-client x 504-day simulation.
#   docker build -t wealthpilot .
#   docker run --rm wealthpilot                                  # run; prints the summary
#   mkdir -p out && docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/out:/app/out" wealthpilot
#                                                                  # ...and keep report.json + audit JSONL
#   docker run --rm wealthpilot python -m pytest -m "not e2e"   # test suite inside the image
#
# Base image pinned by digest (python:3.12-slim, CPython 3.12.16, multi-arch index).
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src

WORKDIR /app

# The application is stdlib-only; the lock pins (with SHA-256 hashes) the test tools.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY pyproject.toml ./
COPY config ./config
COPY src ./src
COPY tests ./tests
COPY examples ./examples

# Output directory (a mount point). The image deliberately runs as root by default: with a
# dedicated non-root user, a plain `docker run -v "$PWD/out:/app/out" ...` failed with
# "Permission denied" whenever the host directory was not writable by that uid (see AI audit log).
# Pass `--user "$(id -u):$(id -g)"` to run unprivileged and get output files owned by you.
RUN mkdir -p /app/out && chmod 0777 /app/out

CMD ["python", "-m", "wealthpilot.run", "--out", "/app/out"]
