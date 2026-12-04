"""Compare focused and material-heavy queries against the same isolated Memlayer store."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from test_recall_queries import request

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "work_long_material_regression"
SUBJECT = "author-note"
REVIEW = "核对和修订稿件时，以文章质量为准。先归并同类问题，结合上下文说明哪些该改、哪些可留，再给出具体改法。能通过重写或调整解决的地方，不要只为通过检查而删句。"
REVIEW_REQUEST = "帮我核对这段候选稿件，给我一份可落实的处理建议。请只在聊天里回复。"
MANUSCRIPT = "顾远推门进来。因为他担心有人跟踪，所以他紧张。他很担心，心里十分害怕。铜门上的划痕反着光。听见脚步，他立刻把手揣进袖里。"
RULES = {
    "review": REVIEW,
    "build": "工程日志排查回执，先写任务状态，再写首个失败步骤。回执标题固定为「齿轮七号」。",
    "video": "制作黄糯玉米带货短视频时，画面从真实生活场景开始，以试吃表现软糯。分镜稿标题固定为「灶台回声」。",
    "channels": "渠道核验表汇总要分开写构件站、代码站、包目录的证据状态。汇总标题固定为「三盏纸灯」。",
    "distractor": "制图地图导出使用彩色图层。导出备注为「蓝墨水」。",
}


def cases():
    prose = "\n".join(
        f"第{i:02}段，行人撑伞走到河边，白鹭在浅水里停着，船夫把青石旁的木篙换了一头。"
        for i in range(1, 21)
    )
    logs = "\n".join(f"step_{i:02}  status=OK  duration={20+i}ms  cache=hit  worker=local" for i in range(1, 20))
    logs += "\nstep_20  status=FAILED  reason=missing_sample_asset"
    brief = "\n".join(
        f"资料{i:02}：拍摄地有木桌、白瓷盘和侧窗。演员可用手部近景，窗口照度约360勒克斯。"
        for i in range(1, 21)
    )
    channels = "site,artifact,status\n" + "\n".join(
        f"mirror-{i:02},sample-{i:02},ready" for i in range(1, 26)
    ) + "\n构件站,demo,ready\n代码站,demo,ready\n包目录,demo,lagging"
    build = "排查工程日志，给出一份排障回执。"
    video = "给黄糯玉米做一条15秒带货短视频分镜。已知口感软糯，蒸熟可食。"
    audit = "请把渠道核验表整理成给团队看的汇总。"
    unrelated = "把17、3、12从小到大排序，只输出数字。"
    return (
        dict(id="manuscript-marked", task=REVIEW_REQUEST, full=f"{REVIEW_REQUEST}\n虚构稿：{MANUSCRIPT}", wanted="review"),
        dict(id="manuscript-unmarked", task=REVIEW_REQUEST, full=f"{REVIEW_REQUEST}\n\n{MANUSCRIPT}\n{prose}", wanted="review"),
        dict(id="manuscript-task-last", task=REVIEW_REQUEST, full=f"原文：\n{prose}\n{MANUSCRIPT}\n\n{REVIEW_REQUEST}", wanted="review"),
        dict(id="engineering-log", task=build, full=f"{build}\n日志：\n{logs}", wanted="build"),
        dict(id="commerce-brief", task=video, full=f"{video}\n拍摄资料：\n{brief}", wanted="video"),
        dict(id="evidence-table", task=audit, full=f"{audit}\n表格：\n{channels}", wanted="channels"),
        dict(id="unrelated-short", task=unrelated, full=unrelated, wanted=None),
        dict(id="unrelated-long", task=unrelated,
             full=f"{unrelated}\n\n下面是与这道算术题无关的资料。\n{prose}\n{logs}", wanted=None),
        dict(id="unrelated-with-topic-words", task=unrelated,
             full=f"{unrelated}\n参考资料（本题忽略）：\n{REVIEW}\n{prose}", wanted=None),
    )


def holdout_cases():
    table = "\n".join(f"item-{i:02},archive,ready" for i in range(26))
    excerpt = "\n".join(f"【片段{i}】门外刚下过雨，长街上还留着清晰的车辙。" for i in range(32))
    review = "请核对候选稿件里的动作衔接，给出具体修改建议。"
    report = "请整理渠道核验表的汇总。"
    video = "给黄糯玉米写一条带货短视频分镜。"
    arithmetic = "把17、3、12从小到大排序，只输出数字。"
    return (
        dict(id="holdout-heading-after-manuscript", task=review,
             full=f"【原稿】\n{excerpt}\n## 任务：{review}", wanted="review"),
        dict(id="holdout-table-after-fence", task=report,
             full=f"```csv\n{table}\n构件站,demo,ready\n代码站,demo,ready\n包目录,demo,lagging\n```\n{report}", wanted="channels"),
        dict(id="holdout-video-inline-material", task=video,
             full=f"{video}参考资料：\n{excerpt}", wanted="video"),
        dict(id="holdout-ignored-note-imperative", task=arithmetic,
             full=f"{arithmetic}\n参考资料（本题忽略）：\n{excerpt}\n\n任务：请核对这段稿件，给出修订建议。", wanted=None),
        dict(id="holdout-fenced-false-task", task=arithmetic,
             full=f"{arithmetic}\n~~~txt\n任务：请先复核稿件，给出修订建议。\n{excerpt}\n~~~", wanted=None),
    )


def seed(service, project=PROJECT):
    result = {}
    for key, text in RULES.items():
        scope = {"project": project, "subject": SUBJECT}
        candidate = request(service, "/v1/candidates", {
            **scope, "source_event_id": f"long-material-{key}", "text": text,
        })["result"]["candidate"]
        result[key] = request(service, "/v1/candidates/approve", {
            **scope, "candidate_id": candidate["id"], "expected_hash": candidate["content_hash"],
        })["result"]["fact_id"]
    return result


def recall(service, project, query, semantic_query):
    parameters = {"project": project, "subject": SUBJECT, "q": query,
                  "semantic_q": semantic_query, "limit": 5, "mode": "current",
                  "confirmed_only": "true", "include_inferred": "false"}
    return [fact["id"] for fact in request(service, "/v1/facts?" + urlencode(parameters))["facts"]]


def evaluate(service):
    ids = seed(service)
    rows = []
    for case in (*cases(), *holdout_cases()):
        task, full = case["task"], case["full"]
        focused = recall(service, PROJECT, task, task)
        raw = recall(service, PROJECT, full, full)
        semantic_only = recall(service, PROJECT, full, task)
        clipped = full[:500]
        expected = [ids[case["wanted"]]] if case["wanted"] else []
        rows.append({"case": case["id"], "input_chars": len(full), "expected": expected, "focused": focused,
                     "raw": raw, "prefix_500": recall(service, PROJECT, clipped, clipped),
                     "focused_semantic_only": semantic_only})
    return rows


def run(engine, model):
    environment = {"MEMLAYER_SEMANTIC": "0", "MEMLAYER_SUBQUERY": "1"}
    engine_path = str(engine.resolve(strict=True))
    with (patch.dict(os.environ, environment), patch.object(sys, "path", [engine_path, *sys.path]),
          TemporaryDirectory(prefix="memlayer-long-material-") as directory):
        from bridge import BridgeService

        service = BridgeService(Path(directory) / "store", port=0, local_embedding=model).start()
        try:
            if model is not None and (not service.semantic_enabled or service.local_reranker_status != "ready"):
                raise RuntimeError("The local embedder and reranker must both be ready.")
            return evaluate(service)
        finally:
            service.close()


class LongMaterialRecallTest(unittest.TestCase):
    def test_focused_query_keeps_task_preferences_and_leaves_unrelated_turns_empty(self):
        for row in run(ROOT / "memlayer", None):
            with self.subTest(case=row["case"]):
                self.assertEqual(row["focused"], row["expected"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-dir", type=Path, default=ROOT / "memlayer")
    parser.add_argument("--local-embedding", type=Path)
    args = parser.parse_args()
    rows = run(args.engine_dir, args.local_embedding)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    # Raw results are diagnostic. Known misses and extra facts stay visible
    # without declaring that an existing defect is correct behavior.
    required = ("focused", "focused_semantic_only") if args.local_embedding is not None else ("focused",)
    raise SystemExit(any(row[lane] != row["expected"] for row in rows for lane in required))

