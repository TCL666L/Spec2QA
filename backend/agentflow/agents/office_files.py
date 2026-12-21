import re
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from agentflow.research_schema import FileKind, Plan, ReportDraft, Source, Verification

MIME_TYPES = {
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}
LABELS = {'verified': '已核实', 'partial': '部分核实', 'unverified': '未核实'}
ILLEGAL_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')


def clean_text(text: str) -> str:
    return ILLEGAL_XML.sub('', text)


def file_name(plan: Plan, kind: FileKind) -> str:
    names = {
        'none': ('会议纪要', '行动清单'),
        'knowledge': ('知识库报告', '知识库证据表'),
    }.get(plan.research, ('调研报告', '调研对比表'))
    return f'{names[kind == "xlsx"]}.{kind}'


def source_time(source: Source) -> str:
    return source.queried_at.strftime('%Y-%m-%d %H:%M:%S UTC')


def cited_sources(sources: list[Source], check: Verification) -> list[Source]:
    identifiers = {ref.source_id for claim in check.claims for ref in claim.citations}
    return [source for source in sources if source.id in identifiers]


def comparison(sources: list[Source], verification: Verification):
    findings = {item.source_id: item for item in verification.findings}
    for source in sources:
        if source.kind != 'github':
            continue
        finding = findings.get(source.id)
        supported = finding is not None and finding.status != 'unverified'
        yield (
            source.title, source.stars if source.stars is not None else '未核实', source.license or '未核实',
            finding.core if supported and finding.core else '未核实',
            finding.scenario if supported and finding.scenario else '未核实',
            LABELS[finding.status] if finding else '未核实', source.url, source_time(source),
        )


def write_document(draft: ReportDraft, plan: Plan, sources: list[Source], check: Verification) -> bytes:
    document = Document()
    for style_name in ('Normal', 'Title', 'Heading 1', 'Heading 2'):
        style = document.styles[style_name]
        style.font.name = 'Microsoft YaHei'
        style.font.color.rgb = RGBColor.from_string('173D30' if style_name.startswith('Heading') else '202A25')
        style.element.get_or_add_rPr().rFonts.set(qn('w:eastAsia'), 'Microsoft YaHei')
    document.styles['Normal'].font.size = Pt(10.5)
    document.styles['Normal'].paragraph_format.line_spacing = 1.23
    document.styles['Normal'].paragraph_format.space_after = Pt(6)
    title_style = document.styles['Title']
    title_style.font.size = Pt(23)
    properties = title_style.element.get_or_add_pPr()
    if (border := properties.find(qn('w:pBdr'))) is not None:
        properties.remove(border)
    document.add_paragraph(clean_text(draft.title), 'Title')
    document.add_paragraph(clean_text(draft.overview if plan.research != 'knowledge'
                                      else '结论依据所选知识库中的实际检索片段。'))
    document.add_paragraph(clean_text(f'核验状态　{LABELS[check.status]}\n{check.summary}'))

    if plan.research == 'none':
        document.add_heading('会议结论', level=1)
        for conclusion in check.conclusions:
            document.add_paragraph(clean_text(conclusion.text), 'List Bullet')
        document.add_heading('待办事项', level=1)
        for item in check.actions:
            document.add_paragraph(clean_text(f'{item.item}　｜　负责人 {item.owner}　｜　期限 {item.deadline}'))
    elif plan.research == 'knowledge':
        document.add_heading('依据知识库核实的内容', level=1)
        for claim in check.claims:
            markers = ' '.join(f'[{ref.source_id}]' for ref in claim.citations)
            document.add_paragraph(clean_text(f'{claim.text} {markers}'), 'List Bullet')
        document.add_heading('引用原文', level=1)
        by_id = {source.id: source for source in sources}
        seen: set[tuple[str, str]] = set()
        for claim in check.claims:
            for ref in claim.citations:
                pair = (ref.source_id, ref.quote)
                if pair in seen:
                    continue
                seen.add(pair)
                source = by_id[ref.source_id]
                document.add_paragraph(clean_text(f'[{source.id}] {source.title} · {source.locator}\n{ref.quote}'))
        sources = []
    elif plan.research == 'github':
        document.add_heading('项目对比', level=1)
        for name, stars, license_id, core, scenario, status, url, queried in comparison(sources, check):
            document.add_heading(clean_text(name), level=2)
            document.add_paragraph(clean_text(f'GitHub Stars　{stars}　　许可证　{license_id}　　{status}'))
            document.add_paragraph(clean_text(f'核心功能　{core}\n适用场景　{scenario}'))
            document.add_paragraph(clean_text(f'项目页面　{url}\n查询时间　{queried}'))
    else:
        document.add_heading('核验发现', level=1)
        for item in check.findings:
            document.add_paragraph(clean_text(f'{LABELS[item.status]}　{item.core or item.note or "未核实"}'))

    if check.issues:
        document.add_heading('待核实事项', level=1)
        for issue in check.issues:
            document.add_paragraph(clean_text(issue), 'List Bullet')
    if sources:
        document.add_heading('来源与查询时间', level=1)
        for source in sources:
            document.add_paragraph(clean_text('\n'.join(filter(None, (
                source.title, source_time(source), source.url, source.api_url, source.readme_url,
            )))))

    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def append_row(sheet, row):
    sheet.append([clean_text(value) if isinstance(value, str) else value for value in row])
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = 's'


def format_sheet(sheet, widths):
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.row_dimensions[1].height = 25
    for row in sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical='top', wrap_text=True)
            if cell.row == 1:
                cell.fill = PatternFill('solid', fgColor='215843')
                cell.font = Font(name='Microsoft YaHei', bold=True, color='FFFFFF')
            else:
                cell.font = Font(name='Microsoft YaHei', size=10, color='25362F')
                if cell.row % 2 == 0:
                    cell.fill = PatternFill('solid', fgColor='EDF5EF')
                if isinstance(cell.value, int):
                    cell.number_format = '#,##0'


def write_workbook(draft: ReportDraft, plan: Plan, sources: list[Source], check: Verification) -> bytes:
    book = Workbook()
    sheet = book.active
    book.properties.title = clean_text(draft.title)
    if plan.research == 'none':
        sheet.title = '行动清单'
        append_row(sheet, ['待办事项', '负责人', '期限', '会议原文依据'])
        for item in check.actions:
            append_row(sheet, [item.item, item.owner, item.deadline, item.excerpt])
        format_sheet(sheet, [45, 18, 19, 48])
        decisions = book.create_sheet('会议结论')
        append_row(decisions, ['结论', '会议原文依据'])
        for conclusion in check.conclusions:
            append_row(decisions, [conclusion.text, conclusion.excerpt])
        format_sheet(decisions, [54, 54])
    elif plan.research == 'knowledge':
        sheet.title = '知识库结果'
        append_row(sheet, ['条目', '数值或标准', '单位', '已核实内容', '引用编号'])
        for claim in check.claims:
            append_row(sheet, [claim.label or claim.text[:45], claim.value, claim.unit, claim.text,
                               '、'.join(ref.source_id for ref in claim.citations)])
        format_sheet(sheet, [25, 18, 12, 58, 16])
        for index in range(2, sheet.max_row + 1):
            sheet.row_dimensions[index].height = 48
        evidence = book.create_sheet('引用原文')
        append_row(evidence, ['引用编号', '文件名称', '定位', '原文', '检索时间'])
        by_id = {source.id: source for source in cited_sources(sources, check)}
        seen = set()
        for claim in check.claims:
            for ref in claim.citations:
                pair = (ref.source_id, ref.quote)
                if pair not in seen:
                    source = by_id[ref.source_id]
                    append_row(evidence, [source.id, source.title, source.locator, ref.quote, source_time(source)])
                    seen.add(pair)
        format_sheet(evidence, [14, 30, 28, 65, 25])
        for index in range(2, evidence.max_row + 1):
            evidence.row_dimensions[index].height = 55
        sources = []
    elif plan.research == 'github':
        sheet.title = '项目对比'
        append_row(sheet, ['项目名称', 'GitHub Stars', '开源许可证', '核心功能', '适用场景', '核验状态', '项目来源', '查询时间'])
        for row in comparison(sources, check):
            append_row(sheet, row)
        format_sheet(sheet, [31, 15, 17, 50, 44, 15, 47, 26])
        for index in range(2, sheet.max_row + 1):
            sheet.row_dimensions[index].height = 58
    else:
        sheet.title = '核验发现'
        append_row(sheet, ['来源', '核验状态', '发现', '说明'])
        source_urls = {source.id: source.url for source in sources}
        for item in check.findings:
            append_row(sheet, [source_urls[item.source_id], LABELS[item.status], item.core, item.note])
        format_sheet(sheet, [46, 14, 55, 48])

    if sources:
        evidence = book.create_sheet('来源')
        append_row(evidence, ['标题', '来源类型', '来源 URL', '元数据接口', 'README 接口', '查询时间'])
        for source in sources:
            append_row(evidence, [source.title, source.kind, source.url, source.api_url, source.readme_url, source_time(source)])
        format_sheet(evidence, [32, 14, 52, 60, 60, 26])

    notes = book.create_sheet('核验说明')
    append_row(notes, ['项目', '说明'])
    append_row(notes, ['整体状态', LABELS[check.status]])
    append_row(notes, ['核验摘要', check.summary])
    for issue in check.issues:
        append_row(notes, ['待核实', issue])
    format_sheet(notes, [20, 85])
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()
