"""Atomic forward-only migrations; never resets a newer user_version."""
import hashlib,sqlite3
from pathlib import Path

CURRENT=50
FILES=((4,'007_writing_foundation.sql'),(5,'008_writing_execution.sql'),(6,'009_writing_evaluation.sql'),(7,'010_writing_completion.sql'),(8,'012_evidence_knowledge.sql'),(9,'013_document_reading.sql'),(10,'014_graph_wiki.sql'),(11,'015_writing_integrity.sql'),(12,'016_writing_validation_indexes.sql'),(13,'017_expense_evidence.sql'),(14,'018_knowledge_operations.sql'),(15,'019_maintenance_retries.sql'),(16,'020_research_studio.sql'),(17,'021_integrated_resources.sql'),(18,'022_request_execution.sql'),(19,'023_ai_runtime.sql'),(20,'024_mcp_integration.sql'),(21,'025_langchain_optimization.sql'),(22,'026_mcp_free_providers.sql'),(23,'027_mcp_task_relations.sql'))

FILES=(*FILES,(24,'028_deepagents_runtime.sql'),(25,'029_deepagent_optimization.sql'),
       (26,'030_persistent_project_map.sql'),(27,'031_project_retrieval.sql'),
       (28,'032_project_index_fk_indexes.sql'),(29,'033_memory_context_protocol.sql'),
       (30,'034_capability_index.sql'),(31,'035_memory_learning.sql'),(32,'036_memory_integrity.sql'),(33,'037_paper_plans.sql'),(34,'038_task_graph_runtime.sql'),(35,'039_task_graph_backfill.sql'),(36,'040_cooperative_execution.sql'),(37,'041_literature_library.sql'),(38,'042_manuscript_delivery.sql'))


FILES=(*FILES,(40,'044_citation_planning.sql'),(41,'045_source_snapshot_review.sql'),(42,'046_project_evidence_closure.sql'),(43,'047_outline_workspace.sql'),(44,'048_paper_budgets.sql'),(45,'049_writing_live.sql'),(46,'050_outline_links.sql'),(47,'051_outline_contracts.sql'),(48,'052_project_evidence_review_events.sql'),(49,'053_outline_v2_completion.sql'),(50,'054_counting_rule_evidence.sql'))

def statements(script):
    pending=''
    for line in script.splitlines(keepends=True):
        pending+=line
        if sqlite3.complete_statement(pending):
            yield pending;pending=''
    if pending.strip():raise RuntimeError('迁移SQL未闭合')

def upgrade(connection):
    from .. import db
    version=connection.execute('PRAGMA user_version').fetchone()[0]
    if version>CURRENT:raise RuntimeError('数据库由更高版本创建')
    connection.commit()
    if 4<=version<CURRENT:
        target=Path(db.DB_PATH).parent/f'migration-before-writing-v{CURRENT}.sqlite3'
        if not target.exists():
            backup=sqlite3.connect(target)
            try:connection.backup(backup)
            finally:backup.close()
    if version<4:
        target=Path(db.DB_PATH).parent/'migration-before-writing-v4.sqlite3'
        if not target.exists():
            backup=sqlite3.connect(target)
            try:connection.backup(backup)
            finally:backup.close()
    connection.execute('CREATE TABLE IF NOT EXISTS schema_migrations(number INTEGER PRIMARY KEY,checksum TEXT NOT NULL,applied_at TEXT NOT NULL)')
    connection.commit()
    directory=Path(__file__).resolve().parents[2]/'migrations'
    for next_version,filename in sorted(FILES):
        content=(directory/filename).read_text(encoding='utf-8');sha=hashlib.sha256(content.encode()).hexdigest()
        old=connection.execute('SELECT checksum FROM schema_migrations WHERE number=?',(next_version,)).fetchone()
        if old:
            if old[0]!=sha:raise RuntimeError('已应用迁移内容被修改：'+filename)
            if next_version>version:raise RuntimeError('数据库版本与迁移日志不一致')
            continue
        if next_version<=version:raise RuntimeError('数据库缺少迁移校验记录')
        connection.execute('BEGIN IMMEDIATE')
        try:
            # The pre-merge v39 and canonical v44 budget scripts were byte-equivalent.
            # Retain both receipts without applying CREATE TABLE twice on old v40 snapshots.
            previous_budget = (next_version == 44 and filename == '048_paper_budgets.sql'
                and connection.execute('SELECT 1 FROM schema_migrations WHERE number=39 AND checksum=?',(sha,)).fetchone())
            if previous_budget:
                import re
                for statement in statements(content):
                    match=re.search(r'CREATE (?:TABLE|INDEX) (\w+)',statement,re.I)
                    alter=re.search(r'ALTER TABLE (\w+) ADD COLUMN (\w+)',statement,re.I)
                    row=match and connection.execute('SELECT sql FROM sqlite_master WHERE name=?',(match[1],)).fetchone()
                    if alter:
                        columns={item[1] for item in connection.execute(f'PRAGMA table_info({alter[1]})')}
                        if alter[2] in columns:continue
                    if not row:
                        raise RuntimeError('旧版篇幅预算结构与已登记迁移不符')
                    if match[0].upper().startswith('CREATE TABLE'):
                        def normalize(sql):
                            return re.sub(r'\s+',' ',re.sub(r'\s+',' ',sql.replace('IF NOT EXISTS ',''))).strip().rstrip(';')
                        if normalize(row[0])!=normalize(statement):
                            raise RuntimeError('旧版篇幅预算表结构与已登记迁移不符')
            else:
                for statement in statements(content):
                    # Some pre-release outline snapshots already contain these columns
                    # while still carrying schema version 50. Reconcile only the known
                    # additive 051 contract migration; do not rewrite its checksum.
                    if next_version == 47 and filename == '051_outline_contracts.sql':
                        import re
                        alter = re.search(r'ALTER TABLE (\w+) ADD COLUMN (\w+)', statement, re.I)
                        if alter and alter[2] in {row[1] for row in connection.execute(f'PRAGMA table_info({alter[1]})')}:
                            continue
                    connection.execute(statement)
            if connection.execute('PRAGMA foreign_key_check').fetchone():raise RuntimeError('迁移外键检查失败')
            connection.execute('INSERT INTO schema_migrations VALUES(?,?,?)',(next_version,sha,db.now()))
            connection.execute(f'PRAGMA user_version={next_version}')
            connection.commit();version=next_version
        except Exception:connection.rollback();raise
