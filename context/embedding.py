"""A batched client for OpenAI-compatible and DashScope Embeddings endpoints."""

from collections import OrderedDict
from contextlib import nullcontext
from hashlib import sha256
from threading import Lock
from typing import Literal
import math
import re

import httpx


TextType = Literal["document", "query"]
_CACHE_LIMITS = {"document": 1024, "query": 256}

_KNOWN_ERROR_CODES = {
    "InvalidApiKey", "InvalidParameter", "InvalidModel", "ModelNotFound",
    "AccessDenied", "Throttling", "model_not_found", "invalid_api_key",
}


def _api_error(response: httpx.Response, *, diagnostic_key: str | None = None) -> RuntimeError:
    code = message = request_id = None
    try:
        body = response.json()
        if isinstance(body, dict):
            nested = body.get("error")
            error = nested if isinstance(nested, dict) else {}
            code = body.get("code") or error.get("code")
            message = body.get("message") or error.get("message")
            request_id = body.get("request_id") or response.headers.get("x-request-id")
    except ValueError:
        pass
    suffix = f" ({code})" if isinstance(code, str) and code in _KNOWN_ERROR_CODES else ""
    if diagnostic_key is not None:
        def clean(value, limit):
            if not isinstance(value, str):
                return ""
            value = value.replace(diagnostic_key, "[redacted]")
            value = re.sub(r"\bsk-[\w-]+", "[redacted]", value)
            return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:limit]

        safe_code = clean(code, 100)
        safe_message = clean(message, 400)
        safe_request_id = clean(request_id, 100)
        suffix = f" ({safe_code})" if safe_code else ""
        if safe_message:
            suffix += f": {safe_message}"
        if safe_request_id:
            suffix += f" [request_id={safe_request_id}]"
    return RuntimeError(f"Embedding API returned HTTP {response.status_code}{suffix}")


class ApiEmbedding:
    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        base_url: str,
        api_key: str,
        model: str,
        batch_size: int = 10,
        protocol: str = "openai",
        show_api_error: bool = False,
    ):
        try:
            url = httpx.URL(base_url.strip().rstrip("/"))
        except (ValueError, httpx.InvalidURL):
            raise ValueError("Embedding base URL is invalid") from None
        if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("Embedding base URL must be HTTPS without credentials, query, or fragment")
        if url.path.endswith("/embeddings"):
            raise ValueError("Use the embedding base URL without the /embeddings suffix")
        if not api_key.strip() or not model.strip() or batch_size < 1:
            raise ValueError("Embedding API key, model, and a positive batch size are required")
        if protocol not in {"openai", "dashscope"}:
            raise ValueError("Unknown embedding API protocol")
        self._client = client
        self.protocol = protocol
        self._dashscope = protocol == "dashscope"
        if self._dashscope and not url.path.endswith("/api/v1"):
            raise ValueError("DashScope base URL must end with /api/v1")
        path = "services/embeddings/text-embedding/text-embedding" if self._dashscope else "embeddings"
        self._endpoint = f"{url}/{path}"
        self._api_key = api_key.strip()
        self._show_api_error = show_api_error
        self._batch_size = batch_size
        self.model = model.strip()
        self.name = f"api:{self.model}"
        self.dim: int | None = None
        self._lock = Lock()
        self._cache: dict[TextType, OrderedDict[bytes, tuple[float, ...]]] = {
            "document": OrderedDict(), "query": OrderedDict(),
        }

    def __call__(self, texts: list[str]) -> list[list[float]]:
        return self.embed(texts, text_type="document")

    def embed(self, texts: list[str], *, text_type: TextType) -> list[list[float]]:
        if text_type not in _CACHE_LIMITS:
            raise ValueError("Unsupported embedding text type")
        if not texts:
            return []
        if any(not text.strip() for text in texts):
            raise ValueError("Embedding inputs must be non-empty")
        keys = [sha256(text.encode("utf-8")).digest() for text in texts]
        with self._lock:
            cache = self._cache[text_type]
            resolved = {}
            missing = {}
            for key, text in zip(keys, texts):
                if key in cache:
                    cache.move_to_end(key)
                    resolved[key] = cache[key]
                else:
                    missing[key] = text
            if missing:
                values = self._fetch(list(missing.values()), text_type=text_type)
                for key, vector in zip(missing, values):
                    cache[key] = resolved[key] = tuple(vector)
                    if len(cache) > _CACHE_LIMITS[text_type]:
                        cache.popitem(last=False)
            return [list(resolved[key]) for key in keys]

    def _fetch(self, texts: list[str], *, text_type: TextType) -> list[list[float]]:
        vectors = []
        client_context = (
            nullcontext(self._client) if self._client is not None
            else httpx.Client(timeout=20.0, trust_env=False)
        )
        with client_context as client:
            for start in range(0, len(texts), self._batch_size):
                vectors.extend(self._request(
                    client, texts[start : start + self._batch_size], text_type=text_type,
                ))
        return vectors

    def _request(
        self, client: httpx.Client, batch: list[str], *, text_type: TextType,
    ) -> list[list[float]]:
        if self._dashscope:
            request_body = {
                "model": self.model, "input": {"texts": batch},
                "parameters": {"text_type": text_type},
            }
        else:
            request_body = {"model": self.model, "input": batch, "encoding_format": "float"}
        try:
            response = client.post(
                self._endpoint,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=request_body,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise RuntimeError("Embedding API request timed out") from None
        except httpx.RequestError:
            raise RuntimeError("Embedding API connection failed") from None
        if not response.is_success:
            raise _api_error(response, diagnostic_key=self._api_key if self._show_api_error else None)
        try:
            payload = response.json()
        except ValueError:
            raise ValueError("Embedding API response is not valid JSON") from None

        if not isinstance(payload, dict):
            raise ValueError("Embedding API response must be a JSON object")
        if self._dashscope:
            output = payload.get("output")
            rows = output.get("embeddings") if isinstance(output, dict) else None
            index_field = "text_index"
        else:
            rows = payload.get("data")
            index_field = "index"
        if not isinstance(rows, list):
            raise ValueError("Embedding API response has no vector list")
        # Some DashScope responses use `index` inside `output.embeddings`.
        # Pick one field for the whole batch so mixed rows cannot bypass validation.
        if self._dashscope and not any(isinstance(row, dict) and "text_index" in row for row in rows):
            index_field = "index"

        def index_error(reason: str) -> ValueError:
            message = f"Embedding API returned {reason} input indices"
            if self._show_api_error:
                shapes = []
                for position, row in enumerate(rows[:12]):
                    if not isinstance(row, dict):
                        shapes.append(f"{position}:row={type(row).__name__}")
                        continue
                    fields = []
                    for field in ("text_index", "index"):
                        if field not in row:
                            shape = "missing"
                        else:
                            value = row[field]
                            shape = f"int:{value}" if type(value) is int else type(value).__name__
                        fields.append(f"{field}={shape}")
                    shapes.append(f"{position}:" + " ".join(fields))
                message += (
                    f" [expected_field={index_field} inputs={len(batch)} returned={len(rows)}"
                    f" rows={'; '.join(shapes)}]"
                )
            return ValueError(message)

        indexed = {}
        for row in rows:
            index = row.get(index_field) if isinstance(row, dict) else None
            if type(index) is not int or not 0 <= index < len(batch) or index in indexed:
                raise index_error("invalid or duplicate")
            vector = row.get("embedding")
            if not isinstance(vector, list) or not vector or any(type(v) not in (int, float) for v in vector):
                raise ValueError("Embedding API returned an invalid vector")
            try:
                values = [float(value) for value in vector]
            except OverflowError:
                raise ValueError("Embedding API returned an invalid vector") from None
            if not all(map(math.isfinite, values)):
                raise ValueError("Embedding API returned an invalid vector")
            indexed[index] = values
        if len(indexed) != len(batch):
            raise index_error("incomplete")
        dimensions = {len(vector) for vector in indexed.values()}
        if len(dimensions) != 1 or (self.dim is not None and self.dim not in dimensions):
            raise ValueError("Embedding API returned inconsistent vector dimensions")
        self.dim = dimensions.pop()
        return [indexed[index] for index in range(len(batch))]
