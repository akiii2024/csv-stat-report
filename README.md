# csv-stat-report

CSV（または Excel）を1つ渡すと、**前処理のチェック → 群間の比較 → 図3枚 → Markdownレポート** をまとめて出力するコマンドラインツールです。

「A群とB群で数値に差があるか、グラフ付きで知りたい」という依頼を、手作業のExcel集計なしで再現可能な形にします。統計の専門家でない人でも、**どう数えたか**がレポートに残るのが特徴です。

## 使い方

```bash
pip install -r requirements.txt
python analyze.py 入力.csv --group 群の列名 --value 数値の列名 --out 出力先/
```

同梱のサンプルで試す場合:

```bash
python analyze.py sample/sales_by_store.csv --group group --value daily_sales --out out
```

出力（`out/` の中）:

| ファイル | 内容 |
|---|---|
| `report.md` | 記述統計・検定結果・図をまとめたレポート |
| `summary.csv` | 群ごとの記述統計（n、平均、標準偏差、中央値、Q1/Q3、外れ値件数） |
| `tests.json` | 検定結果の機械可読版（p値・効果量・QC） |
| `fig_dist.png` | 群ごとのヒストグラム |
| `fig_box.png` | 箱ひげ図＋個別点 |
| `fig_mean_ci.png` | 平均と95%信頼区間 |

実際の出力例: [`docs/example/report.md`](docs/example/report.md)

![箱ひげ図の例](docs/example/fig_box.png)

### オプション

- `--alpha 0.05` 有意水準
- `--title "1日あたり売上（千円）"` 図の軸ラベル（既定は値の列名）

## 何をしているか

1. **入力チェック**: 値が欠損・数値でない行、群が空の行を数えて除外（補完はしません）。件数はレポートに必ず書きます
2. **前処理チェック**: 外れ値は IQR ルール（Q1−1.5×IQR 未満 / Q3+1.5×IQR 超）で **数えるだけ**。削除しません
3. **記述統計**: 群ごとの n・平均・標準偏差・中央値・Q1/Q3・最小・最大
4. **群間の比較（対応なし）**
   - 2群: **Welchのt検定**（主）＋ Mann-Whitney U検定（感度分析）＋ Cohen's d
   - 3群以上: 一元配置分散分析（主）＋ Kruskal-Wallis（感度分析）＋ η²、群の組ごとの Welch t（Holm補正）
   - 正規性は Shapiro-Wilk を「参考値」として載せるだけで、検定の自動選択には使いません
5. **図**: 分布・箱ひげ図・平均と95%信頼区間
6. **レポート**: 上の内容と、**この解析がやっていないこと**を明記

## この解析がやっていないこと

- 因果の解釈（群の違いが結果の原因だとは言いません）
- **対応のあるデザイン**（同一対象の反復測定・被験者内比較）の解析。この版は独立した群のみです
- 欠損値の補完、外れ値の自動削除
- 探索的な多数の検定の補正（多群比較の事後ペアのみ Holm 補正）

## 対応しているデザイン・入力

- 対応なしの 2群以上（1列に群、1列に数値）
- CSV（UTF-8 / UTF-8 BOM / Shift_JIS を自動判定）、TSV、`.xlsx`（`openpyxl` が必要）
- 対応あり・繰り返し測定・時系列データの解析は個別にご相談ください

## 構成

```
analyze.py            本体（1ファイル）
sample/sales_by_store.csv  動作確認用のサンプル（欠損・文字列・空の群・外れ値を含む）
tests/test_analyze.py  pytest の最小テスト
docs/example/          サンプル実行時の出力例
requirements.txt
```

## テスト

```bash
pip install pytest
pytest -q tests
```

## 環境

- Python 3.10 以上
- pandas / numpy / scipy / matplotlib
- 図の日本語表示は Noto Sans CJK JP（Ubuntu）、ヒラギノ（macOS）、游ゴシック／メイリオ（Windows）を自動で探します
