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


def test_default_db_path_is_outside_repository(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DB_PATH", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    settings = Settings()
    assert settings.db_path == tmp_path / "home" / ".jobsearch" / "jobsearch.db"
    repo_root = Path(__file__).resolve().parents[1]
    assert not settings.db_path.resolve().is_relative_to(repo_root)


def test_empty_db_path_falls_back_to_default(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", "")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert Settings().db_path == tmp_path / "home" / ".jobsearch" / "jobsearch.db"


def test_cv_output_dir_defaults_outside_repository(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CV_OUTPUT_DIR", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert Settings().cv_output_dir == tmp_path / "home" / ".jobsearch" / "cv"
