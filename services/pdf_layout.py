"""Geometry and text checks shared by local PDF extraction and Surya.

Coordinates are top-left boxes in the source page/image coordinate system.
The original lines are retained by callers; inferred order is never approval.
"""
import math
import re
import unicodedata
from collections import defaultdict
from statistics import median


def text_issues(text):
    compact = ''.join(text.split())
    if not compact:
        return []
    broken = sum(c == '\ufffd' or unicodedata.category(c) in ('Co', 'Cc', 'Cs') for c in compact)
    issues = []
    if broken or re.search(r'\(cid:\d+\)', text):
        issues.append('unreliable_character_mapping')
    return issues


def line_box(line):
    if line.get('bbox') is not None:
        return list(line['bbox'])
    words = line.get('words', [])
    if not words:
        return None
    boxes = [w['box'] for w in words]
    return [min(b['x'] for b in boxes), min(b['y'] for b in boxes),
            max(b['x'] + b['width'] for b in boxes), max(b['y'] + b['height'] for b in boxes)]


def split_ocr_lines(lines, width):
    """Split engine lines that join both columns, using the actual word gap."""
    result = []
    for line in lines:
        words = line.get('words', [])
        if not words:
            result.append(dict(line))
            continue
        words = sorted(words, key=lambda w: w['box']['x'])
        height = median(w['box']['height'] for w in words)
        groups = [[]]
        for word in words:
            if groups[-1]:
                last = groups[-1][-1]['box']
                gap = word['box']['x'] - last['x'] - last['width']
                if gap > max(height * .75, width * .012):
                    groups.append([])
            groups[-1].append(word)
        for group in groups:
            text = line['text'] if len(groups) == 1 else ' '.join(w['text'] for w in group)
            text = re.sub(r'(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff，。；：、（）])', '', text)
            current = {**line, 'text': text, 'words': group}
            current['bbox'] = line_box({'words': group})
            result.append(current)
    return result


def reading_order(items, width=None):
    """Read each column downwards, retaining spanning titles between bands.

    A gutter needs multiple lines on both sides with overlapping vertical
    ranges. A broad title may span it; an ordinary line may not. Tables should
    be supplied as intact regions rather than individual cells.
    """
    if len(items) < 2:
        return list(items)
    located = [item for item in items if line_box(item) is not None]
    missing = [item for item in items if line_box(item) is None]
    if not located:
        return list(items)
    boxes = {id(item): line_box(item) for item in located}
    extent = width or max(b[2] for b in boxes.values())
    height = median(max(1, b[3] - b[1]) for b in boxes.values())
    top_down = lambda values: sorted(values, key=lambda item: (round(boxes[id(item)][1] / max(2, height * .5)), boxes[id(item)][0]))
    candidates = sorted({b[2] + extent * .018 for b in boxes.values() if extent * .1 < b[2] < extent * .9})
    best = None
    for cut in candidates:
        left = [item for item in located if boxes[id(item)][2] <= cut]
        right = [item for item in located if boxes[id(item)][0] >= cut]
        spanning = [item for item in located if boxes[id(item)][0] < cut < boxes[id(item)][2]]
        if min(len(left), len(right)) < 2:
            continue
        if min(median(boxes[id(item)][2]-boxes[id(item)][0] for item in side) for side in (left,right))<max(height*3,extent*.06):
            continue
        if sum(boxes[id(item)][2] - boxes[id(item)][0] < extent * .5 and item.get('kind',item.get('type')) not in ('heading','caption','table','figure') for item in spanning)>max(1,min(len(left),len(right))*.10):
            continue
        gutter = min(boxes[id(item)][0] for item in right) - max(boxes[id(item)][2] for item in left)
        overlap = min(max(boxes[id(item)][3] for item in left), max(boxes[id(item)][3] for item in right)) - max(min(boxes[id(item)][1] for item in left), min(boxes[id(item)][1] for item in right))
        if gutter < max(extent * .012, height * .75) or overlap < height:
            continue
        score = min(len(left), len(right))
        if best is None or score > best[0]:
            best = (score, cut, spanning)
    if best is None:
        return top_down(located) + missing
    _, cut, spanning = best
    pending = [item for item in located if item not in spanning]
    result = []
    for full in top_down(spanning):
        boundary = (boxes[id(full)][1] + boxes[id(full)][3]) / 2
        band = [item for item in pending if (boxes[id(item)][1] + boxes[id(item)][3]) / 2 < boundary]
        pending = [item for item in pending if item not in band]
        result += reading_order([item for item in band if boxes[id(item)][2] <= cut],width)
        result += reading_order([item for item in band if boxes[id(item)][0] >= cut],width)
        result.append(full)
    result += reading_order([item for item in pending if boxes[id(item)][2] <= cut],width)
    result += reading_order([item for item in pending if boxes[id(item)][0] >= cut],width)
    return result + missing


def margin_key(text):
    return re.sub(r'\d+', '#', re.sub(r'\s+', '', text).casefold())


def margin_candidates(lines, height):
    for index, line in enumerate(lines):
        box = line_box(line)
        if box is None:
            continue
        if box[3] <= height * .07 or box[3] <= height*.09 and len(line.get('text',''))<60 and box[2]-box[0]<height*.4:
            yield index, 'header'
        elif box[1] >= height * .93:
            yield index, 'footer'


def marginalia(pages):
    """Only repeated edge text and standalone edge page numbers are furniture."""
    occurrences = defaultdict(set)
    for number, page in enumerate(pages):
        for index, side in margin_candidates(page['lines'], page['height']):
            occurrences[(side, margin_key(page['lines'][index]['text']))].add(page.get('number',number))
    page_count=len({page.get('number',number) for number,page in enumerate(pages)})
    repeated = {key for key, numbers in occurrences.items() if len(numbers) >= max(2, math.ceil(page_count * .5))}
    results = []
    for page in pages:
        removed = set()
        for index, side in margin_candidates(page['lines'], page['height']):
            text = page['lines'][index]['text'].strip()
            page_number = re.fullmatch(r'(?:[-–—]\s*)?(?:\d{1,5}|[ivxlcdmIVXLCDM]{1,8})(?:\s*[-–—])?|第\s*\d+\s*页(?:\s*[/共]\s*\d+\s*页?)?', text)
            # A lone non-numeric line can be the entire text layer of a sparse page.
            if page_number or (len(page['lines'])>1 and (side, margin_key(text)) in repeated):
                removed.add(index)
        results.append(removed)
    return results
