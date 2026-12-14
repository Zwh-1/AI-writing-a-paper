"""Small, additive indexes for proven hot queries; no source/history deletion."""
import re

INDEXES = {
    'code_units_snapshot_files_v1': "CREATE INDEX IF NOT EXISTS code_units_snapshot_files_v1 ON code_units(snapshot_id,parser_version) WHERE kind='file'",
    'sources_page_method_v1': 'CREATE INDEX IF NOT EXISTS sources_page_method_v1 ON sources(page_id,method)',
    'project_fact_unresolved_scope_v1': "CREATE INDEX IF NOT EXISTS project_fact_unresolved_scope_v1 ON generation_runs(project_id,json_extract(CASE WHEN json_valid(manifest) THEN manifest ELSE '{}' END,'$.project_fact_scope_hash'),created_at DESC) WHERE status IN ('sent','pending','outcome_unknown')",
}


def normalized(sql):
    # SQL keywords are case-insensitive; quoted values retain case and spaces.
    # Collapsing string literals could accept a different partial-index filter.
    tokens=re.findall(r"""'(?:''|[^'])*'|"(?:""|[^"])*"|\[[^\]]*\]|`(?:``|[^`])*`|\w+|\S""",sql.rstrip().rstrip(';'))
    words=[token if token[0] in "'\"[`" else token.casefold() for token in tokens]
    result=[];index=0
    while index<len(words):
        if words[index:index+3]==['if','not','exists']:index+=3
        else:result.append(words[index]);index+=1
    return ''.join(result)


def install(connection):
    # A short timeout lets initialization defer maintenance to the next launch.
    connection.execute('BEGIN IMMEDIATE')
    try:
        for name, sql in INDEXES.items():
            old = connection.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
            if old and normalized(old[0]) != normalized(sql):
                raise RuntimeError('Refusing to replace an index with a different definition: ' + name)
            connection.execute(sql)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
