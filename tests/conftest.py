import pytest

from app.db import connect
from app.seed import seed


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("ENFORCE_HOURS", "0")   # so tests pass at any time of day
    connection = connect(tmp_path / "test.db")
    seed(connection)
    yield connection
    connection.close()
