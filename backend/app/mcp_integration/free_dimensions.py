"""Deterministic dimension checking, separate from numeric/symbolic correctness."""
import ast
from .contracts import fail, digest

UNITS = {'m': {'L': 1}, 'cm': {'L': 1}, 'mm': {'L': 1}, 'km': {'L': 1},
         's': {'T': 1}, 'min': {'T': 1}, 'h': {'T': 1}, 'kg': {'M': 1}, 'g': {'M': 1},
         'A': {'I': 1}, 'K': {'Theta': 1}, 'mol': {'N': 1}, 'cd': {'J': 1},
         'N': {'M': 1, 'L': 1, 'T': -2}, 'Pa': {'M': 1, 'L': -1, 'T': -2},
         'J': {'M': 1, 'L': 2, 'T': -2}, 'W': {'M': 1, 'L': 2, 'T': -3}, 'Hz': {'T': -1}}


def merge(a, b, scale=1):
    result = dict(a)
    for key, value in b.items(): result[key] = result.get(key, 0) + scale*value
    return {key: value for key, value in result.items() if value}


def parse(expression, names, additive=True):
    if not isinstance(expression, str) or len(expression) > 1000: fail('EXPRESSION_LIMIT', '量纲表达式过长')
    try: tree = ast.parse(expression.replace('^', '**'), mode='eval')
    except SyntaxError: fail('EXPRESSION_INVALID', '量纲表达式无效')
    if sum(1 for _ in ast.walk(tree)) > 100: fail('EXPRESSION_LIMIT', '量纲表达式过于复杂')
    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float): return {}
        if isinstance(node, ast.Name) and node.id in names: return names[node.id]
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)): return visit(node.operand)
        if isinstance(node, ast.BinOp):
            a = visit(node.left)
            if isinstance(node.op, ast.Pow):
                from .free_compute import arithmetic
                power = arithmetic(ast.unparse(node.right))
                if abs(power) > 12: fail('EXPRESSION_LIMIT', '量纲指数超出范围')
                return {key: value*power for key, value in a.items() if value*power}
            b = visit(node.right)
            if isinstance(node.op, ast.Mult): return merge(a, b)
            if isinstance(node.op, ast.Div): return merge(a, b, -1)
            if additive and isinstance(node.op, (ast.Add, ast.Sub)):
                if a != b: fail('DIMENSION_MISMATCH', '相加或相减的量具有不同量纲', 422)
                return a
        fail('UNIT_OR_EXPRESSION_UNSUPPORTED', '存在未登记单位、变量或不支持的量纲运算', 422)
    return visit(tree.body)


def execute(args):
    units = args.get('units', {})
    if not units: fail('UNITS_REQUIRED', '量纲核对需要变量到单位的明确映射')
    names = {}
    for name, value in units.items():
        if not name.isidentifier(): fail('UNIT_INVALID', '量纲变量名称无效')
        if isinstance(value, str): names[name] = parse(value, UNITS, False)
        elif isinstance(value, dict) and set(value) <= {'L', 'M', 'T', 'I', 'Theta', 'N', 'J'} and all(type(v) in (int, float) and abs(v) <= 12 for v in value.values()): names[name] = {k: v for k, v in value.items() if v}
        else: fail('UNIT_INVALID', '单位须为登记的SI表达式或基本量纲向量')
    actual = parse(args['expression'], names)
    expected = args.get('formula_ref', {}).get('expected_unit')
    target = parse(expected, UNITS, False) if expected else None
    return {'steps': [{'expression': args['expression'], 'variable_dimensions': names, 'dimension': actual}], 'conditions': args.get('assumptions', []),
            'result': {'dimension': actual, 'expected_dimension': target, 'matches_expected': actual == target if target is not None else None},
            'reproduction': {'engine': 'bounded-si-dimensions-v1', 'input_hash': digest(args), 'dimensional_analysis_performed': True,
                             'unit_scale_conversion_performed': False, 'proves_numeric_correctness': False}}
