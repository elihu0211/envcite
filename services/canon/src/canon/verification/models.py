"""語言模型的介面 `Model`（名字、家族、prompt → 字串）與轉接器。

名字記入推導與驗證紀錄；家族用來強制獨立性，同家族驗證者預設不採計。
轉接器有兩個：Anthropic Messages API，與 OpenAI 相容的 Chat Completions（託管服務或自架），
後者讓開放權重的其他家族也能當驗證者。
"""

import importlib
import json
import os
import random
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Protocol, runtime_checkable

import httpx2
import openai

from canon.net import USER_AGENT
from envcite_jobkit import Disposition, classify_http_status


class ModelError(RuntimeError):
    """呼叫模型失敗（含重試用盡）；抽取與閘門視為這次沒有答案，不中斷管線。"""


class Model(Protocol):
    """語言模型：有名字與家族，並把一個 prompt 補全成一段文字。"""

    @property
    def name(self) -> str:
        """記入紀錄的識別 `家族:模型`，例如 `anthropic:claude-sonnet-5-5`。"""
        ...

    @property
    def family(self) -> str:
        """同家族的模型共享訓練資料與偏誤，不算互相獨立。"""
        ...

    def complete(self, prompt: str) -> str:
        """送出單輪 prompt，回傳模型回答的文字；呼叫失敗以 `ModelError` 表示。"""
        ...


def family_of(agent: str) -> str:
    """名稱 `家族:模型` 的前綴；沒有冒號則整個名稱當家族。"""
    return agent.split(":", 1)[0]


@runtime_checkable
class ConstrainedModel(Model, Protocol):
    """解碼期可帶 JSON Schema 約束的模型；`constrained_extraction` 為真時，抽取才帶 Schema。"""

    constrained_extraction: bool

    def complete(self, prompt: str, *, response_format: Mapping[str, object] | None = None) -> str:
        """同 `Model.complete`，另可帶解碼期的回應格式約束。"""
        ...


class _AnthropicClient(Protocol):
    """Anthropic SDK 用到的部分；SDK 是選用依賴，執行期才以 importlib 載入。"""

    @property
    def messages(self) -> _AnthropicMessages:
        """Messages API。"""
        ...


class _AnthropicMessages(Protocol):
    def create(
        self, *, model: str, max_tokens: int, messages: list[dict[str, str]]
    ) -> _AnthropicReply:
        """送出一輪對話。"""
        ...


class _AnthropicReply(Protocol):
    @property
    def content(self) -> Sequence[_AnthropicBlock]:
        """回應的內容區塊。"""
        ...


class _AnthropicBlock(Protocol):
    #: 區塊種類；只有 `text` 的區塊才有 `text` 欄位。
    type: str
    text: str


class AnthropicModel:
    """Anthropic Messages API；金鑰取自 `ANTHROPIC_API_KEY`，需 `llm` 選用依賴。"""

    family = "anthropic"

    def __init__(self, model_id: str, max_tokens: int = 4096) -> None:
        self.model_id = model_id
        self.max_tokens = max_tokens
        self._client: _AnthropicClient | None = None
        self._api_errors: tuple[type[Exception], ...] = ()

    @property
    def name(self) -> str:
        """記入紀錄的識別 `anthropic:<模型識別>`。"""
        return f"anthropic:{self.model_id}"

    def complete(self, prompt: str) -> str:
        """送出單輪 prompt，回傳回應中文字區塊串接的內容。

        第一次呼叫才載入 SDK 並檢查金鑰；缺 SDK 或缺金鑰是設定錯誤，丟 `RuntimeError`。
        SDK 的 API 錯誤（連線、逾時、狀態碼）與 `ChatCompletionsModel` 一樣丟 `ModelError`，
        驗證管線才會記為無法判定而不中斷；其他例外是程式的錯，照常往外拋。
        """
        if self._client is None:
            try:
                sdk = importlib.import_module("anthropic")
            except ModuleNotFoundError as e:
                raise RuntimeError("anthropic 未安裝：uv sync --extra llm") from e
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise RuntimeError("ANTHROPIC_API_KEY is required")
            self._client = sdk.Anthropic()
            self._api_errors = (sdk.APIError,) if hasattr(sdk, "APIError") else ()
        try:
            message = self._client.messages.create(
                model=self.model_id,
                max_tokens=self.max_tokens,
                messages=[{"role": "user", "content": prompt}],
            )
        except self._api_errors as e:
            raise ModelError(f"{self.name}: {type(e).__name__}: {e}") from e
        return "".join(b.text for b in message.content if b.type == "text")


class Reply(NamedTuple):
    """一次回應裡呼叫端用得到的部分。"""

    content: str | None
    usage: openai.types.CompletionUsage | None
    #: 端點自報的模型名（閘道改用備援時與所問的不同）
    model: str | None


class ChatCompletionsModel:
    """OpenAI 相容的 Chat Completions 端點（以官方 `openai` SDK 實作）。

    `model_id` 是送給端點的模型識別，原樣送出；`family` 由人宣告（獨立性規則所依），
    `base_url` 必填、無預設：不把法規文字悄悄送到未指定的第三方；`api_key` 自架可無。
    名字是 `家族:模型識別`。推理模型的思考計入輸出長度，故 `max_tokens` 預設較大；
    只取 `message.content`。
    """

    def __init__(
        self,
        model_id: str,
        max_tokens: int = 8192,
        timeout: float = 300.0,
        *,
        family: str,
        base_url: str,
        api_key: str | None = None,
        max_retries: int = 3,
        backoff: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        constrained_extraction: bool = False,
    ) -> None:
        self.model_id = model_id
        #: 陳述抽取是否對端點加解碼期約束（JSON Schema）；預設關，即現行行為。只影響抽取陳述的
        #: 呼叫，驗證者與用語定義抽取不受影響。
        self.constrained_extraction = constrained_extraction
        #: 累計的詞元用量，取自回應的 `usage`；端點不回報則維持 0
        self.tokens = {"prompt": 0, "completion": 0}
        self.family = family
        self.max_tokens = max_tokens
        self.timeout = timeout
        self._base_url = base_url
        self._api_key = api_key
        self.max_retries = max_retries
        self.backoff = backoff
        self._sleep = sleep
        self._client = openai.OpenAI(
            base_url=base_url.rstrip("/"),
            api_key=api_key,
            _enforce_credentials=False,
            timeout=timeout,
            max_retries=0,
            default_headers={"User-Agent": USER_AGENT},
        )

    def __repr__(self) -> str:
        return f"ChatCompletionsModel({self.name!r})"  # 不印金鑰

    @property
    def name(self) -> str:
        """記入紀錄的識別 `<家族>:<模型識別>`。"""
        return f"{self.family}:{self.model_id}"

    def complete(self, prompt: str, *, response_format: Mapping[str, Any] | None = None) -> str:
        """送出單輪 prompt，回傳 `message.content`；請求失敗、回應不合或內容為空丟 `ModelError`。

        溫度固定為 0（`assert_distinct` 的別名檢查依賴它）；回應的用量累計進 `tokens`。
        """
        content, usage, _ = self._create(response_format=response_format, prompt=prompt)
        if usage is not None:
            self.tokens["prompt"] += int(usage.prompt_tokens or 0)
            self.tokens["completion"] += int(usage.completion_tokens or 0)
        if not content:
            raise ModelError(
                f"{self.name}: empty content (a reasoning model may have used all max_tokens)"
            )
        return content

    def _create(self, *, prompt: str, response_format: Mapping[str, Any] | None) -> Reply:
        """送出請求。端點問題（408／429／5xx 與連線失敗）退避重試。

        一律要求串流：端點前的代理在一段時間內收不到任何位元組就回 524（Cloudflare 約兩分鐘），
        長回答在非串流下每次都撞上。
        """
        extra_headers = {"Authorization": openai.Omit()} if not self._api_key else None
        kwargs: dict[str, Any] = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if response_format is not None:
            kwargs["response_format"] = dict(response_format)
        if extra_headers is not None:
            kwargs["extra_headers"] = extra_headers
        for attempt in range(self.max_retries + 1):
            try:
                return self._read(self._client.chat.completions.create(**kwargs))
            except openai.APIStatusError as e:
                detail = f"{self.name}: HTTP {e.status_code}: {e.response.content[:200]!r}"
                retry_after = e.response.headers.get("Retry-After")
                if (
                    classify_http_status(e.status_code) is not Disposition.ENDPOINT
                    or attempt == self.max_retries
                ):
                    raise ModelError(detail) from e
                wait = self._wait(attempt, retry_after)
            except (
                openai.APIError,  # 連線失敗、逾時，以及串流中途的錯誤事件
                httpx2.HTTPError,  # 讀串流時斷線，SDK 不包裝
                json.JSONDecodeError,
                ValueError,
            ) as e:
                if attempt == self.max_retries:
                    raise ModelError(f"{self.name}: {type(e).__name__}: {e}") from e
                wait = self._wait(attempt, None)
            self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _read(
        stream: openai.Stream[openai.types.chat.ChatCompletionChunk],
    ) -> Reply:
        """讀完一個回應；不理會 `stream` 的端點回整份 JSON，也照收。"""
        with stream:
            if "text/event-stream" not in stream.response.headers.get("content-type", ""):
                body = json.loads(stream.response.read())
                if not isinstance(body, dict):
                    raise ValueError("the reply is not a JSON object")
                reply = openai.types.chat.ChatCompletion.construct(**body)
                first = reply.choices[0] if reply.choices else None
                text = first.message.content if first and first.message else None
                answer = text if isinstance(text, str) else None
                return Reply(answer, reply.usage, getattr(reply, "model", None))
            parts: list[str] = []
            usage = None
            served = None
            finished = False
            for chunk in stream:
                usage = chunk.usage or usage
                served = chunk.model or served
                for choice in chunk.choices or []:
                    if choice.delta and choice.delta.content:
                        parts.append(choice.delta.content)
                    finished = finished or choice.finish_reason is not None
            if not finished:
                raise ValueError("the stream ended early")
            return Reply("".join(parts), usage, served)

    def _wait(self, attempt: int, retry_after: str | None) -> float:
        """退避秒數：整數的 Retry-After 優先（上限一分鐘），否則指數加抖動。"""
        if retry_after is not None and retry_after.strip().isdigit():
            return float(min(int(retry_after), 60))
        return float(self.backoff * 2**attempt * (0.5 + random.random() / 2))
