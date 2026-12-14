"""Shared visual generation rules for chapter writers and standalone diagrams."""
from .config import ROOT

VERSION = 'academic-visuals.v1'


def guidance(kind=None):
    text=(ROOT / 'prompts' / (VERSION + '.txt')).read_text(encoding='utf-8').strip()
    # Only a chapter kind selects its own content-quality paragraph. A diagram
    # kind must never be bound to a chapter number: when kind is a figure type
    # the whole rule text applies instead of a chapter-specific slice.
    chapter={'requirements':'第三章','system_design':'第四章','implementation':'第五章','results':'第六章'}.get(kind)
    from .visual_quality import GUIDANCE
    text+='\n'+GUIDANCE
    return '\n'.join(line for line in text.splitlines() if not line.startswith(('第三章','第四章','第五章','第六章')) or not chapter or line.startswith(chapter))


def summary():
    return ('图表规则 '+VERSION+'：先定本节要回答的问题，再按论证目的与真实依据选图种，逐项采用本章有效计划，第三至第六章每章至少两张图，其中第四、五章每章至少三张图，图表不设张数或比例上限，表格不抵充图片；'
            '图种目录覆盖用例图、流程图、时序图、数据流图、架构图、功能模块图、类图、合约交互图、电路设计图、ER 图与结构示意图，'
            '不按章节号把第三至第六章分别固定成某一种图，同一章可因不同论证目的用多种图，不同章也可因需求相同用同一种图，同一章不得只用一种图种反复表达同一批材料。'
            '架构分层、业务流程、调用时序、用例关系、模块组成、实体关系、数据流向、链上链下调用与约束电路必须用图，不得只列表格；绪论、相关技术与结论按各自目的配图，不把第三至第六章的数量下限扩大到这些章节；该宿主图表策略与发布规则包的modality分别标注，不把它称为学校强制格式条款。'
            '某图种缺少真实依据时按材料缺口说明，不编造节点、角色或运行结论；不为凑数复制同一材料，同一信息不跨章重复制表。表格一律三线表，已提供字段和记录不得静默截断；数值缺失标为未提供，不猜测数值或测试结果，联合约束完整写入单元格，列宽按内容分配，长英文按词或标识边界换行不折断。'
            '图题表题为不超过二十字的名词性短语，不写过程式或审计式表述，不手写编号。ER按明确引用及可空/唯一条件画基数；静态调用不能当运行时序。'
            '保留skip、todo、失败、未执行状态，不编造测试结果。图后用独立段落解释具体元素、关系和设计理由；编号与交叉引用交给程序，已有图表优先引用。'
            '生成前检查提示词、目标与依据，生成后检查实际图片或Word表格；未完成的视觉或来源语义核对保留待核对状态，不得冒充全部通过。')
