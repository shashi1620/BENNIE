import math
import os
from typing import Optional, List
import httpx

def cosine_similarity(vec_a: List[float], vec_b: List[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)

class BaseEmbeddingProvider:
    model_name: Optional[str] = None

    def is_available(self) -> bool:
        return False

    async def embed(self, text: str) -> Optional[List[float]]:
        return None

class NullEmbeddingProvider(BaseEmbeddingProvider):
    model_name = None

    def is_available(self) -> bool:
        return False

    async def embed(self, text: str) -> Optional[List[float]]:
        return None

class OllamaEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, base_url: str = "http://127.0.0.1:11434", model_name: str = "nomic-embed-text"):
        self.base_url = base_url.rstrip("/")
        self.model_name = model_name
        self._verified_available: Optional[bool] = None

    def is_available(self) -> bool:
        return self._verified_available is True

    async def check_availability(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                tags_resp = await client.get(f"{self.base_url}/api/tags")
                if tags_resp.status_code != 200:
                    self._verified_available = False
                    return False
                models = tags_resp.json().get("models", [])
                matched_models = [m for m in models if self.model_name in m.get("name", "")]
                if not matched_models:
                    self._verified_available = False
                    return False

                # Verify the server actually supports embedding generation (do not trust tag existence alone)
                emb_resp = await client.post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self.model_name, "prompt": "availability probe"},
                )
                if emb_resp.status_code == 200:
                    vec = emb_resp.json().get("embedding")
                    if isinstance(vec, list) and len(vec) > 0:
                        self._verified_available = True
                        return True
        except Exception:
            pass
        self._verified_available = False
        return False

    async def embed(self, text: str) -> Optional[List[float]]:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{self.base_url}/api/embeddings",
                    json={"model": self.model_name, "prompt": text}
                )
                if resp.status_code == 200:
                    emb = resp.json().get("embedding")
                    if isinstance(emb, list) and emb:
                        self._verified_available = True
                        return [float(x) for x in emb]
        except Exception:
            self._verified_available = False
        return None

class OpenAIEmbeddingProvider(BaseEmbeddingProvider):
    def __init__(self, api_base: str, api_key: str, model_name: str = "text-embedding-3-small"):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model_name = model_name

    def is_available(self) -> bool:
        return bool(self.api_key)

    async def embed(self, text: str) -> Optional[List[float]]:
        if not self.api_key:
            return None
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{self.api_base}/embeddings",
                    headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                    json={"model": self.model_name, "input": text}
                )
                if resp.status_code == 200:
                    data = resp.json().get("data", [])
                    if data and isinstance(data[0].get("embedding"), list):
                        return [float(x) for x in data[0]["embedding"]]
        except Exception:
            pass
        return None

def get_embedding_provider() -> BaseEmbeddingProvider:
    emb_provider = os.getenv("BENNIE_EMBEDDING_PROVIDER", "none").lower()
    if emb_provider == "ollama":
        return OllamaEmbeddingProvider(
            base_url=os.getenv("BENNIE_OLLAMA_BASE", "http://127.0.0.1:11434"),
            model_name=os.getenv("BENNIE_EMBEDDING_MODEL", "nomic-embed-text")
        )
    if emb_provider == "openai":
        return OpenAIEmbeddingProvider(
            api_base=os.getenv("BENNIE_API_BASE", "https://api.openai.com/v1"),
            api_key=os.getenv("BENNIE_API_KEY", ""),
            model_name=os.getenv("BENNIE_EMBEDDING_MODEL", "text-embedding-3-small")
        )
    return NullEmbeddingProvider()

