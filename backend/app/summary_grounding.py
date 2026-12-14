"""Locate summary quotations in original ranges; location is not entailment."""
from .research_cards import literal_ranges


def annotate(clean,raw,segments,*,external=True,guidance=False):
    located=0;missing=0
    def point(value,supplied):
        nonlocal located,missing
        quote=supplied.get('quote','');hits={}
        if isinstance(quote,str) and 4<=len(quote)<=1200:
            for segment in segments:
                if segment['page'] not in value['pages']:continue
                for literal,start in literal_ranges(segment['text'],quote):
                    offset=segment.get('char_start',0)+start
                    hits[(segment['page'],offset,literal)]=(segment,literal,offset)
        value.update(quote='',quote_ranges=[],evidence_status='needs_review',semantic_support='not_checked',automated_check=None,evidence_note='')
        if len(hits)==1:
            segment,literal,start=next(iter(hits.values()));located+=1
            value.update(quote=literal,evidence_status='quote_located',quote_ranges=[{'page':segment['page'],'start_cp':start,'end_cp':start+len(literal),
                **{key:segment[key] for key in ('unit_id','origin') if key in segment}}])
            from .literature_evidence import assess
            check=assess(value['text'],literal,external=external)
            value['automated_check']=check
            value['claim_review_required']=bool(set(check['issues'])-{'literal_quotation_located_attribution_requires_check'})
            value['verified_pages']=[segment['page']]
            structures=[u for u in segment.get('structures',[]) if u['char_start']<start+len(literal) and u['char_end']>start]
            value['source_origins']=sorted({u['origin'] for u in structures if u.get('origin')})
            if any(u.get('original_image_review_required') or u.get('source_issues') for u in structures):
                value['claim_review_required']=True;value['evidence_note']='依据来自未完成原图核对的观察文字，需对照原图'
            if set(value['pages'])!={segment['page']}:
                value['claim_review_required']=True;value['evidence_note']='引句仅定位部分引用页，其余页仍需核对'
            if guidance:
                from .rule_verification import guards
                if not guards(value['text'],literal):
                    value['claim_review_required']=True;value['evidence_note']='规范归纳未完整保留原文数值、强弱或条件，需对照完整引句'
        else:
            missing+=1;value['claim_review_required']=True;value['evidence_note']='引句缺失、存在多处或不在本次实际原文范围，需对照原件核对'
    for value,supplied in zip(clean['key_points'],raw['key_points']):point(value,supplied)
    for topic,supplied in zip(clean['topics'],raw['topics']):
        for value,original in zip(topic['points'],supplied['points']):point(value,original)
    clean['quote_checks']={'located':located,'needs_review':missing,'semantic_support':'not_checked'}
    return clean


def inherited_gaps(partials):
    """A synthesis cannot erase a source warning by omitting it from output."""
    from . import db
    unique={}
    for partial in partials:
        gaps=list(partial.get('source_review_gaps',[]))
        for point in [*partial.get('key_points',[]),*[p for t in partial.get('topics',[]) for p in t.get('points',[])]]:
            if point.get('evidence_status')=='needs_review' or point.get('claim_review_required'):gaps.append({'text':point['text'],'pages':point['pages'],'reason':'片段要点的原文引句或条件、数字仍需核对'})
        for gap in gaps:unique.setdefault(db.dumps(gap),gap)
    return list(unique.values())


def source_points(partials):
    """Keep all leaf points outside lossy hierarchical synthesis."""
    from . import db
    unique={}
    for partial in partials:
        candidates=partial.get('source_points')
        if candidates is None:
            candidates=[*partial.get('key_points',[]),*[p for t in partial.get('topics',[]) for p in t.get('points',[])]]
        for point in candidates:
            identity=db.dumps([point.get('text'),point.get('pages'),point.get('quote'),point.get('quote_ranges')])
            unique.setdefault(identity,dict(point))
    return list(unique.values())


def guidance_coverage(value, segments):
    """Unrepresented literal directives remain visible clues, not approved requirements."""
    from .rule_obligation_inventory import inventory
    from .rule_extraction_coverage import folded,classification_issue
    points=source_points([value]);missing=[];count=0
    for segment in segments:
        for item in inventory(segment['text']):
            if not classification_issue(item['quote'],'knowledge'):continue
            count+=1;needle=folded(item['quote'])
            if not any(segment['page'] in point['pages'] and needle in folded(point.get('quote','')) for point in points):
                missing.append({'text':item['quote'],'pages':[segment['page']],
                    'start_cp':segment.get('char_start',0)+item['start'],
                    'reason':'原文规范性片段尚未进入总结引句，需补充整理或明确分类；此处只是原文线索'})
    return {'schema':'summary-guidance-coverage-v1','candidate_count':count,'unrepresented':missing,
            'complete':not missing,'semantic_satisfaction':False}
