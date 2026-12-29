from typing import List
from langchain_core.embeddings import Embeddings as LangChainEmbeddings
from ..rag_runtime import budget, EVENTS
from ..execution import provider_deadline


# 嵌入单次调用批量上限 (text-embedding-3-large 一次最多 2048 条, 这里保守分批)
_EMBED_BATCH_SIZE = 16
_QUERY_EMBED_TIMEOUT_SECONDS = 5.0
_INDEX_EMBED_TIMEOUT_SECONDS = 8.0


class _OpenAICompatEmbeddings(LangChainEmbeddings):
    """OpenAI 官方 Embedding 适配器。

    使用独立的官方 Embedding 端点与模型，可复用后端项目密钥；
    请求通过带总超时的 HTTP 适配器发送。
    实现 LangChain Embeddings 接口 (embed_documents/embed_query), 供 ChromaDB 使用。
    """

    def __init__(self, api_key: str, base_url: str, model: str = "text-embedding-3-large", dimensions: int = 3072):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.dimensions = dimensions
        from ..embedding_identity import embedding_identity
        from types import SimpleNamespace
        self.identity = embedding_identity(SimpleNamespace(embedding_base_url=base_url, llm_base_url="",
            embedding_model=model, embedding_dimensions=dimensions))

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        # 部分中转接口单次限制 10 条, 超出分批 (OpenAI 官方单次上限 2048 条)
        cleaned = [t.replace("\n", " ") for t in texts]
        results: List[List[float]] = []
        for i in range(0, len(cleaned), _EMBED_BATCH_SIZE):
            results.extend(self._embed_bounded(
                cleaned[i:i + _EMBED_BATCH_SIZE], _INDEX_EMBED_TIMEOUT_SECONDS
            ))
        return results

    def embed_query(self, text: str) -> List[float]:
        return self._embed_bounded(
            [text.replace("\n", " ")], _QUERY_EMBED_TIMEOUT_SECONDS
        )[0]

    def _embed_bounded(self, texts, timeout_seconds: float):
        """Total timeout, including a provider that keeps sending tiny chunks.

        The portal also supports callers inside an ASGI startup event loop. Closing
        the async client cancels transport I/O rather than leaving detached work.
        """
        import asyncio
        import httpx
        from anyio.from_thread import start_blocking_portal
        from ..call_budget import async_hooks
        seconds = budget(timeout_seconds)
        async def request():
            async with asyncio.timeout(seconds), httpx.AsyncClient(timeout=seconds, follow_redirects=False,
                    event_hooks=async_hooks("embedding")) as client:
                response = await client.post(self.base_url + "/embeddings",
                    headers={"Authorization": "Bearer " + self.api_key},
                    json={"model": self.model, "input": texts, "encoding_format": "float", "dimensions": self.dimensions})
                response.raise_for_status()
                data = sorted(response.json()["data"], key=lambda row: row["index"])
                if [row["index"] for row in data] != list(range(len(texts))):
                    raise ValueError("Embedding response does not match inputs")
                vectors = [row["embedding"] for row in data]
                if any(len(vector) != self.dimensions for vector in vectors):
                    raise ValueError("Embedding response dimension disagrees with configured index space")
                return vectors
        try:
            with provider_deadline(seconds), start_blocking_portal() as portal:
                return portal.call(request)
        except TimeoutError:
            EVENTS.labels("timeout").inc()
            raise
