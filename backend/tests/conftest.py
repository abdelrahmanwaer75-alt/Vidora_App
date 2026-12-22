"""Test bootstrap.

The test process gets its own throwaway database and an extractor
configuration with every platform disabled, so a test can never reach
the network or depend on state left behind by an earlier run.
"""

import os
import tempfile
import uuid
from pathlib import Path

_TEST_ROOT = Path(tempfile.gettempdir()) / f"vidora-tests-{uuid.uuid4().hex}"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_ROOT / 'vidora-test.db'}"
os.environ["EXTRACTOR_PLATFORMS"] = ""
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("JWT_SECRET", "test-only-secret-that-is-longer-than-32-characters")

import pytest  # noqa: E402

from app.core.security import middleware  # noqa: E402
from app.db import Base, engine  # noqa: E402


@pytest.fixture(autouse=True)
def reset_local_rate_limit_state():
    middleware.rate_limiter._local.clear()
    yield
    middleware.rate_limiter._local.clear()


@pytest.fixture(autouse=True)
def isolated_database():
    """Every test starts from empty tables, whatever ran before it."""
    Base.metadata.create_all(engine)
    yield
    with engine.begin() as connection:
        for table in reversed(Base.metadata.sorted_tables):
            connection.execute(table.delete())


def pytest_sessionfinish(session, exitstatus):
    import shutil

    shutil.rmtree(_TEST_ROOT, ignore_errors=True)
