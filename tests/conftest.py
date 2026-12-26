import pytest

from app.database import initialize_database


@pytest.fixture
def db(tmp_path):
    """A fresh temporary database; the shared one in data/ is never touched."""
    return initialize_database(tmp_path / "test.db")
