from datetime import date
from pathlib import Path
from typing import Any

import pytest

from canon.db import Conn
from canon.law import importer, parsing, write
from canon.law.moj import Moj
from canon.law.parsing import PARSER_VERSION
from tests.sample import stored_snapshot

HISTORY = (
    "1.中華民國八十年五月二十三日總統令制定公布全文 3 條\r\n"
    "2.中華民國一百零七年八月一日總統華總一義字第 10700080891 號令修正公布全文 3 條；並自公布日施行"
)


def _law(code: str, name: str, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "LawLevel": "法律",
        "LawName": name,
        "LawURL": f"https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode={code}",
        "LawModifiedDate": "20180801",
        "LawEffectiveDate": "",
        "LawEffectiveNote": "",
        "LawAbandonNote": "",
        "LawHistories": HISTORY,
        "LawArticles": [
            {
                "ArticleType": "A",
                "ArticleNo": "第 1 條",
                "ArticleContent": "為防制噪音，特制定本法。",
            },
            {
                "ArticleType": "A",
                "ArticleNo": "第 2 條",
                "ArticleContent": "本法用詞如下：\r\n一、噪音。\r\n二、振動。",
            },
        ],
    }
    return base | over


def _scalar(conn: Conn, sql: str, *args: object) -> Any:
    row = conn.execute(sql, args or None).fetchone()
    assert row is not None
    return row[0]


def test_a_law_is_written_with_its_version_events_and_provisions(
    conn: Conn, tmp_path: Path
) -> None:
    stored_snapshot(conn, tmp_path, [_law("T0000001", "噪音管制法")])
    importer.run(conn, tmp_path, Moj())

    resource = _scalar(conn, "SELECT id FROM corpus.legal_resource WHERE local_id = 'T0000001'")
    assert conn.execute(
        "SELECT version_date, title, text_status, text_authority"
        " FROM corpus.legal_expression WHERE resource_id = %s",
        (resource,),
    ).fetchall() == [(date(2018, 8, 1), "噪音管制法", "available", "official_db")]
    assert conn.execute(
        "SELECT event_kind, event_date, expression_id IS NOT NULL FROM corpus.lifecycle_event"
        " WHERE resource_id = %s ORDER BY event_date",
        (resource,),
    ).fetchall() == [
        ("enactment", date(1991, 5, 23), False),
        ("full_amendment", date(2018, 8, 1), True),
    ]

    assert conn.execute(
        "SELECT path, status FROM corpus.provisions_at(%s, 'zho', %s) ORDER BY sort_key",
        (resource, date(2020, 1, 1)),
    ).fetchall() == [
        ("art_1", "in_force"),
        ("art_2", "in_force"),
        ("art_2/para_1", "in_force"),
        ("art_2/para_1/pt_1", "in_force"),
        ("art_2/para_1/pt_2", "in_force"),
    ]
    # 公布日 8 月 1 日，第三日起生效
    assert (
        _scalar(
            conn,
            "SELECT count(*) FROM corpus.provisions_at(%s, 'zho', %s) WHERE status = 'in_force'",
            resource,
            date(2018, 8, 2),
        )
        == 0
    )
    assert (
        _scalar(
            conn,
            "SELECT count(*) FROM corpus.provisions_at(%s, 'zho', %s) WHERE status = 'in_force'",
            resource,
            date(2018, 8, 3),
        )
        == 5
    )
    assert (
        _scalar(
            conn,
            "SELECT corpus.article_text(v.id) FROM corpus.provision_version v"
            " JOIN corpus.provision p ON p.id = v.provision_id"
            " WHERE p.resource_id = %s AND p.path = 'art_2'",
            resource,
        )
        == "本法用詞如下：\n一、噪音。\n二、振動。"
    )
    item = conn.execute("SELECT imported_sha256, parser_version FROM source.item").fetchone()
    assert item is not None and item[1] == PARSER_VERSION


def test_a_law_that_cannot_be_written_is_reported_and_the_rest_goes_in(
    conn: Conn, tmp_path: Path
) -> None:
    # 整批比例過關（不可寫入者不超過 0.5%），單一壞法規才不擋其餘。
    good = [_law(f"T{i:07d}", f"甲{i}法") for i in range(1, 301)]
    bad = _law("T9999999", "壞法", LawLevel="判例")
    stored_snapshot(conn, tmp_path, [*good, bad])
    importer.run(conn, tmp_path, Moj())

    assert (
        _scalar(conn, "SELECT count(*) FROM corpus.legal_resource WHERE local_id LIKE 'T%'") == 300
    )
    assert conn.execute(
        "SELECT severity, problem_code FROM source.import_problem WHERE severity = 'error'"
    ).fetchall() == [("error", "law_level")]
    assert _scalar(conn, "SELECT count(*) FROM source.item WHERE imported_sha256 IS NULL") == 1


def test_a_batch_over_the_limits_writes_nothing(conn: Conn, tmp_path: Path) -> None:
    stored_snapshot(
        conn, tmp_path, [_law("T0000001", "甲法"), _law("T0000002", "乙法", LawLevel="判例")]
    )
    with pytest.raises(importer.BatchRejected, match="不可寫入"):
        importer.run(conn, tmp_path, Moj())
    assert (
        _scalar(conn, "SELECT count(*) FROM corpus.legal_resource WHERE local_id LIKE 'T000000%'")
        == 0
    )


def test_rerunning_is_a_no_op_and_a_parser_upgrade_finds_nothing_to_change(
    conn: Conn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored_snapshot(conn, tmp_path, [_law("T0000001", "噪音管制法")])
    assert importer.run(conn, tmp_path, Moj()).actions == {"added": 1}
    first = _scalar(conn, "SELECT id FROM corpus.legal_expression WHERE title = '噪音管制法'")

    assert importer.run(conn, tmp_path, Moj()).actions == {"skipped": 1}

    monkeypatch.setattr(importer, "PARSER_VERSION", PARSER_VERSION + 1)
    assert importer.run(conn, tmp_path, Moj()).actions == {"unchanged": 1}
    # 沒有東西改變：沒有新版本，也沒有被取代的列。
    assert (
        _scalar(conn, "SELECT id FROM corpus.legal_expression WHERE title = '噪音管制法'") == first
    )
    assert (
        _scalar(
            conn, "SELECT count(*) FROM corpus.provision_version WHERE superseded_at IS NOT NULL"
        )
        == 0
    )
    assert _scalar(conn, "SELECT parser_version FROM source.item") == PARSER_VERSION + 1


def test_dry_run_writes_nothing(conn: Conn, tmp_path: Path) -> None:
    stored_snapshot(conn, tmp_path, [_law("T0000001", "噪音管制法")])
    outcome = importer.run(conn, tmp_path, Moj(), dry_run=True)
    assert outcome.metrics.laws == 1
    assert (
        _scalar(conn, "SELECT count(*) FROM corpus.legal_resource WHERE local_id = 'T0000001'") == 0
    )


def test_a_later_version_ends_the_text_left_open_by_an_unconfirmed_one(
    conn: Conn, tmp_path: Path
) -> None:
    """待確認的那一版不結束舊文字；再下一版帶起點時，隔著它的舊版也要止於該起點。"""
    steps = [
        ("20180801", "為防制噪音，特制定本法。", "本法用詞如下：\r\n一、噪音。", ""),
        (
            "20200101",
            "為防制噪音，特制定本法。",
            "本法用詞如下：\r\n一、噪音管制區。",
            "\r\n3.中華民國一百零九年一月一日總統華總一義字第 1 號令修正公布第 2 條條文",
        ),
        (
            "20210101",
            "為維護環境安寧，特制定本法。",
            "本法用詞如下：\r\n一、噪音管制區。",
            "\r\n3.中華民國一百零九年一月一日總統華總一義字第 1 號令修正公布第 2 條條文"
            "\r\n4.中華民國一百十年一月一日總統華總一義字第 2 號令修正公布第 1 條條文"
            "；並自公布日施行",
        ),
    ]
    # 直接走 `write.apply`：整批驗收的比例門檻不是這裡要驗的。
    for n, (modified, first, second, later) in enumerate(steps):
        articles = [
            {"ArticleType": "A", "ArticleNo": "第 1 條", "ArticleContent": first},
            {"ArticleType": "A", "ArticleNo": "第 2 條", "ArticleContent": second},
        ]
        law = _law(
            "T0000001",
            "噪音管制法",
            LawModifiedDate=modified,
            LawHistories=HISTORY + later,
            LawArticles=articles,
        )
        parsed = parsing.parse(law, pcode="T0000001", data_date=date(2026, 9, 18))
        write.apply(conn, parsed, first_import=n == 0)
        # 每次匯入各自一個交易：`superseded_at` 必須晚於 `recorded_at`。
        conn.commit()

    assert conn.execute(
        "SELECT v.expression_date, lower(v.force_period), upper(v.force_period)"
        " FROM corpus.provision_version AS v JOIN corpus.provision AS p ON p.id = v.provision_id"
        " WHERE p.path = 'art_2' AND v.superseded_at IS NULL ORDER BY v.expression_date"
    ).fetchall() == [
        (date(2018, 8, 1), date(2018, 8, 3), date(2021, 1, 1)),
        (date(2020, 1, 1), None, None),
        (date(2021, 1, 1), date(2021, 1, 1), None),
    ]
