from pathlib import Path

from jobsearch import __version__
from jobsearch.config import Settings


def test_version():
    assert __version__ == "0.1.0"


def test_settings_from_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # make sure no real .env is picked up
    monkeypatch.setenv("CV_MASTER_PATH", str(tmp_path / "cv.md"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    settings = Settings()
    assert settings.cv_master_path == tmp_path / "cv.md"
    assert settings.db_path == tmp_path / "test.db"
    assert settings.config_path == Path("config.yaml")
