"""Rebuildable billing projections maintained in the source write transaction."""
import re
from .expense_ledger_read import FIELDS

TABLE = 'expense_manifest_cache_v1'


def expressions(value):
    paths = ','.join("'$." + name + "'" for name in FIELDS)
    presence = ','.join("json_type(" + value + ",'$." + name + "')" for name in FIELDS)
    return (f'CASE WHEN json_valid({value}) THEN json_extract({value},{paths}) END',
            f'CASE WHEN json_valid({value}) THEN json_array({presence}) END')


def definitions():
    values, presence = expressions('NEW.manifest')
    write = f'INSERT OR REPLACE INTO {TABLE}(run_id,billing_values,billing_presence) VALUES(NEW.id,{values},{presence});'
    return {
        TABLE: f'CREATE TABLE {TABLE}(run_id TEXT PRIMARY KEY,billing_values TEXT,billing_presence TEXT)',
        'expense_manifest_insert_v1': f'CREATE TRIGGER expense_manifest_insert_v1 AFTER INSERT ON generation_runs BEGIN {write} END',
        'expense_manifest_update_v1': f'CREATE TRIGGER expense_manifest_update_v1 AFTER UPDATE OF id,manifest ON generation_runs BEGIN DELETE FROM {TABLE} WHERE run_id=OLD.id; {write} END',
        'expense_manifest_delete_v1': f'CREATE TRIGGER expense_manifest_delete_v1 AFTER DELETE ON generation_runs BEGIN DELETE FROM {TABLE} WHERE run_id=OLD.id; END',
    }


def normalized(sql):
    return re.sub(r'\s+', '', str(sql).rstrip(';')).casefold()


def available():
    from . import db
    expected = definitions()
    found = db.rows('SELECT name,sql FROM sqlite_master WHERE name IN (' + ','.join('?' for _ in expected) + ')', list(expected))
    return len(found) == len(expected) and all(normalized(row['sql']) == normalized(expected[row['name']]) for row in found)


def manage(connection, remove=False):
    # Called only inside the existing idle-only maintenance transaction.
    expected = definitions()
    for name, sql in expected.items():
        old = connection.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
        if old and normalized(old[0]) != normalized(sql):
            raise RuntimeError('Refusing to modify a derived ledger object owned by another definition: ' + name)
    if remove:
        for name in reversed(expected):
            connection.execute('DROP ' + ('TABLE' if name == TABLE else 'TRIGGER') + ' IF EXISTS ' + name)
        return
    complete = all(connection.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone() for name in expected)
    if not complete and connection.execute('SELECT 1 FROM sqlite_master WHERE name=?', (TABLE,)).fetchone():
        connection.execute('DELETE FROM ' + TABLE)
    for name, sql in expected.items():
        if not connection.execute('SELECT 1 FROM sqlite_master WHERE name=?', (name,)).fetchone():
            connection.execute(sql)
    values, presence = expressions('g.manifest')
    connection.execute(f'''INSERT INTO {TABLE}(run_id,billing_values,billing_presence)
        SELECT g.id,{values},{presence} FROM generation_runs g
        WHERE NOT EXISTS(SELECT 1 FROM {TABLE} c WHERE c.run_id=g.id)''')
