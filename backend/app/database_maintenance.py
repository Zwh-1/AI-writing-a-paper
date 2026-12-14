"""Reclaim generated navigation only, retaining raw snapshots and cited files."""
from .source_scope import generated_path


def prepare_generated_cleanup(connection):
    connection.execute('DROP TABLE IF EXISTS temp.generated_files')
    connection.execute('DROP TABLE IF EXISTS temp.generated_units')
    connection.execute('DROP TABLE IF EXISTS temp.generated_origins')
    connection.execute('CREATE TEMP TABLE generated_files(snapshot_id TEXT,relative_path TEXT,PRIMARY KEY(snapshot_id,relative_path)) WITHOUT ROWID')
    candidates = [(row[0],row[1]) for row in connection.execute(
        'SELECT snapshot_id,relative_path FROM repository_snapshot_files') if generated_path(row[1])]
    connection.executemany('INSERT INTO generated_files VALUES(?,?)', candidates)
    # References remain readable from raw snapshot blobs; preserve their
    # navigation too so no historical citation loses a symbol or relation.
    connection.execute("""DELETE FROM generated_files WHERE EXISTS (
        SELECT 1 FROM evidence_items e WHERE e.origin_type='code'
        AND e.origin_id=generated_files.snapshot_id AND json_valid(e.locator_json)
        AND json_extract(e.locator_json,'$.path')=generated_files.relative_path)""")
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ('project_reading_receipts', 'capability_code_paths'):
        if table in tables:
            # Both are durable records of paths actually used by the project.
            connection.execute('DELETE FROM generated_files WHERE EXISTS (SELECT 1 FROM '+table+' r '
                'WHERE r.snapshot_id=generated_files.snapshot_id AND r.relative_path=generated_files.relative_path)')
    connection.execute('CREATE TEMP TABLE generated_origins(id TEXT PRIMARY KEY) WITHOUT ROWID')
    connection.execute('''INSERT INTO generated_origins SELECT u.id FROM generated_files f
        JOIN code_units u ON u.snapshot_id=f.snapshot_id AND u.relative_path=f.relative_path''')
    connection.execute('CREATE TEMP TABLE generated_units(id TEXT PRIMARY KEY) WITHOUT ROWID')
    connection.execute("""INSERT INTO generated_units SELECT u.id FROM generated_files f
        JOIN code_units u ON u.snapshot_id=f.snapshot_id AND u.relative_path=f.relative_path WHERE u.kind!='file'""")
    # Refuse a schema extension with additional unit foreign keys that this
    # maintenance operation has not been taught to preserve.
    for table in tables:
        quoted='"'+table.replace('"','""')+'"'
        for fk in connection.execute('PRAGMA foreign_key_list('+quoted+')'):
            target=fk[2].casefold()
            if target=='code_units' and (table.casefold()!='code_edges' or fk[3].casefold() not in ('from_unit_id','to_unit_id')):
                raise RuntimeError('Unrecognized code-unit reference in '+table)
            if target=='code_edges':
                raise RuntimeError('Unrecognized code-edge reference in '+table)
    return {
        'generated_files': len(candidates),
        'protected_files': len(candidates)-connection.execute('SELECT count(*) FROM generated_files').fetchone()[0],
        'removable_units': connection.execute('SELECT count(*) FROM generated_units').fetchone()[0],
        'removable_edges': connection.execute('SELECT count(*) FROM code_edges WHERE from_unit_id IN (SELECT id FROM generated_origins)').fetchone()[0],
        'file_markers_retained': True,
    }


def prune_generated_navigation(connection):
    # The caller owns one write transaction, after a verified backup. File
    # markers make old snapshot completeness checks continue to work.
    if not connection.in_transaction:
        raise RuntimeError('Cleanup requires an explicit write transaction')
    edges=connection.execute('DELETE FROM code_edges WHERE from_unit_id IN (SELECT id FROM generated_origins)').rowcount
    targets=connection.execute("UPDATE code_edges SET to_unit_id=NULL,resolution_state='generated_target_excluded' "
        'WHERE to_unit_id IN (SELECT id FROM generated_units)').rowcount
    units=connection.execute('DELETE FROM code_units WHERE id IN (SELECT id FROM generated_units)').rowcount
    return {'removed_edges':edges,'removed_units':units,'retained_edges_with_excluded_target':targets}
