"""Bounded polynomial algebra with no eval/import or external service."""
import ast
import math
from .contracts import fail


def polynomial(expression, variable='x'):
    if not variable.isidentifier() or len(variable) > 20 or len(expression) > 1000:
        fail('EXPRESSION_LIMIT', '多项式变量或长度无效')
    try: tree = ast.parse(expression, mode='eval')
    except SyntaxError: fail('EXPRESSION_INVALID', '多项式语法无效')
    if sum(1 for _ in ast.walk(tree)) > 100: fail('EXPRESSION_LIMIT', '多项式过于复杂')
    def combine(a, b, sign=1):
        result = dict(a)
        for power, value in b.items(): result[power] = result.get(power, 0) + sign*value
        return {p: v for p, v in result.items() if v}
    def multiply(a, b):
        result = {}
        for pa, va in a.items():
            for pb, vb in b.items():
                if pa+pb > 12: fail('EXPRESSION_LIMIT', '多项式次数最多12')
                result[pa+pb] = result.get(pa+pb, 0) + va*vb
        return result
    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and abs(node.value) <= 1e12: return {0: node.value}
        if isinstance(node, ast.Name) and node.id == variable: return {1: 1}
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            return {p: v*(-1 if isinstance(node.op, ast.USub) else 1) for p, v in visit(node.operand).items()}
        if isinstance(node, ast.BinOp):
            a, b = visit(node.left), visit(node.right)
            if isinstance(node.op, ast.Add): return combine(a, b)
            if isinstance(node.op, ast.Sub): return combine(a, b, -1)
            if isinstance(node.op, ast.Mult): return multiply(a, b)
            if isinstance(node.op, ast.Div) and set(b) == {0} and b[0]: return {p: v/b[0] for p, v in a.items()}
            if isinstance(node.op, ast.Pow) and set(b) == {0} and type(b[0]) is int and 0 <= b[0] <= 12:
                result = {0: 1}
                for _ in range(b[0]): result = multiply(result, a)
                return result
        fail('EXPRESSION_DENIED', '只支持有界单变量多项式，不执行代码')
    result = visit(tree.body)
    if any(not math.isfinite(v) or abs(v) > 1e100 for v in result.values()): fail('EXPRESSION_LIMIT', '系数超出范围')
    return {p: v for p, v in result.items() if v}


def execute(args):
    variable = args.get('formula_ref', {}).get('variable', 'x')
    values = polynomial(args['expression'], variable); operation = args['operation']
    if operation == 'differentiate': values = {p-1: p*v for p, v in values.items() if p}
    if operation == 'solve':
        degree = max(values, default=0)
        if degree not in (1, 2): fail('SOLVE_DEGREE_LIMIT', '免费符号求解支持一元一次、二次实数根')
        a, b, c = values.get(2, 0), values.get(1, 0), values.get(0, 0)
        discriminant = b*b-4*a*c
        roots = [-c/b] if degree == 1 else [] if discriminant < 0 else [(-b+math.sqrt(discriminant))/(2*a), (-b-math.sqrt(discriminant))/(2*a)]
        result = {'variable': variable, 'real_roots': sorted(set(roots))}
    elif operation in ('simplify', 'differentiate'):
        result = {'variable': variable, 'coefficients': {str(p): v for p, v in sorted(values.items())},
                  'expression': ' + '.join(f'{v}*{variable}**{p}' for p, v in sorted(values.items(), reverse=True)) or '0'}
    else: fail('OPERATION_UNAVAILABLE', '支持evaluate、simplify、differentiate、solve')
    return {'steps': [{'operation': operation, 'method': 'polynomial_coefficients', 'result': result}], 'conditions': args.get('assumptions', []),
            'result': result, 'reproduction': {'engine': 'bounded-polynomial-v1', 'dimensional_analysis_performed': False, 'units': args.get('units', {})}}
