# Whole-market daily data

## Sources and their rules

| Market | Source | Key | Rules that matter |
|---|---|---|---|
| India | [NSE's official MCP servers](https://www.nseindia.com/nse-mcp) (end of day) | none | Information and learning only. Not commercial, not real-time trading, not for training AI. Subject to NSE's Terms of Use |
| US | [Massive](https://massive.com) grouped daily bars, with your own free key | `MASSIVE_API_KEY` | Personal, non-business use. You may store it, but not show it to anyone else. Delete it when the licence ends |
| US names | Nasdaq Trader symbol directory | none | Public list |
| Model stocks | Yahoo through yfinance (as before) | none | Personal, research or educational use |

NSE's page says developers may build apps and dashboards on the feed, while its website terms restrict
automated collection in general. FinSight therefore stays light: about 110 to 200 small requests per run, two runs a day, with a
pause between them, and a year of prices for a company only when someone opens it. If you share FinSight
widely or use it commercially, ask NSE first.

What follows from these rules in the code:
- US-wide data is served to **admins only**, including in lists and search.
- Nothing in the model, RL, backtest or assistant code reads `market_bars`; a test enforces it.
- `finsight-market purge --market usa` deletes a market's data.
- NSE's server also offers a maintenance tool. FinSight calls only named read tools.

## When it runs

Both markets are fetched at **9:30 am New York** (US open: 8:00 pm in India in winter, 7:00 pm in summer) and again at
**9:15 am India** (India open), Monday to Friday.

- At an opening there are only first trades, so each run stores the latest *finished* day. At the US open that is
  India's day just ended and the previous US day. At the India open the same days are fetched again, which picks up
  corrections.
- Massive's free plan releases a US day after midnight New York time, so each US day arrives at the next US open.
- A failed run is retried hourly. If the source has nothing newer, or the data looks bad, there are up to 4 tries per
  opening. If the computer was off, the missed opening runs when the worker starts.

## What happens in each run

1. The Yahoo prices behind the 8 model stocks are refreshed.
2. The exchange's company list and the day's prices are fetched. Fund reference values (INAV) and temporary
   rights (-RE) are left out.
3. Impossible prices are rejected. Missing values stay missing.
4. Stocks that moved sharply are checked for a split or bonus that day, because NSE's "previous close" isn't
   adjusted and would look like a crash.
5. Prices are saved and the day is reviewed. A day rated *bad* is fetched again.

## The review

Plain rules, no AI. Each check is OK, Check or Problem; the worst one decides the verdict.

| Check | OK when |
|---|---|
| Every listed company was asked for | 97% or more had an answer |
| List matches the exchange's own count | within 2% |
| A normal number traded | 60% or more |
| Prices make sense | at most 0.5% rejected |
| Rise/fall count agrees with the exchange | within 3 points |
| Stocks from the last session are still here | at most 5% missing |
| Yesterday's closing prices line up (India) | at most 2% differ |
| Very large moves (over 20%) | at most 1% of stocks; kept out of the top lists |
| Prices agree with Yahoo | within 0.5% for the model stocks |

Top lists show main-board shares with at least Rs 5 crore (or $5 million) traded. "Unusually busy" needs 10 days
of history and shows 10 times the usual volume or more.

## Limits

- NSE only, not BSE-only companies. US: exchange-listed, not OTC.
- NSE's feed has no company names. Download NSE's equity list yourself and run `finsight-market names`.
- NSE prices are adjusted here for splits and bonuses, not dividends. Splits that move a price by less than 6% on
  the day are picked up when the history is loaded, not in that day's change.
- US changes appear from the second fetched day, and a split can look like a large move.
- Market holidays aren't listed in advance; the fetch just finds nothing new.
