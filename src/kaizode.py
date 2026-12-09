"""KAIZODE v2 API クライアント（口コミ収集サービスからのレビュー取得）。

仕様: kaizode-openapi.json（OpenAPI 3.1）
  * ベースURL   : https://kaizode-v2.scorobo.ai/api/v1
  * 認証        : リクエストヘッダ `x-api-key`
  * レート制限  : 20リクエスト/分（超過429）→ 既定3.2秒スロットル＋429リトライ
  * サイズ上限  : レスポンス30MB（超過413）→ limit を控えめにしてページネーション

使い方:
    client = KaizodeClient()                       # KAIZODE_API_KEY 環境変数から
    for ds in client.list_datasets(): ...
    for rv in client.iter_reviews(dataset_id, published_since="2025-01-01"): ...

このモジュールは通信部分と「KAIZODE Review → ParsedReview」変換、
および差分取得のための同期状態（kaizode_sync テーブル）ヘルパーを提供する。
"""
from __future__ import annotations

import itertools
import os
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterator, Optional

from .review_csv import ParsedReview, disambiguate_ids, fallback_id

DEFAULT_BASE_URL = "https://kaizode-v2.scorobo.ai/api/v1"

# KAIZODE から新規に取得するレビューの月間上限（コスト/枠の保護）。
#
# 実効値は DB の app_setting（キー SETTING_MONTHLY_LIMIT）から読む。
# 管理画面から変えられ、デプロイし直しても消えない。未設定ならこの既定値。
# 2026-12-09：上限での制限はしない（使う側が KAIZODE の契約枠をよく知っているため。
# 利用者の判断）。既定を上限いっぱいにして実質止めない。代わりに、1万件以上を
# 新規取得するときは画面で確認を出す（LARGE_FETCH_WARN）。
DEFAULT_MONTHLY_LIMIT = 1_000_000
# これ以上の新規取得は、押す前に確認を出す（件数の見込みは Google の口コミ数から）
LARGE_FETCH_WARN = 10_000
SETTING_MONTHLY_LIMIT = "kaizode_monthly_limit"

# 上限として受け付ける範囲。0 にすると新規取得を止められる。
MONTHLY_LIMIT_MIN = 0
MONTHLY_LIMIT_MAX = 1_000_000

# 後方互換（旧コードが参照している既定値）。実際の判定には使わないこと。
MONTHLY_LIMIT = DEFAULT_MONTHLY_LIMIT


def maps_search_url(name: str) -> str:
    """施設名から Googleマップ検索URLを生成する。

    KAIZODE はURL指定で収集を発注する仕様のため、施設名だけで発注したいときに
    名前を検索クエリに変換して渡す。検索ベースなので同名施設があると取り違える
    可能性がある点に注意（正確に指定したいときは実際の場所URLを使う）。
    """
    q = urllib.parse.quote((name or "").strip())
    return f"https://www.google.com/maps/search/?api=1&query={q}"

STATUS_LABELS = {
    10: "レビュー抽出中",
    20: "解析実行中",
    30: "解析完了",
    40: "レビュー抽出失敗",
}
STATUS_DONE = 30

# 30MB上限対策: 1回のDL件数は控えめに（30,000がAPI上限だがペイロードが太る）
DEFAULT_PAGE_LIMIT = 5000


class KaizodeError(RuntimeError):
    pass


class KaizodeClient:
    """最小限の同期クライアント。20req/分制限に合わせてスロットルする。"""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        session=None,
        min_interval: float = 3.2,   # ~18req/分
        max_retries: int = 3,
    ):
        self.api_key = (api_key or os.environ.get("KAIZODE_API_KEY", "")).strip()
        if not self.api_key:
            raise KaizodeError(
                "KAIZODE_API_KEY が未設定です（環境変数 or KaizodeClient(api_key=...)）"
            )
        # HTTPヘッダ(x-api-key)は latin-1 のみ。日本語などが混じると requests が
        # UnicodeEncodeError で落ちる → ここで分かりやすいエラーにする（プレースホルダ
        # 文字列を貼ってしまった等をここで検出）。
        try:
            self.api_key.encode("latin-1")
        except UnicodeEncodeError:
            raise KaizodeError(
                "APIキーに使えない文字（日本語など）が含まれています。"
                "KAIZODEの正しいAPIキー（半角英数字）を設定してください"
                "（プレースホルダ文字列が残っていないか確認）。"
            )
        self.base_url = base_url.rstrip("/")
        if session is None:
            import requests
            session = requests.Session()
        self._session = session
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._last_request_at = 0.0

    # ------------------------------------------------------------------ #
    def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_request_at)
        if wait > 0:
            time.sleep(wait)

    def _request(self, method: str, path: str, *, params=None, json=None,
                 headers: Optional[dict] = None) -> dict:
        url = f"{self.base_url}{path}"
        hdrs = {"x-api-key": self.api_key, **(headers or {})}
        for attempt in range(self.max_retries + 1):
            self._throttle()
            resp = self._session.request(
                method, url,
                headers=hdrs,
                params=params, json=json, timeout=60,
            )
            self._last_request_at = time.monotonic()
            if resp.status_code == 429 and attempt < self.max_retries:
                time.sleep(65)          # 1分窓が明けるまで待って再試行
                continue
            if resp.status_code >= 400:
                try:
                    body = resp.json()
                    msg = body.get("message", "")
                    # 422 などは項目ごとの理由が別の欄に入る。message だけだと
                    # 「入力内容を確認してください」しか出ず、何が悪いか分からなかった。
                    det = body.get("errors") or body.get("detail") or body.get("details")
                    if det:
                        msg = f"{msg} 詳細: {str(det)[:300]}"
                except Exception:
                    msg = resp.text[:200]
                raise KaizodeError(f"KAIZODE {resp.status_code}: {msg} ({method} {path})")
            if resp.status_code == 204:
                return {}
            return resp.json()
        raise KaizodeError(f"KAIZODE 429: リトライ上限に到達 ({method} {path})")

    # ------------------------------------------------------------------ #
    # データセット
    # ------------------------------------------------------------------ #
    def list_datasets(self) -> list[dict]:
        return self._request("GET", "/datasets").get("data", [])

    def get_dataset(self, dataset_id: str) -> dict:
        return self._request("GET", f"/datasets/{dataset_id}").get("data", {})

    def create_dataset(self, dataset_name: str, urls: list[dict]) -> dict:
        """urls: [{"url": ..., "since": "YYYY-MM-DD"|None, "review_target_name": 施設名}]"""
        return self._request(
            "POST", "/datasets",
            json={"dataset_name": dataset_name, "urls": urls},
        ).get("data", {})

    def rerun_dataset(self, dataset_id: str, urls: Optional[list[dict]] = None,
                      operation_id: Optional[str] = None) -> dict:
        """同じデータセットでレビューを取り直す（KAIZODE の「レビュー再取得」）。

        マニュアル（/manual/guides/collect-again/）より:
          - **差分取得**。取得済みのレビューは重複登録せず、新しいものを追加する
          - 解析完了（status 30）かつ URL が設定されたデータセットでのみ実行できる
          - Free プランでは1回につき1URL、直近1か月以内が対象

        _request は 429 のとき同じ POST を送り直す。送り直しで取り直しが
        二重に走らないよう、**operationId と Idempotency-Key に同じ UUID** を
        付ける（API リファレンスの指定どおり）。
        """
        import uuid  # noqa: PLC0415

        op = operation_id or str(uuid.uuid4())
        body: dict = {"operationId": op}
        if urls:
            body["urls"] = urls
        return self._request("POST", f"/datasets/{dataset_id}/rerun", json=body,
                             headers={"Idempotency-Key": op}).get("data", {})

    # ------------------------------------------------------------------ #
    # レビュー（ページネーション＋差分取得）
    # ------------------------------------------------------------------ #
    def count_reviews(
        self,
        dataset_id: str,
        published_since: Optional[str] = None,
    ) -> Optional[int]:
        """取得できる件数を**引く前に**調べる。分からなければ None。

        1ページ目を limit=1 で引いて pagination.total_items を読むだけ。
        データセット一覧（list_datasets）は件数を持っていないので、
        ここが唯一の手がかり。

        **この呼び出しでも1件は引かれる**ので、呼び出し側は帳簿に
        付けること（plan_sync がやっている）。全件を引いてから
        「上限に当たりました」と言うより、1件で済ませたほうがよい。
        """
        params = {"limit": 1, "page": 0}
        if published_since:
            params["published_since"] = published_since
        body = self._request("GET", f"/datasets/{dataset_id}/reviews",
                             params=params)
        total = (body.get("pagination") or {}).get("total_items")
        if total is None:
            return None
        try:
            return int(total)
        except (TypeError, ValueError):
            return None

    def iter_reviews(
        self,
        dataset_id: str,
        published_since: Optional[str] = None,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> Iterator[dict]:
        page = 0
        while True:
            params = {"limit": limit, "page": page}
            if published_since:
                params["published_since"] = published_since
            body = self._request("GET", f"/datasets/{dataset_id}/reviews", params=params)
            data = body.get("data", [])
            yield from data
            total = (body.get("pagination") or {}).get("total_items")
            page += 1
            if len(data) < limit:
                break
            if total is not None and page * limit >= total:
                break


# ---------------------------------------------------------------------- #
# KAIZODE Review → ParsedReview（DB取り込み形式）
# ---------------------------------------------------------------------- #
def to_parsed_review(r: dict) -> ParsedReview:
    title = (r.get("review_title") or "").strip()
    body = (r.get("review") or "").strip()
    text = f"{title}\n{body}".strip() if title else body

    rating = r.get("review_rating")
    if rating is not None:
        rating = float(rating)
        if rating.is_integer():
            rating = int(rating)

    published = (r.get("published_at") or "")[:19]

    # review_id が空で返ってくることがある。空のままにすると、同じ施設の
    # 2件目以降が UNIQUE(facility_id, review_id) に当たる（取り込み側で
    # 弾くようにしたので、いまは**黙って skip される**＝口コミが消える）。
    # CSV と同じ代用IDを振っておく。重なりは disambiguate_ids が分ける。
    rid = str(r.get("review_id") or "").strip()
    return ParsedReview(
        review_id=rid or fallback_id(text, published,
                                     (r.get("publisher_name") or "").strip()),
        rating=rating,
        text=text,
        review_date=published,
        reviewer_name=(r.get("publisher_name") or "").strip(),
        local_guide=False,
        likes=None,
        owner_response="",
        owner_response_date="",
        subscores=[],
    )


def facility_name_of(r: dict, fallback: str = "不明") -> str:
    return (r.get("review_target_name") or r.get("dataset_name") or fallback).strip()


def match_datasets(datasets: list[dict], query: str) -> list[dict]:
    """データセット名に query が部分一致するものを返す（発注前のプレビュー用）。

    KAIZODE には施設名検索APIが無く、データセットの中身（対象施設）はURL単位で
    しか分からないため、**データセット名**での緩いマッチに留まる（KAIZODE発注時に
    施設名をデータセット名として渡す運用を前提）。各要素に status_label を付与。
    """
    q = (query or "").strip().lower()
    if not q:
        return []
    out = []
    for ds in datasets:
        name = (ds.get("dataset_name") or "")
        if q in name.lower():
            item = dict(ds)
            item["status_label"] = STATUS_LABELS.get(ds.get("status"), str(ds.get("status")))
            out.append(item)
    return out


# ---------------------------------------------------------------------- #
# 同期の本体（CLI と 管理画面の両方から使う）
# ---------------------------------------------------------------------- #
@dataclass
class DatasetPlan:
    """1データセットぶんの見積り。"""
    dataset_id: str
    name: str
    status: int
    available: Optional[int]   # 取得できる件数。None は不明（APIが返さなかった）
    since: Optional[str]       # 差分の起点。None は全件
    ready: bool                # status が解析完了か


@dataclass
class SyncPlan:
    """同期する前の見積り。**引かずに**どうなるかを見せるためのもの。

    無限に取って一発で上限に当たる、という事故を避けるのが目的。
    """
    datasets: list = field(default_factory=list)
    limit: int = 0
    used: int = 0
    remaining: int = 0
    probe_cost: int = 0        # 件数を調べるのに実際に引いた件数

    @property
    def ready_datasets(self) -> list:
        return [d for d in self.datasets if d.ready]

    @property
    def available(self) -> int:
        """取得できそうな合計。不明なぶんは 0 として数える（下振れ側に倒す）。"""
        return sum(d.available or 0 for d in self.ready_datasets)

    @property
    def unknown(self) -> int:
        """件数が分からなかったデータセットの数。"""
        return sum(1 for d in self.ready_datasets if d.available is None)

    @property
    def will_fetch(self) -> int:
        """実際に引かれる見込み（残枠で頭打ち）。"""
        return min(self.available, self.remaining)

    @property
    def exceeds(self) -> bool:
        """残枠に収まらないか。"""
        return self.available > self.remaining

    @property
    def shortfall(self) -> int:
        return max(0, self.available - self.remaining)


def plan_sync(
    client: "KaizodeClient",
    conn,
    *,
    dataset_id: Optional[str] = None,
    full: bool = False,
    count_probe: bool = True,
) -> SyncPlan:
    """同期する前に「何件来るか」と「枠に収まるか」を出す。

    件数の確認そのものが1データセットにつき1件を引くので、その分は
    帳簿に付ける。全件引いてから上限に当たるより桁違いに安い。

    count_probe=False にすると通信せず、件数は不明のまま枠だけ返す。
    """
    month = current_month()
    limit_n = monthly_limit(conn)
    plan = SyncPlan(limit=limit_n, used=get_monthly_usage(conn, month),
                    remaining=monthly_remaining(conn, month, limit_n))

    datasets = client.list_datasets()
    if dataset_id:
        datasets = [d for d in datasets if d.get("dataset_id") == dataset_id]

    probed = 0
    for ds in datasets:
        dsid = ds.get("dataset_id")
        status = ds.get("status")
        ready = status == STATUS_DONE
        since = None if full else get_last_sync(conn, dsid)
        available = None
        if ready and count_probe:
            try:
                available = client.count_reviews(dsid, published_since=since)
                probed += 1
            except Exception:
                available = None      # 件数が読めなくても計画自体は返す
        plan.datasets.append(DatasetPlan(
            dataset_id=dsid, name=ds.get("dataset_name", ""), status=status,
            available=available, since=since, ready=ready))

    if probed:
        # 件数の確認で引いた1件×データセット数。黙って枠を減らさない。
        plan.probe_cost = probed
        add_monthly_usage(conn, probed, month)
        plan.used = get_monthly_usage(conn, month)
        plan.remaining = monthly_remaining(conn, month, limit_n)
    return plan


def sync_datasets(
    client: "KaizodeClient",
    conn,
    *,
    category: Optional[str] = None,
    ftype: str = "comparison",
    dataset_id: Optional[str] = None,
    full: bool = False,
    limit: int = DEFAULT_PAGE_LIMIT,
    log=print,
) -> dict:
    """解析完了(status=30)のデータセットからレビューを差分取得し、DBへ取り込む。

    月間取得上限（monthly_limit(conn)）を超えないよう、当月の残枠までで打ち切る。上限で
    途中停止したデータセットは last_sync を進めない（枠回復後に続きから取得）。

    Returns {"inserted","skipped_dup","datasets_synced","datasets_skipped",
             "fetched","limit_reached","monthly_used","monthly_limit"}.
    """
    from . import db as _db

    month = current_month()
    limit_n = monthly_limit(conn)          # 判定はDBの設定値で行う
    remaining = monthly_remaining(conn, month, limit_n)
    if remaining <= 0:
        used = get_monthly_usage(conn, month)
        log(f"⚠️ 今月のKAIZODE取得上限（{limit_n:,}件）に達しています。"
            f"翌月まで新規取得はできません（今月 {used:,} 件）。")
        return {"inserted": 0, "skipped_dup": 0, "datasets_synced": 0,
                "datasets_skipped": 0, "fetched": 0, "limit_reached": True,
                "monthly_used": used, "monthly_limit": limit_n}

    datasets = client.list_datasets()
    if dataset_id:
        datasets = [d for d in datasets if d.get("dataset_id") == dataset_id]
        if not datasets:
            raise KaizodeError(f"データセットが見つかりません: {dataset_id}")

    total_ins = total_skip = synced = skipped = 0
    fetched = 0
    limit_reached = False
    for ds in datasets:
        dsid = ds.get("dataset_id")
        name = ds.get("dataset_name", "")
        status = ds.get("status")
        if status != STATUS_DONE:
            log(f"⏭️ {name}: {STATUS_LABELS.get(status, status)} のためスキップ")
            skipped += 1
            continue

        budget = remaining - fetched
        if budget <= 0:
            log(f"⚠️ 今月の上限（{limit_n:,}件）に達したため、以降をスキップしました。")
            limit_reached = True
            break

        since = None if full else get_last_sync(conn, dsid)
        log(f"⬇️ {name}: {'全件' if since is None else f'差分（{since} 以降）'}を取得中…")
        # 残枠までしか取らない（islice でページ取得も途中で止まる＝枠を消費しすぎない）。
        # budget+1件目まで覗くことで「ちょうど残枠と同数だった（＝実際は全件取得できた）」
        # ケースを「打ち切られた」と誤判定しないようにする（境界値バグ対策）。
        _batch = list(itertools.islice(
            client.iter_reviews(dsid, published_since=since, limit=limit), budget + 1))
        truncated = len(_batch) > budget        # budget+1件目が実在＝本当に打ち切られた
        reviews = _batch[:budget]
        fetched += len(reviews)

        # **取得した直後に帳簿へ付ける。**
        # 以前は関数の最後で fetched をまとめて加算していたので、途中で
        # 例外（ネットワーク断・Turso の 502・取り込み失敗）が出ると、
        # すでにKAIZODEから引いた件数が帳簿に一切残らなかった。
        # 契約枠は「引いた時点」で消費されるので、帳簿もそこで進めないと
        # 実使用が上限を超える。DBに取り込めたかどうかとは別の話。
        if reviews:
            add_monthly_usage(conn, len(reviews), month)

        if not reviews:
            log("　　新着なし")
            set_last_sync(conn, dsid, name, since)
            synced += 1
            continue

        by_fac: dict[str, list] = {}
        for r in reviews:
            by_fac.setdefault(facility_name_of(r, fallback=name), []).append(r)

        for fac_name, revs in sorted(by_fac.items()):
            fid = _db.upsert_facility(conn, fac_name, ftype=ftype, category=category)
            parsed = [to_parsed_review(r) for r in revs]
            disambiguate_ids(parsed)     # 代用IDが重なったぶんを分ける
            ins, skip = _db.insert_reviews(conn, fid, parsed)
            total_ins += ins
            total_skip += skip
            log(f"　　{fac_name}: {len(revs)}件 (新規{ins}/重複{skip})")

        if truncated:
            # 上限で途中まで取得 → last_sync は進めない（次回同じ since から続きを取得）
            log("　　⚠️ 今月の上限に達したため途中で停止（続きは翌月/枠回復後に取得）")
            return {"inserted": total_ins, "skipped_dup": total_skip,
                    "datasets_synced": synced, "datasets_skipped": skipped,
                    "fetched": fetched, "limit_reached": True,
                    "monthly_used": get_monthly_usage(conn, month),
                    "monthly_limit": limit_n}

        last_pub = max((r.get("published_at") or "") for r in reviews)[:19] or since
        set_last_sync(conn, dsid, name, last_pub)
        synced += 1

    used = get_monthly_usage(conn, month)   # 加算は取得の直後に済ませている
    return {"inserted": total_ins, "skipped_dup": total_skip,
            "datasets_synced": synced, "datasets_skipped": skipped,
            "fetched": fetched, "limit_reached": limit_reached,
            "monthly_used": used, "monthly_limit": limit_n}


# ---------------------------------------------------------------------- #
# 同期状態（差分取得のための published_since 記録）— kaizode_sync テーブル
# ---------------------------------------------------------------------- #
def get_last_sync(conn, dataset_id: str) -> Optional[str]:
    row = conn.execute(
        "SELECT last_published_at FROM kaizode_sync WHERE dataset_id = ?",
        (dataset_id,),
    ).fetchone()
    return row[0] if row else None


def set_last_sync(conn, dataset_id: str, dataset_name: str, last_published_at: Optional[str]) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # DELETE → INSERT の2文にすると、Turso では間に失敗の窓が開く
    # （1文=1往復・トランザクション無し）。行が消えると次回は since=None に
    # なって**全件を再ダウンロード**し、新規0件のまま月枠だけを焼く。
    # 1文の冪等な UPSERT にすれば窓が消え、往復も2→1に減る。
    conn.execute(
        "INSERT OR REPLACE INTO kaizode_sync"
        "(dataset_id, dataset_name, last_published_at, synced_at) "
        "VALUES (?, ?, ?, ?)",
        (dataset_id, dataset_name, last_published_at, ts),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# 月間取得上限（kaizode_usage テーブル）
# --------------------------------------------------------------------------- #
def current_month(now: Optional[datetime] = None) -> str:
    """当月キー 'YYYY-MM'（UTC基準）。"""
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m")


def get_monthly_usage(conn, month: Optional[str] = None) -> int:
    """当月にKAIZODEから取得したレビュー件数。"""
    month = month or current_month()
    row = conn.execute(
        "SELECT downloaded FROM kaizode_usage WHERE month = ?", (month,)
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def add_monthly_usage(conn, n: int, month: Optional[str] = None) -> int:
    """当月の取得件数に n を加算し、加算後の合計を返す。"""
    if n <= 0:
        return get_monthly_usage(conn, month)
    month = month or current_month()
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO kaizode_usage(month, downloaded, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(month) DO UPDATE SET downloaded = downloaded + excluded.downloaded, "
        "updated_at = excluded.updated_at",
        (month, int(n), ts),
    )
    conn.commit()
    return get_monthly_usage(conn, month)


def set_monthly_usage(conn, n: int, month: Optional[str] = None) -> int:
    """当月の取得件数を n に**置き換える**（加算ではない）。

    帳簿はアプリ側で持っているので、KAIZODE 側の実績とはズレうる
    （取り込みの途中でプロセスが落ちた、契約枠を買い増した、など）。
    ズレたまま残枠 0 で止まり続けるのを人の手で直せるようにしておく。
    """
    month = month or current_month()
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT OR REPLACE INTO kaizode_usage(month, downloaded, updated_at) "
        "VALUES (?, ?, ?)",
        (month, max(0, int(n)), ts),
    )
    conn.commit()
    return get_monthly_usage(conn, month)


def reset_monthly_usage(conn, month: Optional[str] = None) -> int:
    """当月の取得件数を 0 に戻す（＝枠を開放する）。戻した後の値を返す。"""
    return set_monthly_usage(conn, 0, month)


def monthly_limit(conn) -> int:
    """当月の新規取得上限。DBの設定を優先し、無ければ既定値。

    毎回DBを引くのは、管理画面で変えた直後から効かせたいため
    （プロセスを再起動しないと反映されない、という事故を避ける）。
    """
    from . import db as _db  # noqa: PLC0415

    n = _db.get_setting_int(conn, SETTING_MONTHLY_LIMIT, DEFAULT_MONTHLY_LIMIT)
    return max(MONTHLY_LIMIT_MIN, min(MONTHLY_LIMIT_MAX, int(n)))


def set_monthly_limit(conn, n: int) -> int:
    """上限を保存して、保存後の値を返す。範囲外は丸める。"""
    from . import db as _db  # noqa: PLC0415

    n = max(MONTHLY_LIMIT_MIN, min(MONTHLY_LIMIT_MAX, int(n)))
    _db.set_setting(conn, SETTING_MONTHLY_LIMIT, n)
    return n


def monthly_remaining(conn, month: Optional[str] = None,
                      limit: Optional[int] = None) -> int:
    """当月の残枠（0未満にはならない）。limit 未指定なら設定値を使う。"""
    if limit is None:
        limit = monthly_limit(conn)
    return max(0, limit - get_monthly_usage(conn, month))


# ---------------------------------------------------------------------- #
# 発注前の「取れそうか」判定
# ---------------------------------------------------------------------- #
@dataclass
class Probe:
    """KAIZODE 側にこの施設の収集が既にあるか、あるなら何件か。

    **件数を聞くのに1件引かれる**（count_reviews）。呼び出し側は帳簿に
    付けること。ここでは通信だけを行い、帳簿は触らない（conn を持たせると
    テストから呼べなくなるため）。probe_cost に実際に引いた件数を入れる。
    """
    datasets: list = field(default_factory=list)   # 名前が一致した収集
    known_count: Optional[int] = None              # 取り込める確定件数
    counts: dict = field(default_factory=dict)     # dataset_id → 件数（不明は None）
    probe_cost: int = 0
    error: str = ""

    @property
    def has_existing(self) -> bool:
        return bool(self.datasets)

    @property
    def ready(self) -> list:
        return [d for d in self.datasets if d.get("status") == STATUS_DONE]

    @property
    def usable(self) -> list:
        """完了済みで、**中身がある**収集。件数不明は使える側に倒す。

        完了していても 0 件の収集はある（URL が施設を指していなかった等）。
        それを「既存の収集あり」として再利用すると、取り込むものが無いまま
        分析に進めず止まる（2026-11-26 に名古屋市美術館で実際に起きた）。
        """
        return [d for d in self.ready
                if self.counts.get(d.get("dataset_id")) != 0]

    @property
    def empty_ready(self) -> list:
        """完了済みだが 0 件の収集。再利用しない。"""
        return [d for d in self.ready
                if self.counts.get(d.get("dataset_id")) == 0]


def saved_count(ds: dict) -> Optional[int]:
    """データセット一覧に載っている「保存済みレビュー件数」の合計。

    一覧（GET /datasets）は URL ごとに review_count を返す（API リファレンス）。
    これで分かれば、口コミを1件ダウンロードして数える必要が無い（枠を使わない）。
    1つでも欠けていれば None（合計を名乗らない）。
    """
    urls = ds.get("urls")
    if not isinstance(urls, list) or not urls:
        return None
    vals = [u.get("review_count") for u in urls if isinstance(u, dict)]
    if not vals or any(not isinstance(v, int) for v in vals):
        return None
    return sum(vals)


def probe_facility(client: "KaizodeClient", query: str) -> Probe:
    """施設名から、KAIZODE 側の収集を探して件数まで確かめる。

    完了済みの収集が見つかったときだけ件数を聞く。走っている最中のものは
    まだ増えるので、確定値として扱わない。

    件数はまず一覧の review_count から取る（**無料**）。載っていないときだけ
    count_reviews で聞く（1件ダウンロードするので枠を1件使う）。
    """
    try:
        matches = match_datasets(client.list_datasets(), query)
    except KaizodeError as e:
        return Probe(error=str(e))
    pr = Probe(datasets=matches)
    done = pr.ready
    if not done:
        return pr
    for ds in done:
        did = ds.get("dataset_id") or ""
        n = saved_count(ds)
        if n is None:
            try:
                n = client.count_reviews(did)
            except KaizodeError as e:
                pr.error = str(e)
                return pr
            pr.probe_cost += 1      # count_reviews は limit=1 で1件引く
        pr.counts[did] = n
    # 中身のある収集だけで合計する。1つでも読めなければ合計は名乗らない
    # （概算に落とす）。中身のある収集が無ければ確定値も無い。
    vals = [pr.counts.get(d.get("dataset_id")) for d in pr.usable]
    if vals and all(v is not None for v in vals):
        pr.known_count = sum(vals)
    return pr
