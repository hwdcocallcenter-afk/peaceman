"""The test suite can never open, read or modify the live SmartCamira database (see the guard at the top of conftest.py). Nothing here touches the live file: the checks use paths only."""
import os
from pathlib import Path

import pytest

from app import db as dbm
from app.config import settings
from conftest import LIVE_DATA_DIR

LIVE_DB = LIVE_DATA_DIR / "demo_multiorg.db"


def test_the_default_database_of_a_test_run_is_not_in_the_live_data_folder():
    # conftest points DATABASE_PATH at a throw-away folder before the application is imported; individual tests patch their own temporary file on top of it
    p = Path(os.environ["DATABASE_PATH"]).resolve()
    assert LIVE_DATA_DIR not in (p, *p.parents) and p.name == "never-the-live-database.db"
    assert os.environ["DATABASE_URL"] == "" and not settings.database_url, "no Postgres / external database is configured for tests"


def test_opening_any_database_in_the_live_data_folder_is_refused_before_anything_is_opened(monkeypatch):
    opened = []
    monkeypatch.setattr(dbm, "_engine", None)
    for target in (LIVE_DB, LIVE_DATA_DIR / "backups" / "any-backup.db", LIVE_DATA_DIR / "new-file.db"):
        with pytest.raises(RuntimeError, match="live data folder"):
            dbm.init_engine(target)
    monkeypatch.setattr(settings, "database_path", LIVE_DB)  # even the setting itself pointing at the live file cannot be used
    with pytest.raises(RuntimeError, match="live data folder"):
        dbm.init_engine()
    assert dbm._engine is None and opened == [], "no engine was created for the live file"


def test_the_live_database_path_is_not_the_one_the_settings_resolve_to_by_default():
    # the real configuration (.env) still names the live file; the test run must not be using it
    assert settings.database_path.resolve() != LIVE_DB.resolve()
