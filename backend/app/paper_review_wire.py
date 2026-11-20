"""Losslessly share repeated complete JSON values in native full-paper reviews."""
from collections import Counter
from copy import deepcopy
import hashlib
import json

FIELD = '_paper_review_wire'
REF = '_paper_review_value_ref'
RECORD = '_pr'
SCHEMA = 'paper.review.exact_values.v1'


def _encoded(value, preserve_order=False):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=not preserve_order)


def _hash(value, preserve_order=False):
    return hashlib.sha256(_encoded(value, preserve_order).encode('utf-8')).hexdigest()


def _pointer(path):
    return '/' + '/'.join(str(part).replace('~', '~0').replace('/', '~1') for part in path)


def _pack_records(payload, values, preserve_order=False):
    """Keep OCR coordinates exactly while writing repeated field names once."""
    counts = Counter()
    def count(value):
        if isinstance(value, dict):
            if RECORD in value:
                return
            if len(value) > 1:
                counts[tuple(value) if preserve_order else tuple(sorted(value))] += 1
            for child in value.values():
                count(child)
        elif isinstance(value, list):
            for child in value:
                count(child)
    count(payload)
    for record in values:
        count(record['value'])
    layouts = []
    indices = {}
    def pack(value):
        if isinstance(value, dict):
            if RECORD in value:
                return {RECORD: ['literal', deepcopy(value)]}
            fields = tuple(value) if preserve_order else tuple(sorted(value))
            children = {key: pack(child) for key, child in value.items()}
            if len(fields) > 1 and counts[fields] >= 3:
                index = indices.get(fields, len(layouts))
                encoded = {RECORD: [index, *[children[key] for key in fields]]}
                if len(_encoded(encoded)) < len(_encoded(children)):
                    if fields not in indices:
                        indices[fields] = index
                        layouts.append(list(fields))
                    return encoded
            return children
        if isinstance(value, list):
            return [pack(child) for child in value]
        return value
    result = pack(payload)
    shared = [{**record, 'value': pack(record['value'])} for record in values]
    return result, shared, layouts


def compact(payload, *, preserve_order=False):
    """No source removal, text truncation, condition merging or capacity change."""
    if FIELD in payload:
        return deepcopy(payload)
    counts = Counter()
    def count(value):
        if isinstance(value, (dict, list)):
            serialized = _encoded(value, preserve_order)
            if len(serialized.encode('utf-8')) >= 512:
                counts[serialized] += 1
            for child in value.values() if isinstance(value, dict) else value:
                count(child)
    count(payload)
    values = []
    indices = {}
    references = {}
    def walk(value, path):
        if isinstance(value, (dict, list)):
            serialized = _encoded(value, preserve_order)
            copies = counts[serialized]
            if path and copies > 1 and len(serialized.encode('utf-8')) * (copies - 1) > 100 * copies + 160:
                if serialized not in indices:
                    indices[serialized] = len(values)
                    values.append({'value': deepcopy(value), 'sha256': _hash(value, preserve_order)})
                index = indices[serialized]
                references[_pointer(path)] = index
                return {REF: index}
            if isinstance(value, dict):
                return {key: walk(child, (*path, key)) for key, child in value.items()}
            return [walk(child, (*path, index)) for index, child in enumerate(value)]
        return value
    view = walk(payload, ())
    if not references:
        return deepcopy(payload)
    view, values, layouts = _pack_records(view, values, preserve_order)
    view[FIELD] = {'schema': SCHEMA, 'references': references, 'values': values, 'record_fields': layouts,
                   'original_sha256': _hash(payload, preserve_order), 'preserve_object_order': preserve_order,
                   'meaning': '本字段只共享逐字相同的完整JSON值，不删除任何原文或定位元数据。'
                   'references的JSON Pointer标识本请求中实际替换的位置；该位置的'
                   '_paper_review_value_ref整数指向values中对应序号的完整value。'
                   '先按位置还原，再逐段核验。数组位置、来源编号、原文范围、规则条件、'
                   '强弱、用途和限制均保持原样；相同值不合并来源身份或提升支持状态。'
                   '未列在references的位置即为原始字面值，不解释其中的同名字段。'
                   'OCR等对象的重复键名仅写一次：{_pr:[整数序号,值1,...]}按record_fields相应序号'
                   '的完整字段名逐项恢复对象，顺序和值不变；{_pr:[literal,对象]}恢复该原始字面对象。'
                   '先恢复_pr对象（包括values内的对象），再按references恢复完整值。'}
    if len(_encoded(view).encode('utf-8')) >= len(_encoded(payload).encode('utf-8')):
        return deepcopy(payload)
    if expand(view) != payload:
        raise ValueError('Full-paper wire sharing did not preserve its complete input')
    return view


def expand(view):
    if FIELD not in view:
        return deepcopy(view)
    meta = view[FIELD]
    if not isinstance(meta, dict) or meta.get('schema') != SCHEMA:
        raise ValueError('Unknown full-paper wire schema')
    references, values = meta.get('references'), meta.get('values')
    preserve_order = meta.get('preserve_object_order', False)
    if type(preserve_order) is not bool:
        raise ValueError('Invalid full-paper object order contract')
    if not isinstance(references, dict) or not isinstance(values, list):
        raise ValueError('Invalid full-paper wire reference table')
    layouts = meta.get('record_fields', [])
    if (not isinstance(layouts, list) or any(not isinstance(row, list) or len(row) != len(set(row))
            or any(not isinstance(key, str) for key in row) for row in layouts)):
        raise ValueError('Invalid full-paper record field table')
    def unpack(value):
        if isinstance(value, dict):
            if set(value) == {RECORD}:
                record = value[RECORD]
                if not isinstance(record, list) or not record:
                    raise ValueError('Invalid full-paper packed record')
                if record[0] == 'literal':
                    if len(record) != 2 or not isinstance(record[1], dict):
                        raise ValueError('Invalid full-paper literal escape')
                    return deepcopy(record[1])
                index = record[0]
                if type(index) is not int or not 0 <= index < len(layouts) or len(record) != len(layouts[index]) + 1:
                    raise ValueError('Invalid full-paper packed record fields')
                return {key: unpack(child) for key, child in zip(layouts[index], record[1:])}
            return {key: unpack(child) for key, child in value.items()}
        if isinstance(value, list):
            return [unpack(child) for child in value]
        return value
    values = [{**record, 'value': unpack(record['value'])} for record in values]
    seen = set()
    def restore(value, path):
        pointer = _pointer(path)
        if pointer in references:
            index = references[pointer]
            if (type(index) is not int or not 0 <= index < len(values)
                    or value != {REF: index}):
                raise ValueError('Invalid full-paper wire reference')
            record = values[index]
            if not isinstance(record, dict) or set(record) != {'value', 'sha256'} or _hash(record['value'], preserve_order) != record['sha256']:
                raise ValueError('Full-paper shared value hash differs')
            seen.add(pointer)
            return deepcopy(record['value'])
        if isinstance(value, dict):
            return {key: restore(child, (*path, key)) for key, child in value.items()}
        if isinstance(value, list):
            return [restore(child, (*path, index)) for index, child in enumerate(value)]
        return value
    result = restore(unpack({key: value for key, value in view.items() if key != FIELD}), ())
    if seen != set(references) or _hash(result, preserve_order) != meta.get('original_sha256'):
        raise ValueError('Full-paper wire input hash or reference locations differ')
    return result
