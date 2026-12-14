"""One stream recorder for standard and agent transports. Only project prose from known JSON paths."""
import json
import time
from . import db
from .ai_runtime.telemetry import record

KINDS = ('write', 'write_paper', 'write_paper_review', 'agent_step')
PROSE = ('draft', 'argument_unit', 'translate', 'evidence_revision')


class ParagraphReader:
    """Incremental JSON lexer. Discard malformed tails and never project arbitrary text fields."""
    def __init__(self):
        self.stack = []
        self.token = None
        self.escape = ''
        self.high = None
        self.started = self.stopped = self.written = False
        self.scalar = ''

    def feed(self, data):
        output = []
        try:
            for ch in data:
                if self.stopped:
                    break
                if self.token:
                    self.string(ch, output)
                elif self.scalar and ch not in ',]} \r\n\t':
                    self.scalar += ch
                    if len(self.scalar) > 128: raise ValueError
                else:
                    if self.scalar:
                        json.loads(self.scalar)
                        self.scalar = ''
                    if ch not in ' \r\n\t': self.structural(ch)
        except (ValueError, IndexError, TypeError):
            self.stopped = True
        return ''.join(output)

    def structural(self, ch):
        if not self.started:
            if ch != '{': raise ValueError
            self.started = True
            self.stack.append(['{', 'key', None, 'root'])
            return
        frame = self.stack[-1]
        container, expect, key, role = frame
        if ch in ']}':
            if (ch == '}') != (container == '{') or expect == 'colon': raise ValueError
            self.stack.pop()
            self.stopped = not self.stack
        elif expect == 'comma':
            if ch != ',': raise ValueError
            frame[1] = 'key' if container == '{' else 'value'
        elif expect == 'key':
            if ch != '"': raise ValueError
            self.token = 'key'
            frame[2] = ''
        elif expect == 'colon':
            if ch != ':': raise ValueError
            frame[1] = 'value'
        else:
            frame[1] = 'comma'
            if ch in '[{':
                if len(self.stack) >= 96: raise ValueError
                child = ('paragraphs' if role == 'root' and key == 'paragraphs' and ch == '[' else
                         'paragraph' if role == 'paragraphs' and ch == '{' else 'other')
                self.stack.append([ch, 'key' if ch == '{' else 'value', None, child])
            elif ch == '"':
                self.token = 'text' if role == 'paragraph' and key == 'text' else 'skip'
                self.separator = self.written
            elif ch in '-0123456789ntf': self.scalar = ch
            else: raise ValueError

    def string(self, ch, output):
        if self.escape:
            self.escape += ch
            if self.escape.startswith('\\u') and len(self.escape) < 6: return
            ch = json.loads('"' + self.escape + '"')
            self.escape = ''
        elif ch == '\\':
            self.escape = ch
            return
        elif ch == '"':
            if self.high is not None: raise ValueError
            if self.token == 'key': self.stack[-1][1] = 'colon'
            self.token = None
            return
        elif ord(ch) < 32: raise ValueError
        if self.high is not None:
            if not 0xdc00 <= ord(ch) <= 0xdfff: raise ValueError
            ch = chr(0x10000 + (self.high - 0xd800) * 1024 + ord(ch) - 0xdc00)
            self.high = None
        elif 0xd800 <= ord(ch) <= 0xdbff:
            self.high = ord(ch)
            return
        elif 0xdc00 <= ord(ch) <= 0xdfff: raise ValueError
        if self.token == 'key':
            if len(self.stack[-1][2]) < 32: self.stack[-1][2] += ch
        elif self.token == 'text':
            if self.separator: output.append('\n\n')
            self.separator = False
            self.written = True
            output.append(ch)


def stage(state):
    m = state['manifest']
    if m.get('structured_json_attempt') or m.get('prior_json_error'): return 'format_repair'
    return m.get('writing_stage') or m.get('stage') or m.get('operation') or state['task']['kind']


def mark(state, kind, payload=None, seq=None, stamp=None):
    # The raw chunk is authoritative. A broken observer must not trigger a resend.
    try:
        _index(state, kind, payload, seq, stamp)
    except Exception:
        import logging
        logging.getLogger(__name__).warning('Writing index unavailable (%s)', kind)


def _index(state, kind, payload, seq, stamp):
    task = state['task']
    if task['kind'] not in KINDS: return
    m = state['manifest']
    attempt = state.get('active') or state.get('last') or {}
    db.execute('''INSERT INTO writing_events(task_id,epoch,run_id,attempt_id,section_id,stage,kind,seq,payload,created_at)
                  VALUES(?,?,?,?,?,?,?,?,?,?)''', (task['id'], task.get('attempt', 0), state['run_id'], attempt.get('id'),
                  m.get('section_id') or (m.get('writing_state') or {}).get('section_id'), stage(state), kind, seq,
                  db.dumps(payload) if payload is not None else None, stamp or db.now()))


def measure(state, kind, start, **extra):
    if start is None: return
    value = state.get('active') or state.get('last') or {}
    record(state['task'], stage(state), kind, 'failed' if extra.get('error_phase') else 'completed', (time.perf_counter() - start) * 1000,
           run_id=state['run_id'], intent_id=state['id'], attempt_id=value.get('id'),
           section_id=state['manifest'].get('section_id'), model=value.get('model'), protocol=value.get('protocol'), **extra)


class CredentialMask:
    """Hold only a suffix that could become a configured credential in the next delta."""
    def __init__(self):
        from . import security, provider
        keys = { (provider._REQUEST.get() or {}).get('key') }
        for profile in ('', 'material-summary', 'gpt-fallback', 'image-generation'):
            try: keys.add(security.get_key(profile) if profile else security.get_key())
            except (OSError, ValueError, RuntimeError): pass
        self.keys = sorted(filter(None, keys), key=len, reverse=True)
        self.pending = ''

    def feed(self, text, final=False):
        value, self.pending = self.pending + text, ''
        for key in self.keys:
            value = value.replace(key, '[已隐藏密钥]')
        if not final:
            size = max((n for key in self.keys for n in range(min(len(value),len(key)-1),0,-1)
                        if value.endswith(key[:n])), default=0)
            if size: value, self.pending = value[:-size], value[-size:]
        return value


def append(text):
    from . import provider, tasks, request_execution
    state = request_execution._SCOPE.get()
    if state is None: return
    task, rid = state['task'], state['run_id']
    attempt = state.get('active') or state.setdefault('untracked', {})
    start = attempt.get('http_started')
    stamp = db.now()
    first = bool(text.strip()) and not attempt.get('content')
    projected = ''
    if task['kind'] in KINDS and stage(state) in PROSE:
        if 'reader' not in attempt: attempt['reader'] = ParagraphReader()
        if 'mask' not in attempt: attempt['mask'] = CredentialMask()
        reader = attempt['reader']
        projected = attempt['mask'].feed(reader.feed(text), final=reader.token != 'text')
    with db.transaction() as c:
        live = c.execute('SELECT cancel_requested,attempt,status FROM tasks WHERE id=?', (task['id'],)).fetchone()
        if tasks.STOP.is_set() or not live or live['cancel_requested'] or live['attempt'] != task.get('attempt', live['attempt']) or live['status'] not in ('running','queued') or (task['kind'] in KINDS and live['status']!='running'):
            raise provider.ProviderError('已停止本地接收，远端费用待核对', unknown=True)
        if 'seq' not in state:
            state['seq'] = c.execute('SELECT COALESCE(MAX(seq),0) FROM stream_chunks WHERE run_id=?', (rid,)).fetchone()[0]
        state['seq'] += 1
        c.execute('INSERT INTO stream_chunks VALUES(?,?,?,?,?)', (rid, state['seq'], text, 'upstream_delta', stamp))
        if first:
            attempt['content'] = True
            mark(state, 'first_content', stamp=stamp)
            measure(state, 'first_model_content', start)
        if projected:
            # Point at ordinary chunks. Store only transformed boundary fragments.
            mark(state, 'content_delta', None if projected == text else projected, state['seq'], stamp)
            if projected.strip() and not attempt.get('preview'):
                attempt['preview'] = True
                measure(state, 'first_preview', start)
        attempt['last_content_at'] = stamp
        attempt['characters'] = attempt.get('characters', 0) + len(text)
