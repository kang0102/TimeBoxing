import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from update_rotation_data import retry_incomplete_stocks, build_snapshot
from rotation_signals import completed_bars

NOW = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)


def bars():
    index = pd.bdate_range(end="2026-12-04", periods=90)
    values = [100. + i for i in range(len(index))]
    return pd.DataFrame({"Open": values, "Close": values, "Adj Close": values,
                         "High": [v + 1 for v in values], "Low": [v - 1 for v in values],
                         "Volume": 1000., "Dividends": 0., "Stock Splits": 0.}, index=index)


def config(market="TW", symbols=("A",)):
    return {"benchmarks": {market: "INDEX"},
            "groups": [{"id": "g", "name": "Group",
                        "stocks": [[s, s, market] for s in symbols]}]}


class RetryTests(unittest.TestCase):
    def test_valid_history_is_not_refetched_or_changed(self):
        frame = bars()
        data = {"INDEX": frame, "A": frame}
        fetch = Mock()
        report = retry_incomplete_stocks(config(), data, {}, {}, NOW, fetch)
        fetch.assert_not_called()
        self.assertEqual(report["attempted"], [])
        self.assertIs(data["A"], frame)

    def test_missing_ticker_recovers_from_individual_multiindex_history(self):
        data = {"INDEX": bars()}
        raw = pd.concat({"A": bars()}, axis=1)
        fetch = Mock(return_value=raw)
        check = {}
        report = retry_incomplete_stocks(config(), data, {}, check, NOW, fetch)
        self.assertEqual(report["recovered"], ["A"])
        self.assertEqual(fetch.call_count, 1)
        self.assertFalse(fetch.call_args.kwargs["threads"])
        self.assertEqual(build_snapshot(config(), data, now=NOW)["coverage"]["available"], 1)

    def test_incomplete_recent_history_is_retried_and_repaired(self):
        for frame in [bars().iloc[-20:], bars().drop(bars().index[-6]), bars().iloc[:-1]]:
            with self.subTest(rows=len(frame)):
                data = {"INDEX": bars(), "A": frame}
                report = retry_incomplete_stocks(config(), data, {}, {}, NOW, Mock(return_value=bars()))
                self.assertEqual(report["recovered"], ["A"])

    def test_stale_missing_and_exception_results_preserve_old_frame_and_exclusion(self):
        raw_missing = bars()
        raw_missing.loc[raw_missing.index[-1], ["Close", "Adj Close"]] = float("nan")
        for result in [bars().iloc[:-1], raw_missing, TimeoutError("provider unavailable")]:
            with self.subTest(result=type(result).__name__):
                old = bars().iloc[:-1]
                data = {"INDEX": bars(), "A": old}
                fetch = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
                report = retry_incomplete_stocks(config("US"), data, {}, {}, NOW, fetch)
                self.assertEqual(report["unresolved"], ["A"])
                self.assertIs(data["A"], old)
                self.assertEqual(build_snapshot(config("US"), data, now=NOW)["coverage"]["available"], 0)

    def test_verified_official_close_retains_provenance(self):
        raw = bars()
        quote = {"date": "2026-12-04", "previous_date": "2026-12-03",
                 "reference_close": 188., "High": 190., "Low": 188., "Close": 189.,
                 "source": "official-test"}
        raw.loc[raw.index[-1], ["Close", "Adj Close"]] = float("nan")
        data, check = {"INDEX": bars()}, {}
        report = retry_incomplete_stocks(config(), data, {"A": quote}, check, NOW, Mock(return_value=raw))
        self.assertEqual(report["recovered"], ["A"])
        self.assertEqual(data["A"].Close.iloc[-1], 189.)
        self.assertEqual(check["repairs"]["A"]["source"], "official-test")
        quote["High"] = 200.
        bad = retry_incomplete_stocks(config(), {"INDEX": bars()}, {"A": quote}, {}, NOW, Mock(return_value=raw))
        self.assertEqual(bad["unresolved"], ["A"])

    def test_unfinished_and_future_rows_cannot_enter_signal(self):
        now = datetime(2026, 12, 4, 18, tzinfo=timezone.utc)
        raw = bars()
        raw.loc[raw.index[-1], ["Close", "Adj Close", "High"]] = 9999.
        data = {"INDEX": bars()}
        retry_incomplete_stocks(config("US"), data, {}, {}, now, Mock(return_value=raw))
        completed = completed_bars(data["A"], "US", now)
        self.assertEqual(completed.index[-1].date().isoformat(), "2026-12-03")
        self.assertEqual(completed.Close.iloc[-1], 188.)

    def test_invalid_or_officially_delayed_benchmark_does_not_authorize_retry(self):
        for index, check in [(bars().iloc[-20:], {}), (bars().iloc[:-1], {"expected_tw_date": "2026-12-04"})]:
            fetch = Mock()
            retry_incomplete_stocks(config(), {"INDEX": index}, {}, check, NOW, fetch)
            fetch.assert_not_called()

    def test_attempt_and_elapsed_limits_stop_new_requests(self):
        fetch = Mock(side_effect=TimeoutError())
        report = retry_incomplete_stocks(config(symbols=("A", "B")), {"INDEX": bars()}, {}, {}, NOW,
                                         fetch, max_attempts=1)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(report["skipped"], ["B"])
        fetch.reset_mock()
        report = retry_incomplete_stocks(config(), {"INDEX": bars()}, {}, {}, NOW, fetch,
                                         time_budget=120, clock=Mock(side_effect=[0, 121]))
        fetch.assert_not_called()
        self.assertEqual(report["skipped"], ["A"])


if __name__ == "__main__":
    unittest.main()
