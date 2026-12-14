"""Compact, read-scoped expense projections; historical calls stay untouched."""
from contextlib import contextmanager
from contextvars import ContextVar
from . import db

FIELDS = ('provider', 'actual_provider', 'provider_snapshot',
          'actual_provider_credential_hash', 'credential_hash', 'pool_used', 'pool_endpoint',
          'cost_evidence', 'expense_unverified_closure', 'billing_interval_proof',
          'transport_failure', 'transport_failure_audit', 'client_request_id', 'response_evidence')
_PROOFS = ContextVar('expense_read_proofs', default=None)


@contextmanager
def proof_scope():
    # A cache lives only for this read, so new receipts, changed tariffs and
    # tampered files are rechecked by the next request, including exports.
    token = _PROOFS.set({'sources': {}, 'audits': {}})
    try:
        yield
    finally:
        _PROOFS.reset(token)


def source(cfg, credential, resolve):
    cache = _PROOFS.get()
    if cache is None:
        return resolve(cfg, credential)
    key = db.dumps([credential, 'image_price' in cfg, {k: cfg.get(k) for k in (
        'base_url', 'model', 'currency', 'input_price', 'output_price', 'image_price','image_input_price_upper_bound',
        'expense_pricing_basis', 'pricing_evidence')}])
    if key not in cache['sources']:
        cache['sources'][key] = resolve(cfg, credential)
    return cache['sources'][key]


def pricing_audits(pid, captured):
    cache = _PROOFS.get()
    key = (pid, captured)
    if cache is not None and key in cache['audits']:
        return cache['audits'][key]
    result = []
    for row in db.rows("""SELECT id,detail FROM audit WHERE project_id=?
        AND action='autopilot_scoped_reference_pricing' AND json_valid(detail)
        AND json_extract(detail,'$.evidence.captured_at')=?""", (pid, captured)):
        saved = db.loads(row['detail'], {})
        members = {}
        for item in saved.get('updated_completed_run_estimates', []):
            members.setdefault(item.get('id'), []).append(item.get('estimate'))
        result.append((row['id'], saved, members))
    if cache is not None:
        cache['audits'][key] = result
    return result


def runs(pid):
    # Multi-path json_extract parses the large manifest once inside SQLite and
    # returns only billing fields, never the saved prompts or response bodies.
    from . import expense_ledger_cache as cache
    values, presence = cache.expressions('g.manifest')
    join = ''
    if cache.available():
        join = f'LEFT JOIN {cache.TABLE} c ON c.run_id=g.id'
        values = f'CASE WHEN c.run_id IS NOT NULL THEN c.billing_values ELSE {values} END'
        presence = f'CASE WHEN c.run_id IS NOT NULL THEN c.billing_presence ELSE {presence} END'
    query = f"""SELECT g.id,g.task_id,g.project_id,g.status,g.model,g.protocol,
        g.usage,g.cost,g.reserved,g.remote_id,g.error,g.created_at,g.budget_charge,
        t.kind AS task_kind,
        {values} AS billing_values, {presence} AS billing_presence
        FROM generation_budget_usage g {join} LEFT JOIN tasks t ON t.id=g.task_id
        WHERE g.project_id=? ORDER BY g.created_at DESC,g.id"""
    for row in db.rows(query, (pid,)):
        values = db.loads(row.pop('billing_values'), [])
        present = db.loads(row.pop('billing_presence'), [])
        # Missing and explicitly null actual identities have different meanings.
        row['manifest'] = {name: value for name, value, kind in zip(FIELDS, values, present) if kind is not None}
        yield row


def summary_id(row):
    from hashlib import sha256
    identity = row['provider_identity']
    key = [row['kind'], row['currency'], row['base_url'], row['model'],
           identity['source'], identity['effective'].get('protocol'),
           identity['effective'].get('credential_hash')]
    return sha256(db.dumps(key).encode()).hexdigest()[:24]


def grouped(rows):
    from decimal import Decimal
    groups = {}
    for row in rows:
        key = summary_id(row)
        group = groups.setdefault(key, {
            'summary_id': key, 'kind': row['kind'], 'label': row['label'],
            'model': row['model'], 'base_url': row['base_url'], 'currency': row['currency'],
            'count': 0, 'gap_count': 0, 'unknown_amount_count': 0,
            'budget_occupation': Decimal(0), 'known_amount': Decimal(0),
            'first_at': row['created_at'], 'last_at': row['created_at'], 'statuses': {},
        })
        group['count'] += 1
        group['gap_count'] += bool(row['gaps'])
        group['budget_occupation'] += Decimal(str(row['budget_occupation']))
        if row['amount'] is None:
            group['unknown_amount_count'] += 1
        else:
            group['known_amount'] += Decimal(str(row['amount']))
        group['first_at'] = min(group['first_at'], row['created_at'])
        group['last_at'] = max(group['last_at'], row['created_at'])
        group['statuses'][row['status']] = group['statuses'].get(row['status'], 0) + 1
    return [{**g, 'budget_occupation': float(g['budget_occupation']),
             'known_amount': float(g['known_amount'])} for g in groups.values()]


def account_runs():
    """Compare account-wide request scope without loading stored prompts/bodies."""
    from . import expense_ledger_cache as cache
    values,presence=cache.expressions('g.manifest');join=''
    if cache.available():
        join=f'LEFT JOIN {cache.TABLE} c ON c.run_id=g.id'
        values=f'CASE WHEN c.run_id IS NOT NULL THEN c.billing_values ELSE {values} END'
        presence=f'CASE WHEN c.run_id IS NOT NULL THEN c.billing_presence ELSE {presence} END'
    rows=db.rows(f"""SELECT g.id,g.task_id,g.project_id,g.status,g.model,g.protocol,
        g.usage,g.cost,g.reserved,g.remote_id,g.error,g.created_at,t.kind,
        {values} AS billing_values,{presence} AS billing_presence
        FROM generation_runs g JOIN tasks t ON t.id=g.task_id {join} ORDER BY g.created_at""")
    for row in rows:
        values=db.loads(row.pop('billing_values'),[]);present=db.loads(row.pop('billing_presence'),[])
        row['manifest']={name:value for name,value,kind in zip(FIELDS,values,present) if kind is not None}
        yield row
