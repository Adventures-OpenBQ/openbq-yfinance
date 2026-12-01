# Copyright 2026 SecretoftheUniverse.com LLC. SPDX-License-Identifier: Apache-2.0
"""Yahoo's statements in OpenBB's standard IncomeStatement/BalanceSheet/CashFlowStatement shape."""
import asyncio
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest


def frame():
    columns = pd.to_datetime(['2025-09-30', '2024-09-30', '2023-09-30'])
    return pd.DataFrame({columns[0]: [416.0, 112.0, np.nan], columns[1]: [391.0, 94.0, 1.0],
                         columns[2]: [383.0, 97.0, 2.0]},
                        index=['Total Revenue', 'Net Income', 'Restructuring And Mergern Acquisition'])


class Asset:
    def __init__(self, seen):
        self.seen = seen

    def get_income_stmt(self, freq):
        self.seen.append(('income', freq))
        return frame()

    def get_balance_sheet(self, freq):
        self.seen.append(('balance', freq))
        return frame()

    def get_cashflow(self, freq):
        self.seen.append(('cash', freq))
        return frame()


@pytest.fixture
def seen(monkeypatch):
    from openbq_yfinance.models import standard_statements
    calls = []
    monkeypatch.setattr(standard_statements, 'ticker', lambda symbol: Asset(calls))
    return calls


def test_one_row_per_period_newest_first_with_line_items_as_columns(seen):
    from openbq_yfinance.models.standard_statements import StandardIncomeFetcher, YfinanceStandardIncomeStatementData
    rows = asyncio.run(StandardIncomeFetcher.fetch_data({'symbol': ' aapl '}))
    assert all(isinstance(r, YfinanceStandardIncomeStatementData) for r in rows)
    assert [r.period_ending for r in rows] == [date(2025, 9, 30), date(2024, 9, 30), date(2023, 9, 30)]
    assert [(r.fiscal_period, r.fiscal_year) for r in rows] == [('FY', 2025), ('FY', 2024), ('FY', 2023)]
    first = rows[0].model_dump()
    assert (first['total_revenue'], first['net_income']) == (416.0, 112.0)
    assert first['restructuring_and_mergern_acquisition'] is None  # NaN is null, never 0
    assert seen == [('income', 'yearly')]


def test_limit_and_periods(seen):
    from openbq_yfinance.models.standard_statements import StandardCashFetcher, StandardIncomeFetcher
    rows = asyncio.run(StandardCashFetcher.fetch_data({'symbol': 'AAPL', 'period': 'quarter', 'limit': 2}))
    assert len(rows) == 2 and {(r.fiscal_period, r.fiscal_year) for r in rows} == {(None, None)}
    rows = asyncio.run(StandardIncomeFetcher.fetch_data({'symbol': 'AAPL', 'period': 'ttm'}))
    assert rows[0].fiscal_period == 'TTM'
    assert seen == [('cash', 'quarterly'), ('income', 'trailing')]


def test_queries_keep_the_yahoo_rules():
    from openbq_yfinance.models.standard_statements import StandardBalanceFetcher, StandardIncomeFetcher
    with pytest.raises(ValueError):
        StandardBalanceFetcher.transform_query({'symbol': 'AAPL', 'period': 'ttm'})
    with pytest.raises(ValueError):
        StandardIncomeFetcher.transform_query({'symbol': 'AAPL,MSFT'})
    with pytest.raises(ValueError):
        StandardIncomeFetcher.transform_query({'symbol': 'AAPL', 'limit': 0})


def test_an_empty_statement_is_empty_data(monkeypatch):
    from openbb_core.provider.utils.errors import EmptyDataError
    from openbq_yfinance.models import standard_statements

    class Empty:
        def get_income_stmt(self, freq):
            return pd.DataFrame()
    monkeypatch.setattr(standard_statements, 'ticker', lambda symbol: Empty())
    with pytest.raises(EmptyDataError):
        asyncio.run(standard_statements.StandardIncomeFetcher.fetch_data({'symbol': 'AAPL'}))


def test_without_openbb_equity_the_statements_have_their_own_routes(seen):
    from fastapi.testclient import TestClient
    from openbb_core.api.rest_api import app
    from openbb_core.app.router import CommandMap
    from openbq_yfinance import yfinance_provider
    from openbq_yfinance.yfinance_router import router
    commands = CommandMap(router=router).commands_model
    assert commands['/equity/fundamental/income'] == 'YfinanceStandardIncomeStatement'
    assert commands['/equity/fundamental/balance'] == 'YfinanceStandardBalanceSheet'
    assert commands['/equity/fundamental/cash'] == 'YfinanceStandardCashFlowStatement'
    assert commands['/fundamental/income'] == 'YfinanceIncomeStatement'  # long form unchanged
    assert 'IncomeStatement' not in yfinance_provider.fetcher_dict
    response = TestClient(app).get('/api/v1/yfinance/equity/fundamental/income', params={'symbol': 'AAPL', 'limit': 1})
    assert response.status_code == 200, response.text
    [row] = response.json()['results']
    assert (row['period_ending'], row['fiscal_period'], row['total_revenue']) == ('2025-09-30', 'FY', 416.0)


def test_with_openbb_equity_the_statements_are_the_standard_models(tmp_path):
    (tmp_path / 'openbb_equity').mkdir()
    (tmp_path / 'openbb_equity' / '__init__.py').write_text('')
    script = (
        'import json\n'
        'from openbq_yfinance import yfinance_provider\n'
        'from openbq_yfinance.yfinance_router import router\n'
        'from openbb_core.app.router import CommandMap\n'
        'f = yfinance_provider.fetcher_dict\n'
        'print(json.dumps({"standard": sorted(k for k in ("IncomeStatement", "BalanceSheet", "CashFlowStatement") if k in f),'
        ' "aliases": sorted(k for k in f if k.startswith("YfinanceStandard")),'
        ' "routes": sorted(k for k in CommandMap(router=router).commands_model if k.startswith("/equity/fundamental"))}))\n'
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), str(Path(__file__).parents[1])]))
    out = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, check=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {
        'standard': ['BalanceSheet', 'CashFlowStatement', 'IncomeStatement'], 'aliases': [], 'routes': []}
