"""Rebuild generated representations and apply note policy at the export boundary.

The selected asset/version remains immutable. Only deterministic local figures
with a source specification are rebuilt; uploaded and model images keep bytes.
"""
from copy import deepcopy
import hashlib
import io
from PIL import Image, ImageChops
from . import db, documents

VERSION = 'export.visuals.v1'


def normalize_notes(document, section, package, project, artifacts):
    from .table_note_policy import from_rules
    note_rules=[r for r in db.loads(package['rules'],[]) if any(term in r.get('statement','') for term in ('表注','表下注'))] if package else []
    if note_rules:
        from .rule_application_plan import build
        rules = build({**package,'rules':db.dumps(note_rules)}, section, 'generate', stage='export', output_profile='docx',
                      _project=project)['applicable']
    else:
        rules = []
    policy = from_rules(rules)
    result = deepcopy(document)
    changes = []
    if policy['auto_generate']:
        return result, changes
    for node in documents.nodes(result):
        if node['type'] != 'table':
            continue
        attrs = node.get('attrs', {})
        asset = artifacts.get(attrs.get('assetVersionId') or attrs.get('artifactId')) or {}
        metadata = asset.get('metadata') or {}
        if isinstance(metadata, str):
            metadata = db.loads(metadata, {})
        note = attrs.get('note')
        # A user-edited note differs from the frozen source and is preserved.
        if (note and metadata.get('generator') == 'paper-visuals-v1'
                and (metadata.get('writing_task_id') or metadata.get('table_note_policy'))
                and note == (metadata.get('spec') or {}).get('note')
                and not metadata.get('local_editorial')):
            attrs['note'] = ''
            changes.append({'section_id':section['id'], 'node_id':attrs.get('nodeId'),
                            'asset_id':attrs.get('artifactId'), 'asset_version_id':attrs.get('assetVersionId'),
                            'suppressed_note':note, 'rule_package_id':package.get('id') if package else None,
                            'reason':'applicable_rules_do_not_require_automatic_table_notes'})
    return result, changes


def representation(asset, attrs=None):
    """Return title-free, tightly cropped PNG/SVG from the exact frozen spec."""
    metadata = asset.get('metadata') or {}
    if isinstance(metadata, str):
        metadata = db.loads(metadata, {})
    if attrs and attrs.get('svgSha256') and attrs['svgSha256'] != metadata.get('svg_sha256'):
        return None
    if (metadata.get('generator') != 'paper-visuals-v1' or not metadata.get('spec')
            or metadata.get('visual_representation') == 'raster' or metadata.get('render_engine')):
        return None
    from .paper_visual_render import render_diagram
    from .visual_delivery import RASTER_SPEC, render_vector, vector_metadata, specification
    spec = deepcopy(metadata['spec'])
    if spec['kind'] == 'three_line_table':
        return None
    spec['title'] = ''  # Word already owns the caption and numbering.
    delivery = specification(metadata.get('delivery_spec'))
    # Render at the required resolution after trimming, rather than upscaling.
    raster = {**delivery, 'width_mm':min(500, delivery['width_mm'] * 1.6)}
    token = RASTER_SPEC.set(raster)
    try:
        png, size = render_diagram(spec)
    finally:
        RASTER_SPEC.reset(token)
    svg = render_vector(spec)
    from lxml import etree
    root = etree.fromstring(svg)
    _, _, logical_w, logical_h = map(float, root.get('viewBox').split())
    image = Image.open(io.BytesIO(png)).convert('RGB')
    bounds = ImageChops.difference(image, Image.new('RGB', image.size, 'white')).getbbox()
    if not bounds:
        raise ValueError('结构图没有可见内容')
    padding = 18
    sx, sy = size[0] / logical_w, size[1] / logical_h
    left = max(0, bounds[0] - round(padding*sx)); top = max(0, bounds[1] - round(padding*sy))
    right = min(size[0], bounds[2] + round(padding*sx)); bottom = min(size[1], bounds[3] + round(padding*sy))
    image = image.crop((left, top, right, bottom))
    output = io.BytesIO(); image.save(output, format='PNG', dpi=(delivery['target_dpi'],)*2)
    png = output.getvalue()
    root.set('viewBox', f'{left/sx} {top/sy} {(right-left)/sx} {(bottom-top)/sy}')
    root.set('width', str((right-left)/sx)); root.set('height', str((bottom-top)/sy))
    # A percentage-sized white rect would otherwise end at the old origin.
    for element in root:
        if element.get('width') == '100%':
            element.set('x', str(left/sx)); element.set('y', str(top/sy))
            element.set('width', str((right-left)/sx)); element.set('height', str((bottom-top)/sy))
    svg = etree.tostring(root)
    info = {**metadata, **vector_metadata(svg), 'width':image.width, 'height':image.height}
    return {'png':png, 'svg':svg, 'metadata':info,
            'provenance':{'schema':VERSION, 'asset_id':asset['id'], 'source_sha256':asset.get('sha256'),
                          'source_renderer_version':metadata.get('renderer_version'), 'renderer_version':8,
                          'rendered_sha256':hashlib.sha256(png).hexdigest(), 'source_spec_unchanged':True}}


def placed_width(metadata, image_size, available_width_mm, available_height_mm):
    """Prefer readable figures that leave room for the surrounding argument."""
    from .visual_delivery import quality
    iw, ih = image_size
    desired = metadata.get('delivery_spec', {}).get('width_mm', 150)
    maximum = min(desired, available_width_mm, available_height_mm * iw / ih)
    compact = min(maximum, 155 * iw / ih)
    # Do not shrink text below the requested minimum simply to save page space.
    if quality(metadata, compact)['text_status'] == 'fail':
        return maximum
    return compact
