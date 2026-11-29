"""Measured forest layout: a hierarchy is not a sequence of workflow steps."""
from .paper_visual_layout import text_size


def layout_tree(spec):
    """Return None for shared children or cycles, preserving the general graph path."""
    nodes = spec['nodes']
    if any(node.get('shape', 'process') != 'process' for node in nodes):
        return None
    by_id = {node['id']: node for node in nodes}
    children = {key: [] for key in by_id}
    parents = {}
    for edge in spec['edges']:
        key = edge['target']
        if key in parents:
            return None
        parents[key] = edge['source']
        children[edge['source']].append(key)
    roots = [key for key in by_id if key not in parents]
    if not roots:
        return None
    locations = {'user': '用户侧', 'on_chain': '链上', 'off_chain': '链下', 'external': '外部接口'}
    heights = {}
    for key, node in by_id.items():
        label = node['label']
        if node.get('location'):
            label += '\n【' + locations[node['location']] + '】'
        heights[key] = max(76, text_size(label, 19, 224)[1] + 28)
    spans = {}
    depths = {}
    def measure(key, depth):
        depths[key] = depth
        sub = [measure(child, depth + 1) for child in children[key]]
        spans[key] = max(heights[key], sum(sub) + 34 * max(0, len(sub) - 1))
        return spans[key]
    for key in roots:
        measure(key, 0)
    # Any disconnected cycle must remain in the graph renderer, not disappear.
    if len(spans) != len(nodes):
        return None
    positions = {}
    def place(key, top):
        x = 55 + depths[key] * 390
        middle = top + spans[key] / 2
        positions[key] = {**by_id[key], 'shape': 'process', 'rank': depths[key],
                          'box': (x, middle - heights[key] / 2, x + 260, middle + heights[key] / 2)}
        child_height = sum(spans[c] for c in children[key]) + 34 * max(0, len(children[key]) - 1)
        y = top + (spans[key] - child_height) / 2
        for child in children[key]:
            place(child, y)
            y += spans[child] + 34
    y = 115
    for key in roots:
        place(key, y)
        y += spans[key] + 50
    width = max(760, 370 + max(depths.values()) * 390)
    height = max(360, y)
    routes = []
    for edge in spec['edges']:
        a, b = positions[edge['source']]['box'], positions[edge['target']]['box']
        start = (a[2], (a[1] + a[3]) / 2)
        end = (b[0], (b[1] + b[3]) / 2)
        gutter = (a[2] + b[0]) / 2
        points = [start, (gutter, start[1]), (gutter, end[1]), end]
        points = [point for index, point in enumerate(points) if index == 0 or point != points[index-1]]
        routes.append((edge, points))
    return width, height, [positions[node['id']] for node in nodes], routes
