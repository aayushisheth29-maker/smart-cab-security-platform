"""Test configuration: run the API in local-dev mode (dev keys honoured) so the
suite works with a plain `pytest tests/` — production never honours these."""
import os
import tempfile

os.environ.setdefault("SMARTCAB_DEBUG", "true")
# Tests create users, rides, driver documents ... — keep that off any real data dir.
os.environ["PERSIST_DIR"] = tempfile.mkdtemp(prefix="smartcab_tests_")
# Never let a developer's real Razorpay keys leak into (or be used by) tests.
for _k in ("RAZORPAY_KEY_ID", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET"):
    os.environ.pop(_k, None)
