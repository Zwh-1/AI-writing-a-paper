"""Extensible vocabulary that turns structural names into readable capability names.

The index derives capabilities from directory and file names, which are written
in whatever language the repository uses. This module holds the default
bilingual glossary, the layer labels and the naming rules; a project can extend
or override any entry without touching the derivation code.

Override order, later wins:
1. ``DEFAULT_TERMS`` below;
2. the project glossary table (``terms``), which the workbench already uses for
   retrieval aliases;
3. the per-project capability vocabulary stored in settings, including
   ``ignore`` (extra plumbing names) and ``rename`` (subject -> display name).

Nothing here is project-specific in a way that would mislabel another
repository: unknown words simply stay as written.
"""
from __future__ import annotations

import re

from . import db

# Word-level glossary. Keys are lowercase English tokens as they appear after
# camelCase splitting; values are the Chinese label used in capability names.
DEFAULT_TERMS = {
    'credential': '凭证', 'credentials': '凭证', 'certificate': '证书',
    'identity': '身份', 'auth': '认证', 'authentication': '认证',
    'authorization': '授权', 'authorize': '授权', 'permission': '权限',
    'permissions': '权限', 'role': '角色', 'roles': '角色', 'user': '用户',
    'users': '用户', 'account': '账户', 'accounts': '账户', 'session': '会话',
    'login': '登录', 'logout': '登出', 'register': '注册', 'recovery': '找回',
    'wallet': '钱包', 'keystore': '密钥库', 'key': '密钥', 'keys': '密钥',
    'signature': '签名', 'sign': '签名', 'verify': '校验', 'verifier': '验证器',
    'verification': '验证', 'validate': '校验', 'validation': '校验',
    'issuer': '发行方', 'issuance': '发行', 'issue': '发行', 'mint': '铸造',
    'minting': '铸造', 'revoke': '撤销', 'revocation': '撤销', 'revoked': '撤销',
    'evolve': '进化', 'evolution': '进化', 'upgrade': '升级', 'downgrade': '降级',
    'sbt': '灵魂绑定代币', 'token': '代币', 'nft': '非同质化代币',
    'contract': '合约', 'contracts': '合约', 'registry': '注册表',
    'reputation': '信誉', 'score': '评分', 'scoring': '评分', 'trust': '信任',
    'guard': '防护', 'guardian': '守护', 'circuit': '熔断', 'breaker': '熔断',
    'pause': '暂停', 'paused': '暂停', 'emergency': '应急', 'freeze': '冻结',
    'governance': '治理', 'election': '选举', 'vote': '投票', 'voting': '投票',
    'proposal': '提案', 'proposals': '提案', 'council': '理事会',
    'impeachment': '弹劾', 'arbitration': '仲裁', 'dispute': '争议',
    'archive': '档案', 'archives': '档案', 'record': '记录', 'records': '记录',
    'transcript': '成绩单', 'grade': '成绩', 'grades': '成绩', 'course': '课程',
    'courses': '课程', 'student': '学生', 'students': '学生', 'teacher': '教师',
    'counselor': '辅导员', 'school': '学校', 'college': '学院',
    'university': '高校', 'education': '教育', 'academic': '学业',
    'achievement': '成就', 'honor': '荣誉', 'award': '奖励', 'scholarship': '奖学金',
    'material': '材料', 'materials': '材料', 'approval': '审批', 'approve': '审批',
    'review': '审核', 'reviewer': '审核人', 'audit': '审计', 'auditing': '审计',
    'settlement': '结算', 'payment': '支付', 'billing': '计费', 'invoice': '账单',
    'batch': '批量', 'bulk': '批量', 'anchor': '锚定', 'anchoring': '锚定',
    'chain': '链', 'blockchain': '区块链', 'bridge': '跨链桥', 'swap': '兑换',
    'transfer': '转移', 'transaction': '交易', 'gas': '燃料费',
    'storage': '存储', 'ipfs': '星际文件系统', 'upload': '上传',
    'download': '下载', 'export': '导出', 'import': '导入', 'imports': '导入',
    'search': '检索', 'query': '查询', 'filter': '筛选', 'pagination': '分页',
    'notification': '通知', 'message': '消息', 'messages': '消息', 'chat': '对话',
    'assistant': '助手', 'agent': '智能体', 'ai': '人工智能', 'model': '模型',
    'prompt': '提示词', 'embedding': '向量', 'vector': '向量', 'index': '索引',
    'cache': '缓存', 'queue': '队列', 'job': '任务', 'jobs': '任务',
    'task': '任务', 'tasks': '任务', 'scheduler': '调度', 'worker': '工作进程',
    'event': '事件', 'events': '事件', 'listener': '监听', 'webhook': '回调',
    'report': '报表', 'reports': '报表', 'statistics': '统计', 'stats': '统计',
    'dashboard': '仪表盘', 'explorer': '浏览器', 'admin': '管理',
    'settings': '设置', 'config': '配置', 'configuration': '配置',
    'profile': '资料', 'profiles': '资料', 'account-settings': '账户设置',
    'error': '错误', 'errors': '错误', 'loading': '加载', 'layout': '布局',
    'broadcast': '公告', 'broadcasts': '公告', 'notice': '通知', 'news': '新闻',
    'feedback': '反馈', 'ticket': '工单', 'support': '支持', 'help': '帮助',
    'legal': '法务', 'privacy': '隐私', 'terms': '条款', 'policy': '策略',
    'monitor': '监控', 'metrics': '指标', 'health': '健康检查', 'log': '日志',
    'logs': '日志', 'diagnostic': '诊断', 'debug': '调试',
    'document': '文档', 'documents': '文档', 'file': '文件', 'files': '文件',
    'image': '图片', 'images': '图片', 'media': '媒体', 'video': '视频',
    'canvas': '画布', 'visual': '可视化', 'visuals': '可视化', 'chart': '图表',
    'theme': '主题', 'i18n': '国际化', 'locale': '语言', 'language': '语言',
    'migration': '迁移', 'migrations': '迁移', 'backup': '备份', 'restore': '恢复',
    'sync': '同步', 'synchronization': '同步', 'transfer-owner': '所有权转移',
    'factory': '工厂', 'proxy': '代理', 'upgradeable': '可升级',
    'implementation': '实现', 'logic': '逻辑', 'handler': '处理器',
    'helper': '辅助', 'shared': '共享', 'common': '通用', 'core': '核心',
    'utils': '工具', 'types': '类型', 'interface': '接口', 'interfaces': '接口',
    'api': '接口', 'service': '服务', 'services': '服务', 'domain': '领域',
    'application': '应用', 'infrastructure': '基础设施', 'features': '功能',
    'pages': '页面', 'page': '页面', 'components': '组件', 'component': '组件',
    'hooks': '钩子', 'store': '状态', 'stores': '状态', 'state': '状态',
    'router': '路由', 'routes': '路由', 'route': '路由', 'controller': '控制器',
    'middleware': '中间件', 'adapter': '适配器', 'adapters': '适配器',
    'repository': '仓储', 'repositories': '仓储', 'entity': '实体',
    'entities': '实体', 'schema': '模式', 'schemas': '模式', 'table': '表',
    'tables': '表', 'database': '数据库', 'db': '数据库', 'sql': '查询语句',
    'main': '主入口', 'entry': '入口', 'bootstrap': '引导', 'runtime': '运行时',
    'workflow': '工作流', 'flow': '流程', 'pipeline': '流水线',
    'orchestration': '编排', 'orchestrator': '编排器', 'strategy': '策略',
    'protocol': '协议', 'member': '成员', 'membership': '成员资格',
    'invite': '邀请', 'invitation': '邀请', 'referral': '推荐',
    'subscription': '订阅', 'plan': '方案', 'pricing': '定价',
    'coupon': '优惠券', 'order': '订单', 'orders': '订单', 'cart': '购物车',
    'product': '产品', 'products': '产品', 'inventory': '库存',
    'customer': '客户', 'customers': '客户', 'contact': '联系人',
    'comment': '评论', 'comments': '评论', 'like': '点赞', 'follow': '关注',
    'tag': '标签', 'tags': '标签', 'category': '分类', 'categories': '分类',
    'brand': '品牌', 'company': '公司', 'organization': '组织',
    'department': '部门', 'team': '团队', 'project': '项目', 'projects': '项目',
    'workspace': '工作区', 'space': '空间', 'folder': '目录',
    'version': '版本', 'versions': '版本', 'revision': '修订',
    'history': '历史', 'timeline': '时间线', 'activity': '动态',
    'attendance': '考勤', 'leave': '请假', 'schedule': '日程',
    'calendar': '日历', 'appointment': '预约', 'booking': '预订',
    'course-selection': '选课', 'exam': '考试', 'exams': '考试',
    'question': '题目', 'questions': '题目', 'paper': '试卷',
    'answer': '答案', 'answers': '答案', 'grading': '阅卷',
    'library': '图书馆', 'literature': '文献', 'citation': '引用',
    'reference': '参考', 'references': '参考', 'bibliography': '参考文献',
    'thesis': '论文', 'manuscript': '文稿', 'draft': '草稿', 'drafts': '草稿',
    'outline': '大纲', 'chapter': '章节', 'chapters': '章节', 'section': '小节',
    'format': '格式', 'formatting': '排版', 'style': '样式', 'template': '模板',
    'export-docx': '导出文档', 'docx': '文档', 'pdf': 'PDF',
    'system': '系统', 'data': '数据', 'file': '文件', 'user': '用户',
    'review': '审核', 'action': '操作', 'actions': '操作', 'event': '事件',
    'status': '状态', 'detail': '详情', 'details': '详情', 'list': '列表',
    'form': '表单', 'forms': '表单', 'table': '表格', 'panel': '面板',
    'dialog': '对话框', 'modal': '弹窗', 'menu': '菜单', 'nav': '导航',
    'header': '页头', 'footer': '页脚', 'sidebar': '侧边栏', 'tab': '标签页',
    'tabs': '标签页', 'card': '卡片', 'cards': '卡片', 'chart': '图表',
    'toolbar': '工具栏', 'filter': '筛选', 'filters': '筛选', 'sort': '排序',
    'column': '列', 'columns': '列', 'row': '行', 'rows': '行', 'cell': '单元格',
    'step': '步骤', 'steps': '步骤', 'wizard': '向导', 'preview': '预览',
    'editor': '编辑器', 'view': '视图', 'views': '视图', 'home': '首页',
    'landing': '落地页', 'profile-page': '个人主页', 'settings-page': '设置页',
    'registration': '登记', 'enrollment': '注册', 'matriculation': '入学',
    'graduation': '毕业', 'alumni': '校友', 'semester': '学期', 'term': '学期',
    'credit': '学分', 'credits': '学分', 'gpa': '平均绩点', 'degree': '学位',
    'diploma': '毕业证书', 'qualification': '资质', 'competency': '能力',
    'skill': '技能', 'skills': '技能', 'growth': '成长', 'progress': '进度',
    'portfolio': '作品集', 'resume': '简历', 'internship': '实习',
    'volunteer': '志愿服务', 'practice': '实践', 'research': '科研',
    'innovation': '创新', 'competition': '竞赛', 'contest': '竞赛',
    'certificate-template': '证书模板', 'credential-type': '凭证类型',
    'selective': '选择性', 'disclosure': '披露', 'privacy-preserving': '隐私保护',
    'zero-knowledge': '零知识', 'proof': '证明', 'proofs': '证明',
    'witness': '见证数据', 'commitment': '承诺', 'nullifier': '空值标记',
    'merkle': '默克尔', 'tree': '树', 'root': '根', 'leaf': '叶节点',
    'path': '路径', 'depth': '深度', 'hash': '哈希', 'nonce': '随机数',
    'replay': '重放', 'deadline': '截止时间', 'expiry': '有效期',
    'timestamp': '时间戳', 'clock': '时钟', 'time': '时间', 'date': '日期',
    'window': '窗口', 'rate': '速率', 'limit': '限制', 'quota': '配额',
    'threshold': '阈值', 'weight': '权重', 'priority': '优先级',
    'level': '等级', 'tier': '层级', 'rank': '排名', 'ranking': '排名',
    'badge': '徽章', 'badges': '徽章', 'medal': '奖章', 'point': '积分',
    'points': '积分', 'reward': '奖励', 'penalty': '惩罚', 'appeal': '申诉',
    'appeals': '申诉', 'complaint': '投诉', 'report-abuse': '举报',
    'verification-request': '核验申请', 'attestation': '证明书',
    'endorsement': '背书', 'recommendation': '推荐信', 'reference-letter': '推荐信',
}

# Layer display names; unknown prefixes fall back to their first path segment.
LAYER_NAMES = {
    'backend/src/domain/': '业务领域层',
    'backend/src/application/': '应用编排层',
    'backend/src/infrastructure/': '基础设施层',
    'backend/src/interfaces/': '接口层',
    'backend/src/security/': '安全控制层',
    'backend/src/shared/': '共享支撑层',
    'backend/src/entry/': '运行入口',
    'backend/src/': '后端源码',
    'backend/app/': '后端模块',
    'frontend/src/features/': '前端业务功能',
    'frontend/src/app/': '前端路由页面',
    'frontend/src/pages/': '前端页面',
    'frontend/src/components/': '前端组件',
    'frontend/src/stores/': '前端状态',
    'frontend/src/api/': '前端接口封装',
    'frontend/src/core/': '前端核心',
    'frontend/src/': '前端源码',
    'frontend/': '前端工程',
    'contracts/contracts/': '智能合约',
    'contracts/': '合约工程',
    'backend/': '后端工程',
    'circom/': '零知识电路',
    'circuits/': '零知识电路',
    'ecosystem/packages/': '生态工具包',
    'ecosystem/': '生态工程',
    'scripts/': '脚本',
    'docs/': '文档',
}

# Default scenario templates by capability kind; the index appends the subject.
SCENARIOS = {
    'contract': ('链上状态变更与约束校验', '合约调用的前置条件与失败分支'),
    'data': ('数据实体与字段约束的说明', '表结构与状态流转的描述'),
    'interface': ('页面交互与用户操作路径', '前端状态与接口调用'),
    'security': ('权限判定与越权防护', '拒绝路径与审计记录'),
    'entry': ('请求进入后的处理链路', '启动与初始化过程'),
    'module': ('业务处理流程与模块协作', '异常与边界条件'),
}

# Names that describe plumbing rather than a subject. Files under them join the
# nearest meaningful parent instead of forming their own capability.
DEFAULT_IGNORE = {
    'utils', 'util', 'helpers', 'helper', 'common', 'shared', 'types', 'type',
    'constants', 'constant', 'config', 'configs', 'errors', 'error', 'hooks',
    'hook', 'styles', 'style', 'assets', 'layouts', 'layout', 'lib', 'libs',
    'mocks', 'mock', 'fixtures', 'fixture', '__tests__', 'test', 'tests',
    'spec', 'specs', 'index', 'src', 'dist', 'build', 'public', 'static',
    'typings', 'interfaces', 'models', 'model', 'dto', 'entities',
    'middlewares', 'middleware', 'decorators', 'guards', 'guard', 'store',
    'stores', 'routes', 'router', 'pages', 'views', 'components', 'composables',
    'directives', 'plugins', 'migrations', 'seeders', 'seeds', 'docs', 'doc',
    'scripts', 'tools', 'bin', 'vendor', 'third_party', 'generated', 'gen',
    'application', 'domain', 'features', 'roles', 'role', 'admin', 'layout',
    'loading', 'error', 'not-found', 'template', 'default', 'providers',
    'context', 'contexts', 'constants', 'enums', 'enum', 'validators',
    'validator', 'parsers', 'parser', 'resolvers', 'resolver', 'graphql',
}

# File stems that only describe a routing placeholder; the directory names the
# feature instead.
PAGE_STEMS = {'page', 'layout', 'loading', 'error', 'not-found', 'route',
              'template', 'default', 'index', 'mod', '__init__', 'main',
              'app', 'server', 'bootstrap', 'setup', 'config'}

# Config or generated files that must never become a capability on their own.
IGNORED_FILE = re.compile(
    r'(?:^|/)(?:package(?:-lock)?\.json|tsconfig[^/]*\.json|yarn\.lock|pnpm-lock\.yaml|'
    r'\.eslintrc[^/]*|\.prettierrc[^/]*|vite\.config\.[jt]s|'
    r'next\.config\.[jt]s|tailwind\.config\.[jt]s|postcss\.config\.[jt]s|'
    r'hardhat\.config\.[jt]s|foundry\.toml|remappings\.txt|'
    r'\.env[^/]*|dockerfile|docker-compose[^/]*\.ya?ml|makefile)$', re.I)

IGNORED_SUFFIX = {'.json', '.yaml', '.yml', '.toml', '.lock', '.css', '.scss',
                  '.less', '.html', '.xml', '.svg', '.png', '.jpg', '.jpeg',
                  '.gif', '.ico', '.woff', '.woff2', '.ttf', '.map', '.md',
                  '.txt', '.rst', '.snap', '.log'}

CJK = re.compile(r'[\u3400-\u9fff]')

# Suffix appended when the layer, not the name, already states the technology.
# Kept short: the capability's own subject stays the dominant word.
LAYER_SUFFIX = {
    'contracts/contracts/': '合约',
}


def overrides(pid):
    """Per-project vocabulary overrides; unknown or malformed values are ignored."""
    value = db.setting('capability_vocabulary:' + pid, {})
    if not isinstance(value, dict):
        return {'terms': {}, 'ignore': [], 'rename': {}, 'layer_names': {}}
    terms = value.get('terms') if isinstance(value.get('terms'), dict) else {}
    ignore = [str(item).casefold() for item in value.get('ignore', []) if isinstance(item, str)]
    rename = value.get('rename') if isinstance(value.get('rename'), dict) else {}
    layer_names = value.get('layer_names') if isinstance(value.get('layer_names'), dict) else {}
    return {'terms': {str(k).casefold(): str(v) for k, v in terms.items()},
            'ignore': ignore,
            'rename': {str(k).casefold(): str(v) for k, v in rename.items()},
            'layer_names': {str(k): str(v) for k, v in layer_names.items()}}


def glossary(pid):
    """Merge the default glossary with the project glossary table and overrides."""
    value = dict(DEFAULT_TERMS)
    for row in db.rows('SELECT zh,en FROM terms WHERE project_id=?', (pid,)):
        for word in re.findall(r'[A-Za-z][A-Za-z0-9]*', str(row['en'])):
            if CJK.search(str(row['zh'])):
                value.setdefault(word.casefold(), str(row['zh']))
    value.update(overrides(pid)['terms'])
    return value


def ignore_names(pid):
    return DEFAULT_IGNORE | set(overrides(pid)['ignore'])


def layer_name(pid, prefix, fallback=''):
    custom = overrides(pid)['layer_names']
    return custom.get(prefix) or LAYER_NAMES.get(prefix) or fallback or prefix.rstrip('/') or '项目'


def label(pid, subject, layer_prefix=''):
    """Translate a subject word by word, but only when every word is known.

    A half-translated name such as "system 防护" reads worse than the original
    and hides which repository term it came from, so partial matches are left
    untouched. A disambiguating subject can repeat the layer word ("熔断 熔断"
    when both the parent segment and the subject are 熔断), so repeats collapse.
    For a Solidity module the layer word moves to the end instead of piling up
    in front: "凭证合约" reads as one thing, "合约 凭证" reads as two.
    """
    if not subject:
        return ''
    renamed = overrides(pid)['rename'].get(subject.casefold())
    if renamed:
        return renamed
    words = subject.split()
    if any(CJK.search(word) for word in words):
        return _title(_dedupe(words))
    terms = glossary(pid)
    if any(word.casefold() not in terms for word in words):
        return _title(_dedupe(words))
    translated = [terms[word.casefold()] for word in words]
    suffix = LAYER_SUFFIX.get(layer_prefix, '')
    if suffix:
        translated = [part for part in translated if part != suffix]
        if not translated:
            return suffix
        translated.append(suffix)
    unique = list(dict.fromkeys(translated))
    # Chinese words read as one term without spaces; Latin words still need them.
    joiner = '' if all(CJK.search(part) for part in unique) else ' '
    return joiner.join(unique)


def _dedupe(words):
    return list(dict.fromkeys(word for word in words if word))


def _title(words):
    parts = []
    for word in words:
        if CJK.search(word):
            parts.append(word)
        else:
            parts.append(word[:1].upper() + word[1:])
    if not parts:
        return ''
    joiner = '' if all(CJK.search(part) for part in parts) else ' '
    return joiner.join(parts)


def keywords_for(pid, subject, extra=()):
    """Search keywords for one capability, in both project languages."""
    words = [word for word in subject.split() if word]
    terms = glossary(pid)
    result = []
    for word in [*words, *extra]:
        if not word:
            continue
        result.append(word)
        translated = terms.get(word.casefold())
        if translated and translated not in result:
            result.append(translated)
    # Reverse direction: a Chinese glossary entry maps back to its English key.
    for english, chinese in terms.items():
        if chinese in result and english not in result and english not in DEFAULT_IGNORE:
            result.append(english)
    return list(dict.fromkeys(result))[:30]
