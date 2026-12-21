"""Structured loaders and chunking, adapted from GPT Researcher's LangChain document flow."""

import re
from collections.abc import Iterator
from io import BytesIO
from pathlib import PurePosixPath
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from docx import Document as WordDocument
from docx.table import Table
from langchain_core.document_loaders import BaseLoader
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from openpyxl import load_workbook
from pypdf import PdfReader

from agentflow.core.llm import TaskError

FORMATS = {'.pdf', '.docx', '.txt', '.md', '.xlsx'}
MAX_UPLOAD = 10 * 1024 * 1024
MAX_DOCUMENTS = 30
MAX_CHUNKS = 600
CHUNK_SIZE = 420
CHUNK_OVERLAP = 80
SPLITTER = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP,
    separators=['\n\n', '\n', '。', '！', '？', '；', '，', ' ', ''],
)


def filename_and_format(name: str) -> tuple[str, str]:
    name = name.strip()
    suffix = PurePosixPath(name).suffix.lower()
    if not name or len(name) > 180 or name.startswith('.') or re.search(r'[/\\:\x00-\x1f\x7f]', name):
        raise TaskError('文件名不合法。')
    if suffix not in FORMATS:
        raise TaskError('仅支持 PDF、DOCX、TXT、MD 和 XLSX。')
    return name, suffix


def inspect_office(data: bytes, main: str) -> None:
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 1200 or sum(entry.file_size for entry in entries) > 40 * 1024 * 1024:
                raise TaskError('Office 文件展开后超出处理限制。')
            for entry in entries:
                path = PurePosixPath(entry.filename)
                if (path.is_absolute() or '..' in path.parts or '\\' in entry.filename or entry.flag_bits & 1
                        or 'vbaproject' in entry.filename.lower() or entry.file_size > 16 * 1024 * 1024):
                    raise TaskError('Office 文件包含不支持的路径、加密、宏或超大组件。')
            if main not in archive.namelist() or '[Content_Types].xml' not in archive.namelist():
                raise TaskError('Office 文件内容与扩展名不匹配。')
    except BadZipFile as error:
        raise TaskError('无法读取 Office 文件。') from error


class StructuredLoader(BaseLoader):
    def __init__(self, name: str, suffix: str, data: bytes):
        self.name = name
        self.suffix = suffix
        self.data = data

    def lazy_load(self) -> Iterator[Document]:
        loaders = {'.pdf': self.pdf, '.docx': self.word, '.xlsx': self.sheet,
                   '.txt': self.text, '.md': self.text}
        for text, metadata in loaders[self.suffix]():
            text = text.strip()
            if text:
                yield Document(page_content=text, metadata={'filename': self.name, **metadata})

    def pdf(self):
        if not self.data.startswith(b'%PDF-'):
            raise TaskError('PDF 内容与扩展名不匹配。')
        reader = PdfReader(BytesIO(self.data))
        if reader.is_encrypted:
            raise TaskError('暂不支持加密 PDF。')
        if len(reader.pages) > 120:
            raise TaskError('PDF 最多支持 120 页。')
        found = False
        for page_number, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or '').strip()
            if text:
                found = True
                yield text, {'page': page_number, 'locator': f'第 {page_number} 页'}
        if not found:
            raise TaskError('PDF 没有可提取的文字。首版不支持扫描件或图片 OCR。')

    def word(self):
        inspect_office(self.data, 'word/document.xml')
        document = WordDocument(BytesIO(self.data))
        heading = ''
        for number, block in enumerate(document.iter_inner_content(), 1):
            if isinstance(block, Table):
                for row_number, row in enumerate(block.rows, 1):
                    text = ' | '.join(cell.text.strip() for cell in row.cells)
                    if text.strip(' |'):
                        yield text, {'paragraph': number, 'heading': heading, 'locator': f'第 {number} 个文档块 · 表格第 {row_number} 行'}
            else:
                style = block.style.name if block.style else ''
                if style.startswith('Heading') or style == 'Title':
                    heading = block.text.strip()[:120]
                yield block.text, {'paragraph': number, 'heading': heading, 'locator': f'第 {number} 个文档块'}

    def sheet(self):
        inspect_office(self.data, 'xl/workbook.xml')
        workbook = load_workbook(BytesIO(self.data), read_only=True, data_only=True, keep_links=False)
        try:
            if len(workbook.worksheets) > 40:
                raise TaskError('Excel 最多支持 40 张工作表。')
            used = 0
            for tab in workbook.worksheets:
                rows = tab.iter_rows(max_col=min(tab.max_column or 40, 40), values_only=True)
                headings = next(rows, ())
                for row_number, row in enumerate(rows, 2):
                    if row_number > 3000:
                        raise TaskError('Excel 行号超出处理限制。')
                    cells = [f'{head or f"第 {index} 列"}：{value}' for index, (head, value) in
                             enumerate(zip(headings, row), 1) if value is not None and str(value).strip()]
                    if not cells:
                        continue
                    used += 1
                    if used > 2000:
                        raise TaskError('Excel 最多支持 2,000 条非空数据行。')
                    yield '；'.join(cells), {'worksheet': tab.title, 'row': row_number,
                                            'locator': f'{tab.title} · 第 {row_number} 行'}
        finally:
            workbook.close()

    def text(self):
        if b'\0' in self.data:
            raise TaskError('纯文本含有二进制数据。')
        for charset in ('utf-8-sig', 'gb18030'):
            try:
                text = self.data.decode(charset)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise TaskError('无法解码文本，请保存为 UTF-8 后重试。')
        if any(ord(char) < 32 and char not in '\r\n\t' for char in text):
            raise TaskError('纯文本含有控制字符。')
        heading = ''
        for number, paragraph in enumerate(re.split(r'\n\s*\n', text), 1):
            if title := re.match(r'^\s*#{1,6}\s+([^\n]+)', paragraph):
                heading = title[1].strip()[:120]
            yield paragraph, {'paragraph': number, 'heading': heading, 'locator': f'第 {number} 段'}


def chunks_for(knowledge_base_id: str, document_id: str, name: str, suffix: str, data: bytes) -> list[Document]:
    chunks: list[Document] = []
    for section in StructuredLoader(name, suffix, data).lazy_load():
        for chunk in SPLITTER.split_documents([section]):
            if len(chunks) >= MAX_CHUNKS:
                raise TaskError(f'文档切分结果超过 {MAX_CHUNKS} 个片段。')
            identifier = str(uuid4())
            chunk.id = identifier
            chunk.metadata.update(knowledge_base_id=knowledge_base_id, document_id=document_id, chunk_id=identifier)
            chunks.append(chunk)
    if not chunks:
        raise TaskError('文件中没有可索引的文本。')
    return chunks
