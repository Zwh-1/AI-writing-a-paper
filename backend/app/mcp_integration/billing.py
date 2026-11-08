"""Separate tool ledger. Reservations and unknown charges survive recovery."""
from decimal import Decimal
import sqlite3
from .. import db, security
from .contracts import money, fail


def charge(pid, task_ids=None, currency=None, manifest_scope=None, task_or_scope=False):
    try:
        query = "SELECT e.*,c.task_id,c.budget_scope_json FROM mcp_cost_entries e JOIN mcp_calls c ON c.id=e.call_id WHERE e.project_id=? AND e.state IN ('reserved','unknown','settled')"
        args = [pid]
        entries = db.rows(query, args)
    except sqlite3.OperationalError as error:
        if 'no such table' in str(error): return Decimal(0)
        raise
    total = Decimal(0)
    for row in entries:
        matches = []
        if task_ids is not None: matches.append(row['task_id'] in task_ids)
        if manifest_scope:
            saved = db.loads(row['budget_scope_json'], {})
            matches.append(all(saved.get(key) == value for key, value in manifest_scope.items()))
        if matches and not (any(matches) if task_or_scope else all(matches)): continue
        if currency and row['currency'] != currency and money(row['amount_decimal']) != 0:
            fail('CURRENCY_CONFLICT', '项目与工具费用币种不一致，需登记换算依据后再执行', 409)
        total += money(row['amount_decimal'])
    return total


def reserve(pid, call, binding):
    policy = binding['policy']; amount = money(policy['price_per_call'])
    same = db.one('SELECT id FROM mcp_cost_entries WHERE call_id=? AND kind=\'reservation\'', (call['id'],))
    if same: return
    calls = db.one('SELECT COUNT(*) n FROM mcp_calls WHERE project_id=? AND binding_id=? AND task_id IS ? AND state NOT IN (\'denied\',\'budget_blocked\',\'cancelled_before_send\')', (pid, binding['id'], call['task_id']))['n']
    if calls > policy['max_calls']: fail('BUDGET_BLOCKED', '此服务的调用次数额度已用尽', 409)
    ledger = db.rows("SELECT e.amount_decimal,c.request_json FROM mcp_cost_entries e JOIN mcp_calls c ON c.id=e.call_id WHERE c.project_id=? AND c.binding_id=? AND e.state IN ('reserved','unknown','settled')", (pid, binding['id']))
    def matches(row):
        if not binding.get('price_operation'): return True
        operation = db.loads(row['request_json'], {}).get('operation', {})
        return operation.get('kind', '') + ':' + operation.get('name', '') == binding['price_operation']
    spent = sum((money(row['amount_decimal']) for row in ledger if matches(row)), Decimal(0))
    if spent + amount > money(policy['max_cost']): fail('BUDGET_BLOCKED', '此服务的金额额度不足', 409)
    from ..budget_usage import _charge
    project = security.require_project(pid)
    from ..expense_evidence import budget_currency
    currency = budget_currency(pid)
    if isinstance(currency, dict): currency = currency.get('currency', 'CNY')
    if amount and currency != policy['currency']: fail('CURRENCY_CONFLICT', '工具币种与项目预算不一致', 409)
    # _charge includes already-reserved MCP amounts; add this call only once.
    if Decimal(str(_charge(pid))) + amount > money(project['budget']): fail('BUDGET_BLOCKED', '项目总预算不足', 409)
    if call['task_id']:
        task = db.one('SELECT payload FROM tasks WHERE id=? AND project_id=?', (call['task_id'], pid))
        task_limit = db.loads(task['payload'], {}).get('budget_limit') if task else None
        if task_limit is not None and Decimal(str(_charge(pid, task_ids=[call['task_id']]))) + amount > money(task_limit):
            fail('BUDGET_BLOCKED', '当前任务预算不足', 409)
    scope = db.loads(call.get('budget_scope_json'), {})
    if scope.get('research_run_id'):
        from ..deepagent_runtime.journal import read
        research=db.one('SELECT policy_blob FROM deepagent_runs WHERE id=? AND project_id=?',(scope['research_run_id'],pid))
        limit=read(research['policy_blob']).get('budget_limit') if research else None
        if not research:fail('NOT_FOUND','研究预算域不存在',404)
        if limit is not None and Decimal(str(_charge(pid,manifest_scope={'research_run_id':scope['research_run_id']})))+amount>money(limit):fail('BUDGET_BLOCKED','研究模型与工具的共同费用上限不足',409)
    if scope.get('writing_session_id'):
        session = db.one('SELECT policy_json FROM writing_sessions WHERE id=? AND project_id=?', (scope['writing_session_id'], pid))
        limit = db.loads(session['policy_json'], {}).get('budget_limit') if session else None
        if limit is not None and Decimal(str(_charge(pid, manifest_scope={'writing_session_id': scope['writing_session_id']}))) + amount > money(limit):
            fail('BUDGET_BLOCKED', '当前写作会话预算不足', 409)
    db.execute('INSERT INTO mcp_cost_entries VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (db.uid(), pid, call['id'], None, 'reservation', str(amount), policy['currency'], 'reserved', policy['pricing_ref'], None, db.now()))


def finish(call_id, *, sent, completed):
    row = db.one("SELECT * FROM mcp_cost_entries WHERE call_id=? AND kind='reservation'", (call_id,))
    if not row: return
    # Only explicit zero-cost pricing can settle without an upstream invoice.
    state = 'released' if not sent else 'settled' if completed and money(row['amount_decimal']) == 0 else 'unknown'
    db.execute('UPDATE mcp_cost_entries SET state=? WHERE id=?', (state, row['id']))


def summary(pid, limit=500, offset=0):
    security.require_project(pid)
    if type(limit) is not int or not 1 <= limit <= 500 or type(offset) is not int or not 0 <= offset <= 1000000:
        fail('INVALID_PAGE', '账本每页1至500条，分页位置须为非负整数')
    entries = db.rows('SELECT id,call_id,kind,amount_decimal,currency,state,pricing_ref,created_at FROM mcp_cost_entries WHERE project_id=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?', (pid, limit, offset))
    amounts = {}
    for row in db.rows("SELECT amount_decimal,currency,state FROM mcp_cost_entries WHERE project_id=? AND state IN ('reserved','unknown','settled')", (pid,)):
        key = row['currency'] + ':' + row['state']; amounts[key] = str(money(amounts.get(key, '0')) + money(row['amount_decimal']))
    counts = db.one("SELECT COUNT(*) total,COUNT(DISTINCT CASE WHEN state='unknown' THEN call_id END) unknown_calls FROM mcp_cost_entries WHERE project_id=?", (pid,))
    return {'entries': entries, 'totals': amounts, 'unknown_calls': counts['unknown_calls'], 'total_entries': counts['total'],
            'totals_scope': 'all_project_entries', 'offset': offset, 'limit': limit,
            'next_offset': offset + len(entries) if offset + len(entries) < counts['total'] else None}


def settle(pid, call_id, body):
    """A user-supplied invoice settles cost only, never an unknown remote effect."""
    from . import registry
    from .contracts import canonical, digest
    if set(body) != {'amount', 'currency', 'receipt_id', 'evidence', 'expected_reservation_id'}:
        fail('INVALID_RECEIPT', '需要金额、币种、凭据ID、原始依据和预留记录ID')
    amount = money(body['amount']); currency = body['currency']
    if currency not in ('CNY', 'USD') or not isinstance(body['receipt_id'], str) or not 1 <= len(body['receipt_id']) <= 200:
        fail('INVALID_RECEIPT', '凭据编号或币种无效')
    if not isinstance(body['evidence'], dict) or not body['evidence'] or len(canonical(body['evidence']).encode()) > 128000:
        fail('INVALID_RECEIPT', '需提供可核对的账单依据')
    with db.transaction():
        call = registry.owned('mcp_calls', pid, call_id)
        reservation = db.one("SELECT * FROM mcp_cost_entries WHERE project_id=? AND call_id=? AND kind='reservation'", (pid, call_id))
        if not reservation or reservation['id'] != body['expected_reservation_id'] or currency != reservation['currency']:
            fail('REVISION_CONFLICT', '币种或预留记录不匹配', 409)
        if call['state'] in ('prepared', 'reserved', 'sending', 'response_received'): fail('CALL_BUSY', '调用仍在处理，暂不能结算', 409)
        directory = registry.owned('mcp_catalogs', pid, call['catalog_id'])
        revision = registry.owned('mcp_server_revisions', pid, directory['server_revision_id'])
        receipt = digest([revision['server_id'], db.loads(revision['config_json'], {}).get('account_fingerprint'), body['receipt_id']])
        evidence = security.put_blob(canonical(body['evidence']).encode('utf-8'))
        prior = db.one("SELECT * FROM mcp_cost_entries WHERE project_id=? AND (remote_receipt=? OR (call_id=? AND kind='actual'))", (pid, receipt, call_id))
        if prior:
            if prior['call_id'] != call_id or prior['remote_receipt'] != receipt or money(prior['amount_decimal']) != amount or prior['pricing_ref'] != 'user-invoice:' + evidence:
                fail('RECEIPT_CONFLICT', '同一调用或账单已经按不同金额/依据结算', 409)
            return prior
        identity = db.uid()
        db.execute('INSERT INTO mcp_cost_entries VALUES(?,?,?,?,?,?,?,?,?,?,?)', (identity, pid, call_id, None, 'actual', str(amount), currency, 'settled', 'user-invoice:' + evidence, receipt, db.now()))
        db.execute("UPDATE mcp_cost_entries SET state='released' WHERE id=?", (reservation['id'],))
        db.audit(pid, 'mcp_cost_receipt_imported', {'call_id': call_id, 'receipt_blob': evidence, 'verification': 'user_supplied_not_independently_verified'})
    return db.one('SELECT * FROM mcp_cost_entries WHERE id=?', (identity,))
