"""Re-run result classification without editing prose or granting source support."""
from copy import deepcopy
import re
from . import documents
from .writing_evidence_quality import _asserts_measurement
from .writing_agent.common import digest

VERSION = 'local.result.classification.v4'


def _text(node):
    if node.get('type') == 'text':
        return node.get('text', '')
    if node.get('type') == 'hardBreak':
        return '\n'
    if node.get('type') in ('citation', 'crossReference', 'footnote', 'formula'):
        return ''
    return ''.join(_text(child) for child in node.get('content', []))


def recheck(item, *, editorial_predecessors=()):
    original = deepcopy(item)
    result = deepcopy(item)
    paragraphs = [(_text(node), [child.get('attrs', {}).get('citationId')
                  for child in documents.nodes(node) if child.get('type') == 'citation'])
                  for node in documents.nodes(item['document'])
                  if node.get('type') in ('paragraph', 'heading')]
    citation = re.compile(r'\[cite:([^\]\r\n]+)\]')
    def matches(text, blocks=paragraphs):
        if not isinstance(text, str):return False
        for body, references in blocks:
            if text == body:return True
            actual = citation.findall(text)
            # Match the complete actual citation sequence and exact body;
            # never strip an unknown marker or rewrite prose to match a row.
            if actual and actual == references and citation.sub('', text) == body:
                return True
        return False
    findings = (item.get('writing_quality') or {}).get('findings', [])
    resolved = [row for row in findings
                if row.get('kind') == 'result_evidence_level'
                and row.get('method') == 'deterministic_evidence_contract'
                and matches(row.get('text'))
                and not _asserts_measurement(row['text'])]
    superseded = []
    if (item.get('section_id') and item.get('writing_quality', {}).get('editorial_document_changed')
            and not any(_asserts_measurement(text) for text, _ in paragraphs)):
        for row in findings:
            if (row in resolved or row.get('kind') != 'result_evidence_level'
                    or row.get('method') != 'deterministic_evidence_contract'):
                continue
            for prior in editorial_predecessors:
                if (prior.get('section_id') != item['section_id']
                        or prior.get('document') == item['document']
                        or row not in prior.get('writing_quality', {}).get('findings', [])):
                    continue
                prior_blocks = [(_text(node), [child.get('attrs', {}).get('citationId')
                                 for child in documents.nodes(node) if child.get('type') == 'citation'])
                                for node in documents.nodes(prior['document'])
                                if node.get('type') in ('paragraph', 'heading')]
                if matches(row.get('text'), prior_blocks):
                    superseded.append(row)
                    break
    resolved += superseded
    if not resolved:
        return result, None
    quality = result['writing_quality']
    quality['findings'] = [row for row in quality['findings'] if row not in resolved]
    receipt = {'version': VERSION, 'method': 'rerun_deterministic_result_classifier',
               'resolved_findings': deepcopy(resolved),
               'superseded_editorial_findings': deepcopy(superseded),
               'document_hash': digest(item['document']), 'semantic_support_unchanged': True}
    quality.setdefault('local_reclassifications', []).append(receipt)
    quality['hash'] = digest({key: value for key, value in quality.items() if key != 'hash'})
    manifest = result['manifest']
    manifest['writing_quality_hash'] = quality['hash']
    manifest['writing_quality_blockers'] = [row for row in manifest.get('writing_quality_blockers', [])
                                          if row not in resolved]
    # Coverage, semantic findings and manuscript text retain their original values.
    assert result['document'] == original['document'] and result['text'] == original['text']
    assert quality.get('semantic') == (original.get('writing_quality') or {}).get('semantic')
    return result, receipt
