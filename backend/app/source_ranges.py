"""Exact, bounded source spans in decoded Unicode code points.

Offsets refer to the decoded immutable file, never to normalized index text.
Whole-line chunks are preferred. A long line is split at code point boundaries
and remains explicitly partial; no missing bytes are represented as observed.
"""
from bisect import bisect_right


def chunks(text, *, max_bytes=6000, max_lines=110, char_start=0, char_end=None):
    if type(max_bytes) is not int or max_bytes < 4 or type(max_lines) is not int or max_lines < 1:
        raise ValueError('Invalid source chunk capacity')
    stop = len(text) if char_end is None else char_end
    if type(char_start) is not int or type(stop) is not int or not 0 <= char_start <= stop <= len(text):
        raise ValueError('Invalid decoded source offsets')
    starts=[];ends=[];offset=0
    for line in text.splitlines(keepends=True):
        starts.append(offset);offset+=len(line);ends.append(offset)
    start_boundaries=set(starts);end_boundaries=set(ends)
    position = char_start
    while position < stop:
        start = position
        size = 0
        line_count = 0
        while position < stop and line_count < max_lines:
            end = min(stop,ends[bisect_right(ends,position)])
            length = len(text[position:end].encode('utf-8'))
            if size + length <= max_bytes:
                size += length
                position = end
                line_count += 1
                continue
            if position > start:
                break
            while position < end:
                length = len(text[position].encode('utf-8'))
                if size + length > max_bytes:
                    break
                size += length
                position += 1
            break
        if position <= start:
            raise ValueError('Source chunk made no progress')
        whole = start in start_boundaries and position in end_boundaries
        yield {'char_start': start, 'char_end': position,
               'line_start': bisect_right(starts, start),
               'line_end': bisect_right(starts, position - 1),
               'byte_count': size, 'complete_lines': whole,
               'offset_unit': 'decoded_unicode_codepoints'}


def line_offsets(text, line_start, line_end):
    lines = text.splitlines(keepends=True)
    if type(line_start) is not int or type(line_end) is not int or not 1 <= line_start <= line_end <= len(lines):
        raise ValueError('Invalid source line range')
    start = sum(len(line) for line in lines[:line_start - 1])
    return start, start + sum(len(line) for line in lines[line_start - 1:line_end])
