import asyncio
import logging
from threading import Lock
from uuid import UUID, uuid4

from langchain_core.documents import Document

from agentflow.core.llm import TaskError
from agentflow.embeddings import LOCAL_MODEL, create_embeddings, embedding_profile
from agentflow.knowledge_parsing import CHUNK_OVERLAP, CHUNK_SIZE, MAX_DOCUMENTS, chunks_for
from agentflow.rag_schema import KnowledgeBase, KnowledgeDocument
from agentflow.settings import Settings
from agentflow.storage import TaskStore, now

logger = logging.getLogger(__name__)


class KnowledgeService:
    def __init__(self, store: TaskStore, settings: Settings):
        self.store = store
        self.settings = settings
        self._client = None
        self._client_lock = Lock()
        self._embedding = None
        self._lock = asyncio.Lock()
        self._jobs: set[asyncio.Task] = set()

    @property
    def embedding_name(self) -> str:
        return LOCAL_MODEL if self.settings.kb_embedding_provider == 'local' else self.settings.kb_embedding_model

    def client(self):
        with self._client_lock:
            if self._client is None:
                import chromadb
                from chromadb.config import Settings as ChromaSettings

                self._client = chromadb.PersistentClient(
                    path=str(self.settings.data_dir / 'chroma'),
                    settings=ChromaSettings(anonymized_telemetry=False),
                )
        return self._client

    @staticmethod
    def collection_name(base_id: UUID) -> str:
        return f'kb_{base_id.hex}'

    def collection(self, base_id: UUID):
        from chromadb.errors import NotFoundError

        try:
            return self.client().get_collection(self.collection_name(base_id), embedding_function=None)
        except NotFoundError:
            return None

    def vectorstore(self, base_id: UUID):
        from langchain_chroma import Chroma

        identity = embedding_profile(self.settings)
        existing = self.collection(base_id)
        if existing is not None and (existing.metadata or {}).get('embedding_profile') != identity:
            raise TaskError('知识库的 Embedding 配置已改变，请使用原配置或新建知识库重新上传。')
        if self._embedding is None:
            self._embedding = create_embeddings(self.settings)
        # Reuses the toolkit's LangChain Chroma persistence and retrieval pattern.
        return Chroma(client=self.client(), collection_name=self.collection_name(base_id),
                      embedding_function=self._embedding,
                      collection_metadata={'hnsw:space': 'cosine', 'embedding_profile': identity})

    async def setup(self) -> None:
        await self.store.db.executescript('''
            CREATE TABLE IF NOT EXISTS knowledge_bases (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS knowledge_documents (
                id TEXT PRIMARY KEY, knowledge_base_id TEXT NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
                filename TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL, chunk_count INTEGER NOT NULL DEFAULT 0,
                error TEXT, created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS knowledge_documents_base ON knowledge_documents (knowledge_base_id, created_at);
        ''')
        stale = await self.store.db.execute_fetchall(
            "SELECT * FROM knowledge_documents WHERE status IN ('processing', 'deleting')",
        )
        for row in stale:
            doc = KnowledgeDocument.model_validate(dict(row))
            try:
                await asyncio.to_thread(self.delete_vectors, doc.knowledge_base_id, doc.id)
                if doc.status == 'deleting':
                    async with self.store.transaction():
                        await self.store.db.execute('DELETE FROM knowledge_documents WHERE id=?', (str(doc.id),))
                    continue
            except Exception as error:
                logger.warning('Knowledge recovery %s ended with %s', doc.id, type(error).__name__)
            await self.set_document(doc.id, 'failed', error='上次处理被中断，请删除文档后重新上传。')

    async def close(self) -> None:
        await asyncio.gather(*self._jobs, return_exceptions=True)

    async def list_bases(self) -> list[KnowledgeBase]:
        async with self.store.lock:
            rows = await self.store.db.execute_fetchall('''
                SELECT b.*, COUNT(d.id) AS document_count, COALESCE(SUM(d.chunk_count), 0) AS chunk_count
                FROM knowledge_bases b LEFT JOIN knowledge_documents d
                ON d.knowledge_base_id=b.id GROUP BY b.id ORDER BY b.created_at DESC
            ''')
        return [KnowledgeBase.model_validate(dict(row)) for row in rows]

    async def create(self, name: str) -> KnowledgeBase:
        base = KnowledgeBase(id=uuid4(), name=name, created_at=now())
        async with self.store.transaction():
            count = (await self.store.db.execute_fetchall('SELECT COUNT(*) FROM knowledge_bases'))[0][0]
            if count >= 12:
                raise TaskError('最多可创建 12 个知识库。')
            await self.store.db.execute('INSERT INTO knowledge_bases VALUES (?, ?, ?)',
                                        (str(base.id), base.name, base.created_at.isoformat()))
        return base

    async def documents(self, base_id: UUID) -> list[KnowledgeDocument]:
        async with self.store.lock:
            base = await self.store.db.execute_fetchall('SELECT id FROM knowledge_bases WHERE id=?', (str(base_id),))
            if not base:
                raise TaskError('知识库不存在。')
            rows = await self.store.db.execute_fetchall(
                'SELECT * FROM knowledge_documents WHERE knowledge_base_id=? ORDER BY created_at DESC', (str(base_id),),
            )
        return [KnowledgeDocument.model_validate(dict(row)) for row in rows]

    async def check_scope(self, base_id: UUID, document_id: UUID | None) -> None:
        documents = await self.documents(base_id)
        if document_id and not any(doc.id == document_id and doc.status == 'ready' for doc in documents):
            raise TaskError('所选文档不存在、未完成索引或不属于当前知识库。')

    async def upload(self, base_id: UUID, name: str, suffix: str, data: bytes) -> KnowledgeDocument:
        doc = KnowledgeDocument(id=uuid4(), knowledge_base_id=base_id, filename=name,
                                size=len(data), status='processing', created_at=now())
        async with self._lock:
            if len(self._jobs) >= 6:
                raise TaskError('正在处理的文档已达上限，请等待当前文档完成。')
            existing = await self.documents(base_id)
            if len(existing) >= MAX_DOCUMENTS:
                raise TaskError(f'每个知识库最多存放 {MAX_DOCUMENTS} 份文档。')
            async with self.store.transaction():
                await self.store.db.execute(
                    '''INSERT INTO knowledge_documents (id, knowledge_base_id, filename, size, status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)''',
                    (str(doc.id), str(base_id), doc.filename, doc.size, doc.status, doc.created_at.isoformat()),
                )
            job = asyncio.create_task(self.index(doc, suffix, data))
            self._jobs.add(job)
            job.add_done_callback(self._jobs.discard)
        return doc

    def add(self, base_id: UUID, chunks: list[Document]) -> None:
        store = self.vectorstore(base_id)
        for start in range(0, len(chunks), 32):
            batch = chunks[start:start + 32]
            store.add_documents(batch, ids=[chunk.id for chunk in batch])

    async def index(self, doc: KnowledgeDocument, suffix: str, data: bytes) -> None:
        try:
            chunks = await asyncio.to_thread(chunks_for, str(doc.knowledge_base_id), str(doc.id), doc.filename, suffix, data)
        except Exception as error:
            await self.set_document(doc.id, 'failed', error=self.index_error(doc, error))
            return
        async with self._lock:
            try:
                await asyncio.to_thread(self.add, doc.knowledge_base_id, chunks)
                await self.set_document(doc.id, 'ready', count=len(chunks))
            except Exception as error:
                try:
                    await asyncio.to_thread(self.delete_vectors, doc.knowledge_base_id, doc.id)
                except Exception as cleanup:
                    logger.warning('Knowledge cleanup %s ended with %s', doc.id, type(cleanup).__name__)
                await self.set_document(doc.id, 'failed', error=self.index_error(doc, error))

    @staticmethod
    def index_error(doc: KnowledgeDocument, error: Exception) -> str:
        if isinstance(error, TaskError):
            return str(error)
        logger.warning('Knowledge indexing %s ended with %s', doc.id, type(error).__name__)
        return '解析或索引失败，请检查文件是否完整以及 Embedding 服务配置。'

    async def set_document(self, doc_id: UUID, status: str, *, count: int = 0, error: str | None = None) -> None:
        async with self.store.transaction():
            await self.store.db.execute('UPDATE knowledge_documents SET status=?, chunk_count=?, error=? WHERE id=?',
                                        (status, count, error, str(doc_id)))

    def delete_vectors(self, base_id: UUID, doc_id: UUID | None = None) -> None:
        collection = self.collection(base_id)
        if collection is None:
            return
        if doc_id is None:
            self.client().delete_collection(collection.name)
        else:
            collection.delete(where={'document_id': str(doc_id)})

    async def delete_document(self, base_id: UUID, doc_id: UUID) -> None:
        async with self._lock:
            docs = await self.documents(base_id)
            doc = next((doc for doc in docs if doc.id == doc_id), None)
            if doc is None:
                raise TaskError('文档不存在。')
            if doc.status == 'processing':
                raise TaskError('请等待文档处理结束后再删除。')
            await self.set_document(doc_id, 'deleting')
            await asyncio.to_thread(self.delete_vectors, base_id, doc_id)
            async with self.store.transaction():
                await self.store.db.execute('DELETE FROM knowledge_documents WHERE id=?', (str(doc_id),))

    async def delete_base(self, base_id: UUID) -> None:
        async with self._lock:
            docs = await self.documents(base_id)
            if any(doc.status == 'processing' for doc in docs):
                raise TaskError('请等待当前知识库的文档处理结束后再删除。')
            async with self.store.transaction():
                await self.store.db.execute(
                    "UPDATE knowledge_documents SET status='deleting', chunk_count=0 WHERE knowledge_base_id=?",
                    (str(base_id),),
                )
            await asyncio.to_thread(self.delete_vectors, base_id)
            async with self.store.transaction():
                await self.store.db.execute('DELETE FROM knowledge_bases WHERE id=?', (str(base_id),))

    def index_details(self, base_id: UUID) -> tuple[int, int]:
        collection = self.collection(base_id)
        if collection is None or not (count := collection.count()):
            return 0, 0
        data = collection.get(limit=1, include=['embeddings'])['embeddings']
        return count, len(data[0]) if data is not None and len(data) else 0

    async def details(self, base_id: UUID) -> dict:
        docs = await self.documents(base_id)
        count, dimension = await asyncio.to_thread(self.index_details, base_id)
        return {'documents': docs, 'vector_count': count, 'dimensions': dimension, 'model': self.embedding_name,
                'chunk_size': CHUNK_SIZE, 'chunk_overlap': CHUNK_OVERLAP}

    def search(self, base_id: UUID, queries: list[str], ids: list[str]) -> list[tuple[Document, float]]:
        store = self.vectorstore(base_id)
        best: dict[str, tuple[Document, float]] = {}
        leaders: list[str] = []
        for query in queries:
            for index, (doc, distance) in enumerate(store.similarity_search_with_score(
                query, k=self.settings.kb_top_k, filter={'document_id': {'$in': ids}},
            )):
                score = 1 - float(distance)
                if score < self.settings.kb_min_similarity:
                    continue
                identifier = doc.metadata['chunk_id']
                if index == 0 and identifier not in leaders:
                    leaders.append(identifier)
                if identifier not in best or score > best[identifier][1]:
                    best[identifier] = (doc, score)
        others = sorted((key for key in best if key not in leaders), key=lambda key: best[key][1], reverse=True)
        return [best[key] for key in [*leaders, *others][:self.settings.kb_top_k]]

    async def retrieve(self, base_id: UUID, doc_id: UUID | None, queries: list[str]) -> list[tuple[Document, float]]:
        async with self._lock:
            docs = await self.documents(base_id)
            ids = [str(doc.id) for doc in docs if doc.status == 'ready' and (doc_id is None or doc_id == doc.id)]
            if not ids:
                return []
            return await asyncio.to_thread(self.search, base_id, queries, ids)
