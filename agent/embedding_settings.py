"""Local workbench configuration for the public embedding demo."""
import base64
import json
import os
import tempfile
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import Field

from agent import settings
from context.embedding import ApiEmbedding
from context.embedding_samples import DOCUMENTS, QUERY
from context.index import ContextIndex


class EmbeddingConfiguration(settings.ModelCredentials):
    model: str = Field(min_length=1, max_length=200)
    protocol: Literal["dashscope", "openai"] = "dashscope"


class EmbeddingSettings:
    def __init__(self, service, task_lock, path, *, load, environment_managed):
        self.service = service
        self.baseline_index = service.context_index
        self.baseline_mode = service.retrieval_mode
        self.task_lock = task_lock
        self.path = Path(path)
        self.lock = RLock()
        self.environment_managed = environment_managed
        self.configuration = None
        self.active = False
        self.load_error = False
        if load and not environment_managed and self.path.exists():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                key = settings.protect_key(
                    base64.b64decode(stored.pop("encrypted_api_key"), validate=True), decrypt=True,
                ).decode("utf-8")
                configuration = EmbeddingConfiguration(**stored, api_key=key)
                self.configuration = configuration
                index = self._build(self._provider(configuration))
                self._activate(configuration, index)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                self.load_error = True

    def active_provider(self) -> ApiEmbedding | None:
        with self.lock:
            provider = self.service.context_index.embedding_provider if self.service.context_index else None
            return provider if isinstance(provider, ApiEmbedding) else None

    def status(self):
        with self.lock:
            configuration = self.configuration
            return {
                "source": "environment" if self.environment_managed else "saved" if self.active else "local",
                "has_api_key": configuration is not None or self.environment_managed,
                "load_error": self.load_error,
                **(configuration.model_dump(exclude={"api_key"}) if configuration else {}),
            }

    def _resolve(self, configuration):
        if configuration.api_key.get_secret_value().strip():
            return configuration
        current = self.configuration
        if current is not None and (configuration.base_url, configuration.protocol) == (
            current.base_url, current.protocol,
        ):
            return configuration.model_copy(update={"api_key": current.api_key})
        raise ValueError("首次配置或修改地址、协议时，请重新填写 Embedding API Key。")

    @staticmethod
    def _provider(configuration):
        try:
            return ApiEmbedding(
                base_url=configuration.base_url, model=configuration.model,
                api_key=configuration.api_key.get_secret_value(), protocol=configuration.protocol,
            )
        except ValueError:
            raise ValueError("请检查模型名称和 HTTPS Base URL，并确认地址与协议匹配。") from None

    @staticmethod
    def _build(provider):
        try:
            return ContextIndex.from_documents(DOCUMENTS, embedding_provider=provider)
        except (OSError, ValueError, RuntimeError):
            raise RuntimeError("公开样例建索引失败，请检查模型、密钥、网络和 API 额度。") from None

    def probe(self, configuration):
        with self.lock:
            provider = self._provider(self._resolve(configuration))
        try:
            return len(provider.embed([QUERY], text_type="query")[0])
        except (ValueError, RuntimeError):
            raise RuntimeError("Embedding 连接测试失败，请检查模型、密钥、网络和 API 额度。") from None

    def save(self, configuration):
        with self.lock:
            configuration = self._resolve(configuration)
            index = self._build(self._provider(configuration))
            with self.task_lock:
                self._persist(configuration)
                self._activate(configuration, index)
            return self.status()

    def forget(self):
        with self.lock, self.task_lock:
            self.path.unlink(missing_ok=True)
            self.service.context_index = self.baseline_index
            self.service.retrieval_mode = self.baseline_mode
            self.configuration = None
            self.active = False
            self.load_error = False
            return self.status()

    def _activate(self, configuration, index):
        self.service.context_index = index
        self.service.retrieval_mode = "hybrid"
        self.configuration = configuration
        self.active = True
        self.load_error = False

    def _persist(self, configuration):
        key = configuration.api_key.get_secret_value().encode("utf-8")
        payload = configuration.model_dump(exclude={"api_key"})
        payload["encrypted_api_key"] = base64.b64encode(settings.protect_key(key)).decode("ascii")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False,
            ) as stream:
                temporary = Path(stream.name)
                json.dump(payload, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
