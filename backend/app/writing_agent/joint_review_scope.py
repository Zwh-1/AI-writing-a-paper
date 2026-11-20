"""Keep complete body text when source checking must remain in leaf stages."""
FULL_QUESTION='逐章对照当前全部候选原文，核查研究对象、术语、角色、机制、数值、计划/完成状态、章节组织与结论边界的一致性。仅报告跨章实质矛盾和缺证结论，不重复章内文风建议。标题须结合其后正文；不可把旧合同中的未写状态当成当前正文缺失。'
TEXT_QUESTION='通读本次提供的全部当前候选正文，逐章对照研究对象、术语、角色、机制描述、数值、计划/完成状态、章节组织和结论边界，检查各章之间的实际矛盾、前后不一致和论点跳步。只依据这些完整正文判断内部关系；不要重报章内文风建议。来源真实性与代码正确性由逐章提供原始证据的审查另行处理，本批未再次提供来源原件，不能仅据此认定正文缺证、外部事实错误或来源不存在，也不能宣称来源事实已经证实。标题须结合其后正文，不得以旧合同中的未写状态替代本次当前正文。'
OUTPUT_NOTE='只返回一个完整JSON对象，必须同时包含findings、coverage_complete与summary。coverage_complete须按本批实际覆盖显式返回true或false，不能省略；findings为空时也要保留其余两字段。summary说明实际范围与限制，不把范围外事实标为已经验证。问题与理由尽量简洁，保留实际定位、严重程度和实质矛盾。'


def select(base,passages,contracts,originals,candidate_scope,fits):
    """No truncation, summary substitution, or promotion of receipts to evidence."""
    payload={**base,'scope':'全部当前候选原文的联合跨章核对','question':FULL_QUESTION+' '+OUTPUT_NOTE,
             'passages':passages,'contracts':contracts,'evidence':originals}
    payload['response_contract']={'format':'one_complete_json_object','required_keys':['findings','coverage_complete','summary'],
        'coverage_complete':'显式JSON布尔值，必须按实际检查范围判断；未完整核对则为false',
        'summary':'简述真实检查范围与限制','findings':'保留实际问题、严重程度和定位；表达简洁'}
    if candidate_scope:payload['current_candidate_scope']=candidate_scope
    if fits(payload):return payload
    internal={**payload,'question':TEXT_QUESTION+' '+OUTPUT_NOTE,'evidence':[],
              'source_scope':{'mode':'internal_consistency_complete_body',
                'source_originals_are_provided_in_leaf_reviews':True,
                'joint_checks_external_factual_support':False,
                'joint_certifies_all_claims':False,
                'policy':'正文全部保留；原始来源的核查范围与发现保留在逐章审查，不将其摘要或回执当作事实证据。本批只核对全文内部关系。'}}
    return internal if fits(internal) else None
