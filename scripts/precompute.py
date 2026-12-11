"""分析の下ごしらえ（言語判定・和訳・施設ごとのスコア）を全施設ぶん済ませる。

毎晩の KAIZODE 同期のあとに GitHub Actions から呼ぶ（.github/workflows/kaizode-sync.yml）。
手元からも:  python scripts/precompute.py [--budget-min 25] [--facility 名前 ...]

時間切れで止まっても進んだぶんは保存済み。次に走らせれば続きから。
和訳は --facility で施設を指定したときだけ（全施設は --translate-all を付けたとき）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import db, places_usage, precompute  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--budget-min", type=float, default=25.0,
                    help="この分数を超えたら区切りで止める（既定 25）")
    ap.add_argument("--facility", nargs="*", help="施設名で絞る（既定は全施設）")
    ap.add_argument("--translate-all", action="store_true",
                    help="全施設の和訳もする（課金。既定は施設を指定したときだけ訳す）")
    a = ap.parse_args()

    conn = db.get_conn()
    db.init_db(conn)
    places_usage.install(conn)     # 定期実行の Gemini 呼び出しも帳簿に付ける
    rep = precompute.run(conn, names=a.facility or None,
                         api_key=os.environ.get("GEMINI_API_KEY", ""),
                         budget_s=a.budget_min * 60,
                         translate_all=a.translate_all)
    if rep.failed:
        print("失敗した施設:", *[f"  {n}: {e}" for n, e in rep.failed], sep="\n")
    print(f"残り {rep.remaining} 施設" if rep.remaining else "全施設の下ごしらえが終わりました")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
