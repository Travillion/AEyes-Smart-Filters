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


def test_project_report_cli_emits_json_inventory(tmp_path, capsys):
    database = tmp_path / "Report Project.aeyes"
    initialize_path(database)
    connection = sqlite3.connect(database)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Alien')"
    )
    connection.commit()
    connection.close()

    exit_code = main(["project", "report", str(database), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert output["projects"][0]["name"] == "Alien"
    assert output["frames"]["canonical_frames"] == 0
    assert output["workflows"]["dsa_requests"] == {}


def test_project_report_cli_emits_human_summary(tmp_path, capsys):
    database = tmp_path / "report.aeyes"
    initialize_path(database)
    connection = sqlite3.connect(database)
    connection.execute(
        "INSERT INTO project(project_id,format_version,name) VALUES ('p',1,'Alien')"
    )
    connection.commit()
    connection.close()

    exit_code = main(["project", "report", str(database)])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Project: Alien (p)" in output
    assert "Frames: 0 canonical frame(s)" in output
    assert "Artifacts: 0 total" in output
