"""Hybrid retrieval: one content-addressed row per passage carries both arms; the semantic arm
recalls what the words miss, and searching never fails because the embedder does."""

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg.conninfo import make_conninfo

from canon import projection
from canon.db import Conn
from canon.embedding import (
    DIMENSION,
    Embedder,
    EmbeddingError,
    EndpointMisconfigured,
    EndpointUnavailable,
    PayloadTooLarge,
)
from canon.net import USER_AGENT
from canon.store.canon_store import CanonStore
from canon.store.retrieval import SEARCH_POOL
from canon.vocabulary import Fixed, Vocabulary, serving
from envcite_jobkit import EndpointError, ExitCode, FatalError, ItemError, Policy
from envcite_segmenter import Segmenter
from tests.fake_web import route_post_json
from tests.test_import import _scalar
from tests.test_incremental import _articles, _first, _law_v1

ON = "2019-06-01"
TEXTS = ("排放廢水者應符合放流水標準", "管制區內不得製造噪音", "地震後應檢查建物")
#: 假的語意：每個概念一個維度，同義詞落在同一維
CONCEPTS = {"廢水": 0, "放流水": 0, "噪音": 1, "聲響": 1, "地震": 2, "建物": 3, "紅燒肉": 4}


class FakeEmbedder:
    def __init__(self, model: str = "fake-m3") -> None:
        self.model = model
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        out = []
        for text in texts:
            v = [0.0] * DIMENSION
            for word, axis in CONCEPTS.items():
                if word in text:
                    v[axis] += 1.0
            v[DIMENSION - 1] += 0.01  # 不讓零向量出現（餘弦距離沒有定義）
            norm = math.sqrt(sum(x * x for x in v))
            out.append([x / norm for x in v])
        return out


class Broken:
    model = "broken"

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbeddingError("down")


def _corpus(conn: Conn, tmp_path: Path) -> None:
    _first(conn, tmp_path, _law_v1(LawArticles=_articles(*TEXTS)))


def _search(dsn: str, query: str, embedder: FakeEmbedder | None) -> list[tuple[str, float, Any]]:
    with CanonStore.from_dsn(dsn) as store:
        segmenter = serving(store.retrieval).segmenter
        hits = store.retrieval.search(
            segmenter.to_tsvector_input(query),
            tokenizer=segmenter.tokenizer_id,
            as_of=ON,
            embedding=None if embedder is None else embedder.embed([query])[0],
            model="" if embedder is None else embedder.model,
        )
        return [(h.number, h.lexical_score, h.semantic_similarity) for h in hits]


def test_one_row_per_passage_carries_both_arms(conn: Conn, tmp_path: Path) -> None:
    _corpus(conn, tmp_path)
    embedder = FakeEmbedder()
    projection.rebuild(conn, embedder)

    rows = conn.execute(
        "SELECT count(*), count(embedding), count(DISTINCT model) FROM retrieval.passage"
    ).fetchone()
    assert rows == (3, 3, 1)
    calls = embedder.calls
    projection.rebuild(conn, embedder)
    assert embedder.calls == calls  # 沒有缺的，就不再呼叫端點


def test_a_new_lexicon_builds_a_new_version_beside_the_old_and_keeps_the_embeddings(
    conn: Conn, tmp_path: Path
) -> None:
    _corpus(conn, tmp_path)
    embedder = FakeEmbedder()
    projection.rebuild(conn, embedder)
    old = _scalar(conn, "SELECT tokenizer FROM retrieval.serving")
    conn.execute("UPDATE corpus.legal_expression SET title = title || '施行細則'")
    conn.commit()
    calls = embedder.calls

    assert projection.rebuild(conn, embedder) == 3

    new = _scalar(conn, "SELECT tokenizer FROM retrieval.serving")
    assert new != old
    assert embedder.calls == calls  # 換詞典不重新嵌入
    # 新版本建好才切換；舊版本的索引在寬限期內原封不動，還沒換過來的副本照常查得到
    for tokenizer in (old, new):
        assert (
            _scalar(
                conn,
                f"SELECT count(*) FROM retrieval.passage_lexical WHERE tokenizer = '{tokenizer}'",
            )
            == 3
        )
    assert _scalar(conn, "SELECT count(embedding) FROM retrieval.passage") == 3


def test_a_new_model_reembeds_without_touching_the_lexical_arm(conn: Conn, tmp_path: Path) -> None:
    _corpus(conn, tmp_path)
    projection.rebuild(conn, FakeEmbedder())

    assert projection.rebuild(conn, FakeEmbedder("fake-m4")) == 0

    assert _scalar(conn, "SELECT count(*) FROM retrieval.passage WHERE model = 'fake-m4'") == 3


def test_the_semantic_arm_recalls_what_the_words_miss(conn: Conn, tmp_path: Path, dsn: str) -> None:
    _corpus(conn, tmp_path)
    embedder = FakeEmbedder()
    projection.rebuild(conn, embedder)

    assert _search(dsn, "聲響", None) == []  # 條文裡沒有這個詞
    (top, *_) = _search(dsn, "聲響", embedder)
    assert top[0] == "2" and top[1] == 0 and top[2] is not None and top[2] > 0.9


def test_both_arms_agreeing_ranks_first(conn: Conn, tmp_path: Path, dsn: str) -> None:
    _corpus(conn, tmp_path)
    embedder = FakeEmbedder()
    projection.rebuild(conn, embedder)

    hits = _search(dsn, "地震 建物", embedder)

    assert hits[0][0] == "3" and hits[0][1] > 0 and hits[0][2] is not None


def test_without_a_query_vector_only_the_words_count(conn: Conn, tmp_path: Path, dsn: str) -> None:
    _corpus(conn, tmp_path)
    projection.rebuild(conn, FakeEmbedder())

    hits = _search(dsn, "噪音", None)

    assert [(n, s is None) for n, _, s in hits] == [("2", True)]


class Spread(FakeEmbedder):
    """每段文字一個互不相同、彼此都很近的向量：HNSW 才把它們當成各自的節點。"""

    def __init__(self) -> None:
        super().__init__("fake-spread")
        self.axes: dict[str, int] = {}

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            v = [0.0] * DIMENSION
            v[0] = 1.0
            v[self.axes.setdefault(text, len(self.axes) + 1)] = 0.1
            out.append(v)
        return out


def test_the_semantic_arm_fills_its_pool_beyond_the_default_ef_search(
    conn: Conn, tmp_path: Path, dsn: str
) -> None:
    """pgvector 一次最多回 `hnsw.ef_search`（預設 40）列：服務要自己要到候選池那麼多。"""
    texts = [f"第{i}類設備應定期檢查" for i in range(SEARCH_POOL + 10)]
    _first(conn, tmp_path, _law_v1(LawArticles=_articles(*texts)))
    embedder = Spread()
    projection.rebuild(conn, embedder)
    # 幾十列時規劃器會改用循序掃描（回全部列），pgvector 1.0.0 起預設的 iterative scan 也會
    # 補足列數；兩者都關掉，量到的才是服務要了多少。
    forced = make_conninfo(
        dsn, options="-c enable_seqscan=off -c enable_sort=off -c hnsw.iterative_scan=off"
    )

    with CanonStore.from_dsn(forced) as store:
        segmenter = serving(store.retrieval).segmenter
        hits = store.retrieval.search(
            segmenter.to_tsvector_input("聲響"),
            tokenizer=segmenter.tokenizer_id,
            as_of=ON,
            limit=SEARCH_POOL,
            embedding=embedder.embed(["聲響"])[0],
            model=embedder.model,
        )

    assert len(hits) == SEARCH_POOL


def test_a_failing_embedder_does_not_fail_the_search(store: CanonStore) -> None:
    from canon.service import build_servicer

    servicer = build_servicer(
        store.laws,
        store.graph,
        store.retrieval,
        Fixed(Vocabulary(Segmenter([]), store.retrieval.law_names())),
        embedder=Broken(),
    )

    assert servicer.search._query_embedding("噪音") is None


def _ok_response(body: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json=body)


def _sent(request: httpx.Request) -> Any:
    """請求的 JSON 本文。"""
    return json.loads(request.content)


def test_the_client_reads_openai_embeddings_and_checks_the_dimension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, Any] = {}

    def ok(request: httpx.Request) -> httpx.Response:
        sent.update(
            url=str(request.url),
            auth=request.headers.get("Authorization"),
            user_agent=request.headers.get("User-Agent"),
            body=_sent(request),
        )
        return _ok_response(
            {
                "data": [
                    {"index": 1, "embedding": [0.0] * DIMENSION},
                    {"index": 0, "embedding": [1.0] * DIMENSION},
                ]
            },
        )

    route_post_json(monkeypatch, ok)
    client = Embedder("bge-m3-embedding", base_url="https://e.example/v1/", api_key="k")

    first, second = client.embed(["甲", "乙"])

    assert (first[0], second[0]) == (1.0, 0.0)  # 依 index 排回輸入順序
    assert sent["url"] == "https://e.example/v1/embeddings" and sent["auth"] == "Bearer k"
    assert sent["user_agent"] == USER_AGENT  # 預設的 Python-urllib 會被端點前的 WAF 擋下
    assert sent["body"] == {"model": "bge-m3-embedding", "input": ["甲", "乙"]}
    route_post_json(
        monkeypatch,
        lambda request: _ok_response({"data": [{"index": 0, "embedding": [0.0] * 3}]}),
    )
    with pytest.raises(EmbeddingError, match="1024"):
        client.embed(["甲"])


def _vectors_response(count: int) -> httpx.Response:
    return _ok_response(
        {"data": [{"index": i, "embedding": [float(i)] * DIMENSION} for i in range(count)]},
    )


def _http_error(code: int) -> httpx.Response:
    return httpx.Response(code, text="x")


def test_a_413_batch_is_split_until_the_endpoint_accepts_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sizes: list[int] = []

    def reply(request: httpx.Request) -> httpx.Response:
        inputs = _sent(request)["input"]
        sizes.append(len(inputs))
        if len(inputs) > 2:
            return _http_error(413)
        return _vectors_response(len(inputs))

    route_post_json(monkeypatch, reply)
    client = Embedder("m", base_url="https://e.example/v1")

    vectors = client.embed(list("abcde"))

    assert len(vectors) == 5
    assert sizes == [5, 2, 3, 1, 2]  # 5 -> (2, 3 -> (1, 2))


def test_a_single_text_over_the_model_limit_is_truncated_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    lengths: list[int] = []

    def reply(request: httpx.Request) -> httpx.Response:
        (text,) = _sent(request)["input"]
        lengths.append(len(text))
        if len(text) > 1000:
            return _http_error(413)
        return _vectors_response(1)

    route_post_json(monkeypatch, reply)
    client = Embedder("m", base_url="https://e.example/v1")

    with caplog.at_level("WARNING"):
        (vector,) = client.embed(["長" * 2000])

    assert len(vector) == DIMENSION
    assert lengths == [2000, 1500, 1125, 843]
    assert "2000" in caplog.text and "843" in caplog.text


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (503, EndpointError),
        (520, EndpointError),  # CDN 前置的端點回 520–524，同屬端點問題
        (429, EndpointError),
        (400, ItemError),
        (401, FatalError),
    ],
)
def test_each_failure_is_one_request_and_names_its_disposition(
    monkeypatch: pytest.MonkeyPatch, status: int, kind: type[Exception]
) -> None:
    calls: list[int] = []

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(len(_sent(request)["input"]))
        return _http_error(status)

    route_post_json(monkeypatch, reply)
    client = Embedder("m", base_url="https://e.example/v1")

    with pytest.raises(EmbeddingError, match=f"HTTP {status}") as raised:
        client.embed(["甲", "乙"])

    assert isinstance(raised.value, kind)
    assert not isinstance(raised.value, PayloadTooLarge)
    assert calls == [2]  # 不在這裡重試，也不拆批：重試是呼叫端政策的事


class Flaky(FakeEmbedder):
    """前 `failures` 次呼叫回端點錯誤，之後正常。"""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self.failures:
            self.failures -= 1
            raise EndpointUnavailable("fake-m3: HTTP 520")
        return super().embed(texts)


NO_WAIT = Policy(max_attempts=3, backoff_base_seconds=0.0, open_action="wait")


def _unembedded(conn: Conn) -> int:
    """字面索引裡有、卻還沒有嵌入的段落數。"""
    return int(
        _scalar(
            conn,
            "SELECT count(*) FROM retrieval.passage_lexical AS l WHERE NOT EXISTS ("
            "  SELECT 1 FROM retrieval.passage AS p"
            "   WHERE p.content_sha256 = l.content_sha256 AND p.embedding IS NOT NULL)",
        )
    )


def test_a_transient_endpoint_error_is_retried_and_the_projection_completes(
    conn: Conn, tmp_path: Path
) -> None:
    _corpus(conn, tmp_path)
    embedder = Flaky(failures=2)

    projection.rebuild(conn, embedder, NO_WAIT)

    assert _unembedded(conn) == 0


def test_a_batch_that_keeps_failing_is_skipped_and_embedded_on_the_next_run(
    conn: Conn, tmp_path: Path
) -> None:
    _corpus(conn, tmp_path)

    projection.rebuild(conn, Flaky(failures=NO_WAIT.max_attempts), NO_WAIT)
    assert _unembedded(conn) > 0

    projection.rebuild(conn, FakeEmbedder(), NO_WAIT)
    assert _unembedded(conn) == 0


class Misconfigured(FakeEmbedder):
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        raise EndpointMisconfigured("fake-m3: HTTP 401")


def test_a_misconfigured_endpoint_stops_the_projection_with_the_fatal_code(
    conn: Conn, tmp_path: Path
) -> None:
    _corpus(conn, tmp_path)

    with pytest.raises(projection.EmbeddingStopped) as stopped:
        projection.rebuild(conn, Misconfigured(), NO_WAIT)

    assert stopped.value.code == ExitCode.FATAL
