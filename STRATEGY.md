# StockSage strategy: what we do, why, and what would change it

Decision support only. StockSage never places an order; the agentic account's
every order still waits for a human confirm.

## What the research found (run `.\start.bat research`; last run 2026-10-01)

61 rule-based strategies on liquid ETFs, 2006-2026, 5 bps costs, each judged on
alpha (return over cash after removing plain SPY and a passive mix of asset
classes) and corrected for how many were tried (White's Reality Check). The
years from 2017 were a holdout, spent only on rules that passed on the earlier
years.

| Family | Result |
|---|---|
| Trend following (SPY, asset classes), asset-class momentum, inverse-vol + trend, dual momentum | Real, repeatable alpha across variants (all-years corrected p about 0.01-0.06). Not one lucky setting |
| Vol targeting | Weak (p about 0.16) |
| Sector rotation, short-term mean reversion | Nothing (p 0.5-0.8) |

**The catch.** From 2017 on, the six or seven rules that passed kept a small
positive alpha (+1% to +3% a year) but none was statistically significant
alone, and every one earned less than plain SPY (5-12% a year against 15%) in
that strong bull run. Their worst drops were 11-27%, against 34% for SPY (and
55% in 2008). So these rules are a **risk dial that cuts crashes and gives up
some upside**, not a way to beat the market. Their alpha is not only 2008: it
stays +2% to +5% a year without it.

Which individual rules sit just under the pass line (corrected p near 0.10)
changes with the random draws, so read the *families*, not a single name.

Separate results from the earlier lab and backtest: the model's weekly buy
picks are no better than random picks; 12-month momentum on stocks looks good
but is within luck once corrected; the look-alike filter did worse than not
using it (-1.39% a period, all below zero). Treat anything on stocks with
extra suspicion: the stock universe is today's winners, which flatters every
momentum test (survivorship).

## Buying red days and selling green days (run `.\start.bat dipbuy`; last run 2026-10-06)

The owner asked: buy $500 on every red day, sell each buy after a green day once
it is up X%, what does that return? Tested on SPY, QQQ, AAPL, MSFT and NVDA over
each one's full daily history (SPY 1993, AAPL 1980, MSFT 1986, QQQ and NVDA
1999): 5 buy rules (every red day, down 1%+, down 2%+, second red day in a row,
red day 10%+ under the 52-week high) x 20 sell rules (never; each buy at +1% to
+50%; everything on a +1/2/3% day; whole position at +5/10/20%; targets with
stops or time limits; a plain 20-day exit). Every buy is new money, so all sell
rules on one buy rule put in the same dollars on the same days. 5 bps slippage,
idle cash at the T-bill rate, no taxes.

| Question | Answer |
|---|---|
| Does any sell rule beat holding the same buys? | **No: 0 of 475**, with fills at the close or the next open, and with sale money in T-bills or SPY. Example: SPY, $1.92M in over 3,834 red days, held = $17.4M (10.9% a year); each buy sold at +2% = $2.8M (2.2% a year) |
| Why does a 100% win rate lose? | Losers are never sold; they wait (one SPY buy 6.6 years, one QQQ buy ~15 years). Between trades the money sits in cash: the SPY +2% rule had ~3% of its money invested on an average day and earned ~$1,400 a year from trading |
| Sale money into SPY instead? | On SPY it just matches holding, minus costs. On the stocks, 10-13% a year against 15-37% for holding them |
| Stops / sell-on-a-big-green-day? | Cut the worst open loss (to ~4% with a -5% stop) but still 2-3% a year; win rates 56-68% |
| Is buying on red days better than any day? | No. Within 0.15 point a year of buying daily. With the waiting time charged (same savings every day, held in T-bills until the signal), waiting for 2%+ drops or 10% corrections never beat buying daily by more than 0.01 point and lost up to 0.5 point (SPY corrections 10.39% vs 10.87%) |
| Any decade where selling won? | Only 2000-2009 on SPY (holding 1.4% a year, profits parked in T-bills 2.3-4.9%) |

Trap to remember: a per-buy IRR makes "wait for a correction" look +0.5 point
better on SPY, because it never charges for the months the cash waited.
`dipbuy.paced` is the fair test. Survivorship: AAPL, MSFT and NVDA were chosen
knowing they won; SPY and QQQ are the fair tickers.

**Policy consequence:** none new. It backs "hold the market, manage risk only".
Profit targets and green-day exits are risk tools; never present one as a way to
earn more than holding.

## Timing one fund: 50 rules on 32 ETFs (run `.\start.bat timing`; last run 2026-10-06)

Trend filters (50-250 day, checked daily or monthly), golden cross, 6/12-month
momentum, volatility targeting, leverage (1.5x, 2x, "2x above trend, 1x below"),
leveraging into dips, RSI(2) and after-red-days mean reversion. Each on 7 broad
funds, the 9 sector SPDRs and 16 industry funds, from each fund's start.
Leverage pays T-bills + 0.75% + 0.9% fee per unit borrowed, calibrated to the
real SSO/QLD within 0.15 point a year. **Edge = return over holding the same
fund at the same volatility** (a constant exposure), so leverage alone does not
count as skill. White's Reality Check across all 50; ranked on years before
2017, then checked on 2017+ and on the industry funds that were never used to choose.

| Finding | Evidence |
|---|---|
| **No rule passed** | Best corrected p 0.31; pass line 0.10 |
| Most consistent: 2x above the 200-day, 1x below (monthly) | +1.6 pts/yr risk-matched (pre-2017 +2.0, after +0.8, industry funds +0.7), ahead on 23/32 funds and all 7 broad ones; typical worst drop 74% vs 64% holding; p 0.44 |
| 200-day trend at 1x, monthly = crash insurance | Typical worst drop 40% vs 64%, costs ~1.3 pts/yr of growth; wins in long bears (2008, 2000-02), loses in V-crashes (2020) and bull markets |
| Check monthly, never daily | Every daily trend rule trailed the same-risk hold (-0.8 to -5.2 pts/yr) |
| Edges fade | RSI(2) dip-buying: positive before 2017, negative after |
| Leverage into dips | Worst idea tested: behind, typical worst drop 86% |
| Real funds, Apr 2007-2026 | SSO above 200d / SPY below 16.4% vs SPY 11.0% (worst 59% vs 55%); QLD/QQQ switch 24.9% vs holding QLD 25.4% |

Where trend rules help: diversified indexes with long bear markets. On narrow
industries they are a coin flip (good on semis, banks, energy; bad on gold
miners, software, transports, homebuilders, small biotech).

**Policy consequence:** unchanged core (hold a broad index). The monthly trend
line stays context, checked on the first trading day of the month. "2x above
200d, 1x below" on SPY is the one rule on watch: at most a 5-10% slice of the
Roth if the owner chooses, never a sheet instruction, until it passes this lab
on a later re-run or earns it on the forward scorecard.

## Options: 130+ strategies (run `.\start.bat options`; last run 2026-10-27)

**Real record first.** Cboe publishes daily history for its option-strategy
indices, priced from real quotes: put-writing (monthly, weekly, 2% out of the
money), covered calls (at the money, 30-delta, 2% OTM, conditional), put
protection, collars, iron condors and butterflies, covered combos, VIX tail
hedges, buffers, plus Nasdaq-100 and Russell 2000 versions. From 2006 to 2026
**none beat holding the S&P 500** on return (11.3% a year); the best matched its
Sharpe (0.56-0.59) by taking less risk. 25 switching rules between these real
streams (VIX level, VIX curve, 200-day trend, half-and-half mixes) also failed
the luck-corrected test. Nasdaq-100 covered calls trailed the Nasdaq by ~3.5% a
year (a real loss, t = -2.3); Russell 2000 versions trailed the Russell.

**Then a model, fitted to that record.** 98 strategies (puts and calls at 7
strike distances, weekly and monthly, spreads, condors, strangles, collars,
protective puts, calls instead of stock, 1.5-2x put-writing, long straddles,
and 5 VIX/trend filters) priced by Black-Scholes from the VIX family. The
price level is fitted each year to Cboe's real at-the-money put-write index
(replica correlation 0.97); the smile is fitted to the real 2%-OTM put-write,
2%-OTM and 30-delta covered call and 5% put-protection indices (all within
~0.6%/yr); the weekly level to the real weekly put-write. Six strategies passed
the development test (2006-2015); **all six failed in 2016-2026**: weekly
far-from-the-money put selling earned 3-5% a year against the S&P's 15%, with no
alpha, and its early result depended on the unverifiable smile.

**Verdict.** Nothing cleared the pre-declared bar (pass the corrected test,
then holdout alpha t > 2 AND at least the S&P 500's return and Sharpe, robust
to the smile). Option selling here buys a smoother ride, not more money.
"Search until one works" was not done: every extra try raises the bar for all,
and the family size is in the report.

**Practical limits even if one had worked.** Your Roth has no options
permission; the margin account and agentic account are Level 2 (covered calls,
cash-secured puts, buying options; no spreads). One S&P 500 index contract
controls hundreds of thousands of dollars (XSP, the mini, about $77,000), and a
covered call needs 100 shares, so at current account sizes these strategies
cannot be placed as tested.

## Why the market moves: news, the economy and the consumer (run `.\start.bat drivers`; last run 2026-10-27)

**Explaining is easy.** Same-month changes in 8 forces (volatility, credit
spreads, the 10-year yield, newspaper-measured policy uncertainty, oil, consumer
sentiment, the yield curve, jobless claims) line up with **59% of the S&P 500's
monthly moves** since 1997. Volatility and credit spreads do most of it: a
normal-sized jump in the VIX goes with about -2.8% that month, a widening in
credit spreads about -0.8%. The other ~40% is what no public number explains.
This is hindsight: it says why a month went the way it did.

**Predicting is not.** 78 rules stood aside (in cash) whenever a force known
beforehand was in its riskiest 30%, or the opposite. The forces were 17 series,
including the newspaper-based uncertainty indexes, plus a combined score. Each
rule was applied to the S&P 500 and to the real put-write index, and the
riskiest-30% rules were also run in the contrarian direction.

- **On today's revised data, one rule looked like a winner:** the put-write
  with an exit on a high combined score earned +3.1% a year alpha in 2012-2026
  with a -9% worst drop.
- **On the figures as they were first published (ALFRED archive), it vanished.**
  Nothing passed even the development test (best p = 0.18). The "edge" was
  hindsight: later revisions to production, permits, retail sales and money
  supply that nobody could have traded on.
- Rules built only on never-revised daily data (markets and the news indexes)
  had no edge either.

**Verdict:** understanding why markets moved is real and useful context, so it
is on the sheet as `DRIVER` lines. Trading on it did not beat holding the index.

## Earnings drift, industry by industry (run `.\start.bat earnings`; last run 2026-10-27)

31,764 earnings reports (yfinance: dates, analyst estimates, surprises) from
today's S&P 500 companies, 2003-2026, each counted only after the company
joined the index. Bought at the close of the session after the reaction; 34
rules (big beats, strong reactions, beat-and-rose, both, contrarian misses;
20 or 60 days; each of 11 sectors).

- **Before 2015 it worked.** Ten rules passed the luck-corrected test (best:
  top 30% on surprise AND reaction, +8.3% a year alpha, t = 5).
- **After 2015 it did not.** Every survivor fell to +0.4% to +2.6% alpha, t of
  0.1 to 0.7, against a bar of 2.8.
- **Most of the early edge was not the earnings at all.** Buying after EVERY
  report, good or bad, earned +4.9% a year before 2015 (today's survivors and
  equal weighting). The drift itself added +4.0% a year then (t = 2.5) and +1.5%
  since (t = 1.2): a published anomaly that has faded, as the research literature
  reports.

## Industries, countries, styles and the calendar (run `.\start.bat groups`; last run 2026-10-27)

51 rules on ~75 funds (40 US industries, 25 countries, 9 styles), 2007-2026,
judged against SPY AND the group held passively: 12-1, 6- and 3-month
momentum, last month's losers, nearness to the 52-week high, lowest
volatility (each with and without a beat-cash filter), turn of the month,
November-April only, the session before holidays. One passed before 2016 (the
three calmest industries, when they beat cash); after 2016 it earned 3.7% a
year with negative alpha. Nothing cleared the bar.

## The overnight effect (tested 2026-11-23; forward test `.\start.bat overnight`)

Hold a fund only from the afternoon to the next open. 42 rules (14 funds: SPY, QQQ,
IWM, DIA, MDY, nine sectors; overnight, intraday, overnight while above the 200-day
average), daily prices 2001-2026, same judge as the labs (alpha vs SPY, Reality Check on
2001-2016, holdout 2017+ for survivors, `holdout_bar`).

- **The day loses, the night earns.** Intraday every fund lost (-8% to -17% a year of
  alpha); the gains came between the close and the open, as the literature reports.
- **Before costs, two rules pass everything**: QQQ and IWM overnight while above their
  200-day average. Holdout 2017+: QQQ 14.5% a year (holding it 19.6%), Sharpe 1.16 vs
  0.81, worst drop -20% vs -35%; IWM 12.8% vs 8.4%, Sharpe 1.16 vs 0.39, -22% vs -41%.
- **Costs decide it.** Two trades a day, ~500 a year. At 0.25 bp a side IWM still
  passes; at 0.5 bp neither clears the holdout bar; at 1 bp nothing passes the
  development test. Robinhood charges no commission, but half the bid-ask gap plus the
  SEC fee on sales is roughly 0.3-0.5 bp a side: on the line.
- **The trader's times are close enough on entry.** Hourly bars, last 2 years: buying
  at 3:30 PM did as well as the close; selling at 10:30 AM cost a good part of the move,
  so a sale must come right at the open (the 9:35 run).
- Every gain is short-term (taxed as income in a taxable account).

**Not promoted.** The forward test (`stocksage/overnight.py`, run by the watcher every
trading day) records the live bid and ask at 3:35 PM and 9:35 AM and, in an uptrend,
holds $10,000 of each fund overnight in the Alpaca PAPER account. After 40 measured days
it judges the cost per side (spread or fill slippage, whichever is worse, plus fees):
<= 0.25 bp survives (worth a proposal to the owner), >= 0.5 bp too costly, between =
on the edge. Alpaca's free quotes are IEX's, wider than the whole market's, so the meter
leans pessimistic. First live reading (2026-11-23 2:42 PM): QQQ 0.39 bp, IWM 0.19 bp half
spread; neither fund was in its uptrend, so only costs were being recorded.

## Insider buying (run `.\start.bat insiders`; last run 2026-10-27)

Every open-market purchase by officers and directors reported to the SEC
(Form 4, SEC quarterly data sets, 2006-2026: 828,235 purchases), dated when it
became public. 7,330 filing days at today's S&P 500 companies (after each
joined); 15 rules (any purchase, $100k+, 3+ insiders within 30 days, CEO/CFO,
directors only; 20/60/120 days). **Nothing passed the development test.** The
control (own every company equally) already earned +4.3% a year before 2016,
and the signals barely added to it; insider clusters looked largest (+12.8%,
t = 1.8 on 1,098 events) but within luck. Research finds the effect mostly in
small companies, where free prices exist only for survivors, so a small-cap
test here would be flattered and was not run.

## Congress: senators' disclosed purchases (run `.\start.bat congresslab`; last run 2026-11-23)

Every stock purchase US senators disclosed electronically, 2014-2020 (the
Senate's own filings, collected by the public Senate Stock Watcher data set;
House filings are PDFs with no free machine-readable history): 2,911
purchases, 1,282 filing days at today's S&P 500 companies (after each joined).
Bought the session after the filing became PUBLIC: filings came a median 18
days after the trade, 90% within 32. 21 rules (any purchase, $15k+, $50k+, 2+
senators within 30 days, own account, repeat buys, disclosed within 15 days;
held 20/60/120 days), development 2014-2017, later years untouched.

- **Nothing passed.** Following senators' disclosed buys did not beat the
  index: "any senator purchase" earned -0.3% to -1.8% a year of alpha, and
  their own-account buys did worse (-4.1%, t -1.7, held 60 days).
- **Clusters leaned the right way but within luck:** 2+ senators buying the
  same stock within 30 days earned +10% to +12% a year (t 1.9, 170 events,
  p 0.22 after the luck correction). The insider lab found the same shape
  (insider clusters +12.8%, t 1.8, within luck). Two independent data sets
  leaning the same way is worth watching, not betting on: the trader records
  cluster buys as IDEA lines (`insider`, `congress`, playbook section 6b), and
  the graded ideas decide.
- Whatever edge members have is in the weeks before disclosure, which the
  public cannot trade.

## Information and the trader's own record (playbook v42, 2026-11-23)

What the trader's 517 graded ideas said on 2026-11-23, now summarised for it
every run (`journal.wisdom`, "WHAT THE RECORD SAYS"): StockSage's own picks
(`brain`, right 90%, +2.9% vs the market over 5 days) and `defensive` picks
(right 71%, +1.6%) work; `momentum` (chasing what just moved) loses (right
40%, -1.7%; in a mixed market -2.8%, right 31%); `earnings` reactions in a
mixed market lean wrong (right 16%). Both HIGH buys after the account move
were bought the day after a 9% jump and lost, so a buy 5%+ up on the day is
now a CHASE (`confidence --jump`): MEDIUM at most until the graded
buy-after-a-jump ideas (`ideas.by_condition`) decide it, LOW at most if they
lose. Information setups (`filing`, `guidance`, `insider`, `congress`) are
graded as ideas first and earn money only through their record.

## Alternative data: contracts and clinical trials (playbook v43, 2026-11-23)

Of the "asymmetric data" sources considered, two are free, official, public and
timely enough for an hourly trader; the rest were set aside (shipping manifests:
paid only; store prices, stock-outs, job postings, app/web traffic: no free
history to test, fragile scrapers, retail terms of use; crypto mempool: a
millisecond game an hourly trader cannot play). Neither kept source has a clean
publication history to backtest without hindsight, so both are FORWARD tests:
the brief carries them (`contracts`, `trials`), the trader writes IDEA lines
(`contract`, `trial`), and the graded ideas decide, exactly like insider and
Congress clusters. Execution stays where it is: StockSage scores and reports,
the trader places orders after a preview and a quote check, and no code path
sends an order by itself.

## Leaning on confidence: sizing by level (scenario lab, 2026-11-23)

Should a HIGH-confidence trade risk more than a LOW one? Two rules against the
live rules on the same simulated markets (4 per world; return change / worst
drawdown change):

| rule | bull | melt-up | bear | crash | chop | noise |
|---|---|---|---|---|---|---|
| risk 2x on HIGH, 0.5x on LOW, from day one | +0.8% / +0.5% | -6.1% / -1.1% | -0.7% / 0 | -5.8% / -0.3% | -0.1% / 0 | -0.1% / -0.6% |
| the same, only once HIGH has clearly beaten LOW (30+ each, gap t 2+) | +0.6% / 0 | 0 | 0 | 0 | 0 | 0 |

Leaning on an unproven label amplifies luck: the labels are noisy, and in fast
markets the bigger bets were as often wrong. Leaning on a proven one never cost
anything and helped where a real edge existed. So `confidence.calibration`
widens risk only once proven, from graded ideas, trades or Alpaca paper
practice trades (each compared only with itself). Borrowed leverage (margin,
leveraged funds, options) stays out: the timing and options labs found it adds
risk, not skill. Prediction markets get a graded forecast ledger first (no
money); sports betting was ruled out (a ~4.5% house cut, winners limited).

## Crypto: what worked on real coin history (run `.\start.bat cryptolab`; last run 2026-11-03)

For the owner-approved crypto test in the agentic account (playbook v25). Daily
closes from Yahoo: 13 major coins (BTC/LTC from 2014, most from 2017-2020) and
four meme coins with clean data (DOGE, WIF, POPCAT, PNUT); SHIB, PEPE, BONK
and FLOKI are left out because Yahoo rounds their sub-cent prices to zero.
Costs 0.5% per side. **Every coin here is a survivor** (dead coins are
missing, which flatters meme coins most), and events in different coins
cluster on the same days, so real samples are smaller than the counts.

- **Trend filter (the one result that held up):** holding BTC or ETH only
  while above the 50-day average (signal at the close, earn the next day)
  beat holding on risk-adjusted terms both before and after 2021 (BTC Sharpe
  1.52 vs 1.27, then 0.75 vs 0.58; max drop -61% vs -77% after 2021; ETH 0.98
  vs 0.77, then 0.79 vs 0.63). The 100-day was mixed (BTC better, ETH worse
  after 2021: 0.54 vs 0.63). **The 20-day failed after 2021** (BTC Sharpe
  -0.02 vs 0.58), and 8 variants were tried, so this
  is "smaller crashes for similar return", not a proven edge. Consistent with
  published work on crypto time-series momentum.
- **Chasing failed:** after a +15% or +30% day, or a first close above the
  50-day average, majors were a coin flip over the next 1-30 days. Holding
  last month's top 3 majors (weekly) grew x2.4 vs x9.4 for holding all of
  them equally (2021+), with a -91% drop.
- **Crashes bounce briefly:** after a major fell >15% in a day it rose the next
  day 64% of the time (median +3.5%, n=272); after a -30% week it rose over the
  next 7 days 65% of the time (median +5.2%). No edge by 30 days.
- **Meme coins** move 1.5-2.8x bitcoin (beta since 2024: DOGE 1.5, WIF 2.0,
  POPCAT 2.4, PNUT 2.8) and every one with clean data sits 81-98% below its
  peak. New ones jumped in their first year (WIF +1741%, POPCAT +4669%) then
  lost 63-95%; DOGE is the exception. Their big-day follow-through results
  (e.g. +20% median a week after a +30% day, n=68) come from the early pumps
  of coins we only know about because they survived: **not usable**.
- **Crypto Fear & Greed (2018-2026):** extreme fear (<20) was followed by a
  higher BTC 30 days later 59% / 69% of the time in the two halves (median
  +2.4% / +3.8%). Extreme greed flipped sign between halves (+22% then -2%): not a
  signal.
- **Weekends are calmer** (BTC Saturday 1.7%/day vs ~3% weekdays) and
  yesterday's BTC move does not predict altcoins today (correlation ~0).

Policy (playbook v25): BTC/ETH trend trades only above the 50-day average;
1-7 day bounce trades after crashes; extreme-fear BTC buys; meme coins only
in a "meme window" (BTC uptrend and memes up over 7 days), at most 5% of the
account; a resting stop on every coin; never chase a jump. The test stops
itself if crypto trades grade "losing money" after 10.

## The trader's rules in every kind of market (run `.\start.bat scenarios`; last run 2026-11-04)

The trader is Claude, so its judgement cannot be replayed; everything it obeys
is code. `scenarios.py` runs a rule-following stand-in through simulated
markets where the truth is PLANTED (which setups make money in which market),
writing the same TAG/IDEA/RUN lines, so the real journal and confidence code
build its memory and size its trades. Six worlds (bull, melt-up, a 2022-style
bear, a 2020-shaped crash and rebound, sideways chop, and a no-edge null
world), 10 one-year markets each, 13 rule sets on the same markets. Planted
edges are assumptions sized like real retail edges (0.4-1% a trade). The lab
proves the rules and the learning loop behave; it cannot say what edges real
markets offer.

**Fixed because of it**
- Verdicts were graded on raw returns: a falling market made a zero-edge
  setup "losing", a rising one makes anything look skilled. Now graded on the
  return beyond SPY over the same closes (`journal.market_adjusted`; same-day
  trades, crypto and inverse funds on their own return).
- Verdict bar raised to t >= 2.5: wrong idea verdicts fell from 11% to 4% of
  decided calls at no measurable cost in return.
- The brake follows the trades' own realized results (`trading_drawdown`),
  not the account's value, which every market dip of parked SPY moved. Both
  earned about the same in the lab; this one measures the trader.
- A mechanical "size HIGH like MEDIUM when HIGH trails LOW" cap cost 2-3% a
  year with no drawdown benefit (10 trades of each is luck); now reported only.
- Setups are graded per market regime (`by_setup_regime`) and confidence
  prefers "this setup in this kind of market" once decided. In one year it
  never decided (zero effect either way): it needs more history.

**What each rule is worth** (variant minus the live rules, median paired over
the same markets; return / worst drawdown)

| Variant | bull | melt-up | bear | crash | chop | no edge |
|---|---|---|---|---|---|---|
| no memory (no learning) | -6.4 / -0.1 | +3.4 / +0.6 | 0.0 / +0.5 | -5.6 / -1.0 | -1.1 / +0.1 | -1.9 / +0.6 |
| no discipline at all | +1.5 / -0.1 | +3.9 / -1.4 | +2.1 / +0.7 | +6.5 / -0.2 | +3.5 / -0.4 | -2.8 / -3.3 |
| tilt (no discipline, double risk after losses) | +6.3 / -4.9 | +9.0 / -2.3 | -2.2 / -3.4 | +23.0 / +3.9 | -5.6 / -2.0 | -4.3 / -4.0 |
| no brake | +0.4 / 0.0 | 0.0 / -0.1 | +0.1 / +0.1 | 0.0 / 0.0 | +1.9 / +2.7 | +1.3 / -2.0 |
| no cool-off | -0.9 / -0.1 | +1.9 / -0.8 | 0.0 / +0.5 | +2.2 / -0.2 | +4.2 / +0.3 | -2.0 / -0.2 |
| no daily limit | 0 | 0 | 0 | 0 | 0 | 0 |
| no "no revenge" rule | +0.8 / 0.0 | -0.2 / 0.0 | 0.0 / 0.0 | +0.6 / 0.0 | +0.4 / -0.1 | +0.1 / -0.1 |
| ignore an undecided record's lean | -5.3 / -0.2 | +5.9 / +0.7 | +0.9 / -0.2 | -5.2 / -2.1 | -1.2 / 0.0 | -4.1 / +0.2 |

Reading it: the memory pays (+6% bull, +6% crash); the guardrails are
insurance, costing a few percent in crashes and chop and saving ~3% of
drawdown in the no-edge world, which is the most realistic one for a new
trader; tilting (sizing up after losses) deepens the worst drawdown by 2-5
points in five of six worlds; the daily limit almost never binds (it is tail
insurance); even an undecided record's lean carries signal, so it keeps its
+/-1 point. Trading added +35% (bull), +43% (melt-up), +29% (crash), +9%
(chop), +5% (no edge) and +0.5% (bear) over just parking the cash, with
drawdowns 2-6 points deeper: entirely because edges were planted. In the
null world the honest expectation is costs and a deeper drawdown.

**How right the memory's verdicts are** (every setup in every market, t >= 2.5):
ideas: 86 right, 4 wrong, found 28% of the real edges; closed trades: 19
right, 10 wrong, found 7.5%. Ideas are about four times the teacher trades
are (more of them, and a passed idea teaches as much as a taken one), which is
why the playbook requires 3+ every run. Proving a 0.5% a trade edge takes ~140
trades; a 1% edge ~60. Within a year most verdicts stay "no clear edge yet",
and that is the correct answer. The lab also prints what the rules make of 16
situations (the confidence level for each) and the watcher's wake-ups through
a selloff, minute by minute.

### The watcher's wake-ups, old against new (run `.\start.bat scenarios --watcher`; last run 2026-11-12)

The three trigger sets (before 2026-11-11; session 1: MOVE sized per stock,
NEAR, HALFWAY; session 2: plus ENTRY and EVENT) run through the real watcher
code on the SAME 60 simulated sessions, minute by minute: 28 ordinary days,
12 down days, 9 selloffs, 11 rallies; four holdings from calm (1.2% normal
day) to wild (7%), each with a 2:1 stop and target; two watched ideas with a
breakout entry; an earnings report on a quarter of the days and a Fed release
on a fifth. Nobody trades in the rehearsal (a touched stop stays held), so it
measures **what the watcher says and when, not what the trader earns**.

| | before | session 1 | session 2 |
|---|---|---|---|
| Wake-ups a day (most in one day) | 3.0 (9) | 3.1 (8) | 4.2 (8) |
| Days at the cap of 10 | 0 | 0 | 0 |
| Shortest gap between two ordinary wake-ups | 20 min | 20 min | 20 min |
| MOVE wake-ups | 104 | 20 | 19 |
| Stops touched: warned before the touch | 13 of 50 (26%) | 23 of 50 (46%) | 22 of 50 (44%) |
| STOP wake-up after the touch (typical / worst) | 0 / 24 min | 0 / 24 min | 0 / 24 min |
| ...with v45's 8-minute limit (re-run 2026-11-23) | 0 / 16 min | 0 / 16 min | 0 / 16 min |
| Halfway to target: told to raise the stop | 0 of 38 | 35 of 38 | 35 of 38 |
| Ideas reaching their entry: trader told | none | none | 45 of 47 |
| Pre-event reviews | none | none | 30 |

v47 (2026-11-23) adds GIVEBACK and SETUP. Same 60 sessions: 4.3 wake-ups a day
against 4.2 for session 2, GIVEBACK said 5 times, STOP still 0 / 16 minutes, the
cap never reached. SETUP needs the brief's cards, which the lab does not simulate,
so its cost is fenced by rule instead: at most 2 setup-only wake-ups a day.

What it shows:
- **Sizing MOVE per stock removed four fifths of the MOVE wake-ups** (104 to
  20): the old flat 3% fired on the wild stock's ordinary days. The wake-ups
  that replaced them (NEAR, HALFWAY) each ask for one specific decision, and
  the total stayed at about 3 a day.
- **A warning before the stop came in 46% of stop touches instead of 26%,**
  typically about 85 minutes ahead. The rest were fast falls from well above
  the stop; for those the STOP wake-up itself is the only signal, and it did
  not get slower: it left in the same minute, and the worst case (24 minutes)
  is a stop touched just before a scheduled run, which that run handles.
- **Session 2 costs about one more wake-up a day** (ideas and reviews) and
  never reached the cap; the 20-minute cooldown held in every set. In live
  trading ENTRY will be rarer than here: the rehearsal plants two fresh
  ideas with a near entry every single day.
- Not measured: whether acting on NEAR, HALFWAY, ENTRY or EVENT makes money.
  Within one session only 1 of 38 halfway positions fell back to its entry,
  too few to say anything. That answer comes from the live wake-up scorecard
  (WAKE-UPS GRADED in the phone report), 10 price-checked wake-ups per kind
  at the earliest.
- The rehearsal found one fault, now fixed: a HALFWAY (or ENTRY) held back
  in a scheduled run's quiet window wrote the same log line every minute
  until the window ended. It never caused an extra wake-up.

## Indicators, entry timing and exits (tested 2026-12-01)

Asked "are we good at taking profits, and which indicators can we trust",
tested on the scan universe (100 names) with the live signal code
(`indicators` formulas, vectorized and checked equal to `compute_features`).
Daily bars 2008-2026 and hourly bars 2024-01 to 2026-12 (Yahoo; the hourly
history is the 730 days Yahoo keeps). Returns are against SPY over the same
span, 0.05% cost a side, uncertainty clustered by week or month. The universe
is today's leaders, so long-run results carry survivorship; comparisons
between rules on the same entries do not.

**The nine signals do not pick winners.** Rank correlation with next 1/5/10/20
day SPY-relative returns is within +/-0.01 for every signal and for both the
learned and the equal-weight model, in every era (2009-16, 2017-22, 2023-26)
and in both market trends. Top fifth minus bottom fifth is a few hundredths of
a percent a trade. The only |t| above 3 is at one day: short-term strength
continues a little (relative strength t 3.5) and the oversold reading is wrong
(RSI reversion t -3.3), and the learned weights (two thirds on RSI reversion
on 2026-12-01) inherit that sign (t -3.2 at one day, about zero at five). The
learner has been fitting noise; a brief verdict is context, not evidence.
What did matter for the trader is its own graded record (playbook v48).

**Entry timing: no run of the day is better.** Buying at any of the seven
regular-session runs gives the same result within 0.01%. The market's return
arrives overnight (SPY +0.065% a night vs +0.003% open to close; 100 names
+0.050% vs +0.009%), so a position sold before the close and bought back the
next day gives up the part that pays. Two-day holds lost about twice as much
per day held as ten-day holds.

**Buying a moderate up day loses.** A stock up 1+ normal day (ATR) more than
SPY, but under 5%, bought at the next open: -0.06 / -0.08 / -0.08% vs SPY over
1 / 5 / 10 days (t -3.2 / -3.3 / -2.9, daily 2009-2026, negative in three of
four eras), and -0.2 to -0.4% a trade under every exit rule on the hourly
data (t about -3, every year). Dips (down 1+ ATR vs SPY) were neutral. A 5%+
jump bought the NEXT morning drifted up (+0.56% over 10 days, t 3.0), which is
not the same trade as chasing it the same day (the trader's own jump ideas
trailed SPY; `confidence._chase` stays). The watcher's SETUP STRENGTH wake-up
is exactly the losing trade.

**Exits: small effects, and moving the stop up early does not pay.** Each rule
was compared with the current one (stop 2 ATR, target 4 ATR, 10 days) on the
SAME entries:

| Rule (vs current), % vs SPY a trade | 200,000 random entries 2009-26 | t | every era? |
|---|---|---|---|
| Breakeven stop after +1.5% | -0.030 | -2.1 | worse or flat |
| Breakeven after +0.5 ATR | -0.039 | -2.5 | worse or flat |
| Keep half the gain after +1 ATR | -0.036 | -2.6 | worse |
| Trail 2 ATR, no target | -0.017 | -2.0 | worse |
| Target 2 ATR | -0.019 | -1.7 | worse or flat |
| No target | +0.009 | 1.5 | mixed |
| Stop 1 ATR / 1.5 ATR | -0.031 / -0.015 | -2.7 / -2.8 | worse |
| Stop 3 ATR (target 6) | +0.027 | 3.0 | better in all four |
| No stop, no target | +0.050 | 3.5 | better in all four |
| 5 days / 20 days | -0.042 / +0.052 | -2.4 / 2.3 | 20 days worse 2022+ |

Raising a stop to breakeven turns more trades into small wins (win rate 49% to
62-70%) but cuts the average: big-cap noise touches the entry often and the
drift that pays comes later. On 40 of the trader's own closed trades a
breakeven-at-+1.5% replay looked far better (+0.7% a trade); on 200,000
entries it is slightly worse, so that was a few large losers in a small
sample. Stops checked only at the hourly runs (watcher off) earned the same
as minute-checked ones (+0.006%): the watcher's value is tail protection and
answering events, not return. Every exit difference is a few hundredths of a
percent, which is cents on the trader's positions; exits are not where the
money is. Fewer trades, holding through nights, and not buying a moderate up
day are.

## Leverage, day trading and a daily profit target (tested 2026-12-01)

Owner's questions: can 2x/3x funds or calls, switched on by broad signals, beat
holding; and does "take +1% a day, never hold overnight, compound it" work.
Same judge as the timing lab (edge = return over the same fund held at the
same volatility; White's Reality Check on 2008-2016; 2017-2026 only for
survivors). Simulated leverage tracks the real UPRO/TQQQ/SSO/QLD/TNA/TECL
within 0.98-0.999 daily correlation and comes out 1-2 points a year
pessimistic, so it does not flatter.

**Leverage timed by broad signals: nothing.** 45 signals (VIX level, curve
and spikes, HYG/IEF credit, copper/gold, the dollar, the 10-year, sector
breadth and breadth thrusts, sector rotation, panic dips and RSI(2),
semis/junk-bond lead-lag, turn of month, options-expiry week, combinations),
each at 2x or 3x, else 1x or else cash: 180 variants on 13 broad and sector
funds. Best corrected p 0.88; most 2017+ edges negative. Leverage adds return
only by adding risk (QQQ "3x above 200d, else 1x": 28.7% a year against
16.4%, worst drop -59% against -48%, and the same-risk constant hold did as
well).

**A daily profit target, never overnight: loses.** Buy at the open (9:35 run),
resting limit at +0.5/1/2/3%, resting stop at -0.5/1/2/3% or none, the rest
sold at the close (3:35 run), 7 day filters, on 14 ETFs since 1999, the real
3x funds since 2010 and the 100 scanned stocks: 525 variants, costs 0.5-1.2
bp a side, a day touching both levels counted as stopped. "+1% every day"
was reached on 27% (ETFs), 65% (3x) and 41% (stocks) of days and still lost
1.6-8.8% a year (ETFs), 18-30% (3x), about 2% (stocks); with stops 60% a year
and 95-100% drawdowns. On hourly bars at the trader's own times (2024-2026)
every target and stop on SPY, QQQ, IWM, TQQQ, UPRO, TNA and SOXL lost after
costs. Two rules passed the development test and did not survive: buying an
ETF at the open after a 0.3% gap down (+19% a year 2008-16, about 0 since)
and 3x funds after a down day with a 0.5% stop (dies with 0.1% stop slippage
and at the trader's times, stopped on 80-91% of days). US stocks' day session
drifts about zero; the misses are bigger than the +1% hits.

**The one live candidate: 3x funds held overnight.** The overnight effect
(above) failed only on costs at 1x; a 3x fund carries three times the
exposure per dollar traded, so its cost per unit of exposure is about a
third. Real fund prices, bought at the close and sold at the next open,
only while the index is above its 200-day average, 1 bp a side:

| | 2010-2016 | 2017-2026 | holding the 1x index 2017-26 |
|---|---|---|---|
| TQQQ | 20.9% a year, worst -35% | 33.2%, worst -50% | QQQ 19.9%, worst -35% |
| TNA | 15.1%, worst -33% | 27.2%, worst -55% | IWM 8.8%, worst -41% |
| UPRO | 6.5% (behind the same-risk hold by 8 points) | 23.8%, worst -45% | SPY 14.6% |

Hourly 2024-2026: buying at the 3:35 run and selling at the 9:35 run kept
90-100% of the close-to-open move (TQQQ +20 bp a night, t 2.2); selling at
10:35 lost a quarter of it. Quoted spreads are one cent (about 0.9 bp half
spread on TQQQ and TNA) plus the SEC fee on sales: right at the 1 bp case,
and at 2 bp a side most of the edge is gone. **Under the lab's own judge it
does not pass:** across the whole family (11 funds x always / above 200d),
edge over the same index held all day at the same volatility, Reality Check
on 2010-2016: best corrected p 0.12 at 1 bp (SOXL always), TQQQ above 200d
0.82, TNA 0.78; 2017+ t at most 1.8; at 2 bp nothing is positive before
2017. The high yearly returns are mostly the leverage, not the timing (a
bull-team / skeptic-team review agreed on costs and reliability as the
gate). At most a paper cost measurement: since 2026-12-01 the overnight forward test also buys TQQQ and TNA on Alpaca PAPER when QQQ / IWM are in their uptrend and measures their real cost per side against 1 / 2 bp lines (`.\start.bat overnight`). Not promoted: cost is the whole
question, the settled-cash rule allows the same money only every other night
(T+1), a late or missed run costs a quarter of the move, drawdowns are
50-80%, and 23/5 trading starts on 2026-12-06. Calls cannot express it (a
day of time decay and a 0.5-2% round-trip spread against a 0.2% move).

## Odd edges and the down-market rules (tested 2026-12-23 to 2026-12-29)

**Odd ideas.** 65 rules on calendars, auctions, weather, funds and flows, fixed before
looking, 2006-2015 to choose and 2016+ to check, luck judged over every idea tried.

- **Treasury auctions: passed** (luck p 0.03 with all 65 counted). Hold TLT except for the 5
  trading days before each 10-, 20- and 30-year auction. Weak on 1986-2005 (+0.7% a year,
  t 1.1), and gone at about 0.10% a side.
- **Month-end stocks to bonds: leaned.** With 4 trading days left, hold TLT instead of SPY if
  SPY is ahead for the month. +2.7% a year on 1986-2005 (t 2.5), thin in ETFs since 2011.
- The other 63 failed. The two above run on paper money (`.\start.bat bondtest`,
  `bondtest.py`): the verdict is on cost per side after 40 fills (0.02% passes, 0.05% fails).
- **High upside:** 12 rules for stocks that may jump, on the index as it really was. Beaten-down
  stocks turning up gained 50%+ in 3 months 7.4% of the time against 0.8%, and lost 30%+ 6.0%
  against 1.9%. No average edge.

**The down mood pointed the wrong way.** Mood `down` = SPY under its 50-day average and down
1%+ in 5 days, bought at the next close, 5 days held.

| Test | Result |
|---|---|
| SPY after `down`, since 1993 | +0.55% against +0.16% otherwise (t 2.5); the reverse before 1975 |
| SPY after `up` | +0.09% against +0.31% (t -2.9) |
| Inverse funds bought in `down` | lost in 2006-12, 2013-19 and 2020-26 (SH -0.5%, SDS -1.1%, SQQQ -2.9%) |
| T-bills instead of SPY in `down` | 3 to 6 points a year worse; worst fall since 2016 -27% against -34% |

**Last week's move, `down` mood only,** S&P 500 as it really was, 2006-2026: last week's worst
fifth beat the average stock by 0.40% in 5 days (t 2.8), the best fifth trailed by 0.29%
(t -2.7). Same sign in all four 5-year blocks, at cut-offs from 5% to 30%, a day or two late, and
without 2008, 2009 and 2020; a 3-ATR stop costs almost nothing. In other moods about 0.05%.
The trader's own ideas agree in direction (led SPY by 3%+ the week before: -1.1%; lagged by
4%+: +1.5%), but its four real buys of such laggards were all stopped out. Today's index list
would have flattered these tests: use the members as they were.

**In force since playbook v56:** no real-money inverse funds, SPY parking in every mood, no
points for the mood, and last week's move in a down market.

## The owner's goal (2026-10-01)

**Maximum growth: hold the market, manage risk only.** The trend rules are
therefore context, not instructions. Sale proceeds default to a broad index
fund, because nothing tested here has beaten one. The sheet keeps a forward
scorecard (below) so any idea that later earns a place does so on live evidence.

## What is in force

1. **Rules, always.** Stop-loss, 25% size cap, 10-day clock (agentic account
   only), $15 floor, cross-account concentration. These need no model skill and
   are stated as orders, tagged `[RULE]`.
2. **A trend dial.** The sheet shows which broad asset classes are above their
   150-day average. It is context, never an order, because the evidence is that
   it lowers risk, not that it raises return.
3. **Model opinions are ideas.** A model BUY is a plain BUY only when look-alike
   history backs it *and* the buy side has earned trust (`STOCKSAGE_ENTRIES`).
   Today neither holds, so buys are listed as ideas.
4. **Where money goes.** Proceeds from trims and sells on the manual accounts
   default to a broad index fund (the one already held, else VTI), unless a plain
   BUY wants the cash.
5. **Forward scorecard.** Every call the sheet makes (rule sells, model sells,
   trims, plain buys, and the buy ideas history did not back) is logged and graded
   against SPY after 10 trading days. Verdicts use `actions.trust_level`, the one
   definition of proof, with uncertainty taken from two-week buckets. It trains
   nothing. This is the only evidence that can promote a buy idea.
6. **Model SELLs** are stated as `[MODEL]`. The live record is promising and the
   backtest inconclusive; treat them as a prompt to look, weigh the rules first.

## How something gets promoted

| Step | Gate |
|---|---|
| Idea tested | counted in the family: every variant tried raises the bar for all |
| Becomes a rule | passes on development years (corrected p < 0.10), then positive on holdout |
| Becomes an instruction | the forward scorecard shows `earned` for that kind of call (enough graded calls and a clear margin over SPY) |

Adding candidates to `research.candidates()` is allowed but is logged by the
family size in the report. Do not delete the ones that failed.

## Cadence

- Daily: the sheet (`.\start.bat today`, the dashboard, the phone copy in Drive).
- First trading day of the month: look at the trend line; a change of state
  is the only time the dial matters.
- Quarterly: re-run `research` and `lab`. A rule that stops passing is demoted.

## Limits to keep in mind

- Three real crashes (2008, 2020, 2022) carry most of what trend rules show.
- Rules like these are published, so some of their past edge may already be gone.
- In a taxable account, selling on a trend signal realises gains; the Roth is the
  natural home for any rotation. The margin account is sized from cash only.
- A rule that trails SPY in a bull market is working as designed. Whether that
  trade is worth it is the owner's choice, not a statistical question.
