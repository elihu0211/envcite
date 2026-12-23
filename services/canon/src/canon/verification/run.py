"""從條文到被接受的標註：抽取 → 驗證 → 接受。

全程無人。重跑冪等：同抽取者與版本已抽過的單元（以現行文字為準）不再抽，已有定論的閘門不再跑。
"""

import argparse
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import psycopg

from canon.db import Conn
from canon.settings import DatabaseSettings
from canon.settings import load as load_settings
from canon.verification import definition_gates
from canon.verification.attempts import record_attempt, reextract
from canon.verification.config import ConfigError
from canon.verification.config import load as load_models
from canon.verification.definition_gates import DefinitionGate
from canon.verification.definitions import (
    defined_terms,
    definition_paths,
    extract_definitions,
)
from canon.verification.distinct import assert_distinct
from canon.verification.extract import extract_unit
from canon.verification.gates.base import Gate
from canon.verification.link import held_states, link_penalties, penalized
from canon.verification.methods import ALL_METHODS, gates_for, gates_from
from canon.verification.models import Model
from canon.verification.pipeline import Settled, settle
from canon.verification.selection import (
    already_extracted,
    pending_laws,
    try_lock,
    units_of,
)

log = logging.getLogger(__name__)


def _never() -> bool:
    return False


@dataclass(frozen=True)
class Run:
    """一次 `run` 的結果：處理的單元、抽到與丟掉的數量、接受結果、定義與抽取過程的計數。"""

    #: 處理的單元數，含略過的
    units: int
    #: 此抽取者與版本已抽過而略過的單元數
    skipped: int
    #: 抽到的陳述數，含事後連到被引用條文的罰則
    extracted: int
    #: 丟掉的輸出數，含定義與沒連成的罰則
    dropped: int
    settled: Settled
    linked: int = 0  # 事後連到被引用條文的罰則數（已含在 extracted）
    definitions: int = 0  # 抽到的用語定義數（不含在 extracted）
    definitions_confirmed: int = 0
    definitions_rejected: int = 0
    #: 陳述抽取的過程計數（不含用語定義與連結罰則的呼叫）
    calls: int = 0
    repairs: int = 0
    syntax_failures: int = 0
    shape_failures: int = 0


@dataclass
class _Extraction:
    """抽取階段累計的計數，欄位語意見 `Run`。"""

    units: int = 0
    skipped: int = 0
    extracted: int = 0
    dropped: int = 0
    definitions: int = 0
    calls: int = 0
    repairs: int = 0
    syntax_failures: int = 0
    shape_failures: int = 0


def _extract(
    conn: Conn,
    extractor: Model,
    laws: Sequence[str],
    agent_version: str,
    stop: Callable[[], bool],
) -> _Extraction:
    """逐部抽用語定義與陳述；`stop` 回 True 後不再開下一個單元。"""
    n = _Extraction()
    for law in laws:
        if stop():
            break
        # 先抽用語定義：陳述的要件要指名本法已定義的用語，兩邊代碼從源頭一致。
        # 定義項（「本法用語，定義如下」之下的款）不當規範抽取，只抽定義。
        in_definitions = set(definition_paths(conn, law))
        for path in units_of(conn, law):
            if path not in in_definitions:
                continue
            n.units += 1
            if already_extracted(conn, law, path, extractor.name, agent_version):
                n.skipped += 1
                continue
            if stop():
                break
            found = extract_definitions(conn, extractor, law, path, agent_version=agent_version)
            record_attempt(conn, law, path, extractor.name, agent_version, found)
            n.definitions += found.loaded.definitions if found.loaded else 0
            n.dropped += len(found.dropped)
            for reason in found.dropped:
                log.warning("丟掉定義 %s %s：%s", law, path, reason[:300])
        terms = defined_terms(conn, law)
        punished = penalized(conn, law)
        for path in units_of(conn, law):
            if path in in_definitions:
                continue
            n.units += 1
            if already_extracted(conn, law, path, extractor.name, agent_version):
                n.skipped += 1
                continue
            if stop():
                break
            out = extract_unit(
                conn,
                extractor,
                law,
                path,
                agent_version=agent_version,
                defined=terms,
                punished_by=punished.get(path, ()),
            )
            record_attempt(conn, law, path, extractor.name, agent_version, out)
            n.extracted += out.loaded.statements if out.loaded else 0
            n.calls += out.counts.calls
            n.repairs += out.counts.repairs
            n.syntax_failures += out.counts.syntax_failures
            n.shape_failures += out.counts.shape_failures
            n.dropped += len(out.dropped)
            for reason in out.dropped:
                log.warning("丟掉 %s %s：%s", law, path, reason[:300])
    return n


def run(
    conn: Conn,
    extractor: Model,
    verifiers: Sequence[Model],
    laws: Sequence[str],
    *,
    agent_version: str,
    required: Sequence[str] = ALL_METHODS,
    allow_same_family: bool = False,
    check_distinct: bool = False,
    gates: Sequence[Gate] | None = None,
    definition_gates_: Sequence[DefinitionGate] | None = None,
    reextract_rounds: int = 0,
    stop_extracting: Callable[[], bool] = _never,
    stop: Callable[[], bool] = _never,
) -> Run:
    """對一批法規抽取、驗證、接受：先抽用語定義與陳述，再接受、重抽、連結罰則，最後接受定義。

    寫入資料庫並分段 commit；不取流程鎖，由呼叫端先 `try_lock`。`check_distinct` 為真時先對
    所有模型做別名檢查，同一個模型的兩個名字丟 `SameModel`。`required` 只管陳述；定義的必要
    方法固定為 `definition_gates.REQUIRED`。

    `stop_extracting` 回 True 後不再開新的抽取，已抽到的照常驗證、接受；`stop` 回 True 後任何
    模型工作都不再開始。兩者只在單元與陳述之間檢查，進行中的呼叫會做完；剩下的下次接著做。
    """
    if check_distinct:
        assert_distinct([extractor, *verifiers])

    def no_more_extraction() -> bool:
        return stop() or stop_extracting()

    n = _extract(conn, extractor, laws, agent_version, no_more_extraction)
    if no_more_extraction():
        log.info("抽取時間用完，沒抽到的單元留到下次")
    chosen = gates if gates is not None else gates_for(verifiers, allow_same_family)
    # 綱要只讓罰則處罰已確認的義務：先接受，再把待連結罰則寫成陳述，再接受那些罰則。
    before = settle(conn, list(required), chosen, stop=stop)
    for _ in range(reextract_rounds):
        redone, again = reextract(
            conn, extractor, laws, agent_version, reextract_rounds, stop=no_more_extraction
        )
        log.info("重抽：%d 個單元，%d 個陳述", redone, again)
        if not redone:
            break
        n.extracted += again
        after_round = settle(conn, list(required), chosen, stop=stop)
        before = Settled(
            before.confirmed + after_round.confirmed,
            before.rejected + after_round.rejected,
            before.rounds + after_round.rounds,
        )
    linked = link_penalties(conn, extractor, stop=stop)
    n.extracted += linked.statements
    n.dropped += len(linked.dropped)
    for reason in linked.dropped:
        log.warning("待連結的罰則沒連成：%s", reason[:300])
    after = settle(conn, list(required), chosen, stop=stop)
    log.info("待連結罰則：%s", held_states(conn))
    settled = Settled(
        before.confirmed + after.confirmed,
        before.rejected + after.rejected,
        before.rounds + after.rounds,
    )
    # 定義與陳述各自接受：必要方法固定是 literal 加往返，沒有往返的重讀者就不確認任何定義。
    chosen_defs = (
        definition_gates_
        if definition_gates_ is not None
        else definition_gates.gates_for(verifiers[0] if verifiers else None, allow_same_family)
    )
    defs = definition_gates.settle(conn, chosen_defs, stop=stop)
    return Run(
        n.units,
        n.skipped,
        n.extracted,
        n.dropped,
        settled,
        linked.statements,
        n.definitions,
        defs.confirmed,
        defs.rejected,
        n.calls,
        n.repairs,
        n.syntax_failures,
        n.shape_failures,
    )


def _elapsed(started: float, minutes: int | None) -> Callable[[], bool]:
    """從 `started`（`time.monotonic`）起過了 `minutes` 分鐘沒有；None 表示不限時。"""
    if minutes is None:
        return _never
    deadline = started + minutes * 60
    return lambda: time.monotonic() >= deadline


def main() -> None:
    """`canon pipeline`：對 `--law` 指定或 `--pending` 挑出的法規跑完整流程，沒有子指令。

    `--check` 只確認設定檔與每個模型都通、沒有別名，不連資料庫。另一個流程持有鎖時不處理，
    直接結束；引數或設定檔不合以 `SystemExit` 結束。
    """
    parser = argparse.ArgumentParser(prog="canon pipeline")
    parser.add_argument("--law", action="append", default=[], help="法規的 pcode，可重複")
    parser.add_argument(
        "--pending",
        action="store_true",
        help="處理還有單元未被此抽取者與版本抽過的現行法規（與 --law 擇一）",
    )
    parser.add_argument(
        "--limit", type=int, help="與 --pending 併用：一次最多處理幾部法規（控制模型費用）"
    )
    parser.add_argument(
        "--extract-minutes",
        type=int,
        help="開跑幾分鐘後不再開新的抽取，改做驗證與接受（預設不限）",
    )
    parser.add_argument(
        "--total-minutes",
        type=int,
        help="開跑幾分鐘後不再開始任何模型工作，正常結束（預設不限；要比排程的期限短）",
    )
    parser.add_argument("--models", type=Path, required=True, help="模型配置檔（models.toml）")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只確認設定檔、端點、金鑰與每個模型都通（開跑前的同一個別名檢查），不連資料庫",
    )
    parser.add_argument("--agent-version", default="pipeline-1")
    parser.add_argument(
        "--reextract",
        type=int,
        choices=range(4),
        default=0,
        help="義務沒有定論的單元最多帶審查意見重抽幾輪（資料庫上限 3）",
    )
    parser.add_argument("--require", default=",".join(ALL_METHODS), help="必要的驗證方法，逗號分隔")
    parser.add_argument(
        "--allow-same-family", action="store_true", help="採計與抽取者同一家族的驗證者（不建議）"
    )
    parser.add_argument(
        "--no-distinct-check", action="store_true", help="略過「同一個模型的別名」檢查"
    )
    args = parser.parse_args()
    started = time.monotonic()
    for flag, minutes in (
        ("--extract-minutes", args.extract_minutes),
        ("--total-minutes", args.total_minutes),
    ):
        if minutes is not None and minutes < 1:
            raise SystemExit(f"{flag} is a positive number of minutes")
    if not args.check:
        if bool(args.law) == args.pending:
            raise SystemExit("give --law (one or more) or --pending, not both and not neither")
        if args.limit is not None and (not args.pending or args.limit < 1):
            raise SystemExit("--limit is a positive number and goes with --pending")
    try:
        models = load_models(args.models)
    except ConfigError as e:
        raise SystemExit(f"{args.models}: {e}") from e
    if args.check:
        assert_distinct(models.everyone)
        log.info("通過：%s", "、".join(m.name for m in models.everyone))
        return
    settings = load_settings(DatabaseSettings)
    extractor, verifiers = models.extractor, list(models.verifiers)
    gates = gates_from(models, args.allow_same_family)
    definition_gates_ = definition_gates.gates_for(models.roundtrip, args.allow_same_family)
    log.info(
        "模型：抽取 %s；驗證 %s",
        extractor.name,
        "、".join(m.name for m in verifiers) or "（沒有）",
    )
    required = [m.strip() for m in args.require.split(",") if m.strip()]
    with psycopg.connect(settings.dsn) as conn:
        if not try_lock(conn):
            log.info("另一個流程正在跑，這次不處理")
            return
        laws = (
            pending_laws(conn, extractor.name, args.agent_version, args.limit)
            if args.pending
            else args.law
        )
        log.info("法規 %d 部：%s", len(laws), "、".join(laws[:20]))
        result = run(
            conn,
            extractor,
            verifiers,
            laws,
            agent_version=args.agent_version,
            required=required,
            allow_same_family=args.allow_same_family,
            check_distinct=not args.no_distinct_check,
            gates=gates,
            definition_gates_=definition_gates_,
            reextract_rounds=args.reextract,
            stop_extracting=_elapsed(started, args.extract_minutes),
            stop=_elapsed(started, args.total_minutes),
        )
    logging.getLogger(__name__).info(
        "單元 %d（略過 %d），抽取 %d 個陳述（含連結的罰則 %d 個；丟掉 %d）；"
        "%d 個確認、%d 個駁回，%d 輪",
        result.units,
        result.skipped,
        result.extracted,
        result.linked,
        result.dropped,
        result.settled.confirmed,
        result.settled.rejected,
        result.settled.rounds,
    )
    tokens = getattr(extractor, "tokens", None)
    logging.getLogger(__name__).info(
        "抽取計數：呼叫 %d，修復 %d，語法失敗 %d，形狀問題 %d；詞元 %s",
        result.calls,
        result.repairs,
        result.syntax_failures,
        result.shape_failures,
        tokens,
    )
