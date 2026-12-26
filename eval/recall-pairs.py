"""Replay 108 synthetic paired-record checks in a fresh local store."""
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "memlayer"))
from bridge import BridgeService
from mcp_stdio import MemlayerBridge

FILLER = [
    "明天春游取消了。", "对账需要发票。", "备份存在第二块硬盘。", "台灯更换电池。",
    "冰箱里存放水果。", "小船正在码头维修。", "播客在周末更新。", "电梯按月检查。",
    "车票需要提前预订。", "开会地点在东院。",
]


def main():
    os.environ["MEMLAYER_SEMANTIC"] = "0"
    checks = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "store"
        bridge = BridgeService(root, port=0).start()
        try:
            for suite in ("notation", "contrast"):
                source = ROOT / "eval" / "fixtures" / f"recall-{suite}.json"
                for index, (pair, query) in enumerate(json.loads(source.read_text(encoding="utf8"))):
                    for reverse in (False, True):
                        for size in (2, 12):
                            project = f"{suite}-{index}-{int(reverse)}-{size}"
                            texts = (pair[::-1] if reverse else pair) + FILLER[:size - 2]
                            for i, text in enumerate(texts):
                                bridge.store.append(dict(project=project, subject="team",
                                    event_id=str(i), text=text, confirmed=True))
                            checks.append((project, query, pair))
        finally:
            bridge.close()
        bridge = BridgeService(root, port=0).start()
        try:
            missed = []
            for project, query, pair in checks:
                client = MemlayerBridge(bridge.url, project, "team")
                facts = client.recall(query, limit=5)["facts"]
                if not set(pair).issubset({row["text"] for row in facts}):
                    missed.append(project)
        finally:
            bridge.close()
    print(f"Both source texts retrieved: {len(checks)-len(missed)}/{len(checks)}")
    if len(checks) != 108 or missed:
        raise SystemExit(f"Check failed. Missing pairs: {missed}")


if __name__ == "__main__":
    main()
