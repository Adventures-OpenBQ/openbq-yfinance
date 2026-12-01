# Copyright 2026 SecretoftheUniverse.com LLC. SPDX-License-Identifier: Apache-2.0
"""Yahoo's chain in OpenBB's standard OptionsChains shape, served either way."""
import asyncio
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pandas as pd
import pytest


def asset(quote):
    class Asset:
        options = ('2026-12-18', '2026-11-20')
        def option_chain(self, expiration):
            calls = pd.DataFrame([
                {'contractSymbol': f'C110{expiration}', 'strike': 110., 'lastPrice': 1.5, 'bid': 1.4, 'ask': 1.6,
                 'volume': 10, 'openInterest': 100, 'impliedVolatility': .3, 'percentChange': -5,
                 'contractSize': 'REGULAR', 'currency': 'USD'},
                {'contractSymbol': f'C90{expiration}', 'strike': 90., 'lastPrice': 11., 'bid': 10.8, 'ask': 11.2,
                 'volume': 1, 'openInterest': 50, 'impliedVolatility': .35, 'contractSize': 'REGULAR'},
            ])
            puts = calls.assign(contractSymbol=lambda f: 'P' + f.contractSymbol.str[1:])
            return SimpleNamespace(calls=calls, puts=puts, underlying=quote)
    return Asset()


QUOTE = {'regularMarketPrice': 100., 'regularMarketTime': 1794963600, 'exchangeTimezoneName': 'America/New_York'}


def test_every_expiration_in_standard_columns(monkeypatch):
    from openbq_yfinance.models import options
    from openbq_yfinance.models.standard_chains import StandardChainsFetcher, YfinanceStandardChainsData
    monkeypatch.setattr(options, 'ticker', lambda symbol: asset(QUOTE))
    data = asyncio.run(StandardChainsFetcher.fetch_data({'symbol': ' aapl '}))
    assert isinstance(data, YfinanceStandardChainsData)
    # Sorted by expiration, then strike, then call before put.
    assert data.expiration == [date(2026, 11, 20)] * 4 + [date(2026, 12, 18)] * 4
    assert data.strike[:4] == [90., 90., 110., 110.]
    assert data.option_type[:2] == ['call', 'put']
    assert set(data.underlying_symbol) == {'AAPL'}
    assert set(data.underlying_price) == {100.}
    assert set(data.eod_date) == {date(2026, 11, 17)}
    assert data.dte[0] == 3 and data.dte[-1] == 31
    assert set(data.contract_size) == {100}  # Yahoo's REGULAR: 100 shares per contract
    row = data.contract_symbol.index('C1102026-11-20')
    assert (data.last_trade_price[row], data.bid[row], data.ask[row]) == (1.5, 1.4, 1.6)
    assert (data.volume[row], data.open_interest[row]) == (10, 100)
    assert data.implied_volatility[row] == .3
    assert data.change_percent[row] == -.05


def test_openbb_core_analysis_runs_on_the_standard_shape(monkeypatch):
    from openbq_yfinance.models import options
    from openbq_yfinance.models.standard_chains import StandardChainsFetcher
    monkeypatch.setattr(options, 'ticker', lambda symbol: asset(QUOTE))
    data = asyncio.run(StandardChainsFetcher.fetch_data({'symbol': 'AAPL'}))
    assert data.expirations == ['2026-11-20', '2026-12-18']
    assert data.strikes == [90., 110.]
    assert data.total_oi['total']['Calls'] == 300
    assert not data.straddle(days=3, strike=110).empty


def test_standard_query_keeps_yahoo_symbol_rules():
    from openbq_yfinance.models.standard_chains import StandardChainsFetcher
    with pytest.raises(ValueError):
        StandardChainsFetcher.transform_query({'symbol': 'AAPL,MSFT'})


def test_without_openbb_derivatives_the_chain_has_its_own_route():
    from openbq_yfinance import yfinance_provider
    from openbq_yfinance.models.standard_chains import DERIVATIVES_INSTALLED
    from openbq_yfinance.yfinance_router import router
    from openbb_core.app.router import CommandMap
    assert not DERIVATIVES_INSTALLED
    assert 'OptionsChains' not in yfinance_provider.fetcher_dict
    assert CommandMap(router=router).commands_model['/derivatives/options/chains'] == 'YfinanceDerivativesOptionsChains'


def test_with_openbb_derivatives_the_chain_is_the_standard_model(tmp_path):
    # find_spec only needs the package to be importable; the stub stands in for the extension.
    (tmp_path / 'openbb_derivatives').mkdir()
    (tmp_path / 'openbb_derivatives' / '__init__.py').write_text('')
    script = (
        'import json\n'
        'from openbq_yfinance import yfinance_provider\n'
        'from openbq_yfinance.yfinance_router import router\n'
        'from openbb_core.app.router import CommandMap\n'
        'f = yfinance_provider.fetcher_dict\n'
        'print(json.dumps({"standard": "OptionsChains" in f,'
        ' "alias": "YfinanceDerivativesOptionsChains" in f,'
        ' "routes": sorted(k for k in CommandMap(router=router).commands_model if "derivatives" in k)}))\n'
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), str(Path(__file__).parents[1])]))
    out = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, check=True)
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {'standard': True, 'alias': False, 'routes': []}
