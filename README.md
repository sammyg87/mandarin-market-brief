# 🍊 Mandarin Market Brief: a weekly AI agent on public USDA data

**👉 [Read this week's brief](LATEST_BRIEF.md)** · [Past briefs](briefs/)

An autonomous AI agent that writes a one-page **mandarin market brief every Monday** for citrus growers and shippers. It pulls live wholesale prices and import volumes from USDA Market News, compares them with last week and last year, and writes the brief. A guardrail checks every figure. Nobody touches it: GitHub Actions runs it and commits the new brief to this repo.

Built by **Samuel Gonzalez**, Farm Analyst in California's Central Valley moving into FP&A. Part of a series of finance and ag agents (see my GitHub profile).

---

## What's in the brief

- **Bottom line:** two sentences on where the market is.
- **Prices:** California against import competition (Peru, Chile, Australia, Uruguay, South Africa) by product and package, with week-over-week and year-over-year changes.
- **Import arrivals:** pounds by origin against last week and last year.
- **What to watch next week.**
- Full price and volume tables underneath.

## How it works

```
USDA My Market News API (free)
  ├─ Wholesale terminal-market prices: Atlanta, Baltimore, Boston, Chicago, Columbia,
  │  Detroit, Los Angeles, Philadelphia, Asheville
  └─ Daily truck, air and boat movement (import arrivals)
        │   this week · last week · same week last year
        ▼
CODE: median price per product / origin / package, % changes, volume by origin
        ▼
AGENT LOOP (Claude + 5 tools)
  get_overview · get_prices · get_movement · get_market_comments · get_history
        ▼
Brief ──► GUARDRAIL: every $ and % must exist in the data ──► briefs/ + LATEST_BRIEF.md
        ▼
history/weekly_prices.csv (memory for season trends)
```

**Design choices**
- **Prices are compared only within the same package.** A 25 lb carton and a carton of 10 3-lb bags are different products, so changes are never mixed across packs.
- **The AI never calculates.** Code computes every number, and the agent investigates and explains.
- **It flags thin data.** Lines with only a few quotes or markets are called out.
- **It runs on a schedule with memory.** Each week's prices are saved, so trends build over the season.

## Sample: first run, week ending Nov 27, 2026

From the agent's brief (9 markets, 217 price quotes):

> **Bottom line:** Prices were mostly flat this week, and reporters called most markets steady. California clementines still sell at a premium to Peru and Chile. Import volume fell sharply week on week, mainly because Chile dropped.

| Clementines, carton of 10 3-lb bags | This week | Last week | vs last year |
|---|---:|---:|---:|
| California | $44.50 | $44.50 | +17.1% |
| Peru | $40.00 | $40.00 | +19.4% |
| Chile | $36.25 | $35.50 | +6.6% |

**A judgment call I liked:** on the first run, the volume data held no California shipments, and the agent said plainly that this looked like a data gap rather than zero volume. It didn't invent a market share. USDA's daily movement dataset covers **import arrivals**, so the brief now reports volume that way.

## Run it yourself

```bash
pip3 install anthropic pandas requests
export MMN_API_KEY="your-usda-key"        # free: mymarketnews.ams.usda.gov → My Profile
export ANTHROPIC_API_KEY="your-key"

python3 mandarin_brief_agent.py              # latest week
python3 mandarin_brief_agent.py --no-ai      # tables only
python3 mandarin_brief_agent.py --end 2026-12-04
```

**Automation:** `.github/workflows/weekly_brief.yml` runs every Monday at about 8am Pacific, using repository secrets `MMN_API_KEY` and `ANTHROPIC_API_KEY`.

## Data notes

- Source: USDA Agricultural Marketing Service, Specialty Crops Market News (public domain).
- Prices are wholesale terminal-market prices (sales by receivers to wholesalers and retailers), not FOB shipping point. They're shown as the median of each quote's "mostly" range, or of its low-high range when there's no "mostly" range.
- Volumes are import arrivals by truck, air and boat in pounds, as reported to USDA, and may be revised.
- This is independent analysis of public data, not affiliated with any company.

## Tech

Python · pandas · USDA MARS API · Claude API (tool use) · GitHub Actions
