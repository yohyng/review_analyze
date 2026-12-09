"""スライドごとの「このページが示していること」を Gemini に書かせる。

■ 課金の線
  スライドは描画のたびに走る。ここから LLM を呼ぶと歯止めが無いので、
  **生成は事前に1回だけ**行い、slide_summary テーブルに保存する。
  描画側（preview / slides）は保存済みを読むだけ。NMSI と同じ扱い。

■ 鍵の持ち方
  (施設, スライド, 事実のハッシュ, モデル)。
  ハッシュの材料は「そのスライドが示している数字そのもの」なので、
  数字が変われば自然に作り直される。文言だけ変えても作り直されない。

■ 何を渡すか
  スライドのHTMLではなく、**そのページが示している事実だけ**を渡す。
  HTMLを投げると体裁の話をされるし、トークンも無駄になる。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Optional

MODEL_FALLBACK = "gemini-1.5-flash"

# スライド名 → 人が読む見出し。プロンプトに文脈として渡す。
SLIDE_TITLES = {
    "slide2_market_position": "市場内ポジション（順位・強み弱みTOP3）",
    "slide2_market_detail": "市場内ポジション詳細（全観点のスコアとマッピング）",
    "slide3_competitor_compare": "選択競合との比較（指標別の折れ線とヒートマップ）",
    "slide3_competitor_detail": "選択競合との比較 詳細",
    "slide4_timeline": "時間軸分析（口コミ数と評価の推移・変化点）",
    "slide5_space_experience": "空間・体験分析（10観点のレーダー）",
    "slide5_space_detail": "空間・体験分析 詳細",
    "slide6_voices": "特徴的な口コミ",
    "slide7_discussion": "ディスカッションポイント",
    "slide8_vision": "戦略提案 ― 施設の未来像 A・B・C",
    "slide8_nmsi": "体験満足度 NMSI（7フェーズ）",
    "slide9_data_quality": "このデータについて（分母と信頼区間）",
}


@dataclass
class Summary:
    slide: str
    headline: str = ""
    body: str = ""
    bullets: list = field(default_factory=list)   # 箇条書き型のページ用
    categories: dict = field(default_factory=dict)  # {カテゴリ: 1文}
    overall: str = ""                            # 全体評価（1段落）
    peers: list = field(default_factory=list)    # 競合ごとの差分（7P）
    matrix: dict = field(default_factory=dict)   # コンテンツ／空間設計（10P）
    plans: list = field(default_factory=list)    # 未来像 A・B・C（8枚目）
    foundation: list = field(default_factory=list)  # 共通して必要な基盤整備
    data: dict = field(default_factory=dict)     # 形ごとの中身（data_json）
    from_cache: bool = False

    def __bool__(self) -> bool:
        return bool(self.headline or self.body or self.bullets
                    or self.categories or self.overall or self.peers
                    or self.matrix or self.plans or self.data)


# --------------------------------------------------------------------------- #
# そのスライドが示している「事実」を bundle から取り出す
# --------------------------------------------------------------------------- #
def facts_for(slide: str, b: dict) -> dict:
    """スライドが示している数字だけを抜く。HTMLは渡さない。"""
    def topics(n=5):
        names = b.get("topic_names") or []
        vals = b.get("topic_values") or []
        base = b.get("overall_topic") or {}
        rows = [{"観点": t, "スコア": round(v / 20, 2),
                 "基準": round(base.get(t, 50.0) / 20, 2)}
                for t, v in zip(names, vals)]
        rows.sort(key=lambda r: r["スコア"] - r["基準"], reverse=True)
        return {"上位": rows[:n], "下位": rows[-n:][::-1]}

    def evidence(top: int | None = None, *, excerpts: bool = True) -> dict:
        """口コミから測れる事実。無ければ空の辞書（キー自体を出さない）。

        **空の配列を渡さない。** 渡すと「話題が無かった」と読まれる。
        """
        ev = b.get("review_evidence")
        if not ev:
            return {}
        try:
            got = ev.as_facts()
        except Exception:
            return {}
        rows = got.get("話題") or []
        if top is not None:
            rows = rows[:top]
        if not excerpts:
            rows = [{k: v for k, v in r.items() if k != "抜粋"} for r in rows]
        if not rows:
            return {}
        return {**{k: v for k, v in got.items() if k != "話題"},
                "話題": rows}

    common = {
        "施設": b.get("target"),
        "口コミ件数": b.get("n_reviews"),
        "比較の基準": b.get("baseline_label"),
        "比較の範囲": b.get("scope_label"),
    }

    if slide == "slide2_market_position":
        # カテゴリ別要約と全体評価の両方がこのページ。数字だけを渡す。
        from . import categories as _cat  # noqa: PLC0415

        return {**common,
                "順位": b.get("rank"), "母数": b.get("total_fac"),
                "総合スコア5点": (round(b["overall_sentiment"] / 20, 2)
                             if b.get("overall_sentiment") is not None else None),
                "強み弱み": topics(3),
                "カテゴリ": _cat.facts_for_prompt(b.get("category_scores") or [])}
    if slide == "slide2_market_detail":
        return {**common,
                "順位": b.get("rank"), "母数": b.get("total_fac"),
                "強み弱み": topics(5)}
    if slide == "slide3_competitor_detail":
        # 1施設ずつ突き合わせるページ。**差は LLM に取らせず、ここで取る。**
        # 引き算を任せると桁を間違えた値が本文に出る（点数は本文に書かせない
        # 決まりだが、間違った差から選んだ指標はそのまま残ってしまう）。
        mine = {t: v for t, v in zip(b.get("topic_names") or [],
                                     b.get("topic_values") or [])}
        pts = b.get("peer_topic_scores") or {}
        rows = []
        for name in (b.get("peer_names") or []):
            vals = pts.get(name) or {}
            axes = [{"指標": t,
                     "対象": round(mine[t] / 20, 2),
                     "競合": round(vals[t] / 20, 2),
                     "差": round((mine[t] - vals[t]) / 20, 2)}
                    for t in mine if t in vals]
            # 差の大きい順。LLM が 2〜4 個選ぶときの手がかりにする。
            axes.sort(key=lambda a: abs(a["差"]), reverse=True)
            rows.append({"競合施設": name, "指標": axes})
        out = {**common, "比較": rows}
        # 言及率だけ渡す（抜粋は渡さない）。このページは指標の差が主役で、
        # 原文を渡すと競合ごとの差分ではなく自館の口コミの話になる。
        ev = evidence(10, excerpts=False)
        if ev:
            out["自館の口コミから測れること"] = ev
        return out
    if slide.startswith("slide3"):
        return {**common, "競合": b.get("peer_names"), "強み弱み": topics(5)}
    if slide == "slide4_timeline":
        # **件数も渡す。** ポジ／ネガのスコアだけ見せると、口コミ1件の月と
        # 50件の月が同じ重みで読まれ、「〜月に不満が増えた」と書かれてしまう。
        rows = [{"月": ym, "口コミ件数": n,
                 "ポジティブ": round(pos, 2), "ネガティブ": round(neg, 2),
                 "差分": round(diff, 2)}
                for (ym, n, pos, neg, diff, *_rest) in (b.get("monthly_series") or [])]
        cps = []
        for c in (b.get("change_points") or []):
            get = (c.get if isinstance(c, dict) else lambda k, d=None: getattr(c, k, d))
            cps.append({"月": get("ym"), "向き": get("direction"),
                        "変化pt": get("delta_pt"), "口コミ件数": get("n_reviews"),
                        "語": list(get("keywords") or [])[:6]})
        # 変化点の月に言及率が動いた話題。**これがあると要因に触れられる。**
        # 無いときは「話題の増減」キーを出さない（空の配列を渡すと
        # 「動きが無かった」と読まれる）。
        out = {**common, "分析期間": b.get("period_label"),
               "月次": rows, "変化点": cps}
        shifts = [v for v in (b.get("topic_shifts") or {}).values() if v]
        if shifts:
            out["話題の増減"] = shifts
        return out
    if slide == "slide5_space_detail":
        # 「コンテンツ」「空間設計」の軸を**カテゴリに分けて**渡す。並べ替えずに渡すと、
        # コンテンツ側の話が空間設計の欄に書かれる。
        from . import categories as _cat  # noqa: PLC0415

        mine = dict(zip(b.get("topic_names") or [], b.get("topic_values") or []))
        base = b.get("overall_topic") or {}
        axes = (b.get("space_axes") or [t for t in mine
                                        if _cat.category_of(t) in
                                        ("コンテンツ", "空間設計")])
        out: dict = {"コンテンツ": [], "空間設計": []}
        for t in axes:
            cat = _cat.category_of(t)
            if cat not in out or t not in mine:
                continue
            out[cat].append({"指標": t, "スコア": round(mine[t] / 20, 2),
                             "比較基準": round(base.get(t, 50.0) / 20, 2),
                             "差": round((mine[t] - base.get(t, 50.0)) / 20, 2)})
        res = {**common, "カテゴリ別の指標": out}
        ev = evidence(12)
        if ev:
            res["口コミから測れること"] = ev
        return res
    if slide.startswith("slide5"):
        return {**common, "空間10観点": topics(5)}
    if slide == "slide6_voices":
        # 4象限で選んだ口コミの原文。**見出し・要約・示唆だけを書かせる。**
        # 抜粋は原文から取らせ、コードで実在を確かめる（_verbatim）。
        cards = []
        for v in (b.get("voices") or [])[:4]:
            raw = (getattr(v, "raw", "") or "").strip()
            if raw:
                cards.append({"区分": getattr(v, "quadrant", ""),
                              "星": getattr(v, "rating", None),
                              "本文": raw[:600]})
        return {**common, "口コミ": cards}
    if slide == "slide7_discussion":
        st, wk = topics(3)["上位"], topics(3)["下位"]
        mention = {}
        ev = b.get("review_evidence")
        sal = b.get("topic_salience") or {}
        for r in wk:
            if r["観点"] in sal:
                mention[r["観点"]] = f'{sal[r["観点"]]:.1f}%'
        out = {**common,
               "強み": st, "弱み": wk,
               # 弱みの言及量。**少ないなら「語られていない」で、不満ではない。**
               "弱みの言及率（全文に占める割合）": mention,
               "弱み1位": wk[0]["観点"] if wk else "",
               "口コミから測れること": evidence(12)}
        return out
    if slide == "slide8_vision":
        # 3案はこのレポート全体を踏まえた企画仮説なので、1ページ分では足りない。
        # **強み・弱み・カテゴリ・競合・拾った課題をまとめて渡す。**
        from . import categories as _cat  # noqa: PLC0415

        issues = []
        for i in (b.get("issues") or [])[:3]:
            g = (i.get if isinstance(i, dict)
                 else lambda k, d=None: getattr(i, k, d))
            issues.append({"観点": g("topic"), "比較基準との差": g("gap5"),
                           "根拠": g("evidence") or "", "仮説": g("hypothesis") or ""})
        return {**common,
                "順位": b.get("rank"), "母数": b.get("total_fac"),
                "競合": b.get("peer_names"),
                "強み弱み": topics(5),
                "カテゴリ": _cat.facts_for_prompt(b.get("category_scores") or []),
                "拾った課題": issues,
                # 言及率・平均★・原文の抜粋。**ここが未来像の具体の出どころ。**
                # 以前は4象限の代表1件ずつしか渡しておらず、指標名の
                # 言い換えしか書けなかった。
                "口コミから測れること": evidence()}
    if slide == "slide8_nmsi":
        n = b.get("nmsi") or {}
        return {**common, "NMSI": n.get("nmsi"), "解釈": n.get("interpretation"),
                "フェーズ": [{"フェーズ": p.get("フェーズ"), "効果": p.get("E_i"),
                         "文数": p.get("文数")}
                        for p in (n.get("phases") or [])]}
    if slide == "slide9_data_quality":
        r = b.get("reliability") or {}
        return {**common,
                "全件": r.get("total"), "使えた": r.get("usable"),
                "日本語以外": r.get("foreign"),
                "星評価": r.get("rating_mean"),
                "星の95%区間": [r.get("rating_lo"), r.get("rating_hi")]}
    return common


def fact_hash(facts: dict) -> str:
    raw = json.dumps(facts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# 生成
# --------------------------------------------------------------------------- #
PROMPT = """あなたは施設の口コミ分析レポートの読み手を助ける編集者です。

以下は、レポート1ページが示している数字です。このページを初めて見る人が
「結局このページは何を言っているのか」を掴めるように、短くまとめてください。

ページ: {title}

数字:
{facts}

制約:
- 数字にない話をしないこと。推測を書かないこと。
- 「〜と思われる」「〜かもしれない」のような曖昧語を使わないこと。
- headline は20文字以内。体言止め。
- body は80文字以内。1文か2文。数字を1つ以上含めること。
- 出力は次のJSONだけ:
{{"headline": "...", "body": "..."}}"""


# ── スライド別のプロンプト ──────────────────────────────────────────── #
#    既定は上の PROMPT（見出し＋1〜2文）。形が違うページだけここで上書きする。
#    slide3 は利用部門が書いた指示をそのまま採用した（2026-11-15 のデッキ由来）。
#    箇条書き3点で、点数・順位を本文に出さず、因果を断定しない、という条件が
#    先に決まっていたので、こちらで言い換えずに原文を使う。
SLIDE3_PROMPT = """あなたは施設の競合比較を行うデータアナリストです。
比較表を俯瞰し、指定競合と並べたときに対象施設がどのような施設として見えるかを、
改善担当者向けに箇条書き3点でまとめてください。

ページ: {title}

数字:
{facts}

### 分析手順
1. **強み** 対象施設が競合を上回る指標から、施設の特徴をよく表すものを選び、
   利用者にとってどのような価値が際立っているかを述べる。
2. **改善余地** 対象施設が競合を下回る指標から、施設のどの側面に弱さがあるかを
   述べる。同じ領域でも評価が分かれる場合は、その違いを取り上げる。
   例として、多様性や更新性が高く、品質の評価が低い組み合わせがある。
3. **評価の特徴** 「体験満足度」「再訪意向」「推奨意向」などを照らし合わせ、
   評価の開きや共通する傾向を述べる。明確な開きがない場合は、表全体から
   読み取れる別の特徴を取り上げる。

### 記述ルール
- 指標は表の正式名称を使い、個別に「」で囲む。見立てには括弧を付けない。
- 各項目は短い見立てから始め、根拠となる指標を1〜3個示す。
- **点数や順位は本文に記載しない。**「競合すべてを上回る」などの表現は、
  比較可能な全施設で確認できた場合に使う。差が小さい場合は近い水準として扱う。
- 比較は同じ指標の施設間で行う。「全体平均」列は施設数に含めない。
- スコアが言及量を示す場合は、話題に上がる傾向として表現する。
- 指標の高低を結びつけて特徴を述べる際は、**因果関係を断定しない。
  表にない原因、口コミの内容、具体的な利用場面は補わない。**

### 出力形式
次のJSONだけを返す。各要素は「**短い見立て。**「指標名」「指標名」を使って、
競合との違いを1文で示す。」の形にする。
{{"bullets": ["...", "...", "..."]}}"""

# SLIDE 2 のページ要約。利用部門が書いた2つの指示を1本にまとめている
# （2026-11-15 のデッキ由来。4P「全体評価」と 4P右下「カテゴリ別評価」）。
# 同じページの同じ数字を見るので、呼び出しを1回にして両方返させる。
# **条件は原文のまま**。順位・点数を本文に書かない、言及の少なさを低評価と
# 決めつけない、一部の口コミを施設全体に広げない、という決めが先にあったため。
SLIDE2_PROMPT = """あなたは施設改善を支援するデータアナリストです。
対象施設の評価項目と比較対象施設のスコアを読み、2つの出力を返してください。

ページ: {title}

数字:
{facts}

══ 出力1: 全体評価 ══

### 分析の観点
1. 施設を特徴づける価値を見極める。比較対象との評価差を照らし合わせ、
   個別の強みを、利用者がこの施設を訪れる理由としてまとめる。
2. 施設の価値がどの場面で十分に届いていないかを捉える。評価の低い項目に
   ついて、どの側面に課題があるかを示す。体験満足度・再訪意向・推奨意向
   との関係は、全体像を説明するうえで重要な場合に取り上げる。
3. 施設改善の観点から、何が主要な課題かを結論づける。施設の魅力そのもの、
   魅力へのアクセス、館内での体験、運営品質など、どこに課題があるのかを
   示す。複数の弱点が同じ課題に結びつく場合は、一つにまとめる。
   明確な弱点が見られない場合は、評価を支えている要素を結論とする。

### 根拠の扱い
- **順位、点数、平均との差は判断材料として使い、本文には記載しない。**
- 要因と結果が同時に観測された場合は、それぞれの傾向として記述する。
- **一部の口コミや特定の利用場面に見られる課題は、施設全体に広げて
  表現しない。**

日本語で150〜180字程度、3文・1段落。
第1文で「どんな価値を持つ施設か」を言い切る。
第2文で、その価値を支える体験と、課題が現れる場面を具体的に示す。
第3文で、施設改善の観点から全体をどう評価するかをまとめる。

══ 出力2: カテゴリ別評価 ══

各カテゴリの順位を見た担当者が、その順位の中身を一読で理解できるように、
カテゴリごとに評価を1文で要約してください。

### 判断手順
1. カテゴリ内の全項目を見て、比較対象との差が目立つ項目と、
   カテゴリの順位だけでは見えにくい項目間のばらつきを確認する。
2. 要約に入れる論点を最大2つに絞る。全体に同じ傾向が見られる場合は
   代表的な特徴を1つ選ぶ。強い項目と弱い項目が混在する場合は、両方を示す。

### 記述ルール
- 順位・点数・平均との差は論点の選定に使う。**要約欄には数値を繰り返さない。**
- カテゴリ内の項目だけで評価する。
- スコアが言及量を表す場合、**言及が少ないことを低評価と判断せず**、
  確認できた範囲を示す。
- 「総合評価」は、体験満足度・比較優位性・再訪意向・推奨意向を扱う
  評価カテゴリとして要約する。
- 入力が不足し、評価傾向を読み取れない場合は「判断材料が限られる」と記載する。

各カテゴリの要約は日本語1文、40〜60字程度。

══ 返す形 ══
次のJSONだけを返す。
{{"overall": "...",
  "categories": {{"コンテンツ": "...", "空間設計": "...", "サービス": "...",
  "価格・決済": "...", "アクセス": "...", "ブランド": "...", "総合評価": "..."}}}}"""

# 7P「指定競合との比較」施設別の差分分析。利用部門が書いた指示をそのまま
# 採用した（2026-11-15 のデッキ由来）。競合を1施設ずつ取り上げる、点数を
# 本文に書かない、仮説は断定しない、という決めが先にあったので言い換えない。
#
# **原文は渡していない。** このページは指標の差が主役で、原文を渡すと
# 競合ごとの差分ではなく自館の口コミの話になる。言及率だけを渡している。
PEER_DIFF_PROMPT = """あなたは施設の競合比較を行うデータアナリストです。
対象施設と指定競合を1施設ずつ比較し、各競合について「評価差分」「読み解き」
「仮説」を出力してください。**指定された競合は、入力順にすべて取り上げて
ください。**

ページ: {title}

指標別スコアと差（5点満点。差は対象施設−競合）:
{facts}

### 分析手順
1. **評価差分** 同じ指標で2施設を比較し、この相手と並べたときに特徴が出る
   指標を2〜4個選ぶ。対象施設と競合、それぞれがどの指標で上回るかを示す。
   差が小さい項目は、近い水準として扱う。
2. **読み解き** 選んだ指標を組み合わせ、両施設がそれぞれどんな点で評価されて
   いるかを述べる。たとえば「展示の幅と新しさ」「空間の使いやすさと質感」の
   ように、指標名から利用者が感じる価値を具体化する。体験満足度・再訪意向・
   推奨意向に特徴的な開きがあれば取り上げる。
3. **仮説** 評価差分を手がかりに、対象施設では何が評価されやすく、何が競合
   ほど評価に表れにくいのかを、利用者の目線で1文にまとめる。

### 記述ルール
- 個別指標は表の正式名称を使い、指標ごとに「」で囲む。
- **点数や順位は論点を選ぶために使い、本文では評価の方向と意味を伝える。**
- 競合ごとに、その相手との違いを最もよく説明する組み合わせを選ぶ。
- 仮説は「〜が評価されている可能性がある」など、検証できる見立てとして書く。
  **指標の差を根拠に、原因や利用者の心理を断定しない。**
- スコアが言及量を示す場合は、話題に上がる傾向として扱う。
- 比較できる指標が不足している施設も取り上げ、判断できる範囲を示す。
- 口コミ原文は渡していない。**具体的な場面や原文の内容を補わない。**

### 出力形式
次のJSONだけを返す。competitors は入力順。見出しは20字以内、
各項目は1〜2文。ページ全体の総括や施策提案は付けない。
{{"competitors": [{{"name": "競合施設名",
  "headline": "この比較で最も特徴的な違い",
  "diff": "どちらの施設が、どの指標で上回るか",
  "reading": "指標の組み合わせから見える、両施設の評価の違い",
  "hypothesis": "対象施設で評価されやすい体験と、競合ほど評価に表れにくい点"}}]}}"""


# 9P下段「時間軸分析」の要約。利用部門が書いた指示をそのまま採用した
# （2026-11-15 のデッキ由来）。件数と割合を併記させる、1件の口コミを
# 傾向に広げない、スコアが動いた原因と断定しない、という決めが先にあった。
#
# **口コミ原文は渡していない。** 原文の指示には代表口コミを使う手順が
# あるが、ここは月次の数字と、monthly_topics が測った「話題の増減」
# （語・向き・言及率）だけで書かせる。
TIMELINE_PROMPT = """あなたは施設の口コミを分析するデータアナリストです。
月別の推移を読み、期間全体の傾向、評価が動いた月、その前後に何が起きて
いるかを、改善担当者向けに箇条書き3点でまとめてください。

ページ: {title}

月別のスコアと件数、変化点の月に言及率が動いた話題:
{facts}

### 「話題の増減」の読み方
これは、変化点の月の口コミと、その前後の月の口コミで、**その語を含む
口コミの割合**を比べた結果です。「増」はその月に多く語られた話題、
「減」はその月に語られなくなった話題を意味します。
**割合の差であって、原因ではありません。**

### 分析手順
1. **期間全体の傾向** どちらの評価が優勢な月が多いかを確認し、期間を通じて
   繰り返し現れる傾向を示す。
2. **最も重要な変化と、同じ月に動いた話題** プラス・マイナスが逆転した月、
   または差分が大きく動いた月を選ぶ。好評が減ったのか、不満が増えたのか、
   両方が動いたのかを確認する。**その月の「話題の増減」から、動きの大きい
   話題を1〜2件取り上げる。**
3. **直近の状態** 期間の終わりに近い数か月がどちらに向いているかを示す。

### 記述ルール
- 該当する月を明記する。取り上げた語は「」で囲む。
- **1件の口コミは「1件あった」と記述する。口コミ件数が月によって異なる
  場合は、件数をあわせて示す。** 件数の少ない月の動きを、施設全体の傾向に
  広げない。
- 差分がプラスのまま低下した場合は「プラス幅が縮んだ」と書く。
  ネガティブ側が上回った場合に「ネガティブに転じた」と書く。
- **スコアが動いた原因とは断定しない。** 「〜のため評価が下がった」ではなく
  「同じ月に『〜』への言及が増えている」と書く。
- 「話題の増減」に無い語を話題として挙げない。**口コミ原文は渡していない
  ので、具体的な展示名・場所・場面・発言の内容を補わない。**
- 言及率の数値（◯%）は本文に書かない。話題が増えた・減ったという向きまでを
  書く。**言及が減ったことを低評価と断定しない。**
- 「話題の増減」が渡されていない月については、確認できた評価の動きまでを
  記述する。

### 出力形式
次のJSONだけを返す。各要素は「**短い見立て。**該当する月と、確認できた
動きを1〜2文で示す。」の形にする。
{{"bullets": ["...", "...", "..."]}}"""


# 10P下段「空間体験分析」の要約。利用部門が書いた指示をそのまま採用した
# （2026-11-15 のデッキ由来）。コンテンツと空間設計を別々に、各3点。
#
# 原文の指示は「関連する口コミ原文（取得できる場合）」と条件付きだった。
# 2026-11-29 から review_evidence の言及率・平均★・抜粋を渡している。
SPACE_MATRIX_PROMPT = """あなたは施設の空間と体験を分析するデータアナリスト
です。施設別スコア表を読み、対象施設の「コンテンツ」と「空間設計」をそれぞれ
3点で評価してください。各カテゴリで「強み」「評価の特徴」「改善の着眼点」を
1点ずつ示します。

ページ: {title}

カテゴリ別の指標と比較基準との差、口コミから測れること:
{facts}

### 分析手順
1. **強み** コンテンツでは、何を見たり体験したりできることが魅力になって
   いるかを書く。空間設計では、外観・館内の印象、動線、設備、快適性などの
   うち、どの側面が体験を支えているかを書く。
2. **評価の特徴** カテゴリ内で、評価の差や組み合わせに注目する。たとえば
   「体験の多様性と更新性は評価されるが、品質は比較基準に届かない」
   「印象は好評だが、使い勝手で評価が分かれる」のように、指標を並べて
   初めて見える特徴を説明する。差が小さい場合は、比較対象と近い水準に
   ある項目を示す。
3. **改善の着眼点** 優先して確認する点を1つ示す。

### 記述ルール
- 本文で取り上げる指標は表の正式名称を使い、個別に「」で囲む。
- **点数や順位は論点の選定に使い、本文では比較の傾向とその意味を伝える。**
- スコアが口コミ言及率を示す場合は「話題に上がりやすい」「言及が少ない」と
  表現する。**言及が少ないことを低評価と判断しない。**
- 3点で同じ内容を繰り返さない。各項目は1〜2文に収める。
- **「口コミから測れること」に無い展示名・場所・場面を補わない。** 抜粋は
  原文そのままなので、そこに出た内容には触れてよい。抜粋1件の内容を
  施設全体の傾向として広げない。
- 言及率や平均★の数値は本文に書かない。
- 片方のカテゴリに指標が無い場合も欄を出し、判断できる範囲を示す。

### 出力形式
次のJSONだけを返す。ページ全体の総括は付けない。
{{"matrix": {{
  "コンテンツ": {{"強み": "...", "評価の特徴": "...", "改善の着眼点": "..."}},
  "空間設計": {{"強み": "...", "評価の特徴": "...", "改善の着眼点": "..."}}}}}}"""


# 8枚目「戦略提案 ― 施設の未来像 A・B・C」。2026-11-15 デッキ 13P の指示:
#   「変化の方向性を A,B,C 案として提示し、未来の新たな施設の在り方の
#     可能性を示す」
#
# **ここは企画仮説であって、データから自動で決まるものではない。** 空の枠を
# 出すと「まだ考えていない」のか「考えた結果が無い」のか分からなくなるので、
# 生成に失敗したら slides.slide8_vision は1枚も出さない（返り値が空文字）。
#
# 口コミは review_evidence が測った言及率・平均★と、話題ごとの抜粋1〜2件を
# 渡している。**抜粋は原文そのまま**なので具体に触れられるが、各話題につき
# 数件にすぎないので、渡した範囲を超えた場面を書かせない。
VISION_PROMPT = """あなたは施設の中期的な方向性を検討する企画担当者です。
対象施設の評価指標・カテゴリ別の傾向・拾った課題・口コミから測れることを読み、
施設の未来像を3案（A・B・C）として提示してください。

ページ: {title}

分析結果:
{facts}

### 3案の作り方
- 3案は**互いに違う方向**を向いていること。同じ打ち手を言い換えただけの案を
  並べない。評価されている価値をどう伸ばすか、届いていない価値をどう届けるか、
  関係が続かない点をどう変えるか、のように軸を変える。
- 各案は、**既に評価されている指標を出発点にする。** 何も支えのない構想を
  書かない。
- 「拾った課題」のうち少なくとも1つは、どこかの案で扱う。

### 各案の4項目
1. **方向性（name）** 施設の性格を言い表す短い名前。全角14〜22字程度。
   改行したい位置に \n を1つ入れてよい。
2. **口コミから見えた可能性（seen）** その案の根拠になっている評価の傾向と、
   実際に語られている話題を書く。**「口コミから測れること」の話題を1〜2件
   取り上げる。** 日本語60〜90字。
3. **施設をどう変えるか** 2つに分けて書く。
   - shift: 「『いまの姿』から\n『こうなる』へ」の1文（改行 \n を1つ入れる）
   - change: 具体的に何を変えるかを1文（40〜60字）
4. **運営側が議論すること（question）** 答えではなく、意思決定が必要な問いを
   1つ書く。「〜か。」で終える。日本語40〜70字。

### 共通して必要な基盤整備（foundation）
3案のどれを選んでも必要になる土台を2〜3件。title は8〜14字、
detail は中身を並べた12〜20字（例「動線・サイン・当日案内」）。

### 全体まとめ（overall）
確立している価値と、整えるべき点、3案につなぐ流れを日本語100〜130字、
2文で書く。

### 記述ルール
- **点数・順位・平均との差は案の選定に使い、本文には書かない。**
- 指標を本文で挙げるときは正式名称を「」で囲む。
- スコアが言及量を示す場合は「話題に上がりやすい」「言及が少ない」と書く。
  **言及が少ないことを低評価と断定しない。**
- **因果関係を断定しない。** 「〜のため」ではなく、同時に見られる傾向として
  書く。
- **「口コミから測れること」に無い話題・展示名・場所・場面を補わない。**
  抜粋は原文そのままだが、各話題につき1〜2件にすぎない。抜粋1件の内容を
  施設全体の傾向として広げず、「言及率」の高い話題を全体の傾向として扱う。
- 言及率や平均★の数値は本文に書かない。話題として語られているかどうか、
  という向きまでを書く。
- 社名・自治体名・他施設名を新たに持ち出さない。

### 出力形式
次のJSONだけを返す。案はちょうど3件。
icon は次から1つ選ぶ — planet, flask, family, route, bench, speech, shield
{{"overall": "...",
  "plans": [{{"name": "...", "seen": "...", "shift": "...", "change": "...",
             "question": "...", "icon": "..."}}],
  "foundation": [{{"title": "...", "detail": "...", "icon": "..."}}]}}"""


# アイコンは描画側の _ICONS にあるものだけ。知らない名前は捨てる。
ICONS = ("planet", "flask", "family", "route", "bench", "speech", "shield")


# 4P「時間軸分析」（20261127版）。冒頭1文＋変化点ごとの1行。
TIMELINE_POINTS_PROMPT = """あなたは施設の口コミを分析するデータアナリストです。
月別の推移と、変化点の月に言及率が動いた話題を読み、「この推移から言えること」を
冒頭の1文と、変化点ごとの1行にまとめてください。

ページ: {title}

月別のスコアと件数、変化点、話題の増減:
{facts}

### 出力
- headline: 期間全体の傾向を1文（50〜70字）。期間の月数と口コミ件数を含め、
  繰り返し語られている話題を2〜3語挙げる。
- points: **変化点ごとに1件**、時系列順。変化点が無ければ空の配列。
  - when: 「2026年4月」の形
  - label: 動きを8字以内で（例「評価の上昇」「プラス幅の縮小」「再低下・回復」）
  - text: 同じ月に動いた話題と確認された声を1〜2文（50〜80字）。

### 記述ルール
- **スコアが動いた原因とは断定しない。** 「同じ月に〜への言及が増えた」と書く。
- 「話題の増減」に無い語を話題として挙げない。口コミ原文は渡していないので、
  具体的な場面を補わない。
- 言及率を書くときは「前後の月の言及率→その月の言及率」の形で、渡した値を
  そのまま使う。**計算し直さない。**
- 件数が数件の話題を、その月全体の傾向として書かない。

次のJSONだけを返す。
{{"headline": "...", "points": [{{"when": "...", "label": "...", "text": "..."}}]}}"""


# 6P「特徴的な口コミ」（20261127版）。カード1枚＝見出し／要約／抜粋／示唆。
VOICE_CARDS_PROMPT = """あなたは施設の口コミを読み解く編集者です。
4つの区分で選ばれた口コミそれぞれについて、カードの文言を作ってください。

ページ: {title}

口コミ:
{facts}

### 各カード
- kind: 入力の「区分」をそのまま
- title: その口コミが示す論点を、体言止め20字以内で
- summary: 口コミの内容を、第三者の視点で1〜2文（40〜60字）
- excerpt: **本文から一字一句そのまま抜き出した**部分（30〜120字）。
  言い換え・省略・翻訳をしない。英語の口コミは英語のまま抜く。
- implication: 企画への示唆を1文（20〜35字）。「〜する。」で終える。

### 記述ルール
- 本文に無い内容を補わない。1件の口コミを施設全体の傾向として書かない。
- 投稿者を特定しうる情報（名前・日付の詳細など）を書かない。

入力と同じ順に4件。次のJSONだけを返す。
{{"cards": [{{"kind": "...", "title": "...", "summary": "...",
              "excerpt": "...", "implication": "..."}}]}}"""


# 7P「ディスカッションポイント」（20261127版）。強化3・改善3＋弱み1位の行。
DISCUSSION_PROMPT = """あなたは施設の改善を企画する担当者です。
強み・弱みと、口コミから測れる話題を読み、議論のたたき台を作ってください。

ページ: {title}

分析結果:
{facts}

### 作るもの
1. strengthen（強化すべきポイント｜既存の魅力を伸ばす）を3件
2. improve（改善すべきポイント｜体験のつまずきを解消する）を3件
3. band（弱み1位への対応）を1件。**「弱み1位」に挙げた指標について書く。**

各件の項目:
- title: 施策の方向を、改行位置に \n を1つ入れて2行・各12字以内
- seen: 口コミから見えたこと。1文（35〜55字）
- proposal: 提案する施策。1文（35〜55字）。小さく試せる形で書く。
- question: 議論したいこと。意思決定が要る問いを1つ。「〜か？」で終える。
- icon: 次から1つ — planet, flask, family, route, bench, speech, shield

### 記述ルール
- seen は「口コミから測れること」の話題と抜粋に基づける。**渡していない展示名・
  場所・場面を補わない。**
- **弱みの言及率が低い場合、それは不満ではなく「語られていない」ことを示す。**
  そのときは「〜を挙げる声が少なく、語られていない」と書き、不満があるとは書かない。
- 点数・順位は本文に書かない。因果を断定しない。
- strengthen と improve で同じ施策を繰り返さない。

次のJSONだけを返す。
{{"strengthen": [{{"title": "...", "seen": "...", "proposal": "...", "question": "...", "icon": "..."}}],
  "improve": [...],
  "band": {{"title": "...", "seen": "...", "proposal": "...", "question": "...", "icon": "shield"}}}}"""


PROMPTS = {
    "slide3_competitor_compare": SLIDE3_PROMPT,
    "slide2_market_position": SLIDE2_PROMPT,
    "slide3_competitor_detail": PEER_DIFF_PROMPT,
    "slide4_timeline": TIMELINE_POINTS_PROMPT,
    "slide6_voices": VOICE_CARDS_PROMPT,
    "slide7_discussion": DISCUSSION_PROMPT,
    "slide5_space_detail": SPACE_MATRIX_PROMPT,
    "slide8_vision": VISION_PROMPT,
}

# 返ってくる形。ページごとに違うので、判定を1か所にまとめる。
#   bullets    … ["...", ...]            （5P下段）
#   categories … {カテゴリ: 1文} ＋ 全体評価（4P）
#   peers      … [{name, headline, ...}] （7P。競合1施設につき1ブロック）
SHAPES = {
    "slide3_competitor_compare": "bullets",
    "slide2_market_position": "categories",
    "slide3_competitor_detail": "peers",
    "slide4_timeline": "timeline",
    "slide6_voices": "voices",
    "slide7_discussion": "discussion",
    "slide5_space_detail": "matrix",
    "slide8_vision": "plans",
}

# 既定の12枚構成で、**実際に生成文を表示するページ**。
#   build_all の既定をこれにする。SLIDE_TITLES 全部を回すと、画面に出ない
#   ページぶんまで課金される（slide2_market_detail / slide5_space_experience /
#   slide6_voices / slide8_nmsi / slide9_data_quality は生成文を読んでいない）。
#   並びは資料の順。**ここに足すときは、描画側に読む処理があるか確かめること。**
DECK_SLIDES = (
    "slide2_market_position",
    "slide3_competitor_compare",
    "slide3_competitor_detail",
    "slide4_timeline",
    "slide5_space_detail",
    "slide6_voices",
    "slide7_discussion",
    "slide8_vision",
)

# 後方互換。**この2つは SHAPES から導く**（別々に持つと必ずずれる）。
CATEGORY_SLIDES = tuple(k for k, v in SHAPES.items() if v == "categories")


def shape_of(slide: str) -> str:
    return SHAPES.get(slide, "default")


def prompt_for(slide: str) -> str:
    return PROMPTS.get(slide, PROMPT)


def is_bullet_slide(slide: str) -> bool:
    """箇条書き型で出すページか。描画側が形を切り替えるのに使う。"""
    return shape_of(slide) == "bullets"


def is_category_slide(slide: str) -> bool:
    """カテゴリ別要約（{カテゴリ: 1文}）で返るページか。"""
    return shape_of(slide) == "categories"


def is_peer_slide(slide: str) -> bool:
    """競合1施設ごとの差分（7P）で返るページか。"""
    return shape_of(slide) == "peers"


# 10P の行。順序は資料の並び。**勝手に増やさない。**
MATRIX_COLUMNS = ("コンテンツ", "空間設計")
MATRIX_ROWS = ("強み", "評価の特徴", "改善の着眼点")


def is_matrix_slide(slide: str) -> bool:
    """コンテンツ／空間設計の2列3行（10P）で返るページか。"""
    return shape_of(slide) == "matrix"


# 8枚目の1案ぶんの項目。資料の列順。**勝手に増やさない。**
PLAN_FIELDS = ("name", "seen", "shift", "change", "question", "icon")
N_PLANS = 3


def is_plans_slide(slide: str) -> bool:
    """未来像 A・B・C（8枚目）で返るページか。"""
    return shape_of(slide) == "plans"


def generate(slide: str, b: dict, api_key: str, *,
             model: Optional[str] = None) -> tuple[Summary, str]:
    """1枚ぶん生成する。戻りは (Summary, エラー文字列)。

    **課金される。** 描画から呼ばないこと。
    """
    from . import llm  # noqa: PLC0415

    facts = facts_for(slide, b)
    shape = shape_of(slide)
    bullet, cats = shape == "bullets", shape == "categories"
    prompt = prompt_for(slide).format(
        title=SLIDE_TITLES.get(slide, slide),
        facts=json.dumps(facts, ensure_ascii=False, indent=2, default=str),
    )
    # 7P は競合1施設につき3項目。施設数ぶん必要なので上限を分けている。
    #   日本語は1文字≒1トークン強。戦略提案（vision）は枠の指定が無く 900 で
    #   途中切れし「JSONの解析に失敗」になっていた（2026-12-07）。余裕を持たせる。
    #   それでも切れたら call_json が枠を倍にして1回やり直す。
    cap = {"default": 600, "peers": 3200, "plans": 3000, "vision": 3600,
           "voices": 2400, "discussion": 3200, "timeline": 1500,
           "categories": 1500, "matrix": 1500}.get(shape, 1500)
    data, err = llm.call_json(prompt, api_key, max_tokens=cap, temperature=0.2)
    # JSON だけを返させる設定にしてから、外側の {"competitors": [...]} を省いて
    # 配列だけを返すことがある（2026-12-09「選択競合との比較 詳細：想定外の応答」）。
    # 配列ならページの形に合わせて包み直す。
    if isinstance(data, list) and not err:
        data = {{"peers": "competitors", "bullets": "bullets", "plans": "plans",
                 "voices": "cards", "timeline": "points"}
                .get(shape, "items"): data}
    if err or not isinstance(data, dict):
        return Summary(slide=slide), (err or f"想定外の応答（{type(data).__name__}）")
    if cats:
        from . import categories as _cat  # noqa: PLC0415

        got = data.get("categories")
        if not isinstance(got, dict):
            got = {}
        # 知らないカテゴリ名は捨てる。資料の7カテゴリ以外を増やさない。
        clean = {k: str(v).strip() for k, v in got.items()
                 if k in _cat.ORDER and str(v).strip()}
        overall = str(data.get("overall") or "").strip()
        if not clean and not overall:
            return Summary(slide=slide), "全体評価もカテゴリ別要約も空でした"
        return Summary(slide=slide, categories=clean, overall=overall), ""
    if shape == "matrix":
        got = data.get("matrix")
        if not isinstance(got, dict):
            got = {}
        clean = {}
        for col in MATRIX_COLUMNS:
            cell = got.get(col)
            if not isinstance(cell, dict):
                continue
            # 知らない行は捨てる。資料の3行以外を増やさない。
            vals = {r: str(cell.get(r) or "").strip() for r in MATRIX_ROWS}
            if any(vals.values()):
                clean[col] = vals
        if not clean:
            return Summary(slide=slide), "コンテンツ／空間設計の要約が空でした"
        return Summary(slide=slide, matrix=clean), ""
    if shape == "timeline":
        return _parse_timeline(slide, data, b)
    if shape == "voices":
        return _parse_voices(slide, data, b)
    if shape == "discussion":
        return _parse_discussion(slide, data, b)
    if shape == "plans":
        plans = []
        for got in (data.get("plans") or []):
            if not isinstance(got, dict):
                continue
            row = {k: str(got.get(k) or "").strip() for k in PLAN_FIELDS}
            if row["icon"] not in ICONS:
                row["icon"] = ("planet", "flask", "family")[len(plans) % 3]
            # name が無い案は描画側で捨てられる。ここで落として数を合わせる。
            if row["name"]:
                plans.append(row)
        if not plans:
            return Summary(slide=slide), "3案が空でした"
        # **案を増やさない。** 資料は A・B・C の3列ぶんしか場所が無い。
        plans = plans[:N_PLANS]
        base = [{"title": str(x.get("title") or "").strip(),
                 "detail": str(x.get("detail") or "").strip(),
                 "icon": (str(x.get("icon") or "") if str(x.get("icon") or "") in ICONS
                          else ("route", "bench", "speech", "shield")[i % 4])}
                for i, x in enumerate(data.get("foundation") or [])
                if isinstance(x, dict) and str(x.get("title") or "").strip()]
        return Summary(slide=slide, plans=plans, foundation=base[:4],
                       overall=str(data.get("overall") or "").strip()), ""
    if shape == "peers":
        want = list(b.get("peer_names") or [])
        rows = []
        for got in (data.get("competitors") or []):
            if not isinstance(got, dict):
                continue
            name = str(got.get("name") or "").strip()
            row = {k: str(got.get(k) or "").strip()
                   for k in ("headline", "diff", "reading", "hypothesis")}
            if name and any(row.values()):
                rows.append({"name": name, **row})
        if not rows:
            return Summary(slide=slide), "競合ごとの差分が空でした"
        # **入力順に戻す。** 並びが変わると、左のマッピングと照合できない。
        # 名前を知らないものは落とす（勝手に施設を増やさせない）。
        order = {n: i for i, n in enumerate(want)}
        # 施設名を少し縮めて返すことがある（「…（江戸川区…）」を落とす等）。
        # 入力の名前の一部・全体と一致すれば同じ施設とみなす（増やさせはしない）。
        def _canon(nm):
            if nm in order:
                return nm
            hit = [w for w in want if nm and (nm in w or w in nm)]
            return hit[0] if len(hit) == 1 else nm
        for r in rows:
            r["name"] = _canon(r["name"])
        rows = [r for r in rows if r["name"] in order]
        rows.sort(key=lambda r: order[r["name"]])
        if not rows:
            return Summary(slide=slide), "知らない施設名しか返りませんでした"
        return Summary(slide=slide, peers=rows), ""
    if bullet:
        items = [str(x).strip() for x in (data.get("bullets") or []) if str(x).strip()]
        if not items:
            return Summary(slide=slide), "箇条書きが空でした"
        return Summary(slide=slide, bullets=items[:3]), ""
    head = str(data.get("headline") or "").strip()
    body = str(data.get("body") or "").strip()
    if not head and not body:
        return Summary(slide=slide), "見出しも本文も空でした"
    return Summary(slide=slide, headline=head, body=body), ""


# --------------------------------------------------------------------------- #
# 20261127版の形の受け取り。**知らないものは捨てる**（数・名前・アイコン）。
# --------------------------------------------------------------------------- #
def _s(x) -> str:
    return str(x or "").strip()


def _parse_timeline(slide: str, data: dict, b: dict):
    head = _s(data.get("headline"))
    n_cp = len(b.get("change_points") or [])
    pts = []
    for got in (data.get("points") or []):
        if isinstance(got, dict):
            row = {k: _s(got.get(k)) for k in ("when", "label", "text")}
            if row["when"] and row["text"]:
                pts.append(row)
    # 変化点より多い行は作らせない（グラフの ①②③ と対応しなくなる）
    pts = pts[:n_cp]
    if not head and not pts:
        return Summary(slide=slide), "時間軸の要約が空でした"
    return Summary(slide=slide, headline=head, data={"points": pts}), ""


def _norm_ws(t: str) -> str:
    return "".join((t or "").split())


def _verbatim(excerpt: str, raw: str) -> str:
    """抜粋が原文にそのまま含まれていれば〔前略〕〔後略〕を付けて返す。

    含まれていなければ**原文の先頭を切って**使う。言い換えた引用は出さない。
    """
    from . import review_evidence  # noqa: PLC0415

    ex, rw = _s(excerpt), (raw or "").strip()
    if ex and _norm_ws(ex) in _norm_ws(rw):
        head = not _norm_ws(rw).startswith(_norm_ws(ex))
        tail = not _norm_ws(rw).endswith(_norm_ws(ex))
        return (("〔前略〕" if head else "") + ex + ("〔後略〕" if tail else ""))
    cut = review_evidence.clip(rw, 120)
    return cut + ("〔後略〕" if len(cut) < len(rw) and not cut.endswith("…") else "")


def review_clip(t: str) -> str:
    from . import review_evidence  # noqa: PLC0415
    return review_evidence.clip(t, 120) if t else ""


def _parse_voices(slide: str, data: dict, b: dict):
    from . import reliability  # noqa: PLC0415

    voices = [v for v in (b.get("voices") or []) if (getattr(v, "raw", "") or "").strip()][:4]
    got = [x for x in (data.get("cards") or []) if isinstance(x, dict)]
    cards = []
    for i, v in enumerate(voices):
        g = got[i] if i < len(got) else {}
        raw = getattr(v, "raw", "") or ""
        lang = reliability.language_of(raw)
        cards.append({
            # 区分はこちらで決めたもの。LLM に書き換えさせない。
            "kind": getattr(v, "quadrant", ""),
            "title": _s(g.get("title")) or (getattr(v, "quote", "") or "")[:20],
            "summary": _s(g.get("summary")),
            "quote": _verbatim(g.get("excerpt"), raw),
            # 日本語以外の原文には保存済みの和訳を併記する（訳は AI によるもの）
            "quote_ja": (review_clip(getattr(v, "raw_ja", "") or "")
                         if lang != "ja" else ""),
            "quote_lang": {"ja": "日本語", "mixed": "日本語・英語",
                           "foreign": "日本語以外"}.get(lang, ""),
            "implication": _s(g.get("implication")),
        })
    if not any(c["summary"] for c in cards):
        return Summary(slide=slide), "口コミカードの文言が空でした"
    return Summary(slide=slide, data={"cards": cards}), ""


def _parse_discussion(slide: str, data: dict, b: dict):
    def card(x, i, default_icon):
        if not isinstance(x, dict):
            return None
        row = {k: _s(x.get(k)) for k in ("title", "seen", "proposal", "question")}
        if not row["title"]:
            return None
        ic = _s(x.get("icon"))
        row["icon"] = ic if ic in ICONS else default_icon[i % len(default_icon)]
        return row

    st = [c for c in (card(x, i, ("planet", "flask", "family"))
                      for i, x in enumerate(data.get("strengthen") or [])) if c][:3]
    im = [c for c in (card(x, i, ("route", "bench", "speech"))
                      for i, x in enumerate(data.get("improve") or [])) if c][:3]
    if not st and not im:
        return Summary(slide=slide), "ディスカッションのカードが空でした"
    band = card(data.get("band"), 0, ("shield",))
    weak = (facts_for("slide7_discussion", b).get("弱み1位") or "")
    if band and weak:
        # 見出しの前置きはこちらで付ける（どの弱みへの対応かを取り違えさせない）
        band["tag"] = f"弱み1位「{weak}」への対応"
    out = {"strengthen": st, "improve": im}
    if band:
        out["band"] = band
    return Summary(slide=slide, data=out), ""


# --------------------------------------------------------------------------- #
# 保存と読み出し
# --------------------------------------------------------------------------- #
def _facility_id(conn, name: str):
    row = conn.execute("SELECT id FROM facility WHERE name = ?", (name,)).fetchone()
    if row is None:
        return None
    return row["id"] if not isinstance(row, tuple) else row[0]


def model_name() -> str:
    from . import llm  # noqa: PLC0415

    f = getattr(llm, "current_model", None)
    return f() if f else getattr(llm, "GEMINI_MODEL", MODEL_FALLBACK)


def get(conn, facility: str, slide: str, b: dict) -> Optional[Summary]:
    """保存済みを読む。**通信しない**。無ければ None。"""
    fid = _facility_id(conn, facility)
    if fid is None:
        return None
    row = conn.execute(
        "SELECT headline, body, bullets_json, categories_json, overall_text, "
        "peers_json, matrix_json, plans_json, foundation_json, data_json "
        "FROM slide_summary "
        "WHERE facility_id = ? AND slide = ? AND fact_hash = ? AND model = ?",
        (fid, slide, fact_hash(facts_for(slide, b)), model_name()),
    ).fetchone()
    if row is None:
        return None
    g = (lambda k, i: row[k] if not isinstance(row, tuple) else row[i])
    try:
        bullets = json.loads(g("bullets_json", 2) or "[]")
    except Exception:
        bullets = []
    try:
        cats = json.loads(g("categories_json", 3) or "{}")
    except Exception:
        cats = {}
    try:
        peers = json.loads(g("peers_json", 5) or "[]")
    except Exception:
        peers = []
    try:
        matrix = json.loads(g("matrix_json", 6) or "{}")
    except Exception:
        matrix = {}
    try:
        plans = json.loads(g("plans_json", 7) or "[]")
    except Exception:
        plans = []
    try:
        base = json.loads(g("foundation_json", 8) or "[]")
    except Exception:
        base = []
    try:
        data = json.loads(g("data_json", 9) or "{}")
    except Exception:
        data = {}
    return Summary(slide=slide, headline=g("headline", 0), body=g("body", 1),
                   data=data if isinstance(data, dict) else {},
                   bullets=bullets if isinstance(bullets, list) else [],
                   categories=cats if isinstance(cats, dict) else {},
                   overall=g("overall_text", 4) or "",
                   peers=peers if isinstance(peers, list) else [],
                   matrix=matrix if isinstance(matrix, dict) else {},
                   plans=plans if isinstance(plans, list) else [],
                   foundation=base if isinstance(base, list) else [],
                   from_cache=True)


def save(conn, facility: str, slide: str, b: dict, s: Summary) -> None:
    fid = _facility_id(conn, facility)
    if fid is None:
        return
    conn.execute(
        "INSERT OR REPLACE INTO slide_summary"
        "(facility_id, slide, fact_hash, model, headline, body, bullets_json,"
        " categories_json, overall_text, peers_json, matrix_json,"
        " plans_json, foundation_json, data_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (fid, slide, fact_hash(facts_for(slide, b)), model_name(),
         s.headline, s.body, json.dumps(s.bullets, ensure_ascii=False),
         json.dumps(s.categories, ensure_ascii=False), s.overall,
         json.dumps(s.peers, ensure_ascii=False),
         json.dumps(s.matrix, ensure_ascii=False),
         json.dumps(s.plans, ensure_ascii=False),
         json.dumps(s.foundation, ensure_ascii=False),
         json.dumps(s.data, ensure_ascii=False)),
    )
    conn.commit()


def build_all(conn, facility: str, b: dict, api_key: str, *,
              slides: Optional[list] = None, force: bool = False,
              progress_cb=None) -> dict:
    """レポート全枚ぶん作る。保存済みは飛ばす（課金しない）。

    戻り: {"created": n, "cached": n, "failed": [(slide, 理由)]}
    """
    names = slides if slides is not None else list(DECK_SLIDES)
    created = cached = skipped = 0
    failed: list = []
    for i, slide in enumerate(names, 1):
        if progress_cb:
            progress_cb(i, len(names), slide)
        if not has_input(slide, b):
            skipped += 1          # 書く材料が無い。呼ばない（課金しない）
            continue
        if not force and get(conn, facility, slide, b):
            cached += 1
            continue
        s, err = generate(slide, b, api_key)
        if err or not s:
            failed.append((slide, err or "空の応答"))
            continue
        save(conn, facility, slide, b, s)
        created += 1
    return {"created": created, "cached": cached, "failed": failed,
            "skipped": skipped}


def has_input(slide: str, b: dict) -> bool:
    """そのページの文章を書く材料があるか。無ければ LLM を呼ばない。"""
    if slide == "slide6_voices":
        return any((getattr(v, "raw", "") or "").strip()
                   for v in (b.get("voices") or []))
    if slide == "slide3_competitor_detail":
        return bool(b.get("peer_names"))
    return True
