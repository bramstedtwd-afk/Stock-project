"""Data-layer behavior that matters for signal integrity — all offline."""

import json
import time
from datetime import datetime

import pandas as pd

from stocksage.data import MARKET_TZ, MarketData, drop_partial_bar
from tests.conftest import make_ohlcv


def test_drop_partial_bar_removes_todays_bar_while_market_open():
    df = make_ohlcv(days=50)
    # Pretend "now" is 11am ET on the frame's final bar date.
    last_day = df.index[-1]
    now = datetime(last_day.year, last_day.month, last_day.day, 11, 0, tzinfo=MARKET_TZ)
    trimmed = drop_partial_bar(df, now=now)
    assert len(trimmed) == len(df) - 1
    assert trimmed.index[-1] == df.index[-2]


def test_drop_partial_bar_keeps_completed_bars():
    df = make_ohlcv(days=50)
    last_day = df.index[-1]
    after_close = datetime(last_day.year, last_day.month, last_day.day, 17, 0, tzinfo=MARKET_TZ)
    assert len(drop_partial_bar(df, now=after_close)) == len(df)
    next_day = datetime(last_day.year, last_day.month, last_day.day + 1 if last_day.day < 28 else 28, 9, 0, tzinfo=MARKET_TZ)
    # A frame ending on an earlier day is untouched even during market hours.
    if next_day.date() != last_day.date():
        assert len(drop_partial_bar(df, now=next_day)) == len(df)


def test_history_serves_from_cache_without_network(tmp_path):
    md = MarketData(cache_dir=tmp_path)
    df = make_ohlcv(days=80)
    md._write_cache("FAKE", "1y", df)
    out = md.history("FAKE")
    assert out is not None and len(out) >= len(df) - 1  # at most the partial bar dropped
    pd.testing.assert_frame_equal(out, drop_partial_bar(df), check_freq=False)


def test_prefetch_skips_fresh_cache(tmp_path):
    md = MarketData(cache_dir=tmp_path)
    md._write_cache("AAA", "1y", make_ohlcv(days=80))
    md._write_cache("BBB", "1y", make_ohlcv(days=80, seed=9))
    # Everything cached -> no download attempted, zero fetched.
    assert md.prefetch(["AAA", "BBB"]) == 0


def test_earnings_date_uses_disk_cache(tmp_path):
    md = MarketData(cache_dir=tmp_path)
    now = time.time()
    # The empty string is a cached "no date found" — it must be honored as an
    # answer, not treated as a miss, or every scan re-pays the network cost.
    (tmp_path / "earnings_dates.json").write_text(
        json.dumps({"AAPL": ["2026-07-30", now], "NOPE": ["", now]})
    )
    assert md.earnings_date("AAPL") == "2026-07-30"
    assert md.earnings_date("NOPE") is None


def test_earnings_misses_expire_far_sooner_than_hits(tmp_path):
    """A 'no date' answer is usually an unreachable source. Caching that for
    days would keep the earnings blackout switched off long after a fix."""
    from stocksage.data import EARNINGS_CACHE_TTL_SECONDS, EARNINGS_MISS_TTL_SECONDS

    assert EARNINGS_MISS_TTL_SECONDS < EARNINGS_CACHE_TTL_SECONDS
    md = MarketData(cache_dir=tmp_path)
    now = time.time()
    aged = now - (EARNINGS_MISS_TTL_SECONDS + 60)  # older than a miss may live
    (tmp_path / "earnings_dates.json").write_text(
        json.dumps({"HIT": ["2026-09-30", aged], "MISS": ["", aged]})
    )
    cache = md._earnings_cache(now=now)
    assert "HIT" in cache      # a found date is still good at this age
    assert "MISS" not in cache  # the failure is retried instead


def test_earnings_cache_tolerates_the_older_flat_format(tmp_path):
    """Brains written before per-entry timestamps must still be readable."""
    md = MarketData(cache_dir=tmp_path)
    (tmp_path / "earnings_dates.json").write_text(json.dumps({"AAPL": "2026-07-30"}))
    assert md.earnings_date("AAPL") == "2026-07-30"


def test_calendar_fallback_handles_both_yfinance_shapes():
    """get_earnings_dates returns an empty frame on some versions without
    raising, which silently switched the earnings blackout off. .calendar is
    populated in those cases."""
    from stocksage.data import _calendar_earnings_dates

    assert _calendar_earnings_dates({"Earnings Date": ["2026-10-28"]}) == ["2026-10-28"]
    # A bare (non-list) value, as some versions return.
    assert _calendar_earnings_dates({"Earnings Date": "2026-10-28"}) == ["2026-10-28"]
    # Unrecognizable input yields nothing rather than raising.
    assert _calendar_earnings_dates(None) == []
    assert _calendar_earnings_dates({}) == []
    assert _calendar_earnings_dates({"Earnings Date": None}) == []


def test_fetch_falls_through_to_calendar_when_frame_is_empty(monkeypatch, tmp_path):
    import pandas as pd

    from stocksage.data import MarketData as MD

    class FakeTicker:
        def __init__(self, symbol):
            pass

        def get_earnings_dates(self, limit=12):
            return pd.DataFrame()  # empty, no exception — the real failure mode

        @property
        def calendar(self):
            return {"Earnings Date": ["2026-10-28"]}

    import types
    fake_yf = types.SimpleNamespace(Ticker=FakeTicker)
    monkeypatch.setitem(__import__("sys").modules, "yfinance", fake_yf)

    md = MD(cache_dir=tmp_path)
    from datetime import date as _d

    assert md._fetch_earnings_date("AAPL", today=_d(2026, 8, 10)) == "2026-10-28"


def test_backup_prices_come_from_tiingo_only_with_a_key(monkeypatch):
    import json as _json

    from stocksage import data as data_mod

    rows = [{"date": f"2026-10-{d:02d}T00:00:00.000Z", "adjOpen": 10.0 + d, "adjHigh": 11.0 + d, "adjLow": 9.0 + d,
             "adjClose": 10.5 + d, "adjVolume": 1000} for d in range(1, 11)]
    seen = []

    def fetch(url):
        seen.append(url)
        return _json.dumps(rows)

    monkeypatch.delenv("STOCKSAGE_TIINGO_KEY", raising=False)
    assert data_mod.tiingo_history("AAPL", fetch=fetch) is None and not seen, "no key, no request"
    monkeypatch.setenv("STOCKSAGE_TIINGO_KEY", "k123")
    df = data_mod.tiingo_history("BRK.B", fetch=fetch)
    assert list(df.columns) == ["Open", "High", "Low", "Close", "Volume"] and len(df) == 10 and df["Close"].iloc[-1] == 20.5
    assert "/brk-b/" in seen[0]
    assert data_mod.tiingo_history("BTC-USD", fetch=fetch) is None and data_mod.tiingo_history("^VIX", fetch=fetch) is None
    assert data_mod.tiingo_history("AAPL", fetch=lambda u: (_ for _ in ()).throw(OSError("down"))) is None


# --- Yahoo news down: Google News fills in, one log line per run ---

def _yahoo_news(monkeypatch, behaviour):
    import sys
    import types

    calls = []

    class FakeTicker:
        def __init__(self, t):
            self.t = t

        @property
        def news(self):
            calls.append(self.t)
            return behaviour(self.t)

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=FakeTicker))
    return calls


def _google(monkeypatch, titles):
    from datetime import datetime, timezone

    from stocksage import news as news_mod

    asked = []

    def fake(query, fetch=None):
        asked.append(query)
        return [{"title": t, "publisher": "Wire", "link": "", "published": datetime(2026, 11, 30, tzinfo=timezone.utc)}
                for t in titles]

    monkeypatch.setattr(news_mod, "google_news", fake)
    return asked


def test_when_yahoo_news_is_down_headlines_come_from_google_and_yahoo_is_asked_only_twice(tmp_path, monkeypatch, caplog):
    import logging

    from stocksage.data import NEWS_DOWN_AFTER, MarketData

    def down(t):
        raise RuntimeError("*** YAHOO! FINANCE IS CURRENTLY DOWN! ***")

    yahoo = _yahoo_news(monkeypatch, down)
    google = _google(monkeypatch, ["Coca-Cola raises dividend"])
    m = MarketData(cache_dir=tmp_path)
    with caplog.at_level(logging.WARNING, logger="stocksage.data"):
        got = {t: m.news(t) for t in ["KO", "PG", "WMT", "MCD"]}
    assert all(v and v[0]["title"] == "Coca-Cola raises dividend" for v in got.values())
    assert isinstance(got["KO"][0]["published"], str)
    assert len(yahoo) == NEWS_DOWN_AFTER == 2  # then the run stops asking Yahoo
    assert len(google) == 4
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "Google News" in warnings[0].getMessage()


def test_when_yahoo_news_works_google_is_not_asked(tmp_path, monkeypatch):
    from stocksage.data import MarketData

    _yahoo_news(monkeypatch, lambda t: [{"title": f"{t} headline", "publisher": "Y", "link": "",
                                         "providerPublishTime": 1}])
    google = _google(monkeypatch, ["unused"])
    got = MarketData(cache_dir=tmp_path).news("KO")
    assert got[0]["title"] == "KO headline"
    assert google == []


def test_holding_news_does_not_read_google_twice_when_yahoo_is_down(tmp_path, monkeypatch):
    from stocksage import news as news_mod
    from stocksage.data import MarketData

    def down(t):
        raise RuntimeError("down")

    _yahoo_news(monkeypatch, down)
    google = _google(monkeypatch, ["Coca-Cola raises dividend"])
    news_mod.holding_news("KO", "Coca-Cola Co", market=MarketData(cache_dir=tmp_path),
                          now=__import__("datetime").datetime(2026, 11, 30, 12, tzinfo=__import__("datetime").timezone.utc))
    assert len(google) == 1  # its own name search only, no ticker fallback on top
