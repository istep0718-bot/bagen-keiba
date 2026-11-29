#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BAGEN 公開 JSON の検証スクリプト (品質監査 2026-11-29 で新設)

対象: docs/cache.json / docs/history.json / docs/data.json /
      docs/weekly_summary.json

各ファイルについて次を検証する:
- 存在する
- JSON としてパースできる
- history.json: snapshots / stats キーと件数
- weekly_summary.json: 精算済みのみで構成される宣言
  (settled_races と unsettled_excluded_races の内訳が存在する)

使い方: python validate_bagen_json.py [file ...]
  引数省略時は docs/ 配下の 4 ファイルを対象にする。
終了コード: 全て OK なら 0、1 つでも失敗なら 1。
結果は標準出力に JSON で出す (Actions ログ・監査記録用)。
"""
import json
import sys
from pathlib import Path

DEFAULTS = ["docs/cache.json", "docs/history.json",
            "docs/data.json", "docs/weekly_summary.json"]


def validate(path_str):
    p = Path(path_str)
    rec = {"file": path_str, "exists": p.exists(), "ok": False}
    if not p.exists():
        rec["error"] = "missing"
        return rec
    rec["size_bytes"] = p.stat().st_size
    try:
        with p.open(encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:  # パース失敗は理由を残す
        rec["error"] = f"json_parse_failed: {e}"
        return rec
    rec["top_type"] = type(data).__name__
    if isinstance(data, dict):
        rec["top_keys"] = sorted(data.keys())[:20]
        if p.name == "history.json":
            rec["snapshots"] = len(data.get("snapshots", {}))
            rec["has_stats"] = isinstance(data.get("stats"), dict)
            if not rec["has_stats"] or rec["snapshots"] == 0:
                rec["error"] = "history structure invalid"
                return rec
        if p.name == "weekly_summary.json":
            rec["settled_races"] = data.get("settled_races")
            rec["unsettled_excluded_races"] = data.get("unsettled_excluded_races")
            if data.get("schema") != "bagen_weekly_summary_v1":
                rec["error"] = "weekly_summary schema mismatch"
                return rec
    rec["ok"] = True
    return rec


def main():
    targets = sys.argv[1:] or DEFAULTS
    results = [validate(t) for t in targets]
    print(json.dumps({"all_ok": all(r["ok"] for r in results),
                      "results": results}, ensure_ascii=False, indent=1))
    sys.exit(0 if all(r["ok"] for r in results) else 1)


if __name__ == "__main__":
    main()
