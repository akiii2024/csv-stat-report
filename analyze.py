#!/usr/bin/env python3
"""CSVを入れると「前処理チェック → 群間比較 → 図 → Markdownレポート」を出力するCLI。

使い方:
    python analyze.py sample/sales_by_store.csv --group group --value sales --out out/

出力 (--out の中):
    report.md        人が読むレポート（記述統計・検定・図への参照）
    summary.csv      群ごとの記述統計と外れ値件数
    tests.json       検定結果の機械可読版
    fig_dist.png     群ごとのヒストグラム
    fig_box.png      箱ひげ図＋個別点
    fig_mean_ci.png  平均と95%信頼区間

方針:
- 外れ値は IQR ルールで "数えるだけ"。自動で削除しない（数え方を後から変えない）。
- 欠損は群・値のどちらかが欠けた行を除外し、除外件数を必ずレポートに書く。
- 検定は「対応なしの2群 or 多群」。対応あり（同一被験者の反復）は未対応。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy import stats

ALPHA = 0.05
FONT_FILES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",  # Ubuntu/Debian
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",  # macOS
    "C:/Windows/Fonts/YuGothM.ttc",  # Windows
    "C:/Windows/Fonts/meiryo.ttc",
]
FONT_FAMILIES = ["Noto Sans CJK JP", "Hiragino Sans", "Yu Gothic", "Meiryo", "DejaVu Sans"]


def setup_fonts() -> None:
    """日本語が豆腐にならないよう、実在する日本語フォントを探して設定する。"""
    for p in FONT_FILES:
        if Path(p).exists():
            try:
                matplotlib.font_manager.fontManager.addfont(p)
                name = matplotlib.font_manager.FontProperties(fname=p).get_name()
                plt.rcParams["font.family"] = [name, "DejaVu Sans"]
                return
            except Exception:
                pass
    plt.rcParams["font.family"] = FONT_FAMILIES


setup_fonts()
plt.rcParams["axes.unicode_minus"] = False


def load_table(path: Path) -> pd.DataFrame:
    """CSV/TSV/Excel を読む。文字化け対策で utf-8-sig → utf-8 → cp932 の順に試す。"""
    if path.suffix.lower() in {".xlsx", ".xls"}:
        return pd.read_excel(path)
    last_err: Exception | None = None
    for enc in ("utf-8-sig", "utf-8", "cp932"):
        try:
            return pd.read_csv(path, encoding=enc)
        except UnicodeDecodeError as e:  # 次のエンコーディングへ
            last_err = e
    raise ValueError(f"文字コードを判定できませんでした: {path.name} ({last_err})")


def clean(df: pd.DataFrame, group_col: str, value_col: str):
    """検証と前処理。戻り値: (cleaned_df, qc_dict)"""
    if group_col not in df.columns:
        raise ValueError(f"群の列がありません: {group_col!r} / 列一覧: {list(df.columns)}")
    if value_col not in df.columns:
        raise ValueError(f"値の列がありません: {value_col!r} / 列一覧: {list(df.columns)}")

    n_rows = len(df)
    work = df[[group_col, value_col]].copy()
    work[value_col] = pd.to_numeric(work[value_col], errors="coerce")
    work[group_col] = work[group_col].map(lambda v: v.strip() if isinstance(v, str) else v)
    empty_group = work[group_col].isna() | (work[group_col].astype(str).str.strip() == "")

    n_bad_value = int(work[value_col].isna().sum())
    n_bad_group = int((empty_group & ~work[value_col].isna()).sum())
    work = work[~empty_group].dropna(subset=[value_col])
    qc = {
        "n_rows_input": n_rows,
        "n_rows_used": len(work),
        "n_rows_excluded": n_rows - len(work),
        "n_excluded_missing_or_non_numeric_value": n_bad_value,
        "n_excluded_empty_group": n_bad_group,
    }
    return work, qc


def iqr_outliers(x: np.ndarray) -> np.ndarray:
    q1, q3 = np.percentile(x, [25, 75])
    iqr = q3 - q1
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    return (x < lo) | (x > hi)


def describe(work: pd.DataFrame, group_col: str, value_col: str) -> pd.DataFrame:
    rows = []
    for g, sub in work.groupby(group_col, sort=True):
        x = sub[value_col].to_numpy(dtype=float)
        rows.append({
            "group": g,
            "n": len(x),
            "mean": float(np.mean(x)),
            "sd": float(np.std(x, ddof=1)) if len(x) > 1 else float("nan"),
            "median": float(np.median(x)),
            "q1": float(np.percentile(x, 25)),
            "q3": float(np.percentile(x, 75)),
            "min": float(np.min(x)),
            "max": float(np.max(x)),
            "outliers_iqr": int(iqr_outliers(x).sum()),
        })
    return pd.DataFrame(rows)


def cohen_d(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = len(a), len(b)
    sp2 = ((na - 1) * np.var(a, ddof=1) + (nb - 1) * np.var(b, ddof=1)) / (na + nb - 2)
    if sp2 <= 0:
        return float("nan")
    return float((np.mean(a) - np.mean(b)) / np.sqrt(sp2))


def holm(pvals: list[float]) -> list[float]:
    """Holm 法。入力順のまま補正済み p を返す。"""
    m = len(pvals)
    order = np.argsort(pvals)
    adj = np.empty(m)
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, (m - rank) * pvals[idx])
        adj[idx] = min(1.0, running)
    return adj.tolist()


def run_tests(work: pd.DataFrame, group_col: str, value_col: str, alpha: float) -> dict:
    groups = {g: sub[value_col].to_numpy(dtype=float) for g, sub in work.groupby(group_col, sort=True)}
    names = list(groups)
    out: dict = {"alpha": alpha, "design": "independent", "groups": names, "k": len(names)}
    if len(names) < 2:
        out["note"] = "群が1つしかないため検定は行っていません"
        return out
    if any(len(v) < 2 for v in groups.values()):
        out["note"] = "各群2件以上必要です"
        return out

    # 正規性の参考値（Shapiro-Wilk）。検定の自動選択には使わない。
    shapiro = {}
    for g, v in groups.items():
        if 3 <= len(v) <= 5000:
            w, p = stats.shapiro(v)
            shapiro[g] = {"W": float(w), "p": float(p)}
    out["shapiro"] = shapiro

    if len(names) == 2:
        a, b = groups[names[0]], groups[names[1]]
        t_res = stats.ttest_ind(a, b, equal_var=False)
        mw_res = stats.mannwhitneyu(a, b, alternative="two-sided")
        out["primary"] = {
            "name": "Welchのt検定（対応なし）",
            "statistic": float(t_res.statistic),
            "df": float(t_res.df),
            "p": float(t_res.pvalue),
            "significant": bool(t_res.pvalue < alpha),
        }
        out["sensitivity"] = {
            "name": "Mann-Whitney U検定（感度分析）",
            "statistic": float(mw_res.statistic),
            "p": float(mw_res.pvalue),
            "significant": bool(mw_res.pvalue < alpha),
        }
        out["effect_size"] = {"name": "Cohen's d", "value": cohen_d(a, b)}
    else:
        arrays = [groups[g] for g in names]
        f_res = stats.f_oneway(*arrays)
        k_res = stats.kruskal(*arrays)
        all_v = np.concatenate(arrays)
        grand = all_v.mean()
        ss_between = sum(len(a) * (a.mean() - grand) ** 2 for a in arrays)
        ss_total = float(np.sum((all_v - grand) ** 2))
        out["primary"] = {
            "name": "一元配置分散分析（対応なし）",
            "statistic": float(f_res.statistic),
            "p": float(f_res.pvalue),
            "significant": bool(f_res.pvalue < alpha),
        }
        out["sensitivity"] = {
            "name": "Kruskal-Wallis検定（感度分析）",
            "statistic": float(k_res.statistic),
            "p": float(k_res.pvalue),
            "significant": bool(k_res.pvalue < alpha),
        }
        out["effect_size"] = {"name": "η²", "value": float(ss_between / ss_total) if ss_total > 0 else float("nan")}
        # 事前に決めた 2 群間の総当たり（Welch）＋Holm 補正
        pair_rows, raw_ps = [], []
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                r = stats.ttest_ind(groups[names[i]], groups[names[j]], equal_var=False)
                raw_ps.append(float(r.pvalue))
                pair_rows.append({
                    "a": names[i], "b": names[j],
                    "statistic": float(r.statistic), "p_raw": float(r.pvalue),
                    "d": cohen_d(groups[names[i]], groups[names[j]]),
                })
        for row, p_adj in zip(pair_rows, holm(raw_ps)):
            row["p_holm"] = p_adj
            row["significant"] = bool(p_adj < alpha)
        out["pairwise"] = pair_rows
    return out


def ci95(x: np.ndarray) -> float:
    """平均の95%信頼区間の半幅（t分布）。"""
    n = len(x)
    if n < 2:
        return float("nan")
    return float(stats.t.ppf(0.975, n - 1) * np.std(x, ddof=1) / np.sqrt(n))


def make_figs(work: pd.DataFrame, group_col: str, value_col: str, out_dir: Path, label: str) -> list[str]:
    d = out_dir
    groups = {g: sub[value_col].to_numpy(dtype=float) for g, sub in work.groupby(group_col, sort=True)}
    names = list(groups)
    colors = plt.cm.tab10(np.linspace(0, 0.8, max(len(names), 2)))

    # 1) ヒストグラム
    fig, axes = plt.subplots(1, len(names), figsize=(4.2 * len(names), 3.4), sharey=True, squeeze=False)
    for ax, g, c in zip(axes[0], names, colors):
        ax.hist(groups[g], bins="auto", color=c, alpha=0.85, edgecolor="white")
        ax.set_title(f"{g} (n={len(groups[g])})")
        ax.set_xlabel(label)
    axes[0][0].set_ylabel("件数")
    fig.suptitle("群ごとの分布")
    fig.tight_layout()
    p1 = d / "fig_dist.png"
    fig.savefig(p1, dpi=150)
    plt.close(fig)

    # 2) 箱ひげ図＋個別点
    fig, ax = plt.subplots(figsize=(max(4.5, 1.4 * len(names) + 2), 4.2))
    ax.boxplot([groups[g] for g in names], tick_labels=names, widths=0.5, showmeans=True,
               meanprops={"marker": "D", "markerfacecolor": "white", "markeredgecolor": "black"})
    rng = np.random.default_rng(0)
    for i, g in enumerate(names, start=1):
        x = groups[g]
        ax.scatter(i + rng.uniform(-0.12, 0.12, len(x)), x, s=14, alpha=0.65, color=colors[i - 1], zorder=3)
    ax.set_ylabel(label)
    ax.set_title("箱ひげ図（白い菱形は平均、点は個別値）")
    fig.tight_layout()
    p2 = d / "fig_box.png"
    fig.savefig(p2, dpi=150)
    plt.close(fig)

    # 3) 平均と95%CI
    means = [groups[g].mean() for g in names]
    errs = [ci95(groups[g]) for g in names]
    fig, ax = plt.subplots(figsize=(max(4.5, 1.4 * len(names) + 2), 4.2))
    ax.bar(names, means, yerr=errs, capsize=6, color=colors[:len(names)], alpha=0.85)
    ax.set_ylabel(label)
    ax.set_title("平均と95%信頼区間")
    for i, (m, e) in enumerate(zip(means, errs)):
        ax.text(i, m + (e if np.isfinite(e) else 0), f"{m:.2f}", ha="center", va="bottom", fontsize=9)
    fig.tight_layout()
    p3 = d / "fig_mean_ci.png"
    fig.savefig(p3, dpi=150)
    plt.close(fig)
    return [p1.name, p2.name, p3.name]


def fmt_p(p: float) -> str:
    if p < 0.001:
        return f"{p:.3g}"
    return f"{p:.3f}"


def write_report(path: Path, src_name: str, group_col: str, value_col: str, qc: dict,
                 desc: pd.DataFrame, tests: dict, fig_names: list[str]) -> None:
    L: list[str] = []
    L.append(f"# データ分析レポート: {src_name}")
    L.append("")
    L.append(f"- 群の列: `{group_col}` / 値の列: `{value_col}`")
    L.append(f"- 入力行数: {qc['n_rows_input']} 行 → 解析に使った行: {qc['n_rows_used']} 行"
             f"（除外 {qc['n_rows_excluded']} 行: 値が欠損/数値でない {qc['n_excluded_missing_or_non_numeric_value']} 行、"
             f"群が空 {qc['n_excluded_empty_group']} 行）")
    L.append("- 欠損は行ごと除外（補完はしていません）")
    L.append("")
    L.append("## 1. 前処理チェック")
    L.append("")
    L.append("- 外れ値は IQR ルール（Q1−1.5×IQR 未満 / Q3+1.5×IQR 超）で **数えただけ**。削除していません。")
    if desc["outliers_iqr"].sum() == 0:
        L.append("- IQR基準の外れ値: 0件")
    else:
        L.append("- IQR基準の外れ値: " + "、".join(f"{r.group} {r.outliers_iqr}件" for r in desc.itertuples()) )
    L.append("")
    L.append("## 2. 記述統計")
    L.append("")
    L.append("| 群 | n | 平均 | 標準偏差 | 中央値 | Q1 | Q3 | 最小 | 最大 |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for r in desc.itertuples():
        L.append(f"| {r.group} | {r.n} | {r.mean:.2f} | {r.sd:.2f} | {r.median:.2f} | {r.q1:.2f} | {r.q3:.2f} | {r.min:.2f} | {r.max:.2f} |")
    L.append("")
    L.append("## 3. 群間比較")
    L.append("")
    if "primary" in tests:
        pr = tests["primary"]
        extra = f"（df={pr['df']:.1f}）" if "df" in pr else ""
        sig = "有意" if pr["significant"] else "有意でない"
        L.append(f"- **主検定: {pr['name']}** — 統計量 {pr['statistic']:.3f}{extra}, "
                 f"p = {fmt_p(pr['p'])}, α={tests['alpha']} で**{sig}**")
        se = tests["sensitivity"]
        L.append(f"- 感度分析: {se['name']} — p = {fmt_p(se['p'])}（{'有意' if se['significant'] else '有意でない'}）")
        es = tests["effect_size"]
        L.append(f"- 効果量: {es['name']} = {es['value']:.3f}")
        if tests.get("shapiro"):
            sh = "、".join(f"{g} p={fmt_p(v['p'])}" for g, v in tests["shapiro"].items())
            L.append(f"- 正規性の参考（Shapiro-Wilk）: {sh}")
            L.append("  - ※正規性の検定は標本が小さいと検出力が低いので、検定の選択には使っていません。")
    else:
        L.append(f"- {tests.get('note', '検定なし')}")
    if "pairwise" in tests:
        L.append("")
        L.append("### 群の組ごとの比較（Welchのt検定・Holm補正）")
        L.append("")
        L.append("| 組 | 統計量 | 生のp | Holm補正後p | Cohen's d |")
        L.append("|---|---|---|---|---|")
        for r in tests["pairwise"]:
            L.append(f"| {r['a']} vs {r['b']} | {r['statistic']:.3f} | {fmt_p(r['p_raw'])} | {fmt_p(r['p_holm'])} | {r['d']:.3f} |")
    L.append("")
    L.append("## 4. 図")
    L.append("")
    titles = ["群ごとの分布", "箱ひげ図", "平均と95%信頼区間"]
    for fn, t in zip(fig_names, titles):
        L.append(f"### {t}")
        L.append(f"![{t}]({fn})")
        L.append("")
    L.append("## 5. このレポートがやっていないこと")
    L.append("")
    L.append("- 因果の解釈（群の違いが結果の原因だとは言えません）")
    L.append("- 対応のあるデザイン（同じ対象の反復測定・被験者内比較）の解析。この版は独立した群だけです")
    L.append("- 欠損値の補完、外れ値の自動削除")
    L.append("- 事前登録のない探索的な多数の検定の補正（多群比較の事後ペアのみHolm補正）")
    L.append("")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CSVの群間比較レポートを生成する")
    ap.add_argument("input", type=Path, help="入力ファイル (.csv / .tsv / .xlsx)")
    ap.add_argument("--group", required=True, help="群を表す列名")
    ap.add_argument("--value", required=True, help="数値の列名")
    ap.add_argument("--out", type=Path, default=Path("out"), help="出力先ディレクトリ")
    ap.add_argument("--alpha", type=float, default=ALPHA, help=f"有意水準 (既定 {ALPHA})")
    ap.add_argument("--title", default=None, help="図の軸ラベル（既定: 値の列名）")
    args = ap.parse_args(argv)

    if not args.input.exists():
        print(f"エラー: 入力ファイルがありません: {args.input}", file=sys.stderr)
        return 2
    try:
        df = load_table(args.input)
    except Exception as e:
        print(f"エラー: 読み込みに失敗しました: {e}", file=sys.stderr)
        return 2
    try:
        work, qc = clean(df, args.group, args.value)
    except ValueError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2
    if qc["n_rows_used"] == 0:
        print("エラー: 解析できる行がありません（群と値の列を確認してください）", file=sys.stderr)
        return 2

    args.out.mkdir(parents=True, exist_ok=True)
    desc = describe(work, args.group, args.value)
    tests = run_tests(work, args.group, args.value, args.alpha)
    fig_names = make_figs(work, args.group, args.value, args.out, args.title or args.value)

    desc.round(6).to_csv(args.out / "summary.csv", index=False)
    payload = {"input": args.input.name, "group_col": args.group, "value_col": args.value,
               "qc": qc, "descriptive": desc.round(6).to_dict(orient="records"), "tests": tests}
    (args.out / "tests.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    write_report(args.out / "report.md", args.input.name, args.group, args.value, qc, desc, tests, fig_names)

    print(f"done: {args.out}/report.md")
    if "primary" in tests:
        print(f"  {tests['primary']['name']}: p={tests['primary']['p']:.4g} "
              f"({'有意' if tests['primary']['significant'] else 'n.s.'}) alpha={tests['alpha']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
