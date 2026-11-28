from aeyes.config import AppConfig


def test_config_directory_paths(tmp_path):
    config = AppConfig(data_dir=tmp_path)

    assert config.models_dir == tmp_path / "models"
    assert config.projects_dir == tmp_path / "projects"
    assert config.cache_dir == tmp_path / "cache"
    assert config.logs_dir == tmp_path / "logs"


def test_create_directories(tmp_path):
    config = AppConfig(data_dir=tmp_path)

    config.create_directories()

    assert config.models_dir.is_dir()
    assert config.projects_dir.is_dir()
    assert config.cache_dir.is_dir()
    assert config.logs_dir.is_dir()
