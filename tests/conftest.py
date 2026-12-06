import os

from hypothesis import HealthCheck, settings

# Deterministic Hypothesis runs: same examples every time, no example database.
settings.register_profile(
    "ci", derandomize=True, database=None, deadline=None, max_examples=300,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile("stress", derandomize=False, database=None, deadline=None, max_examples=3000)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
