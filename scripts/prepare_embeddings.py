"""Download and verify the pinned Stage 03 model, then run a CPU smoke check."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from agentflow.embeddings import BgeEmbeddings, LOCAL_MODEL, MODEL_REVISION


if __name__ == '__main__':
    model = BgeEmbeddings()
    vector = model.embed_query('差旅报销需要哪些凭证？')
    assert len(vector) == 512 and abs(sum(value * value for value in vector) - 1) < 1e-4
    print(f'{LOCAL_MODEL} / {MODEL_REVISION} / CPU / {len(vector)} dimensions')
