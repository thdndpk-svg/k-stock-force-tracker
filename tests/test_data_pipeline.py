from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from data_loader import discover_market_csv, discover_search_universe_csv
from kis_supply import aggregate_supply_rows
from models import StockSnapshot
from stock_web_app import merged_search_snapshots


class DataPipelineTest(unittest.TestCase):
    def test_kis_trade_value_scales_to_implied_price_times_quantity(self) -> None:
        payload = {
            "output": [
                {
                    "hts_kor_isnm": "삼성전자",
                    "mksc_shrn_iscd": "005930",
                    "stck_prpr": "362500",
                    "frgn_ntby_qty": "243000",
                    "frgn_ntby_tr_pbmn": "88088",
                }
            ]
        }

        rows = aggregate_supply_rows(payload, "foreign", trade_date=date(2026, 6, 19))

        self.assertEqual(rows[0]["foreign_net_value"], 88_088_000_000)

    def test_discover_market_csv_prefers_kis_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp)
            (data_dir / "sample_market.csv").write_text("code,name\n000001,샘플\n", encoding="utf-8")
            (data_dir / "kis_market.csv").write_text("code,name\n005930,삼성전자\n", encoding="utf-8")

            self.assertEqual(discover_market_csv(data_dir).name, "kis_market.csv")

    def test_discover_search_universe_uses_full_market_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp)
            (data_dir / "kis_market.csv").write_text("code,name\n005930,삼성전자\n", encoding="utf-8")
            (data_dir / "data_2203_20260619.csv").write_text("code,name\n000660,SK하이닉스\n", encoding="utf-8")

            self.assertEqual(discover_search_universe_csv(data_dir).name, "data_2203_20260619.csv")

    def test_search_universe_preserves_name_when_kis_name_is_code(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data_dir = Path(temp)
            (data_dir / "data_2203_20260619.csv").write_text(
                "code,name,market,close,change_rate,open,high,low,volume,trading_value\n035720,카카오,KOSPI,60000,1,60000,61000,59000,100,6000000\n",
                encoding="utf-8",
            )
            primary = StockSnapshot(
                code="035720",
                name="035720",
                market="KIS",
                trade_date=date(2026, 7, 2),
                open=61000,
                high=62000,
                low=60000,
                close=61500,
                prev_close=60000,
                volume=200,
                trading_value=12_300_000,
                change_rate=2.5,
            )

            snapshots, _ = merged_search_snapshots([primary], data_dir)
            merged = next(item for item in snapshots if item.code == "035720")

            self.assertEqual(merged.name, "카카오")
            self.assertEqual(merged.market, "KOSPI")
            self.assertEqual(merged.close, 61500)


if __name__ == "__main__":
    unittest.main()
