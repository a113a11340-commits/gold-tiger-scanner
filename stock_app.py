"""
================================================================================
金虎男法則：網頁版（Streamlit）— 均線突破（帶量＋上揚）／跌破
（本檔名為 stock_app.py，可直接覆蓋原本的 stock_app.py）
================================================================================
由 Google Apps Script「火箭平行加速整合版」精簡而來，只保留兩個訊號：

  1. 🚀 突破（三個條件必須同時成立）
       ① 均線由下往上突破：昨收 < 昨日均線，且今收 > 今日均線
       ② 帶量：今日量 > 昨日量 × 1.2（倍數可調）
       ③ 均線上揚：今日均線 > 昨日均線
  2. 📉 跌破（只看價位，不看量、不看均線方向）
       昨收 ≥ 昨日均線，且今收 < 今日均線

  短均線、長均線（試算表 C、D 欄天數）各自獨立判斷。
  已移除：2日法則、反2日、林恩如、朱家泓、阿水、破底翻、RSI鈍化、多頭背離，
         以及與這些策略綁定的「個股回測勝率／策略記憶試算表」。
  紅色＝突破，綠色＝跌破。可手動推播到 Discord。

------------------------------------------------------------------------------
【與 Apps Script 版的差異】
  - 歷史資料改抓 1 年（原版 200 天約 135 個交易日，長均線超過 120 日會「資料/參數不足」）。
  - 網頁無法自己「每天 13:20 自動跑」，見下方【自動排程】說明。

------------------------------------------------------------------------------
【安裝與部署步驟】
  1. 新增 requirements.txt，內容三行：
         streamlit
         pandas
         requests
         plotly
  2. 用本檔案覆蓋 GitHub 上的 stock_app.py，並更新 requirements.txt。
  3. 若沿用原本的 App 不用重建；新建則到 streamlit.app 建立，Main file 維持 stock_app.py。
  4. 股票清單試算表必須設為「知道連結的任何人可檢視」，否則網頁讀不到。
  5. 設定 Discord（選用）：App → Settings → Secrets，貼上一行：
         DISCORD_WEBHOOK_URL = "你的 webhook 網址"
     ⚠️ 不要把 webhook 網址直接寫在程式碼裡並上傳到 GitHub（公開的人都能用它發訊息）。

【取得分頁 gid 的方法】
  在試算表點開某個分頁，網址最後面的 gid=數字 就是該分頁的 gid。
  把「分頁名稱 → gid」填到下方 CONFIG["SHEETS"]（或在網頁左側欄修改）。

【試算表欄位格式】（第 1 列為標題，從第 2 列開始）
  A：股票代號   B：名稱   C：短均線天數   D：長均線天數

【自動排程（每天 13:20）】
  Streamlit 網頁只有人打開時才會執行，無法自行排程。兩個做法：
    (a) 繼續用原本的 Apps Script 排程（最簡單，那邊的觸發器不受影響）。
    (b) 之後若想完全搬到網頁端，可改用 GitHub Actions 的 cron 定時執行。
        需要時再跟我說，我幫你把掃描邏輯拆成可獨立執行的腳本。
================================================================================
"""

import io
import re
import time
import concurrent.futures
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import plotly.graph_objects as go
import streamlit as st

st.set_page_config(page_title="金虎男法則", layout="wide")

# ==============================================================================
# 0. 參數設定區（想調整都改這裡）
# ==============================================================================
CONFIG = {
    # 股票清單試算表（網址 /d/ 與 /edit 中間那一段）
    "SHEET_BASE": "https://docs.google.com/spreadsheets/d/1OGsbVKW-h8xwWq_9EO-W172WvdPbfDwjTx533WKaaX4",

    # 要掃描的分頁：{顯示名稱: gid}
    # ⚠️ 請把「請填gid」換成實際的 gid 數字（見上方說明）。
    # 不要放「訊號彙整」，那是輸出分頁。
    "SHEETS": {
        "工作表1": "https://docs.google.com/spreadsheets/d/1OGsbVKW-h8xwWq_9EO-W172WvdPbfDwjTx533WKaaX4/edit?gid=0#gid=0",
        "工作表10": "https://docs.google.com/spreadsheets/d/1OGsbVKW-h8xwWq_9EO-W172WvdPbfDwjTx533WKaaX4/edit?gid=319819318#gid=319819318",
        "工作表2": "https://docs.google.com/spreadsheets/d/1OGsbVKW-h8xwWq_9EO-W172WvdPbfDwjTx533WKaaX4/edit?gid=1779050796#gid=1779050796",
        "工作表3": "https://docs.google.com/spreadsheets/d/1OGsbVKW-h8xwWq_9EO-W172WvdPbfDwjTx533WKaaX4/edit?gid=462300633#gid=462300633",
    },

    # 歷史資料區間。長均線超過 200 日時改 "2y"。
    "HISTORY_RANGE": "1y",

    # 同時抓資料的執行緒數。Yahoo 若常擋請求，調小（例如 6）。
    "WORKERS": 45,

    # 試算表 CSV 快取秒數（按「清除快取」可強制重抓）。
    "CACHE_TTL": 120,

    # 「帶量」門檻：今日量 > 昨日量 × 此倍數，才算突破成立。
    # 想放寬改小（例如 1.0 = 只要比昨天多），想更嚴格改大（例如 1.5）。
    "VOLUME_MULTIPLIER": 1.2,

    # 是否要求「均線上揚」才算突破。True = 要；False = 不看均線方向。
    "REQUIRE_MA_UP": True,

    # 是否要求「帶量」才算突破。True = 要；False = 不看量。
    "REQUIRE_VOLUME": True,

    # 計算均線時，歷史根數要超過「均線天數 + 此值」才算資料足夠。
    "EXTRA_BARS": 10,

    # Discord 單則訊息字數上限（官方 2000，留緩衝）。
    "DISCORD_LIMIT": 1800,

    # K 線圖顯示最近幾根日線
    "CHART_BARS": 120,

    # 顏色關鍵字（訊號文字含這些字就上色）
    "RED_KEYS": ["突破"],
    "GREEN_KEYS": ["跌破"],
    "RED_COLOR": "#E74C3C",
    "GREEN_COLOR": "#27AE60",
    "SHORT_MA_COLOR": "#F39C12",   # 圖上短均線顏色
    "LONG_MA_COLOR": "#2980B9",    # 圖上長均線顏色
}

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
SYMBOL_CACHE = {}  # 記住每檔是 .TW（上市）還是 .TWO（上櫃），減少重試


# ==============================================================================
# 1. 讀取股票清單（Google 試算表公開 CSV）
# ==============================================================================
@st.cache_data(ttl=CONFIG["CACHE_TTL"], show_spinner=False)
def fetch_sheet_csv(base, gid):
    url = f"{base}/export?format=csv&gid={gid}"
    res = SESSION.get(url, timeout=15)
    res.raise_for_status()
    res.encoding = "utf-8"
    text = res.text
    # 沒公開時 Google 會回登入頁（HTML）
    if text.lstrip().startswith("<"):
        raise ValueError("讀到的是網頁而非 CSV，請確認試算表已設為「知道連結的任何人可檢視」且 gid 正確")
    return text


def to_int(v):
    try:
        return int(float(str(v).strip()))
    except Exception:
        return 0


def load_stocks(gid):
    """回傳 [{id, name, sP, lP}, ...]；只保留代號格式正確的列。"""
    text = fetch_sheet_csv(CONFIG["SHEET_BASE"], gid)
    df = pd.read_csv(io.StringIO(text), dtype=str).fillna("")
    stocks = []
    for _, row in df.iterrows():
        if len(row) < 4:
            continue
        sid = str(row.iloc[0]).strip()
        if not re.fullmatch(r"\d{4,6}[A-Za-z]?", sid):
            continue
        stocks.append({
            "id": sid,
            "name": str(row.iloc[1]).strip(),
            "sP": to_int(row.iloc[2]),
            "lP": to_int(row.iloc[3]),
        })
    return stocks


# ==============================================================================
# 2. 抓 Yahoo Finance 歷史資料（最新一天排在最前面）
# ==============================================================================
def get_history(sid):
    order = [".TW", ".TWO"]
    if sid in SYMBOL_CACHE:
        cached = SYMBOL_CACHE[sid]
        order = [cached] + [s for s in order if s != cached]

    for sfx in order:
        try:
            url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sid}{sfx}"
                   f"?range={CONFIG['HISTORY_RANGE']}&interval=1d")
            res = SESSION.get(url, timeout=10)
            if res.status_code != 200:
                continue
            q = res.json()["chart"]["result"][0]["indicators"]["quote"][0]
            cl, hi, lo = q.get("close", []), q.get("high", []), q.get("low", [])
            op, vo = q.get("open", []), q.get("volume", [])
            ts = res.json()["chart"]["result"][0].get("timestamp", [])
            tz8 = timezone(timedelta(hours=8))

            closes, highs, lows, opens, vols, dates = [], [], [], [], [], []
            for i in range(len(cl) - 1, -1, -1):  # 由新到舊
                if cl[i] is not None and hi[i] is not None and lo[i] is not None:
                    closes.append(float(cl[i]))
                    highs.append(float(hi[i]))
                    lows.append(float(lo[i]))
                    opens.append(float(op[i]) if i < len(op) and op[i] is not None else float(cl[i]))
                    vols.append(float(vo[i]) if i < len(vo) and vo[i] is not None else 0.0)
                    dates.append(datetime.fromtimestamp(ts[i], tz8).strftime("%Y-%m-%d") if i < len(ts) else "")
            if not closes:
                continue
            SYMBOL_CACHE[sid] = sfx
            return {"closes": closes, "highs": highs, "lows": lows, "opens": opens, "vols": vols, "dates": dates}
        except Exception:
            continue
    return None


# ==============================================================================
# 3. 核心計算：突破（帶量 + 均線上揚）／跌破（只看價位）
# ==============================================================================
def calc_metrics(s_p, l_p, h):
    closes, vols = h["closes"], h["vols"]
    max_p = max(s_p, l_p)
    if max_p <= 0 or len(closes) < max_p + CONFIG["EXTRA_BARS"]:
        return {"price": "資料/參數不足", "signal": "", "vol": ""}

    # 索引 0 = 今日（最新），1 = 昨日
    t_close, y_close = closes[0], closes[1]
    t_vol, y_vol = vols[0], vols[1]
    is_vol_up = t_vol > y_vol * CONFIG["VOLUME_MULTIPLIER"]   # 帶量

    def get_ma(period, offset=0):
        if period <= 0 or len(closes) < offset + period:
            return 0.0
        return sum(closes[offset:offset + period]) / period

    periods = []
    if s_p > 0:
        periods.append(("短", s_p))
    if l_p > 0:
        periods.append(("長", l_p))

    signals = []
    has_breakout = False

    for kind, d in periods:
        if len(closes) < d + CONFIG["EXTRA_BARS"]:
            continue
        t_ma, y_ma = get_ma(d, 0), get_ma(d, 1)
        label = f"{kind}({d}MA:{t_ma:.2f})"

        # -------- 突破：由下往上穿越均線 + 帶量 + 均線上揚 --------
        crossed_up = (y_close < y_ma) and (t_close > t_ma)
        ma_up = t_ma > y_ma
        if (crossed_up
                and (ma_up or not CONFIG["REQUIRE_MA_UP"])
                and (is_vol_up or not CONFIG["REQUIRE_VOLUME"])):
            signals.append(f"🚀突破{label}⬆️")
            has_breakout = True

        # -------- 跌破：只看價位（昨收在均線上 → 今收跌到均線下）--------
        if (y_close >= y_ma) and (t_close < t_ma):
            signals.append(f"📉跌破{label}")

    price = f"{t_close:.2f}"
    if not signals:
        return {"price": price, "signal": "", "vol": ""}

    # 量能欄：只在有突破時顯示（跌破不看量）
    vol_tag = "🔴量增(>%.1f倍)" % CONFIG["VOLUME_MULTIPLIER"] if (has_breakout and is_vol_up) else ""
    return {"price": price, "signal": " + ".join(signals), "vol": vol_tag}


def scan_one(stock):
    """回傳 (結果列, 歷史資料)；只有有訊號的才保留歷史資料（用來畫圖）。"""
    row = {"代號": stock["id"], "名稱": stock["name"], "短參數": stock["sP"] or "",
           "長參數": stock["lP"] or "", "現價": "", "訊號": "", "量能": ""}
    hist = None
    try:
        h = get_history(stock["id"])
        if h is None:
            row["現價"] = "API錯誤"
            return row, None
        r = calc_metrics(stock["sP"], stock["lP"], h)
        row["現價"], row["訊號"], row["量能"] = r["price"], r["signal"], r["vol"]
        if r["signal"]:
            hist = h
    except Exception:
        row["現價"] = "計算錯誤"
    return row, hist


def run_scan(stocks, progress, label):
    rows = [None] * len(stocks)
    hists = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=CONFIG["WORKERS"]) as ex:
        futs = {ex.submit(scan_one, s): i for i, s in enumerate(stocks)}
        for n, f in enumerate(concurrent.futures.as_completed(futs), 1):
            row, hist = f.result()
            rows[futs[f]] = row
            if hist is not None:
                hists[row["代號"]] = hist
            progress.progress(n / len(stocks), text=f"{label}：{n}/{len(stocks)}")
    return pd.DataFrame(rows), hists


# ==============================================================================
# 4. 顯示與 Discord 推播
# ==============================================================================
def color_row(row):
    s = str(row["訊號"])
    if any(k in s for k in CONFIG["RED_KEYS"]):
        style = f"color: {CONFIG['RED_COLOR']}; font-weight: bold"
    elif any(k in s for k in CONFIG["GREEN_KEYS"]):
        style = f"color: {CONFIG['GREEN_COLOR']}; font-weight: bold"
    else:
        style = "font-weight: bold"
    return [style] * len(row)


def show_signals(df_sig):
    if df_sig.empty:
        st.info("沒有觸發訊號的標的。")
        return
    st.dataframe(df_sig.style.apply(color_row, axis=1),
                 use_container_width=True, hide_index=True)


def make_chart(hist, title, s_p, l_p):
    """K 線 + 短/長均線（紅漲綠跌，台股習慣）。hist 為由新到舊，這裡轉成由舊到新。"""
    closes = hist["closes"]
    n = min(CONFIG["CHART_BARS"], len(closes))
    idx = list(range(n - 1, -1, -1))  # 由舊到新
    x = [hist["dates"][i] for i in idx]

    fig = go.Figure()
    fig.add_trace(go.Candlestick(
        x=x,
        open=[hist["opens"][i] for i in idx], high=[hist["highs"][i] for i in idx],
        low=[hist["lows"][i] for i in idx], close=[closes[i] for i in idx],
        increasing_line_color=CONFIG["RED_COLOR"], decreasing_line_color=CONFIG["GREEN_COLOR"],
        name="K線"))
    for kind, d, color in (("短", s_p, CONFIG["SHORT_MA_COLOR"]), ("長", l_p, CONFIG["LONG_MA_COLOR"])):
        if d and d > 0:
            ma = [sum(closes[i:i + d]) / d if len(closes) >= i + d else None for i in idx]
            fig.add_trace(go.Scatter(x=x, y=ma, mode="lines", name=f"{kind}{d}MA",
                                     line=dict(color=color, width=2)))
    fig.update_layout(title=title, height=440, xaxis_rangeslider_visible=False,
                      margin=dict(l=10, r=10, t=50, b=10),
                      legend=dict(orientation="h", y=1.08))
    fig.update_xaxes(type="category", nticks=10)  # 略過休市日，不留空隙
    return fig


def show_chart(df_sig, hists, key):
    """選一檔有訊號的股票，顯示 K 線與均線。"""
    if df_sig.empty:
        return
    options = [f"{r['代號']} {r['名稱']}" for _, r in df_sig.iterrows()]
    pick = st.selectbox("查看 K 線圖", options, key=f"pick_{key}")
    row = df_sig.iloc[options.index(pick)]
    hist = hists.get(str(row["代號"]))
    if hist is None:
        st.info("沒有這檔的歷史資料。")
        return
    st.plotly_chart(make_chart(hist, pick, to_int(row["短參數"]), to_int(row["長參數"])),
                    use_container_width=True, key=f"chart_{key}")


def get_webhook():
    try:
        return st.secrets.get("DISCORD_WEBHOOK_URL", "")
    except Exception:
        return ""


def send_discord(msg):
    url = get_webhook()
    if not url:
        return False
    try:
        r = SESSION.post(url, json={"content": msg}, timeout=10)
        return r.status_code in (200, 204)
    except Exception:
        return False


def push_discord(df_sig):
    date_str = datetime.now().strftime("%Y/%m/%d %H:%M")
    if df_sig.empty:
        return send_discord(f"📊 **【金唬男法則 - 選股訊號日報】** ({date_str})\n今日未產生觸發訊號標的。")

    msg = (f"📊 **【金唬男法則 - 選股訊號日報】** ({date_str})\n"
           f"🎯 符合條件：**{len(df_sig)}** 檔\n-----------------------------------\n")
    ok = True
    for _, r in df_sig.iterrows():
        vol = f" | {r['量能']}" if r["量能"] else ""
        item = f"**{r['代號']} {r['名稱']}** | 現價：{r['現價']}{vol}\n└ {r['訊號']}\n-----------------------------------\n"
        if len(msg) + len(item) > CONFIG["DISCORD_LIMIT"]:
            ok = send_discord(msg) and ok
            msg = ""
        msg += item
    if msg:
        ok = send_discord(msg) and ok
    return ok


# ==============================================================================
# 5. 網頁介面
# ==============================================================================
st.title("金虎男法則（網頁版）")
st.caption(f"{datetime.now().strftime('%Y-%m-%d %H:%M')}｜突破（帶量＋均線上揚）／跌破｜資料來源 Yahoo Finance")

# ---- 左側欄：分頁設定 ----
with st.sidebar:
    st.header("分頁設定")
    st.caption("每行一個分頁，格式：名稱,gid")
    default_text = "\n".join(f"{k},{v}" for k, v in CONFIG["SHEETS"].items())
    sheets_text = st.text_area("要掃描的分頁", value=default_text, height=140)
    auto_push = st.checkbox("掃描完成後自動推播 Discord", value=False)
    if st.button("清除快取"):
        st.cache_data.clear()
        SYMBOL_CACHE.clear()
        st.session_state.pop("gt_results", None)
        st.rerun()

sheets = {}
for line in sheets_text.splitlines():
    if "," in line:
        name, gid = [x.strip() for x in line.split(",", 1)]
        if name and gid.isdigit():
            sheets[name] = gid

if not sheets:
    st.warning("請先在左側（或 CONFIG['SHEETS']）填入分頁名稱與正確的 gid 數字。")

col1, col2 = st.columns(2)
do_scan = col1.button("🚀 掃描全部分頁", type="primary", use_container_width=True, disabled=not sheets)
do_push = col2.button("📢 推播目前結果到 Discord", use_container_width=True)

if do_scan:
    results = {}
    hists_all = {}
    errors = []
    for name, gid in sheets.items():
        try:
            stocks = load_stocks(gid)
        except Exception as e:
            errors.append(f"{name}：{e}")
            continue
        if not stocks:
            errors.append(f"{name}：沒有讀到有效的股票代號")
            continue
        bar = st.progress(0.0, text=f"{name}：準備中…")
        results[name], h_part = run_scan(stocks, bar, name)
        hists_all.update(h_part)
        bar.empty()
    st.session_state["gt_results"] = results
    st.session_state["gt_hist"] = hists_all
    st.session_state["gt_time"] = datetime.now().strftime("%H:%M:%S")
    for e in errors:
        st.error(e)

    if auto_push and results:
        all_sig = pd.concat([d[d["訊號"] != ""] for d in results.values()], ignore_index=True)
        st.success("已推播 Discord") if push_discord(all_sig) else st.warning("Discord 推播失敗，請確認 Secrets 的 DISCORD_WEBHOOK_URL")

results = st.session_state.get("gt_results", {})
hists = st.session_state.get("gt_hist", {})

if do_push:
    if not results:
        st.warning("請先掃描。")
    else:
        all_sig = pd.concat([d[d["訊號"] != ""] for d in results.values()], ignore_index=True)
        st.success("已推播 Discord") if push_discord(all_sig) else st.warning("Discord 推播失敗，請確認 Secrets 的 DISCORD_WEBHOOK_URL")

if results:
    st.success(f"✅ 校準完畢（{st.session_state.get('gt_time', '')}）")
    tab_names = ["訊號彙整"] + list(results.keys())
    tabs = st.tabs(tab_names)

    # 訊號彙整：所有分頁有訊號的標的
    with tabs[0]:
        frames = []
        for name, d in results.items():
            sig = d[d["訊號"] != ""].copy()
            sig.insert(0, "分頁", name)
            frames.append(sig)
        summary = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        st.metric("符合條件", f"{len(summary)} 檔")
        show_signals(summary)
        show_chart(summary, hists, "summary")

    # 各分頁明細
    for i, (name, d) in enumerate(results.items(), start=1):
        with tabs[i]:
            sig = d[d["訊號"] != ""]
            failed = d[d["現價"].isin(["API錯誤", "計算錯誤", "資料/參數不足"])]
            c1, c2, c3 = st.columns(3)
            c1.metric("總檔數", len(d))
            c2.metric("有訊號", len(sig))
            c3.metric("抓取失敗/參數不足", len(failed))
            show_signals(sig)
            show_chart(sig, hists, name)
            if not failed.empty:
                with st.expander("查看失敗或參數不足的標的"):
                    st.dataframe(failed, use_container_width=True, hide_index=True)
else:
    st.info("按「掃描全部分頁」開始。")

st.markdown("---")
st.caption("僅供學習監控。投資有風險，請獨立判斷並自負盈虧。")
