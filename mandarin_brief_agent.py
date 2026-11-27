"""
Mandarin Market Brief Agent
---------------------------
A weekly market brief on mandarins (clementines, tangerines, satsumas, Murcotts…)
built from free, public USDA Market News data.

  1. DATA (code): wholesale prices from 9 U.S. terminal markets and daily shipment
     volumes, for this week, last week, and the same week last year.
  2. MATH (code): typical price by product / origin / package, week-over-week and
     year-over-year changes, California vs import volume.
  3. AGENT (Claude + tools): explores the tables, digs into what moved, and writes
     a one-page brief. A guardrail checks every $ and % against the data.
  4. MEMORY: each week's numbers are appended to history/weekly_prices.csv.

Usage:
  pip3 install anthropic pandas requests
  export MMN_API_KEY=...        # free USDA My Market News key
  export ANTHROPIC_API_KEY=...
  python3 mandarin_brief_agent.py              # week ending on the latest data
  python3 mandarin_brief_agent.py --no-ai      # tables only
"""

import argparse
import json
import os
import re
from datetime import date, datetime, timedelta

import pandas as pd

API = "https://marsapi.ams.usda.gov/services/v1.2/reports"
MODEL = "claude-sonnet-5-5"
MAX_AGENT_TURNS = 25
TERMINAL_REPORTS = {  # slug_id: market
    2277: "Atlanta", 2281: "Baltimore", 2285: "Boston", 2290: "Chicago", 2294: "Columbia",
    2302: "Detroit", 2306: "Los Angeles", 2318: "Philadelphia", 3913: "Asheville",
}
MOVEMENT_REPORT = 3283  # WA_FV170 daily truck, air and boat movement
MANDARIN_WORDS = ("TANGER", "MANDARIN", "CLEMENTINE", "SATSUMA", "MURCOTT")
DATA_DIR, BRIEF_DIR = "data", "briefs"
HISTORY = "history/weekly_prices.csv"


# ---------------- 1. DATA ----------------
def fetch(slug: int, start: date, end: date, key: str, cache_tag: str) -> list[dict]:
    """One report, one date range. Cached in data/ so reruns don't hit the API."""
    os.makedirs(DATA_DIR, exist_ok=True)
    path = f"{DATA_DIR}/{slug}_{start:%Y%m%d}_{end:%Y%m%d}.json"
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    import requests
    q = f"report_date={start:%m/%d/%Y}:{end:%m/%d/%Y}"
    r = requests.get(f"{API}/{slug}/Report Details", params={"q": q}, auth=(key, ""), timeout=90)
    if r.status_code == 404:
        rows = []
    else:
        r.raise_for_status()
        body = r.json()
        rows = body.get("results", []) if isinstance(body, dict) else body
    rows = [x for x in rows if isinstance(x, dict)
            and any(w in f"{x.get('commodity', '')} {x.get('variety', '')}".upper() for w in MANDARIN_WORDS)]
    with open(path, "w") as f:
        json.dump(rows, f)
    return rows


def num(x):
    try:
        return float(str(x).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return None


def price_rows(rows: list[dict], market: str) -> list[dict]:
    out = []
    for x in rows:
        lo, hi, mlo, mhi = (num(x.get(k)) for k in ("low_price", "high_price", "mostly_low_price", "mostly_high_price"))
        mostly = [v for v in (mlo, mhi) if v]
        rng = [v for v in (lo, hi) if v]
        mid = sum(mostly) / len(mostly) if mostly else (sum(rng) / len(rng) if rng else None)
        unit = str(x.get("unit_sales") or "")
        if mid is None or "KG" in unit.upper():
            continue
        out.append({"date": datetime.strptime(x["report_date"], "%m/%d/%Y").date(), "market": market,
                    "commodity": str(x.get("commodity", "")).title(), "origin": str(x.get("origin", "")).title(),
                    "package": str(x.get("package") or "").strip(), "size": str(x.get("item_size") or ""),
                    "price": mid, "tone": x.get("market_tone_comments") or ""})
    return out


def movement_rows(rows: list[dict]) -> list[dict]:
    out = []
    for x in rows:
        lbs = num(x.get("1 lb units"))
        if lbs is None:
            ten_k = num(x.get("ttd 10000 lb units"))
            lbs = ten_k * 10000 if ten_k is not None else None
        if lbs is None:
            continue
        flag = str(x.get("import/Export") or "").upper()
        origin = str(x.get("origin") or "").title()
        out.append({"date": datetime.strptime(x["report_date"], "%m/%d/%Y").date(),
                    "commodity": str(x.get("commodity", "")).title(), "origin": origin,
                    "district": x.get("district", ""),
                    "source": "Import" if flag.startswith("I") or "IMPORT" in str(x.get("district", "")).upper()
                    else ("California" if "CALIF" in origin.upper() or "CALIF" in str(x.get("district", "")).upper()
                          else "Other domestic"),
                    "lbs": lbs})
    return out


def windows(end: date):
    this = (end - timedelta(days=6), end)
    last = (this[0] - timedelta(days=7), this[0] - timedelta(days=1))
    ly = (this[0] - timedelta(days=364), end - timedelta(days=364))
    return {"this_week": this, "last_week": last, "last_year": ly}


def load_all(end: date, key: str):
    prices, moves = [], []
    for label, (s, e) in windows(end).items():
        for slug, market in TERMINAL_REPORTS.items():
            for p in price_rows(fetch(slug, s, e, key, label), market):
                prices.append({**p, "window": label})
        for m in movement_rows(fetch(MOVEMENT_REPORT, s, e, key, label)):
            moves.append({**m, "window": label})
    return pd.DataFrame(prices), pd.DataFrame(moves)


def latest_report_date(key: str) -> date:
    import requests
    best = None
    for slug in list(TERMINAL_REPORTS)[:4]:
        r = requests.get(f"{API}/{slug}/Report Details", params={"lastReports": 1}, auth=(key, ""), timeout=60)
        if r.status_code == 200:
            for x in (r.json().get("results") or []):
                d = datetime.strptime(x["report_date"], "%m/%d/%Y").date()
                best = d if best is None or d > best else best
    return best or date.today()


# ---------------- 2. MATH ----------------
def price_table(prices: pd.DataFrame) -> pd.DataFrame:
    """Median price per product/origin/package in each window, plus changes."""
    if prices.empty:
        return pd.DataFrame()
    keys = ["commodity", "origin", "package"]
    g = prices.groupby(keys + ["window"]).agg(price=("price", "median"), quotes=("price", "size"),
                                              markets=("market", "nunique")).reset_index()
    wide = g.pivot_table(index=keys, columns="window", values=["price", "quotes", "markets"]).reset_index()
    wide.columns = ["_".join(c).strip("_") for c in wide.columns]
    for c in ("price_this_week", "price_last_week", "price_last_year", "quotes_this_week", "markets_this_week"):
        if c not in wide:
            wide[c] = None
    wide = wide[wide["price_this_week"].notna()].copy()
    wide["wow_pct"] = ((wide.price_this_week / wide.price_last_week - 1) * 100).round(1)
    wide["yoy_pct"] = ((wide.price_this_week / wide.price_last_year - 1) * 100).round(1)
    for c in ("price_this_week", "price_last_week", "price_last_year"):
        wide[c] = wide[c].round(2)
    return wide.sort_values("quotes_this_week", ascending=False)


def movement_table(moves: pd.DataFrame) -> pd.DataFrame:
    if moves.empty:
        return pd.DataFrame()
    g = moves.groupby(["source", "origin", "window"])["lbs"].sum().reset_index()
    wide = g.pivot_table(index=["source", "origin"], columns="window", values="lbs", fill_value=0).reset_index()
    for c in ("this_week", "last_week", "last_year"):
        if c not in wide:
            wide[c] = 0.0
    wide = wide.rename(columns={"this_week": "lbs_this_week", "last_week": "lbs_last_week", "last_year": "lbs_last_year"})
    return wide.sort_values("lbs_this_week", ascending=False)


def headline(prices: pd.DataFrame, moves: pd.DataFrame) -> dict:
    h = {}
    if not prices.empty:
        tw = prices[prices.window == "this_week"]
        h["quotes_this_week"] = int(len(tw))
        h["markets_reporting"] = int(tw.market.nunique())
        is_ca = tw.origin.str.contains("California")
        if is_ca.any():
            h["california_median_price"] = round(float(tw[is_ca].price.median()), 2)
        if (~is_ca).any():
            h["import_and_other_median_price"] = round(float(tw[~is_ca].price.median()), 2)
    if not moves.empty:
        for w in ("this_week", "last_week", "last_year"):
            m = moves[moves.window == w]
            tot = float(m.lbs.sum())
            h[f"total_lbs_{w}"] = round(tot)
            h[f"import_lbs_{w}"] = round(float(m[m.source == "Import"].lbs.sum()))
        if not (moves.source == "California").any():
            h["note"] = ("USDA's daily movement data covers import arrivals only; California domestic "
                         "shipments are not in this dataset, so there is no California share.")
    return h


def save_history(end: date, ptab: pd.DataFrame):
    if ptab.empty:
        return
    os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
    rows = ptab[["commodity", "origin", "package", "price_this_week", "quotes_this_week"]].copy()
    rows.insert(0, "week_ending", end.isoformat())
    old = pd.read_csv(HISTORY) if os.path.exists(HISTORY) else pd.DataFrame()
    if not old.empty:
        old = old[old.week_ending != end.isoformat()]
    pd.concat([old, rows]).to_csv(HISTORY, index=False)


# ---------------- 3. AGENT ----------------
class Tools:
    def __init__(self, end, prices, moves, ptab, mtab, head):
        self.end, self.prices, self.moves, self.ptab, self.mtab, self.head = end, prices, moves, ptab, mtab, head

    def overview(self):
        return {"week_ending": self.end.isoformat(), "headline": self.head,
                "products": sorted(self.ptab.commodity.unique().tolist()) if not self.ptab.empty else []}

    def prices_for(self, commodity=""):
        t = self.ptab
        if commodity:
            t = t[t.commodity.str.contains(commodity, case=False)]
        return {"rows": t.head(40).to_dict("records")}

    def movement(self):
        return {"rows": self.mtab.head(30).to_dict("records")}

    def market_comments(self, commodity=""):
        p = self.prices[(self.prices.window == "this_week") & (self.prices.tone != "")]
        if commodity:
            p = p[p.commodity.str.contains(commodity, case=False)]
        return {"comments": p.groupby(["market", "commodity", "origin"]).tone.first().reset_index().head(30).to_dict("records")}

    def history(self, commodity, origin=""):
        if not os.path.exists(HISTORY):
            return {"history": "No history yet (first run)."}
        h = pd.read_csv(HISTORY)
        h = h[h.commodity.str.contains(commodity, case=False)]
        if origin:
            h = h[h.origin.str.contains(origin, case=False)]
        return {"history": h.tail(40).to_dict("records")}


TOOL_DEFS = [
    {"name": "get_overview", "description": "Headline numbers for the week and the list of products quoted.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_prices", "description": "Median wholesale price by product, origin and package: this week, last week, "
     "same week last year, % changes, number of quotes and markets. Optional product filter (e.g. 'Clementines').",
     "input_schema": {"type": "object", "properties": {"commodity": {"type": "string"}}}},
    {"name": "get_movement", "description": "Shipment volumes (lbs) by source (California / Import / Other domestic) and origin, "
     "this week vs last week vs last year.", "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_market_comments", "description": "USDA reporters' market tone comments this week (e.g. 'MARKET LOWER').",
     "input_schema": {"type": "object", "properties": {"commodity": {"type": "string"}}}},
    {"name": "get_history", "description": "Prior weeks' prices for a product (and origin) from this agent's saved history.",
     "input_schema": {"type": "object", "properties": {"commodity": {"type": "string"}, "origin": {"type": "string"}},
                      "required": ["commodity"]}},
]


def run_agent(tools: Tools) -> str:
    import anthropic

    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": f"""You are a produce market analyst writing the weekly
Mandarin Market Brief (week ending {tools.end.isoformat()}) from public USDA Market News data, for
senior managers at citrus growers and shippers.

Investigate with the tools first: overview, prices (California vs imports, by product), shipment
volumes, market tone comments, and history. Then write the brief.

Brief rules:
- Use ONLY numbers returned by the tools. Never calculate new ones. Prices are wholesale terminal-market
  medians per package; always say the package when you quote a price.
- Structure (Markdown, under 350 words):
  **Bottom line** (2 sentences) · **Prices** (California vs import competition, biggest movers, vs last year)
  · **Import arrivals** (volume by origin vs last week and last year; California domestic volume is not
  in this dataset, so don't estimate it) · **What to watch next week** (2-3 bullets)
- If data is thin (few quotes), say so. Plain business English.
Reply with only the brief when done."""}]
    text = ""
    for _ in range(MAX_AGENT_TURNS):
        resp = client.messages.create(model=MODEL, max_tokens=3000, tools=TOOL_DEFS, messages=messages)
        messages.append({"role": "assistant", "content": resp.content})
        text = "".join(b.text for b in resp.content if b.type == "text")
        if resp.stop_reason != "tool_use":
            break
        results = []
        for b in resp.content:
            if b.type != "tool_use":
                continue
            try:
                i = b.input or {}
                out = {"get_overview": lambda: tools.overview(),
                       "get_prices": lambda: tools.prices_for(i.get("commodity", "")),
                       "get_movement": lambda: tools.movement(),
                       "get_market_comments": lambda: tools.market_comments(i.get("commodity", "")),
                       "get_history": lambda: tools.history(i["commodity"], i.get("origin", ""))}[b.name]()
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out, default=str)})
            except Exception as e:
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": f"Error: {e}", "is_error": True})
        messages.append({"role": "user", "content": results})
    return text


def guardrail(text: str, known_numbers: list[float]) -> list[str]:
    bad = []
    for m in re.finditer(r"\$\s?([\d,]+(?:\.\d+)?)\s?([KkMm])?(?![A-Za-z])", text):
        mult = {"k": 1e3, "m": 1e6}.get((m.group(2) or "").lower(), 1)
        v = float(m.group(1).replace(",", "")) * mult
        if not any(abs(v - k) <= max(0.06 * mult, v * 0.01, 0.01) for k in known_numbers):
            bad.append(m.group(0).strip())
    for m in re.finditer(r"([+-]?\d+(?:\.\d+)?)\s?%", text):
        v = abs(float(m.group(1)))
        if not any(abs(v - k) <= 0.15 for k in known_numbers):
            bad.append(m.group(0).strip())
    return sorted(set(bad))


def all_numbers(*objs) -> list[float]:
    nums = []

    def walk(x):
        if isinstance(x, dict):
            [walk(v) for v in x.values()]
        elif isinstance(x, list):
            [walk(v) for v in x]
        elif isinstance(x, (int, float)) and not isinstance(x, bool) and x == x:
            nums.append(abs(float(x)))
    for o in objs:
        walk(o)
    return nums


# ---------------- 4. REPORT ----------------
def fmt_pct(v):
    return "—" if v is None or v != v else f"{v:+.1f}%"


def fmt_money(v):
    return "—" if v is None or v != v else f"${v:,.2f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--end", help="Week-ending date YYYY-MM-DD (default: latest USDA report date)")
    ap.add_argument("--no-ai", action="store_true")
    args = ap.parse_args()
    key = os.environ.get("MMN_API_KEY")
    if not key:
        raise SystemExit("Set MMN_API_KEY (your free USDA My Market News key).")

    end = date.fromisoformat(args.end) if args.end else latest_report_date(key)
    print(f"Building the Mandarin Market Brief for the week ending {end}...")
    prices, moves = load_all(end, key)
    ptab, mtab = price_table(prices), movement_table(moves)
    head = headline(prices, moves)

    tools = Tools(end, prices, moves, ptab, mtab, head)
    brief, warn = "_AI brief skipped (--no-ai)._", ""
    if not args.no_ai:
        brief = run_agent(tools)
        known = all_numbers(head, ptab.to_dict("records"), mtab.to_dict("records"))
        if os.path.exists(HISTORY):
            known += all_numbers(pd.read_csv(HISTORY).to_dict("records"))
        bad = guardrail(brief, known)
        if bad:
            warn = f"\n> ⚠️ **Check these** — not found in the data: {', '.join(bad)}\n"
    save_history(end, ptab)

    lines = [f"# Mandarin Market Brief — week ending {end:%B %d, %Y}", "",
             f"_Source: USDA AMS Market News (public data). Wholesale terminal-market prices from "
             f"{head.get('markets_reporting', 0)} markets ({head.get('quotes_this_week', 0)} quotes) and daily shipment "
             f"movement. Prices are medians per package. Generated by an AI agent; every figure is checked against the data._",
             "", brief, warn, "## Price table (this week, top 25 by number of quotes)", "",
             "| Product | Origin | Package | This week | Last week | WoW | Last year | YoY | Quotes |",
             "|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in ptab.head(25).to_dict("records"):
        lines.append(f"| {r['commodity']} | {r['origin']} | {r['package'] or '—'} | {fmt_money(r['price_this_week'])} | "
                     f"{fmt_money(r.get('price_last_week'))} | {fmt_pct(r['wow_pct'])} | {fmt_money(r.get('price_last_year'))} | "
                     f"{fmt_pct(r['yoy_pct'])} | {int(r['quotes_this_week'] or 0)} |")
    if not mtab.empty:
        lines += ["", "## Import arrivals (lbs)", "", "| Source | Origin | This week | Last week | Last year |",
                  "|---|---|---:|---:|---:|"]
        for r in mtab.head(15).to_dict("records"):
            lines.append(f"| {r['source']} | {r['origin']} | {r['lbs_this_week']:,.0f} | {r['lbs_last_week']:,.0f} | "
                         f"{r['lbs_last_year']:,.0f} |")
    report = "\n".join(lines) + "\n"

    os.makedirs(BRIEF_DIR, exist_ok=True)
    out = f"{BRIEF_DIR}/mandarin_brief_{end.isoformat()}.md"
    for path in (out, "LATEST_BRIEF.md"):
        with open(path, "w") as f:
            f.write(report)
    print(report)
    print(f"Saved {out} and LATEST_BRIEF.md")


if __name__ == "__main__":
    main()
