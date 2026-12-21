import re

from agentflow.research_schema import FileKind, Verification

OUTPUT = re.compile(r'生成|输出|交付|导出|制作|给出|提供|产出|整理成|保存为|\b(?:generate|export|create|deliver)\b', re.I)
FORMAT_PATTERNS: tuple[tuple[FileKind, str], ...] = (
    ('docx', r'(?<![A-Za-z0-9])(?:word|docx)(?![A-Za-z0-9])'),
    ('xlsx', r'(?<![A-Za-z0-9])(?:excel|xlsx)(?![A-Za-z0-9])'),
)
ACTION_COUNT = re.compile(r'(?:列出|记录|保留|提取|整理)\s*([1-9一二两三四五六七八九])\s*[条项个]\s*(?:行动|待办|任务)')


def explicit_deliverables(prompt: str) -> list[FileKind]:
    required = set()
    for clause in re.split(r'[。！；;\n]', prompt):
        if not OUTPUT.search(clause):
            continue
        for kind, pattern in FORMAT_PATTERNS:
            positive = re.search(pattern, clause, re.I)
            negative = re.search(r'(?:不需要|不要|无需|不必|无需生成|不生成|不输出|禁止生成|without)\s*' + pattern, clause, re.I)
            if positive and not negative:
                required.add(kind)
    return [kind for kind, _ in FORMAT_PATTERNS if kind in required]


def verify_office_fields(check: Verification, prompt: str) -> Verification:
    if check.status != 'verified':
        return check
    issues = []
    if re.search(r'待办|行动清单|行动项', prompt) and not check.actions:
        issues.append('未核实任务要求的待办事项。')
    if re.search(r'会议结论|会议决定', prompt) and not check.conclusions:
        issues.append('未核实任务要求的会议结论。')
    if re.search(r'负责人|责任人|责任者', prompt) and any(action.owner == '未指定' for action in check.actions):
        issues.append('部分待办事项缺少可核实的负责人。')
    if re.search(r'期限|截止日期|截止时间', prompt) and any(action.deadline == '未指定' for action in check.actions):
        issues.append('部分待办事项缺少可核实的期限。')
    if match := ACTION_COUNT.search(prompt):
        number = match[1]
        count = int(number) if number.isdecimal() else '一二三四五六七八九'.index(number.replace('两', '二')) + 1
        if len(check.actions) < count:
            issues.append(f'请求 {count} 项待办，核实到 {len(check.actions)} 项。')
    return check.model_copy(update={'status': 'partial', 'issues': [*check.issues, *issues][:12]}) if issues else check
