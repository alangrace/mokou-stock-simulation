"""全市场候选筛选：新浪快照 + 行业映射 + 日 K 打分（纯标准库）。

职责边界：

- 只负责「把全市场变成可打分的候选列表」，不管池子、不管下单；
- 粗筛尽量便宜（只打一次分页快照），贵的日 K 只在粗筛通过后才拉；
- 阈值全部由调用方传入，模块内不写死策略参数。

数据源：

- 全市场快照：新浪 ``Market_Center.getHQNodeData``（分页，约 8 秒覆盖 5500+ 只）
- 行业分类：新浪 ``getHQNodes``（48 个行业节点，约 6 秒，带磁盘缓存）
- 日 K：复用 ``market.MarketClient`` 的三级回退链（东财 → 腾讯 → 新浪）
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime
from statistics import fmean
from typing import Any

from .config import DATA_DIR, TZ
from .indicators import compute
from .market import MarketClient, MarketError, _UA
from .planner import score_candidate

SINA_NODE_URL = (
    "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData"
)
SINA_NODES_URL = (
    "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodes"
)
SINA_HEADERS = {"User-Agent": _UA, "Referer": "https://finance.sina.com.cn"}
INDUSTRY_CACHE = DATA_DIR / "industry_map.json"

# 各数据源行业名 → 统一行业名（用于同行业上限，跨源一致）
#
# 三个来源：
# - 申万一级（31 个，轮动层实际使用的分类，覆盖 100%）
# - 新浪行业（48 个，历史遗留/兜底）
# - 计划文件里人手写的行业名
SECTOR_CANON = {
    # ---- 申万一级 31 个 ----
    "煤炭": "煤炭",
    "石油石化": "石化",
    "基础化工": "化工",
    "钢铁": "钢铁",
    "有色金属": "有色",
    "电子": "电子",
    "汽车": "汽车",
    "家用电器": "家电",
    "食品饮料": "食品饮料",
    "纺织服饰": "纺织服装",
    "轻工制造": "轻工",
    "医药生物": "医药",
    "公用事业": "公用事业",
    "交通运输": "交运",
    "房地产": "房地产",
    "商贸零售": "消费",
    "社会服务": "消费",
    "银行": "金融",
    "非银金融": "金融",
    "建筑材料": "建材",
    "建筑装饰": "建筑",
    "电力设备": "电力设备",
    "机械设备": "机械",
    "国防军工": "军工",
    "计算机": "计算机",
    "传媒": "传媒",
    "通信": "通信",
    "美容护理": "消费",
    "农林牧渔": "农业",
    "环保": "公用事业",
    "综合": "其他",
    # ---- 新浪 48 个（历史口径） ----
    "金融行业": "金融",
    "银行": "金融",
    "保险": "金融",
    "券商": "金融",
    "互联网券商": "金融",
    "电力行业": "电力",
    "发电设备": "电力",
    "煤炭行业": "煤炭",
    "石油行业": "石化",
    "化工行业": "化工",
    "化纤行业": "化工",
    "食品行业": "食品饮料",
    "酿酒行业": "食品饮料",
    "食品饮料": "食品饮料",
    "白酒": "食品饮料",
    "生物制药": "医药",
    "医疗器械": "医药",
    "医药": "医药",
    "供水供气": "公用事业",
    "公用事业": "公用事业",
    "环保行业": "公用事业",
    "公路桥梁": "建筑",
    "建筑建材": "建筑",
    "建筑": "建筑",
    "房地产": "房地产",
    "交通运输": "交运",
    "有色金属": "有色",
    "有色": "有色",
    "钢铁行业": "钢铁",
    "农林牧渔": "农业",
    "农药化肥": "农业",
    "汽车制造": "汽车",
    "摩托车": "汽车",
    "汽车": "汽车",
    "家电行业": "家电",
    "电器行业": "家电",
    "家电": "家电",
    "电子器件": "电子",
    "电子信息": "电子",
    "仪器仪表": "电子",
    "电子": "电子",
    "机械行业": "机械",
    "纺织机械": "机械",
    "船舶制造": "机械",
    "飞机制造": "机械",
    "纺织行业": "纺织服装",
    "服装鞋类": "纺织服装",
    "商业百货": "消费",
    "酒店旅游": "消费",
    "传媒娱乐": "传媒",
    "水泥行业": "建材",
    "玻璃行业": "建材",
    "陶瓷行业": "建材",
    "造纸行业": "造纸包装",
    "印刷包装": "造纸包装",
    "塑料制品": "化工",
    "物资外贸": "消费",
    "开发区": "房地产",
    "其它行业": "其他",
    "综合行业": "其他",
    "家具行业": "消费",
}


def canonical_sector(raw: Any) -> str:
    """把计划/申万/新浪三套行业名收敛成同一套；未知行业原样返回。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    return SECTOR_CANON.get(text, text)


def _fetch_json(url: str, timeout: float = 20.0) -> Any:
    last: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=SINA_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001 - 外部不可信输入，统一重试
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise MarketError(f"新浪接口失败: {type(last).__name__}: {last}")


def market_snapshot(pages: int = 60, num: int = 100) -> list[dict]:
    """拉全市场快照（按代码排序分页，约 8 秒）。"""
    rows: list[dict] = []
    for page in range(1, pages + 1):
        query = urllib.parse.urlencode(
            {"page": page, "num": num, "sort": "symbol", "asc": 1, "node": "hs_a", "symbol": "", "_s_r_a": "page"}
        )
        try:
            chunk = _fetch_json(f"{SINA_NODE_URL}?{query}")
        except MarketError:
            if rows:
                break
            raise
        if not isinstance(chunk, list) or not chunk:
            break
        rows.extend(item for item in chunk if isinstance(item, dict))
        if len(chunk) < num:
            break
    return rows


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def industry_map(*, refresh: bool = False) -> dict[str, str]:
    """股票代码 → 新浪行业名；按天缓存到 data/industry_map.json。"""
    today = datetime.now(TZ).date().isoformat()
    if not refresh and INDUSTRY_CACHE.exists():
        try:
            cached = json.loads(INDUSTRY_CACHE.read_text(encoding="utf-8"))
            if cached.get("date") == today and isinstance(cached.get("map"), dict):
                return {str(k): str(v) for k, v in cached["map"].items()}
        except (OSError, ValueError):
            pass
    tree = _fetch_json(SINA_NODES_URL)
    # 用「申万行业」（31 个一级行业）而不是「新浪行业」（48 个）：
    # 实测申万覆盖粗筛池 243/243 = 100%，新浪行业只有 77%（新股、次新、部分主板缺失）。
    nodes = _find_node(tree, "申万行业")
    mapping: dict[str, str] = {}
    for item in (nodes or []):
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        industry, node_id = str(item[0]), str(item[2])
        page = 1
        while True:
            query = urllib.parse.urlencode(
                {"page": page, "num": 100, "sort": "symbol", "asc": 1, "node": node_id, "symbol": "", "_s_r_a": "page"}
            )
            try:
                rows = _fetch_json(f"{SINA_NODE_URL}?{query}")
            except MarketError:
                break
            if not isinstance(rows, list) or not rows:
                break
            for row in rows:
                if isinstance(row, dict) and row.get("code"):
                    mapping[str(row["code"])] = industry
            if len(rows) < 100:
                break
            page += 1
    try:
        INDUSTRY_CACHE.write_text(
            json.dumps({"date": today, "map": mapping}, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass
    return mapping


def _find_node(node: Any, label: str) -> list | None:
    if isinstance(node, list):
        if node and node[0] == label:
            return node[1] if len(node) > 1 and isinstance(node[1], list) else None
        for child in node:
            found = _find_node(child, label)
            if found:
                return found
    return None


def coarse_filter(
    rows: list[dict],
    *,
    min_mktcap_wan: float = 5_000_000.0,
    min_price: float = 3.0,
    main_board_only: bool = True,
) -> list[dict]:
    """便宜的粗筛：只看快照字段，不打日 K。

    - 主板（60/00 开头），排除科创/创业/北交所；
    - 排除 ST / *ST / 退市整理；
    - 总市值 ≥ ``min_mktcap_wan`` 万元（默认 500 亿）；
    - 现价 ≥ ``min_price``。
    """
    out: list[dict] = []
    for row in rows:
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not code or not name:
            continue
        if main_board_only and not (code.startswith("60") or code.startswith("00")):
            continue
        if "ST" in name.upper() or "退" in name:
            continue
        if _num(row.get("mktcap")) < min_mktcap_wan:
            continue
        price = _num(row.get("settlement")) or _num(row.get("trade"))
        if price < min_price:
            continue
        out.append({"code": code, "name": name, "price": price, "raw": row})
    return out


def score_symbols(
    candidates: list[dict],
    market: MarketClient,
    sectors: dict[str, str],
    *,
    min_amt20_yi: float = 3.0,
    min_bars: int = 70,
    kline_limit: int = 140,
) -> list[dict]:
    """对粗筛结果拉日 K 打分；失败的票跳过，不阻塞整轮。"""
    out: list[dict] = []
    for item in candidates:
        code = item["code"]
        try:
            bars = market.kline(code, 101, kline_limit)
        except MarketError:
            continue
        if len(bars) < min_bars:
            continue
        # bar.volume 单位是「手」，成交额(元) = 手 × 100 股/手 × 价格
        amt20 = fmean(bar.volume * 100.0 * bar.close for bar in bars[-20:]) / 1e8
        if amt20 < min_amt20_yi:
            continue
        try:
            ind = compute(bars)
        except ValueError:
            continue
        quote = {"price": bars[-1].close, "change_pct": bars[-1].pct_chg}
        score, reasons = score_candidate(ind, quote, {"code": code, "name": item["name"]})
        out.append(
            {
                "code": code,
                "name": item["name"],
                "sector": sectors.get(code, ""),
                "score": score,
                "price": round(bars[-1].close, 3),
                "rsi6": ind.get("rsi6"),
                "above_ma20": bool(ind.get("above_ma20")),
                "above_ma60": bool(ind.get("ma60") and bars[-1].close > ind["ma60"]),
                "pct_20d": ind.get("pct_20d"),
                "pos_20d": ind.get("pos_20d"),
                "atr_pct": ind.get("atr_pct"),
                "amt20_yi": round(amt20, 2),
                "reasons": reasons,
            }
        )
    return out


def scan(
    market: MarketClient | None = None,
    *,
    min_mktcap_wan: float = 5_000_000.0,
    min_amt20_yi: float = 3.0,
    min_price: float = 3.0,
    refresh_industry: bool = False,
    verbose: bool = False,
) -> dict:
    """完整扫描：快照 → 粗筛 → 日 K 打分 → 返回带指标的候选列表。"""
    started = time.time()
    market = market or MarketClient()
    rows = market_snapshot()
    sectors = industry_map(refresh=refresh_industry)
    coarse = coarse_filter(rows, min_mktcap_wan=min_mktcap_wan, min_price=min_price)
    scored = score_symbols(coarse, market, sectors, min_amt20_yi=min_amt20_yi)
    elapsed = round(time.time() - started, 1)
    if verbose:
        print(
            f"扫描：全市场 {len(rows)} 只 → 粗筛 {len(coarse)} 只 → 有效打分 {len(scored)} 只"
            f"（{elapsed}s）"
        )
    return {
        "scanned": len(rows),
        "coarse": len(coarse),
        "scored": scored,
        "elapsed": elapsed,
        "as_of": datetime.now(TZ).isoformat(timespec="seconds"),
    }
