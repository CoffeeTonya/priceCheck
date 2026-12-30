import streamlit as st
import pandas as pd
import numpy as np
import requests
import os
import csv
import time
from datetime import datetime
from io import BytesIO
import math

try:
    import tomllib
except ModuleNotFoundError:
    tomllib = None

st.set_page_config(page_title="楽天市場 最安値価格検索", layout="wide")

st.markdown('<link rel="stylesheet" href="style.css">', unsafe_allow_html=True)

st.markdown("""
    <style>
    [data-testid="stMainBlockContainer"] {
        padding: 1.5rem 1.5rem 4rem !important;
        max-width: 100% !important;
    }
    .rakuten-result {
        overflow-x: auto;
        margin-top: 0.5rem;
    }
    .rakuten-result table {
        width: max-content;
        min-width: 100%;
        border-collapse: collapse;
        font-size: 13px;
        line-height: 1.4;
    }
    .rakuten-result th,
    .rakuten-result td {
        border: 1px solid #ddd;
        padding: 8px 10px;
        vertical-align: middle;
        text-align: left;
    }
    .rakuten-result th {
        white-space: nowrap;
        background: #f6f3ee;
        font-weight: 600;
    }
    .rakuten-result td {
        white-space: nowrap;
    }
    .rakuten-result img {
        width: 80px;
        height: 80px;
        object-fit: contain;
        display: block;
    }
    .rakuten-result a {
        color: #1a4f8b;
        text-decoration: none;
    }
    .rakuten-result .no-image {
        display: inline-block;
        width: 80px;
        color: #888;
        text-align: center;
        white-space: nowrap;
    }
    </style>
""", unsafe_allow_html=True)

# 旧 app.rakuten.co.jp は 2026-05-14 に停止した。503 の本文は JSON ではないため、
# response.json() が「Expecting value」で落ちる。
REQUEST_URL = "https://openapi.rakuten.co.jp/ichibams/api/IchibaItem/Search/20260701"
ALLOWED_SITE = "https://tonya.co.jp"
REQUEST_INTERVAL_SEC = 1.1


def load_local_secrets():
    """起動ディレクトリに依存せず、secrets.toml を読む。"""
    if tomllib is None:
        return {}
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(script_dir, ".streamlit", "secrets.toml"),
        os.path.normpath(os.path.join(
            script_dir, "..", "..", "..", "..", "04_Archives", "07_Development", ".streamlit", "secrets.toml"
        )),
    ]
    for path in candidates:
        try:
            with open(path, "rb") as f:
                return tomllib.load(f)
        except Exception:
            continue
    return {}


LOCAL_SECRETS = load_local_secrets()


def get_setting(name, default=""):
    try:
        if name in st.secrets:
            return str(st.secrets[name]).strip()
    except Exception:
        pass
    if name in LOCAL_SECRETS:
        return str(LOCAL_SECRETS[name]).strip()
    return os.environ.get(name, default).strip()


def current_credentials():
    """画面入力があればそれを使い、無ければ secrets を使う。"""
    app_id = str(st.session_state.get("rakuten_app_id", "")).strip() or get_setting("RAKUTEN_APP_ID")
    access_key = str(st.session_state.get("rakuten_access_key", "")).strip() or get_setting("RAKUTEN_ACCESS_KEY")
    return app_id, access_key


def render_rakuten_credentials():
    """公開アプリでは secrets.toml が無いので、未設定のときだけ入力欄を出す。

    secrets から読めた値は画面に出さない。アクセスキーが公開ページへ漏れないようにする。
    """
    stored_id = get_setting("RAKUTEN_APP_ID")
    stored_key = get_setting("RAKUTEN_ACCESS_KEY")
    if stored_id and stored_key:
        return

    st.sidebar.warning("楽天の認証情報が未設定です")
    app_id = st.sidebar.text_input(
        "アプリID（applicationId）",
        value=str(st.session_state.get("rakuten_app_id", "")),
    )
    access_key = st.sidebar.text_input(
        "アクセスキー（accessKey）",
        value=str(st.session_state.get("rakuten_access_key", "")),
        type="password",
    )
    st.sidebar.caption(
        "公開アプリでは Streamlit Cloud の Secrets に "
        "RAKUTEN_APP_ID と RAKUTEN_ACCESS_KEY を入れてください。"
    )
    st.session_state.rakuten_app_id = app_id
    st.session_state.rakuten_access_key = access_key
    st.sidebar.markdown("* * * ")


def search_rakuten(params):
    """楽天市場の商品検索APIを1回呼ぶ。認証不足と非JSON応答は例外にする。"""
    app_id, access_key = current_credentials()
    if not app_id or not access_key:
        raise RuntimeError(
            "楽天のアプリID（applicationId）とアクセスキー（accessKey）が未設定です。"
            "ローカルは .streamlit/secrets.toml、公開アプリは Streamlit Cloud の Secrets に "
            "RAKUTEN_APP_ID と RAKUTEN_ACCESS_KEY を入れてください。"
        )

    query = dict(params)
    query["applicationId"] = app_id
    headers = {
        "accessKey": access_key,
        "Origin": ALLOWED_SITE,
        "Referer": ALLOWED_SITE + "/",
    }
    response = requests.get(REQUEST_URL, params=query, headers=headers, timeout=30)
    time.sleep(REQUEST_INTERVAL_SEC)
    try:
        result = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"楽天APIが JSON 以外を返しました（HTTP {response.status_code}）。"
        ) from exc

    if response.status_code != 200 or "error" in result or "errors" in result:
        message = ""
        if isinstance(result, dict):
            message = result.get("error_description") or ""
            errors = result.get("errors")
            if isinstance(errors, dict):
                message = errors.get("errorMessage") or message
        raise RuntimeError(
            f"楽天APIエラー（HTTP {response.status_code}）: {message or '応答を確認してください'}"
        )
    return result


def read_csv_flexible(uploaded_file):
    """UTF-8（BOM付き）と Shift_JIS の商品マスタを読む。"""
    raw = uploaded_file.getvalue() if hasattr(uploaded_file, "getvalue") else uploaded_file.read()
    last_error = None
    for encoding in ("utf-8-sig", "utf-8", "cp932"):
        try:
            return pd.read_csv(BytesIO(raw), encoding=encoding)
        except Exception as exc:
            last_error = exc
    raise last_error


def to_int_price(value):
    """16800.000 のような文字列や小数を整数円にする。"""
    if pd.isna(value) or str(value).strip() == "":
        raise ValueError("価格が空です")
    return int(float(str(value).replace(",", "")))


def first_image_url(images):
    """mediumImageUrls から先頭の画像URLを取り出す。"""
    if isinstance(images, list) and images:
        first = images[0]
        if isinstance(first, dict):
            return str(first.get("imageUrl") or "").strip()
        return str(first).strip()
    if isinstance(images, str):
        return images.strip()
    return ""


def image_cell(images, item_url):
    """表に出す画像リンク。画像が無ければ空文字。"""
    image_url = first_image_url(images)
    if not image_url:
        return '<span class="no-image">なし</span>'
    return (
        f'<a href="{item_url}" target="_blank" rel="noopener">'
        f'<img src="{image_url}" alt=""></a>'
    )


def postage_label(flag):
    """postageFlag を画面用の文言にする。0=送料込、1=送料別。"""
    try:
        value = int(flag)
    except (TypeError, ValueError):
        return flag
    if value == 0:
        return "送料込"
    if value == 1:
        return "送料別"
    return flag


DISPLAY_FORMATS = {
    "最安値": "{:,.0f}",
    "ポイント数": "{:,.0f}",
    "価格-ポイント": "{:,.0f}",
    "レビュー件数": "{:,.0f}",
    "レビュー平均点": "{:.2f}",
    "仕入単価": "{:,.0f}",
    "通販単価": "{:,.0f}",
    "価格差": "{:,.0f}",
    "最安時粗利額": "{:,.0f}",
    "最安時粗利率": "{:.2f}",
    "推奨価格": "{:,.0f}",
}


def show_result_table(df):
    """検索結果を横スクロールできる表で出す。pandas 3 では to_html(index=False) が効かない。"""
    display_df = df.copy()
    if "送料" in display_df.columns:
        display_df["送料"] = display_df["送料"].map(postage_label)

    formatters = {
        column: fmt for column, fmt in DISPLAY_FORMATS.items() if column in display_df.columns
    }

    def highlight_shop(row):
        color = "background-color: #ffe0ef;" if row.get("ショップ") == "FRESH ROASTER珈琲問屋 楽天市場店" else ""
        return [color for _ in row]

    wrap_columns = [column for column in ("ショップ", "商品名") if column in display_df.columns]
    styled = (
        display_df.style
        .hide(axis="index")
        .apply(highlight_shop, axis=1)
        .format(formatters, na_rep="")
    )
    if wrap_columns:
        styled = styled.set_properties(
            subset=wrap_columns,
            **{"white-space": "normal", "min-width": "180px", "max-width": "420px"},
        )
    html = styled.to_html(escape=False)
    st.markdown(f'<div class="rakuten-result">{html}</div>', unsafe_allow_html=True)


st.title('楽天市場 最安値価格検索')

# 機能選択
selected_item = st.sidebar.radio('検索機能を選んでください', ['個別検索', 'csv検索', '価格更新ファイル作成'])
st.sidebar.markdown("* * * ")
render_rakuten_credentials()


if selected_item == '個別検索':
    st.subheader('検索フォームに入力した商品を価格が安い順で出力')
    st.text('送料は商品個別で設定されている場合のみ（3,980円以上で送料無料の場合は送料別で取得される）')

    # 検索ワード
    search_keyword = st.sidebar.text_input('検索ワード')
    orFlag = st.sidebar.radio(
        "複数ワード入力時（0:AND検索 / 1:OR検索）",
        (0, 1)
    )
    st.sidebar.text('※スペースで複数ワード検索可')
    ng_keyword = st.sidebar.text_input('除外ワード', value="部品 中古")
    hits = st.sidebar.number_input('検索数（30まで）', min_value=1, max_value=30, value=10, step=1)
    minPrice = st.sidebar.number_input('最小金額', value=1)
    maxPrice = st.sidebar.number_input('最大金額', value=999999)
    review = st.sidebar.radio(
        "レビュー（0:すべて / 1:レビューあり）",
        (0, 1)
    )

    tax01 = st.sidebar.checkbox('軽減税率')

    if search_keyword == '':
        st.text('検索ワードにテキストを入力してください')
    else:
        # 入力パラメータ
        search_params = {
            "format": "json",
            "keyword": search_keyword,
            "NGKeyword": ng_keyword,
            "orFlag": orFlag,
            "minPrice": minPrice,
            "maxPrice": maxPrice,
            "hasReviewFlag": review,
            "availability": 1,
            "hits": hits,
            "page": 1,
            'sort': '+itemPrice',
        }

        try:
            result = search_rakuten(search_params)
        except RuntimeError as api_error:
            st.error(str(api_error))
            st.stop()

        # 検索結果チェック
        if 'Items' not in result or len(result['Items']) == 0:
            st.warning('検索結果が見つかりませんでした。検索条件を変更してください。')
            st.stop()

        # 格納（自社店舗を除外）
        item_list = []
        item_key = ['shopName', 'itemCode', 'itemName', 'itemPrice', 'pointRate', 'postageFlag', 'itemUrl', 'reviewCount', 'reviewAverage', 'endTime', 'mediumImageUrls']
        for i in range(0, len(result['Items'])):
            tmp_item = {}
            item = result['Items'][i]['Item']
            # 自社店舗を除外
            if item.get('shopName') == 'FRESH ROASTER珈琲問屋 楽天市場店':
                continue
            for key in item_key:
                if key in item:
                    tmp_item[key] = item[key]
            item_list.append(tmp_item.copy())

        df = pd.DataFrame(item_list)

        # カラムの順番と名前を変更
        df = df.reindex(columns=['mediumImageUrls', 'shopName', 'itemName', 'itemUrl', 'itemPrice', 'pointRate', 'postageFlag', 'reviewCount', 'reviewAverage', 'endTime'])
        df.columns = ['画像', 'ショップ', '商品名', 'URL', '最安値', 'P倍付', '送料', 'レビュー件数', 'レビュー平均点', 'SALE終了']

        # 画像にリンクをつける
        df['画像'] = df.apply(lambda row: image_cell(row["画像"], row["URL"]), axis=1)

        # 商品名にリンクをつける
        df['商品名'] = df.apply(
            lambda row: f'<a href="{row["URL"]}" target="_blank">{row["商品名"]}</a>',
            axis=1
        )

        # ポイント計算
        if tax01:
            df['ポイント数'] = (round((df['最安値'] / 1.08) * 0.01 * df['P倍付'])).astype(int)
        else:
            df['ポイント数'] = (round((df['最安値'] / 1.1) * 0.01 * df['P倍付'])).astype(int)

        df['価格-ポイント'] = df['最安値'] - df['ポイント数']

        df = df[['画像', 'ショップ', '商品名', '最安値', '送料', 'ポイント数', '価格-ポイント', 'レビュー件数', 'レビュー平均点', 'SALE終了']]

        # インデックスをリセット
        df = df.reset_index(drop=True)

        st.text('最安値昇順 / 画像クリックで商品ページへ')
        
        # CSVファイルとしてデータを出力するボタン
        csv = df.to_csv(index=False, encoding='utf-8-sig').encode('utf-8-sig')

        st.download_button(
            label="CSVファイルとしてダウンロード",
            data=csv,
            file_name='楽天市場検索結果.csv',
            mime='text/csv',
        )
        
        # Streamlitアプリ内でテーブルを表示
        show_result_table(df)



# ------------------------------------------------------------------------------------

if selected_item == 'csv検索':
    st.subheader('csvファイル内にある各商品の最安値を出力')
    st.text('送料は商品個別で設定されている場合のみ（3,980円以上で送料無料の場合は送料別で取得される）')

    st.sidebar.markdown('csv1: リスト内商品すべて検索<br>csv1&2: 販売中のみ検索<br>csv2: 検索不可', unsafe_allow_html=True)
    st.sidebar.markdown("* * * ")

    uploaded_file1 = st.sidebar.file_uploader("【csv1】汎用明細T9999：商品マスタ", type="csv", key="csv1")
    uploaded_file2 = st.sidebar.file_uploader("【csv2】goods：商品エクスポート", type="csv", key="csv2")
    st.sidebar.markdown("* * * ")
    ng_keyword = st.sidebar.text_input('除外ワード', value="部品 中古")

    # ファイルがアップロードされたか確認
    if uploaded_file1 is not None:
        if uploaded_file2 is None:
            try:
                df = read_csv_flexible(uploaded_file1)
                required_columns = ['JANコード', '仕入単価', '通販単価', '商品コード', '税率区分名', '商品分類6名']
                missing_columns = [name for name in required_columns if name not in df.columns]
                if missing_columns:
                    raise RuntimeError("csv1に必要な列がありません: " + "、".join(missing_columns))

                # 結果を格納するリスト
                item_list = []

                # CSVの各行を処理する
                for index, row in df.iterrows():
                    search_keyword = str(row['JANコード']).strip()
                    if search_keyword.endswith('.0'):
                        search_keyword = search_keyword[:-2]
                    if search_keyword == '' or search_keyword.lower() == 'nan':
                        continue
                    try:
                        minPrice = to_int_price(row['仕入単価'])
                        maxPrice = to_int_price(float(row['通販単価']) * 1.5)
                        purchase_cost = to_int_price(row['仕入単価'])
                        web_price = to_int_price(row['通販単価'])
                    except (ValueError, TypeError):
                        continue
                    product_code = row['商品コード']
                    tax_class = row['税率区分名']
                    ships_free = row['商品分類6名']

                    # 自社店舗を除外するため、最安から数件取る
                    search_params = {
                        "format": "json",
                        "keyword": search_keyword,
                        "NGKeyword": ng_keyword,
                        "minPrice": minPrice,
                        "maxPrice": maxPrice,
                        "availability": 1,
                        "hits": 5,
                        "page": 1,
                        'sort': '+itemPrice',
                    }

                    try:
                        result = search_rakuten(search_params)
                    except RuntimeError as api_error:
                        if "未設定" in str(api_error):
                            raise
                        continue
                    if 'Items' not in result or len(result['Items']) == 0:
                        continue

                    # 格納（自社店舗を除外して最安値1件のみ取得）
                    item_key = ['shopName', 'itemCode', 'itemName', 'itemPrice', 'pointRate', 'postageFlag', 'itemUrl', 'reviewCount', 'reviewAverage', 'endTime', 'mediumImageUrls']
                    for i in range(len(result['Items'])):
                        tmp_item = {}
                        item = result['Items'][i]['Item']
                        # 自社店舗を除外
                        if item.get('shopName') == 'FRESH ROASTER珈琲問屋 楽天市場店':
                            continue
                        for key in item_key:
                            if key in item:
                                tmp_item[key] = item[key]
                        tmp_item['商品コード'] = product_code
                        tmp_item['仕入単価'] = purchase_cost
                        tmp_item['通販単価'] = web_price
                        tmp_item['税率区分名'] = tax_class
                        tmp_item['商品分類6名'] = ships_free
                        item_list.append(tmp_item.copy())
                        break  # 最安値1件のみ取得したらループを抜ける

                if not item_list:
                    raise RuntimeError("検索結果がありませんでした。JANコード、価格の範囲、除外ワードを確認してください。")

                # 結果をDataFrameに変換
                df_result = pd.DataFrame(item_list)

                # カラムの順番と名前を変更
                df_result = df_result.reindex(columns=['商品コード', 'mediumImageUrls', 'shopName', 'itemName', 'itemUrl', 'itemPrice', 'pointRate', 'postageFlag', 'endTime', '仕入単価', '通販単価', '税率区分名', '商品分類6名'])
                df_result.columns = ['商品コード', '画像', 'ショップ', '商品名', 'URL', '最安値', 'P倍付', '送料', 'SALE終了', '仕入単価', '通販単価', '税率区分名', '送料区分']

                # 画像にリンクをつける
                df_result['画像'] = df_result.apply(lambda row: image_cell(row["画像"], row["URL"]), axis=1)

                # 商品名にリンクをつける
                df_result['商品名'] = df_result.apply(
                    lambda row: f'<a href="{row["URL"]}" target="_blank">{row["商品名"]}</a>',
                    axis=1
                )

                # ポイント計算（税率区分名に基づいて計算）
                df_result['ポイント数'] = df_result.apply(
                    lambda row: round((row['最安値'] / 1.08) * 0.01 * row['P倍付']) if row['税率区分名'] == '軽減税率' else round((row['最安値'] / 1.1) * 0.01 * row['P倍付']),
                    axis=1
                )
                df_result['価格-ポイント'] = df_result['最安値'] - df_result['ポイント数']

                # ポイント計算（税率区分名に基づいて計算）
                df_result['最安時粗利額'] = df_result.apply(
                    lambda row: (row['最安値'] - round(row['仕入単価']*1.08)) if row['税率区分名'] == '軽減税率' else (row['最安値'] - round(row['仕入単価']*1.1)),
                    axis=1
                )

                df_result['最安時粗利率'] = df_result.apply(
                    lambda row: math.floor((1 - (row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1)) / row['最安値']) * 1000) / 1000,
                    axis=1
                )

                df_result['価格-ポイント'] = df_result['最安値'] - df_result['ポイント数']
                df_result['価格差'] = df_result['通販単価'] - df_result['最安値']

                df_result['推奨価格時粗利率'] = df_result.apply(
                    lambda row: float(format(
                        (1 - math.floor(row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1)) / row['最安値']))),
                    axis=1
                )

                df_result['推奨価格'] = df_result.apply(
                    lambda row: row['最安値'] if row['推奨価格時粗利率'] > 0.2 else (
                        math.ceil(row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1) / (1 - 0.17)) if row['最安時粗利率'] >= 2000 else math.ceil(row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1) / (1 - 0.2))
                    ),
                    axis=1
                )

                df_result['変更価格'] = ''
                df_result['変更後粗利額'] = df_result.apply(
                    lambda row: f"=IF(G{row.name + 2}=\"課税\", O{row.name + 2} - H{row.name + 2}*1.1, O{row.name + 2} - H{row.name + 2}*1.08)",
                    axis=1
                )

                df_result['変更後粗利率'] = df_result.apply(
                    lambda row: f"=ROUNDDOWN(IF(G{row.name + 2}=\"課税\", (1-(H{row.name + 2})*1.1/O{row.name + 2}), (1-(H{row.name + 2})*1.08/O{row.name + 2})),2)",
                    axis=1
                )

                df_result = df_result[['商品コード', '画像', 'ショップ', '商品名', '最安値', '送料', '税率区分名', '仕入単価', '通販単価', '価格差', '送料区分', '最安時粗利額', '最安時粗利率', '推奨価格', '変更価格', '変更後粗利額', '変更後粗利率']]


                # CSVファイルとしてデータを出力するボタン
                csv = df_result.to_csv(index=False, encoding='utf-8-sig').encode('utf-8-sig')

                st.download_button(
                    label="CSVファイルとしてダウンロード",
                    data=csv,
                    file_name='楽天市場検索結果.csv',
                    mime='text/csv',
                )

                # Streamlitで結果を表示
                show_result_table(df_result)


            except Exception as e:
                # エラーメッセージを表示
                st.error(f"csv1の読み込み中にエラーが発生しました: {e}")
        
        else:
            try:
                df1 = read_csv_flexible(uploaded_file1)
                df2 = read_csv_flexible(uploaded_file2)
                df1['商品コード'] = df1['商品コード'].map(lambda value: str(value).strip().removesuffix('.0'))
                df2['商品コード'] = df2['商品コード'].map(lambda value: str(value).strip().removesuffix('.0'))
                df_merged = pd.merge(df1, df2, on='商品コード', how='inner')
                df_merged = df_merged[['商品コード', '商品名', 'JANコード', '通販単価', '仕入単価', '税率区分名', '商品分類6名']]

                # 結果を格納するリスト
                item_list = []

                # CSVの各行を処理する
                for index, row in df_merged.iterrows():
                    search_keyword = str(row['JANコード']).strip()
                    if search_keyword.endswith('.0'):
                        search_keyword = search_keyword[:-2]
                    if search_keyword == '' or search_keyword.lower() == 'nan':
                        continue
                    try:
                        minPrice = to_int_price(row['仕入単価'])
                        maxPrice = to_int_price(float(row['通販単価']) * 1.5)
                        purchase_cost = to_int_price(row['仕入単価'])
                        web_price = to_int_price(row['通販単価'])
                    except (ValueError, TypeError):
                        continue
                    product_code = row['商品コード']
                    tax_class = row['税率区分名']
                    ships_free = row['商品分類6名']

                    search_params = {
                        "format": "json",
                        "keyword": search_keyword,
                        "NGKeyword": ng_keyword,
                        "minPrice": minPrice,
                        "maxPrice": maxPrice,
                        "availability": 1,
                        "hits": 5,
                        "page": 1,
                        'sort': '+itemPrice',
                    }

                    try:
                        result = search_rakuten(search_params)
                    except RuntimeError as api_error:
                        if "未設定" in str(api_error):
                            raise
                        continue
                    if 'Items' not in result or len(result['Items']) == 0:
                        continue

                    # 格納（自社店舗を除外して最安値1件のみ取得）
                    item_key = ['shopName', 'itemCode', 'itemName', 'itemPrice', 'pointRate', 'postageFlag', 'itemUrl', 'reviewCount', 'reviewAverage', 'endTime', 'mediumImageUrls']
                    for i in range(len(result['Items'])):
                        tmp_item = {}
                        item = result['Items'][i]['Item']
                        # 自社店舗を除外
                        if item.get('shopName') == 'FRESH ROASTER珈琲問屋 楽天市場店':
                            continue
                        for key in item_key:
                            if key in item:
                                tmp_item[key] = item[key]
                        tmp_item['商品コード'] = product_code
                        tmp_item['仕入単価'] = purchase_cost
                        tmp_item['通販単価'] = web_price
                        tmp_item['税率区分名'] = tax_class
                        tmp_item['商品分類6名'] = ships_free
                        item_list.append(tmp_item.copy())
                        break  # 最安値1件のみ取得したらループを抜ける

                if not item_list:
                    raise RuntimeError("検索結果がありませんでした。JANコード、価格の範囲、除外ワードを確認してください。")

                # 結果をDataFrameに変換
                df_result = pd.DataFrame(item_list)

                # カラムの順番と名前を変更
                df_result = df_result.reindex(columns=['商品コード', 'mediumImageUrls', 'shopName', 'itemName', 'itemUrl', 'itemPrice', 'pointRate', 'postageFlag', 'endTime', '仕入単価', '通販単価', '税率区分名', '商品分類6名'])
                df_result.columns = ['商品コード', '画像', 'ショップ', '商品名', 'URL', '最安値', 'P倍付', '送料', 'SALE終了', '仕入単価', '通販単価', '税率区分名', '送料区分']

                # 画像にリンクをつける
                df_result['画像'] = df_result.apply(lambda row: image_cell(row["画像"], row["URL"]), axis=1)

                # 商品名にリンクをつける
                df_result['商品名'] = df_result.apply(
                    lambda row: f'<a href="{row["URL"]}" target="_blank">{row["商品名"]}</a>',
                    axis=1
                )

                # ポイント計算（税率区分名に基づいて計算）
                df_result['ポイント数'] = df_result.apply(
                    lambda row: round((row['最安値'] / 1.08) * 0.01 * row['P倍付']) if row['税率区分名'] == '軽減税率' else round((row['最安値'] / 1.1) * 0.01 * row['P倍付']),
                    axis=1
                )
                df_result['価格-ポイント'] = df_result['最安値'] - df_result['ポイント数']

                # ポイント計算（税率区分名に基づいて計算）
                df_result['最安時粗利額'] = df_result.apply(
                    lambda row: (row['最安値'] - round(row['仕入単価']*1.08)) if row['税率区分名'] == '軽減税率' else (row['最安値'] - round(row['仕入単価']*1.1)),
                    axis=1
                )
                
                df_result['最安時粗利率'] = df_result.apply(
                    lambda row: math.floor((1 - (row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1)) / row['最安値']) * 1000) / 1000,
                    axis=1
                )

                df_result['価格-ポイント'] = df_result['最安値'] - df_result['ポイント数']
                df_result['価格差'] = df_result['通販単価'] - df_result['最安値']

                df_result['推奨価格時粗利率'] = df_result.apply(
                    lambda row: float(format(
                        (1 - (row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1)) / row['最安値']))),
                    axis=1
                )

                df_result['推奨価格'] = df_result.apply(
                    lambda row: row['最安値'] if row['推奨価格時粗利率'] >= 0.2 else (
                        math.ceil(row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1) / (1 - 0.17)) if row['最安時粗利率'] >= 2000 else math.ceil(row['仕入単価'] * (1.08 if row['税率区分名'] == '軽減税率' else 1.1) / (1 - 0.2))
                    ),
                    axis=1
                )

                df_result['変更価格'] = ''
                df_result['変更後粗利額'] = df_result.apply(
                    lambda row: f"=IF(G{row.name + 2}=\"課税\", O{row.name + 2} - H{row.name + 2}*1.1, O{row.name + 2} - H{row.name + 2}*1.08)",
                    axis=1
                )

                df_result['変更後粗利率'] = df_result.apply(
                    lambda row: f"=ROUNDDOWN(IF(G{row.name + 2}=\"課税\", (1-(H{row.name + 2})*1.1/O{row.name + 2}), (1-(H{row.name + 2})*1.08/O{row.name + 2})),2)",
                    axis=1
                )

                df_result = df_result[['商品コード', '画像', 'ショップ', '商品名', '最安値', '送料', '税率区分名', '仕入単価', '通販単価', '価格差', '送料区分', '最安時粗利額', '最安時粗利率', '推奨価格', '変更価格', '変更後粗利額', '変更後粗利率']]

                # CSVファイルとしてデータを出力するボタン
                csv = df_result.to_csv(index=False, encoding='utf-8-sig').encode('utf-8-sig')

                today_date_8digit = datetime.today().strftime('%Y%m%d')

                st.download_button(
                    label="CSVファイルをダウンロード",
                    data=csv,  # csv は CSV データを含む文字列またはバイナリデータにしておく
                    file_name=f"{today_date_8digit}価格調査結果.csv",
                    mime='text/csv',
                )

                # Streamlitで結果を表示
                show_result_table(df_result)

            except Exception as e:
                # エラーメッセージを表示
                st.error(f"csv1の読み込み中にエラーが発生しました: {e}")

# ------------------------------------------------------------------------------------

if selected_item == '価格更新ファイル作成':
    st.subheader('価格更新用のcsvファイルを作成')

    uploaded_file3 = st.sidebar.file_uploader("csv検索でダウンロードしたファイル", type="csv", key="csv3")

    # ファイルがアップロードされたか確認
    if uploaded_file3 is not None:
        try:
            df00 = pd.read_csv(uploaded_file3, encoding='utf-8')

            # 楽天用データの作成
            df01 = df00[['商品コード', '変更価格', '通販単価']]
            df01 = df01.rename(columns={'商品コード': '商品管理番号（商品URL）', '変更価格': '通常購入販売価格'})

            # 商品番号関連の列を文字列型に変換
            df01['商品番号'] = df01['商品管理番号（商品URL）'].astype(str)
            df01['SKU管理番号'] = df01['商品管理番号（商品URL）'].astype(str)
            df01['システム連携用SKU番号'] = df01['商品管理番号（商品URL）'].astype(str)

            # 通常購入販売価格をstr型に変換（int型だとNaNを入れられないため）
            df01['通常購入販売価格'] = df01['通常購入販売価格'].astype(str)
            df01['表示価格'] = df01['通販単価'].astype(str)

            # 新しい列を追加して、値を入れない（NaNに設定）
            df01['バリエーション項目キー1'] = np.nan
            df01['バリエーション項目キー2'] = np.nan
            df01['バリエーション項目選択肢1'] = np.nan
            df01['バリエーション項目選択肢2'] = np.nan
            df01['二重価格文言管理番号'] = str(1)

            # 行を複製し、元の行の通常購入販売価格、SKU関連の値を削除（NaNに変更）
            for i in range(0, len(df01)):
                # 複製する行をコピー
                duplicated_row = df01.loc[i].copy()

                # 元のデータの「通常購入販売価格」とSKU関連番号をNaNにする
                df01.loc[i, '通常購入販売価格'] = np.nan
                df01.loc[i, '表示価格'] = np.nan
                df01.loc[i, 'SKU管理番号'] = np.nan
                df01.loc[i, 'システム連携用SKU番号'] = np.nan
                df01.loc[i, '二重価格文言管理番号'] = np.nan

                # 複製した行をデータフレームに追加（複製行は元の値を保持）
                df01 = pd.concat([df01, pd.DataFrame([duplicated_row])], ignore_index=True)

            # 商品管理番号（商品URL）で並び替え
            df01_sorted = df01.sort_values(by=['商品管理番号（商品URL）', '商品番号'])

            # 通常購入販売価格に値が入っている場合、商品番号をNaNにする
            df01_sorted.loc[df01_sorted['通常購入販売価格'].notna(), '商品番号'] = np.nan
            df_rakuten = df01_sorted[['商品管理番号（商品URL）', '商品番号', 'SKU管理番号', 'システム連携用SKU番号', 'バリエーション項目キー1', 'バリエーション項目キー2', 'バリエーション項目選択肢1', 'バリエーション項目選択肢2', '通常購入販売価格', '表示価格', '二重価格文言管理番号']]

            # CSVファイルとしてデータを出力するボタン
            csv_rakuten = df_rakuten.to_csv(index=False, encoding='shift-jis').encode('utf-8-sig')

            st.download_button(
                label="楽天用CSVファイルをダウンロード",
                data=csv_rakuten,
                file_name='楽天アップロード用.csv',
                mime='text/csv',
            )

            # Yahoo用データの作成
            df02 = df00[['商品コード', '通販単価', '変更価格']]
            df02 = df02.rename(columns={'商品コード': 'code', '通販単価': 'original-price', '変更価格': 'price'})

            # 販売価格をstr型に変換（int型だとNaNを入れられないため）
            df02['original-price'] = df02['original-price'].astype(str)
            df02['price'] = df02['price'].astype(str)

            # CSVファイルとしてデータを出力するボタン
            csv_yahoo = df02.to_csv(index=False, encoding='shift-jis').encode('utf-8-sig')

            st.download_button(
                label="Yahoo用CSVファイルをダウンロード",
                data=csv_yahoo,
                file_name='Yahooアップロード用.csv',
                mime='text/csv',
            )

            # 自社サイト用データの作成
            # 現在の日付と時刻を取得
            now = datetime.now()

            # 月や日、時間をゼロパディングなしにする
            start_date = f"{now.year}/{now.month}/{now.day} 00:00"
            end_date = f"2050/12/31 23:59"

            # 商品コードはint型、変更価格はfloat型に変換
            df03 = df00[['商品コード', '通販単価', '変更価格', '税率区分名']]
            df03 = df03.rename(columns={'商品コード': '品番3', '通販単価': '販売価格(税込)[レベル1：通常会員]', '変更価格': 'セール価格(税込)[レベル1：通常会員]'})

            # 通常会員の設定
            df03['販売価格(税込)[レベル1：通常会員]'] = df03['販売価格(税込)[レベル1：通常会員]']
            df03['ポイント数[レベル1：通常会員]'] = df03.apply(
                lambda row: int(row['販売価格(税込)[レベル1：通常会員]'] / 1.1 * 0.01) if row['税率区分名'] == '課税' else int(row['販売価格(税込)[レベル1：通常会員]'] / 1.08 * 0.01),
                axis=1
            )
            df03['セール開始日[レベル1：通常会員]'] = start_date
            df03['セール終了日[レベル1：通常会員]'] = end_date
            df03['セール価格(税込)[レベル1：通常会員]'] = df03['セール価格(税込)[レベル1：通常会員]']
            df03['セールポイント数[レベル1：通常会員]'] = df03.apply(
                lambda row: int(row['セール価格(税込)[レベル1：通常会員]'] / 1.1 * 0.01) if row['税率区分名'] == '課税' else int(row['セール価格(税込)[レベル1：通常会員]'] / 1.08 * 0.01),
                axis=1
            )

            # シルバー会員の設定
            df03['販売価格(税込)[レベル1：シルバー会員]'] = df03['販売価格(税込)[レベル1：通常会員]']
            df03['ポイント数[レベル1：シルバー会員]'] = df03.apply(
                lambda row: int(row['販売価格(税込)[レベル1：シルバー会員]'] / 1.1 * 0.01) if row['税率区分名'] == '課税' else int(row['販売価格(税込)[レベル1：シルバー会員]'] / 1.08 * 0.01),
                axis=1
            )
            df03['セール開始日[レベル1：シルバー会員]'] = start_date
            df03['セール終了日[レベル1：シルバー会員]'] = end_date
            df03['セール価格(税込)[レベル1：シルバー会員]'] = df03['セール価格(税込)[レベル1：通常会員]']
            df03['セールポイント数[レベル1：シルバー会員]'] = df03.apply(
                lambda row: int(row['セール価格(税込)[レベル1：シルバー会員]'] / 1.1 * 0.01) if row['税率区分名'] == '課税' else int(row['セール価格(税込)[レベル1：シルバー会員]'] / 1.08 * 0.01),
                axis=1
            )

            # ゴールド会員の設定
            df03['販売価格(税込)[レベル1：ゴールド会員]'] = df03['販売価格(税込)[レベル1：通常会員]']
            df03['ポイント数[レベル1：ゴールド会員]'] = df03.apply(
                lambda row: int(row['販売価格(税込)[レベル1：ゴールド会員]'] / 1.1 * 0.02) if row['税率区分名'] == '課税' else int(row['販売価格(税込)[レベル1：ゴールド会員]'] / 1.08 * 0.02),
                axis=1
            )
            df03['セール開始日[レベル1：ゴールド会員]'] = start_date
            df03['セール終了日[レベル1：ゴールド会員]'] = end_date
            df03['セール価格(税込)[レベル1：ゴールド会員]'] = df03['セール価格(税込)[レベル1：通常会員]']
            df03['セールポイント数[レベル1：ゴールド会員]'] = df03.apply(
                lambda row: int(row['セール価格(税込)[レベル1：ゴールド会員]'] / 1.1 * 0.02) if row['税率区分名'] == '課税' else int(row['セール価格(税込)[レベル1：ゴールド会員]'] / 1.08 * 0.02),
                axis=1
            )

            # プラチナ会員の設定
            df03['販売価格(税込)[レベル1：プラチナ会員]'] = df03['販売価格(税込)[レベル1：通常会員]']
            df03['ポイント数[レベル1：プラチナ会員]'] = df03.apply(
                lambda row: int(row['販売価格(税込)[レベル1：プラチナ会員]'] / 1.1 * 0.03) if row['税率区分名'] == '課税' else int(row['販売価格(税込)[レベル1：プラチナ会員]'] / 1.08 * 0.03),
                axis=1
            )
            df03['セール開始日[レベル1：プラチナ会員]'] = start_date
            df03['セール終了日[レベル1：プラチナ会員]'] = end_date
            df03['セール価格(税込)[レベル1：プラチナ会員]'] = df03['セール価格(税込)[レベル1：通常会員]']
            df03['セールポイント数[レベル1：プラチナ会員]'] = df03.apply(
                lambda row: int(row['セール価格(税込)[レベル1：プラチナ会員]'] / 1.1 * 0.03) if row['税率区分名'] == '課税' else int(row['セール価格(税込)[レベル1：プラチナ会員]'] / 1.08 * 0.03),
                axis=1
            )

            df_tonya = df03[['品番3'
                        ,'販売価格(税込)[レベル1：通常会員]', 'ポイント数[レベル1：通常会員]', 'セール開始日[レベル1：通常会員]', 'セール終了日[レベル1：通常会員]', 'セール価格(税込)[レベル1：通常会員]', 'セールポイント数[レベル1：通常会員]'
                        ,'販売価格(税込)[レベル1：シルバー会員]', 'ポイント数[レベル1：シルバー会員]', 'セール開始日[レベル1：シルバー会員]', 'セール終了日[レベル1：シルバー会員]', 'セール価格(税込)[レベル1：シルバー会員]', 'セールポイント数[レベル1：シルバー会員]'
                        ,'販売価格(税込)[レベル1：ゴールド会員]', 'ポイント数[レベル1：ゴールド会員]', 'セール開始日[レベル1：ゴールド会員]', 'セール終了日[レベル1：ゴールド会員]', 'セール価格(税込)[レベル1：ゴールド会員]', 'セールポイント数[レベル1：ゴールド会員]'
                        ,'販売価格(税込)[レベル1：プラチナ会員]', 'ポイント数[レベル1：プラチナ会員]', 'セール開始日[レベル1：プラチナ会員]', 'セール終了日[レベル1：プラチナ会員]', 'セール価格(税込)[レベル1：プラチナ会員]', 'セールポイント数[レベル1：プラチナ会員]'
                        ]]

            # CSVファイルとしてデータを出力するボタン
            csv_tonya = df_tonya.to_csv(index=False, encoding='shift-jis').encode('utf-8-sig')

            st.download_button(
                label="自社用CSVファイルをダウンロード",
                data=csv_tonya,
                file_name='自社アップロード用.csv',
                mime='text/csv',
            )

            # Streamlitで結果を表示（スタイリングが必要であれば適用）
            st.write('csvファイルを出力できます')

        except Exception as e:
            # エラーメッセージを表示
            st.error(f"csv1の読み込み中にエラーが発生しました: {e}")
