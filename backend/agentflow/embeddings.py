from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings

from agentflow.core.llm import TaskError
from agentflow.settings import ROOT, Settings

MODEL_REPO = 'Xenova/bge-small-zh-v1.5'
MODEL_REVISION = '75c43b069aac4d136ba6bc1122f995fedcfd2781'
LOCAL_MODEL = 'BAAI/bge-small-zh-v1.5 ONNX INT8'
MODEL_CACHE = ROOT / '.cache' / 'embeddings' / MODEL_REVISION
ASSETS = {
    'onnx/model_quantized.onnx': (24010842, '15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc'),
    'tokenizer.json': (439125, '48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26'),
}
QUERY_PREFIX = '为这个句子生成表示以用于检索相关文章：'


def prepare_assets(directory: Path = MODEL_CACHE) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for source, (expected_size, digest) in ASSETS.items():
        target = directory / Path(source).name
        if (target.is_file() and target.stat().st_size == expected_size
                and (not digest or sha256(target.read_bytes()).hexdigest() == digest)):
            continue
        temporary = None
        try:
            with NamedTemporaryFile(dir=directory, suffix='.part', delete=False) as temp:
                temporary = Path(temp.name)
                total = 0
                with httpx.stream('GET', f'https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{source}',
                                  follow_redirects=True, timeout=45) as response:
                    response.raise_for_status()
                    for block in response.iter_bytes():
                        total += len(block)
                        if total > expected_size:
                            raise TaskError('Embedding 文件大小与锁定版本不符。')
                        temp.write(block)
            if total != expected_size or (digest and sha256(temporary.read_bytes()).hexdigest() != digest):
                raise TaskError('Embedding 文件校验失败。')
            temporary.replace(target)
        except (httpx.HTTPError, OSError) as error:
            raise TaskError('无法下载本地 Embedding 模型。请检查模型下载网络或运行 scripts/prepare_embeddings.py。') from error
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


class BgeEmbeddings(Embeddings):
    """ONNX encoder with the BGE query prefix, CLS pooling and L2 normalization."""

    def __init__(self, directory: Path = MODEL_CACHE):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        prepare_assets(directory)
        self.tokenizer = Tokenizer.from_file(str(directory / 'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(directory / 'model_quantized.onnx'), options,
                                            providers=['CPUExecutionProvider'])

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        import numpy as np

        vectors = []
        for start in range(0, len(texts), 8):
            rows = self.tokenizer.encode_batch(texts[start:start + 8])
            inputs = {'input_ids': [row.ids for row in rows], 'attention_mask': [row.attention_mask for row in rows],
                      'token_type_ids': [row.type_ids for row in rows]}
            pooled = self.session.run(None, {item.name: np.asarray(inputs[item.name], dtype=np.int64)
                                            for item in self.session.get_inputs()})[0][:, 0, :]
            vectors.extend((pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)).tolist())
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([QUERY_PREFIX + text])[0]


def embedding_profile(settings: Settings) -> str:
    if settings.kb_embedding_provider == 'local':
        return f'local:{MODEL_REVISION}'
    return f'external:{settings.kb_embedding_base_url}:{settings.kb_embedding_model}'


def create_embeddings(settings: Settings) -> Embeddings:
    if settings.kb_embedding_provider == 'local':
        return BgeEmbeddings()
    if not settings.kb_embedding_api_key.get_secret_value().strip():
        raise TaskError('外部 Embedding 缺少 KB_EMBEDDING_API_KEY。')
    return OpenAIEmbeddings(model=settings.kb_embedding_model, base_url=str(settings.kb_embedding_base_url),
                            api_key=settings.kb_embedding_api_key, check_embedding_ctx_length=False,
                            request_timeout=30, max_retries=1)
