from __future__ import annotations

import json
import sqlite3

from aeyes.main import main
from aeyes.project import initialize_path


def test_project_verify_cli_emits_json_for_clean_database(tmp_path, capsys):
    database = tmp_path / "Movie project.aeyes"
    initialize_path(database)

    exit_code = main(["project", "verify", str(database), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["ok"] is True
    assert output["profile"] == "standard"
    assert output["database"] == str(database.resolve())


def test_project_verify_cli_returns_nonzero_for_invalid_database(tmp_path, capsys):
    database = tmp_path / "broken.aeyes"
    initialize_path(database)
    connection = sqlite3.connect(database)
    connection.execute("DROP TABLE schema_migration")
    connection.commit()
    connection.close()

    exit_code = main(["project", "verify", str(database), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert output["ok"] is False
    assert any(item["code"] == "SCHEMA_TABLE_MISSING" for item in output["findings"])


def test_project_verify_cli_does_not_create_missing_database(tmp_path, capsys):
    database = tmp_path / "missing.aeyes"

    exit_code = main(["project", "verify", str(database)])

    assert exit_code == 2
    assert not database.exists()
    assert "does not exist" in capsys.readouterr().err
