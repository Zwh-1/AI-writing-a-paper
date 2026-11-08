import sqlite3
from test_workbench import client
from app import db
from app.writing_agent import migrations


def test_v19_upgrade_creates_mcp_tables_atomically_and_repeated_start_is_safe(client, tmp_path, monkeypatch):
    # Build a real v19 database using the unmodified v4-v19 SQL history.
    old_path = tmp_path / 'prior' / 'workbench.sqlite3'; old_path.parent.mkdir()
    monkeypatch.setattr(db, 'DB_PATH', old_path)
    current, files = migrations.CURRENT, migrations.FILES
    monkeypatch.setattr(migrations, 'CURRENT', 19)
    monkeypatch.setattr(migrations, 'FILES', [(version, path) for version, path in files if version <= 19])
    db.init()
    with db.connect() as connection:
        assert connection.execute('PRAGMA user_version').fetchone()[0] == 19
        assert not connection.execute("SELECT name FROM sqlite_master WHERE name='mcp_calls'").fetchone()
    monkeypatch.setattr(migrations, 'CURRENT', current)
    monkeypatch.setattr(migrations, 'FILES', files)
    db.init(); db.init()
    with db.connect() as connection:
        assert connection.execute('PRAGMA user_version').fetchone()[0] == current
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='mcp_calls'").fetchone()
        assert not connection.execute('PRAGMA foreign_key_check').fetchall()
        assert {'task_id', 'lease_epoch'} <= {row[1] for row in connection.execute('PRAGMA table_info(mcp_auth_sessions)')}
    backup = sqlite3.connect(old_path.parent / f'migration-before-writing-v{current}.sqlite3')
    try: assert backup.execute('PRAGMA user_version').fetchone()[0] == 19
    finally: backup.close()
