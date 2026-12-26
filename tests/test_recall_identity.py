"""Synthetic regression tests for lexical retrieval and fact identity.

Verifies strict separation of search normalization from fact identity across all notation,
case, NFKC, punctuation, decimal, path, syntax, bracket/quote, whitespace, negation, order,
and provenance/source classes, plus corpus-size invariance, insertion-order invariance,
low-overlap single-attribute recall, weak-field multi-subtask recall, and full lifecycle safety.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest

MEMLAYER_DIR = Path(__file__).resolve().parents[1] / "memlayer"
if str(MEMLAYER_DIR) not in sys.path:
    sys.path.insert(0, str(MEMLAYER_DIR))

from bridge import BridgeService
from recall_ranker import (
    LexicalIndex,
    normalize_search,
    rank_lexical,
    strict_fact_identity,
)

UNRELATED_FILLER = [
    ("u01", "园区食堂每周四供应玉米排骨汤与清炒油麦菜，餐盘统一放回东侧回收台。"),
    ("u02", "温室花房滴灌电磁阀在春季改为每周二清晨六点半自动开启十五分钟。"),
    ("u03", "古籍阅览室要求入内佩戴棉质手套并关闭所有相机闪光灯。"),
    ("u04", "行政楼班车晚班发车时间为二十一点二十分，固定停靠北门候车廊。"),
    ("u05", "体育馆屋顶排水槽每季度由物业电工清理落叶并复核防水密封胶。"),
    ("u06", "咖啡机研磨豆仓每日闭店前清空并擦净残留咖啡油脂。"),
    ("u07", "快递驿站冷链包裹滞留满二十四小时自动拨打语音提醒。"),
    ("u08", "会议室投影仪备用遥控器存放在前台蓝色收纳盒第二格。"),
    ("u09", "绿化带修剪枯枝统一装袋堆放在西侧围墙临时清运暂存点。"),
    ("u10", "年度消防演练疏散集合点设在主楼南侧广场旗杆正前方。"),
]


def _mk_items(rows: list[tuple[str, str, list[str]]], project: str = "p_test") -> list[dict]:
    return [
        {
            "id": fid,
            "project": project,
            "subject": "note",
            "perspective": "self",
            "source_ids": sids,
            "tags": [],
            "valid_from": "2026-01-01T00:00:00+00:00",
            "valid_to": None,
            "text": txt,
            "recorded_at": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00",
        }
        for i, (fid, txt, sids) in enumerate(rows)
    ]


class TestFactIdentityAndRecall(unittest.TestCase):
    def _rank_ids(self, items: list[dict], query: str, limit: int = 5, **kwargs) -> list[str]:
        idx = LexicalIndex(items)
        norm = normalize_search(query)
        return [r[2]["id"] for r in rank_lexical(items, query, norm, None, index=idx, limit=limit, **kwargs)]

    def test_all_seven_plus_notation_classes_never_collapsed_both_orders_and_sizes(self):
        notation_cases = [
            # 1. Case sensitivity (units & identifiers)
            (
                "case_unit",
                "激光探头额定功率上限记录为 5 mW，超限自动断电。",
                "激光探头额定功率上限记录为 5 MW，超限自动断电。",
                "激光探头额定功率上限记录是多少？把相关原文都找出来。",
            ),
            # 2. Decimal / punctuation significance
            (
                "decimal_dot",
                "精密阀芯允许间隙公差标准为 1.5 mm。",
                "精密阀芯允许间隙公差标准为 15 mm。",
                "精密阀芯允许间隙公差标准两条记录有什么差异？",
            ),
            # 3. NFKC superscript / math notation
            (
                "nfkc_power",
                "声学衰减校准系数按 10² 档位执行复测。",
                "声学衰减校准系数按 102 档位执行复测。",
                "声学衰减校准系数档位记录有哪些？",
            ),
            # 4. Syntax / parentheses grouping
            (
                "syntax_parens",
                "费用结算公式记为 (a+b)*c 按月核对。",
                "费用结算公式记为 a+b*c 按月核对。",
                "费用结算公式的两个版本原文分别怎么写的？",
            ),
            # 5. Path / colon / dot separator
            (
                "path_sep",
                "归档脚本默认读取配置路径 config/prod.yaml 完成加载。",
                "归档脚本默认读取配置路径 config/prod:yaml 完成加载。",
                "归档脚本默认读取配置路径的两条记录分别是什么？",
            ),
            # 6. Quotes / brackets semantics
            (
                "quotes_brackets",
                "日志过滤规则匹配字面量 \"NULL\" 才触发拦截。",
                "日志过滤规则匹配字面量 NULL 才触发拦截。",
                "日志过滤规则匹配 NULL 触发拦截的两条原文是什么？",
            ),
            # 7. Internal whitespace / formatting semantics
            (
                "internal_ws",
                "校验命令行参数格式要求写为 --mode fast 执行。",
                "校验命令行参数格式要求写为 --modefast 执行。",
                "校验命令行参数格式要求的两条原文是什么？",
            ),
            # 8. Opposite permission & negation
            (
                "opposite_perm",
                "北区夜间换货经主管复核后允许直接上门取件。",
                "南区夜间换货经主管复核后不允许直接上门取件。",
                "北区和南区夜间换货经主管复核后能直接上门取件吗？",
            ),
            # 9. Swapped step order
            (
                "step_order",
                "夜间靠岸检修必须先检查导航灯再递交通行牌。",
                "夜间靠岸检修必须先递交通行牌再检查导航灯。",
                "夜间靠岸检修检查导航灯和递交通行牌的先后顺序两条原文是什么？",
            ),
        ]

        filler_rows = [(k, t, [k]) for k, t in UNRELATED_FILLER]
        for name, t1, t2, q in notation_cases:
            with self.subTest(case=name):
                pair = [("a", t1, ["src_a"]), ("b", t2, ["src_b"])]
                for ordered in (pair, list(reversed(pair))):
                    ids_2 = set(self._rank_ids(_mk_items(ordered), q))
                    ids_12 = set(self._rank_ids(_mk_items(ordered + filler_rows), q))
                    self.assertEqual(ids_2, {"a", "b"}, f"2-doc failed on {name}")
                    self.assertTrue({"a", "b"}.issubset(ids_12), f"12-doc failed on {name}")

    def test_identical_text_different_provenance_preserved_while_same_source_folded(self):
        # Identical text from TWO DIFFERENT sources must BOTH be retained (traceability!)
        diff_src = _mk_items([
            ("f1", "高空作业前须由班长双签安全确认单。", ["audit_2026_01"]),
            ("f2", "高空作业前须由班长双签安全确认单。", ["audit_2026_02"]),
        ])
        self.assertNotEqual(strict_fact_identity(diff_src[0]), strict_fact_identity(diff_src[1]))
        self.assertEqual(set(self._rank_ids(diff_src, "高空作业安全确认单要求")), {"f1", "f2"})

        # Identical text + identical scope + identical source IS safely folded
        same_src = _mk_items([
            ("f1", "高空作业前须由班长双签安全确认单。", ["audit_2026_01"]),
            ("f2", "高空作业前须由班长双签安全确认单。", ["audit_2026_01"]),
        ])
        self.assertEqual(strict_fact_identity(same_src[0]), strict_fact_identity(same_src[1]))
        self.assertEqual(len(self._rank_ids(same_src, "高空作业安全确认单要求")), 1)

    def test_low_overlap_single_attribute_and_weak_field_multi_subtask_protected(self):
        filler_rows = [(k, t, [k]) for k, t in UNRELATED_FILLER]
        # Low-surface-overlap single-attribute query (short record matches 1 rare distinctive bigram)
        items_single = _mk_items([
            ("attr1", "地热井口防喷器密封胶芯现行备件编码为「玄隼-31」。", ["attr1"]),
            ("attr2", "地热井口巡检压力表每周一上午九点校准一次。", ["attr2"]),
        ] + filler_rows)
        q_low = "麻烦帮我查一下前面提过的那个防喷器备件编码现在叫什么来着，给我编号就行？"
        self.assertIn("attr1", self._rank_ids(items_single, q_low))

        # Multi-subtask query where field 3 has weak surface overlap while field 1+2 score very high
        items_multi = _mk_items([
            ("m1", "大促发货打包台采用双层瓦楞加固箱「松纹-11」封装易碎品。", ["m1"]),
            ("m2", "大促发货打包台复称员由赵明远担任并核对净重。", ["m2"]),
            ("m3", "异常件退回仓库后统一贴「赤签-88」分拣标识。", ["m3"]),
        ] + filler_rows)
        q_multi = "大促发货打包台易碎品用什么加固箱、复称员是谁，另外东西退回库房时贴什么标识？"
        got = set(self._rank_ids(items_multi, q_multi))
        self.assertTrue({"m1", "m2", "m3"}.issubset(got), f"Missing weak field in {got}")

    def test_store_vs_query_distinction_and_full_real_store_lifecycle(self):
        """Distinguish store persistence (full record query) from query-time recall filtering
        across notation pairs, incremental write, retraction, expiration, as_of, and isolation."""
        with tempfile.TemporaryDirectory(prefix="recall-test-") as tmp:
            root = Path(tmp) / "store"
            mirror = Path(tmp) / "mirror"
            svc = BridgeService(root, port=0, retraction_mirror=mirror)
            try:
                # Write notation-distinct pair with different sources
                r1 = svc.writer.submit("append", {
                    "event_id": "src_mw_small", "project": "p1", "subject": "s1",
                    "text": "脉冲发射器测试阈值定为 5 mW。", "trust": "direct", "confirmed": True,
                })
                r2 = svc.writer.submit("append", {
                    "event_id": "src_mw_big", "project": "p1", "subject": "s1",
                    "text": "脉冲发射器测试阈值定为 5 MW。", "trust": "direct", "confirmed": True,
                })
                # Write identical text from two distinct sources
                svc.writer.submit("append", {
                    "event_id": "dup_src_1", "project": "p1", "subject": "s1",
                    "text": "值班室夜间锁门前检查总闸状态。", "trust": "direct", "confirmed": True,
                })
                svc.writer.submit("append", {
                    "event_id": "dup_src_2", "project": "p1", "subject": "s1",
                    "text": "值班室夜间锁门前检查总闸状态。", "trust": "direct", "confirmed": True,
                })
                # 1) Verify full records persisted in store (distinguish storage vs recall)
                stored = svc.store.query("p1", "s1", "current", False, True)
                self.assertEqual(len(stored), 4)

                # 2) Verify recall retains BOTH notation variants AND BOTH differently-sourced duplicates
                rec_mw = svc.recall("p1", "s1", "脉冲发射器测试阈值是多少？", limit=5)
                self.assertEqual({f["text"] for f in rec_mw}, {"脉冲发射器测试阈值定为 5 mW。", "脉冲发射器测试阈值定为 5 MW。"})
                rec_dup = svc.recall("p1", "s1", "值班室夜间锁门检查什么？", limit=5)
                self.assertEqual(len(rec_dup), 2)
                self.assertEqual({tuple(f["source_ids"]) for f in rec_dup}, {("dup_src_1",), ("dup_src_2",)})

                # 3) Incremental append after cache warm -> immediately visible
                svc.writer.submit("append", {
                    "event_id": "live_new", "project": "p1", "subject": "s1",
                    "text": "最新备用发电机启机口令改为「松风-702」。", "trust": "direct", "confirmed": True,
                })
                rec_live = svc.recall("p1", "s1", "备用发电机启机口令改成什么了？", limit=5)
                self.assertTrue(any("松风-702" in f["text"] for f in rec_live))

                # 4) Retract one of the notation pair -> only the surviving one returns
                svc.writer.submit("retract", {"fact_id": r1["fact_id"], "project": "p1", "subject": "s1", "reason": "wrong unit"})
                rec_after_ret = svc.recall("p1", "s1", "脉冲发射器测试阈值是多少？", limit=5)
                self.assertEqual([f["text"] for f in rec_after_ret], ["脉冲发射器测试阈值定为 5 MW。"])

                # 5) Expired fact, cross-project, cross-subject, unconfirmed -> ZERO leak
                past_iso = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
                svc.writer.submit("append", {
                    "event_id": "exp1", "project": "p1", "subject": "s1",
                    "text": "过期口令：冷杉-19。", "trust": "direct", "confirmed": True, "valid_to": past_iso,
                })
                svc.writer.submit("append", {
                    "event_id": "other_p", "project": "p2", "subject": "s1",
                    "text": "跨项目秘密：冷杉-20。", "trust": "direct", "confirmed": True,
                })
                svc.writer.submit("append", {
                    "event_id": "other_s", "project": "p1", "subject": "s2",
                    "text": "跨主体秘密：冷杉-21。", "trust": "direct", "confirmed": True,
                })
                svc.writer.submit("candidate_create", {
                    "project": "p1", "subject": "s1", "source_event_id": "unconf1",
                    "perspective": "self", "text": "未确认草案：冷杉-22。",
                })
                self.assertEqual(svc.recall("p1", "s1", "冷杉秘密", limit=5), [])
                self.assertFalse(any("冷杉" in f["text"] for f in svc.recall("p1", "s1", "冷杉口令秘密", limit=5)))
            finally:
                svc.close()


class ConcurrentColdReads(unittest.TestCase):
    def test_first_readers_build_one_posting_per_document(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        items = [{"id": str(i), "text": "港口交接表的青色小船" * 22 + str(i)}
                 for i in range(1000)]
        index = LexicalIndex(items)
        gate = Barrier(6, timeout=15)

        def read(_):
            gate.wait()
            postings, counts = index.ensure_char_index(items)
            return counts["港"], list(postings["港"])

        with ThreadPoolExecutor(max_workers=6) as workers:
            for observed in workers.map(read, range(6)):
                self.assertEqual(observed, (len(items), list(range(len(items)))))

        more = [{"id": "extra", "text": "港口新增"}]
        child = LexicalIndex.extend(index, more)
        self.assertEqual(child.ensure_char_index(items + more)[1]["港"], 1001)
        self.assertEqual(index.ensure_char_index(items)[1]["港"], 1000)


if __name__ == "__main__":
    unittest.main()
