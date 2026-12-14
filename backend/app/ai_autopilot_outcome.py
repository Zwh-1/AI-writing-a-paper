"""Do not label every policy/transport pause as exhausted money."""

def pause_kind(reason):
    text=str(reason or '')
    if not text:return None
    if any(word in text for word in ('运行进程','版本','尚未加载','RUNTIME_BUILD_MISMATCH')):return 'runtime_update'
    if any(word in text for word in ('费用未核实','账单','计价依据','币种','已登记金额')):return 'expense_evidence'
    if any(word in text for word in ('未确认','未核实','未知','连接中断')):return 'remote_review'
    if any(word in text for word in ('预算不足','达到本次总预算','等待预算','共享预算','总预算不足')):return 'budget'
    return 'processing_error'


def summarize(state, blocked=None, deferred=None):
    from collections import Counter
    materials, rules = state['materials'], state['rules']
    reasons = Counter(str(item.get('reason') or '等待判定') for item in state.get('exceptions', []))
    top = [{'reason': reason, 'count': count} for reason, count in reasons.most_common(5)]
    pending_materials = max(0, materials['total'] - materials['automatic_completed'])
    pending_rules = max(0, rules['total'] - rules['automatic_completed'])
    extraction=state.get('extraction',{})
    pending_sources=max(0,extraction.get('total',0)-extraction.get('automatic_completed',0))
    visual_pages=extraction.get('unread_visual_pages',0)
    message = (f"已完成资料 {materials['automatic_completed']}/{materials['total']} 份、"
               f"规则判定 {rules['automatic_completed']}/{rules['total']} 条；"
               f"剩余 {pending_materials} 份资料、{pending_rules} 条规则。")
    if pending_sources or visual_pages:message+=f'原文提取尚缺 {pending_sources} 个来源，{visual_pages} 页原图待读。'
    if blocked: message += '暂停原因：' + str(blocked)
    elif deferred: message += f'{len(deferred)} 份资料等待解析完成。'
    elif top: message += '待处理原因：' + '；'.join(f"{item['reason']}（{item['count']}项）" for item in top[:3])
    return {'message': message, 'pending_materials': pending_materials, 'pending_rules': pending_rules,'pending_sources':pending_sources,'unread_visual_pages':visual_pages,
            'reasons': top, 'next_action': 'resolve_exceptions' if top and not blocked else 'resume_unfinished' if blocked else 'view_results'}
