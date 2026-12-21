from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from agentflow.agents.knowledge_agent import UNKNOWN, knowledge_answer, validate_knowledge
from agentflow.core.llm import TaskError
from agentflow.embeddings import ASSETS, MODEL_CACHE
from agentflow.knowledge_parsing import inspect_office
from agentflow.rag_schema import CitedClaim, EvidenceQuote
from agentflow.research_schema import Source, Verification
from agentflow.service import create_app
from agentflow.settings import Settings


def test_citations_reject_unknown_source_and_invented_number():
    source = Source(id='K1', kind='knowledge', title='差旅制度', url='', summary='住宿上限为480元/晚。',
                    locator='第 2 页', queried_at=datetime.now(UTC), page=2)
    good = CitedClaim(text='住宿上限 480 元/晚。', citations=[EvidenceQuote(source_id='K1', quote='住宿上限为480元/晚。')])
    wrong = good.model_copy(update={'text': '住宿上限 490 元/晚。'})
    invented = good.model_copy(update={'citations': [EvidenceQuote(source_id='K9', quote='住宿上限为480元/晚。')]})
    check = validate_knowledge(Verification(status='verified', summary='核验', claims=[good, wrong, invented]), [source])
    assert check.status == 'partial' and check.claims == [good]
    assert '490' not in knowledge_answer(check)
    assert knowledge_answer(validate_knowledge(Verification(status='verified', summary='核验', claims=[wrong]), [source])) == UNKNOWN


def test_upload_boundary_and_invalid_type(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    with TestClient(create_app(settings), base_url='http://localhost') as client:
        kb = client.post('/api/knowledge-bases', json={'name': '测试库'}).json()
        route = '/api/knowledge-bases/' + kb['id'] + '/documents'
        assert client.post(route, params={'filename': '../.env.txt'}, content=b'test').status_code == 400
        assert client.post(route, params={'filename': 'app.exe'}, content=b'test').status_code == 400
        assert client.post(route, params={'filename': 'empty.txt'}, content=b'').status_code == 400
        assert client.post(route, params={'filename': 'large.txt'}, headers={'Content-Length': str(11 * 1024 * 1024)},
                           content=b'test').status_code == 413
        assert client.delete('/api/knowledge-bases/' + kb['id']).status_code == 204
        assert client.get('/api/knowledge-bases').json() == []


def test_office_archive_rejects_traversal_before_loading():
    data = BytesIO()
    with ZipFile(data, 'w') as archive:
        archive.writestr('../outside.txt', 'test')
        archive.writestr('[Content_Types].xml', '')
        archive.writestr('word/document.xml', '')
    with pytest.raises(TaskError, match='路径'):
        inspect_office(data.getvalue(), 'word/document.xml')


@pytest.mark.skipif(not all((MODEL_CACHE / Path(name).name).exists() for name in ASSETS),
                    reason='Local CPU model is not prepared. Run scripts/prepare_embeddings.py.')
def test_real_cpu_vector_retrieval_and_synchronized_delete(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    with TestClient(create_app(settings), base_url='http://localhost') as client:
        kb = client.post('/api/knowledge-bases', json={'name': '向量测试库'}).json()
        route = '/api/knowledge-bases/' + kb['id']
        documents = [
            ('费用.txt', '上海的酒店住宿上限为480元每人每晚。'),
            ('休假.md', '# 休假制度\n\n正式员工每服务年度享有12天带薪年假。'),
        ]
        created = []
        for filename, content in documents:
            posted = client.post(route + '/documents', params={'filename': filename}, content=content.encode())
            assert posted.status_code == 202
            created.append(posted.json())
        end = monotonic() + 20
        while monotonic() < end:
            detail = client.get(route).json()
            if all(row['status'] == 'ready' for row in detail['documents']):
                break
            sleep(.15)
        count = sum(row['chunk_count'] for row in detail['documents'])
        assert count == detail['vector_count'] and detail['dimensions'] == 512
        kb_id = UUID(kb['id'])
        service = client.app.state.knowledge
        results = client.portal.call(service.retrieve, kb_id, None, ['出差到上海住宾馆的最高额度是多少？'])
        assert results[0][0].metadata['filename'] == '费用.txt'
        assert client.delete(route + '/documents/' + created[0]['id']).status_code == 204
        removed = next(row['chunk_count'] for row in detail['documents'] if row['id'] == created[0]['id'])
        assert client.get(route).json()['vector_count'] == count - removed
        results = client.portal.call(service.retrieve, kb_id, None, ['出差到上海住宾馆的最高额度是多少？'])
        assert all(doc.metadata['document_id'] != created[0]['id'] for doc, _ in results)
        assert client.delete(route).status_code == 204
        assert service.collection(kb_id) is None
