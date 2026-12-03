"""Reference data for the simulation: users, instruments, a paper portfolio, strategies and their positions.

Idempotent: running it again never duplicates rows. Every figure is SIMULATED.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import ComplianceSetting, Instrument, Portfolio, Position, Strategy, User

INSTRUMENTS = {
    # symbol: (name, sector, reference price in INR, typical volume per tick)
    "RELIANCE": ("Reliance Industries", "Energy", 1285.0, 9000),
    "TCS": ("Tata Consultancy Services", "IT", 3450.0, 3000),
    "INFY": ("Infosys", "IT", 1520.0, 7000),
    "HDFCBANK": ("HDFC Bank", "Banking", 1650.0, 8000),
    "ICICIBANK": ("ICICI Bank", "Banking", 1250.0, 9000),
    "SBIN": ("State Bank of India", "Banking", 790.0, 15000),
    "WIPRO": ("Wipro", "IT", 255.0, 20000),
    "ITC": ("ITC", "FMCG", 410.0, 18000),
    # wider universe: candidates for the rebalancer's suggested picks
    "LT": ("Larsen & Toubro", "Infrastructure", 3600.0, 3000),
    "BHARTIARTL": ("Bharti Airtel", "Telecom", 1580.0, 6000),
    "HINDUNILVR": ("Hindustan Unilever", "FMCG", 2450.0, 3000),
    "AXISBANK": ("Axis Bank", "Banking", 1150.0, 8000),
    "KOTAKBANK": ("Kotak Mahindra Bank", "Banking", 1780.0, 4000),
    "MARUTI": ("Maruti Suzuki", "Auto", 11800.0, 800),
    "SUNPHARMA": ("Sun Pharmaceutical", "Pharma", 1750.0, 4000),
    "ASIANPAINT": ("Asian Paints", "Consumer", 2400.0, 2500),
    "NTPC": ("NTPC", "Power", 360.0, 15000),
}

#: SIMULATED, illustrative fundamentals (not real company data): P/E, ROE %, debt/equity (None for banks),
#: EPS growth % and dividend yield %. They drive the rebalancer's deterministic viability score.
FUNDAMENTALS = {
    "RELIANCE": (24, 9.5, 0.4, 7, 0.4), "TCS": (28, 50, 0.1, 9, 1.8), "INFY": (25, 31, 0.1, 8, 2.6),
    "HDFCBANK": (19, 16, None, 13, 1.1), "ICICIBANK": (18, 18, None, 17, 0.8), "SBIN": (9.5, 17, None, 12, 1.8),
    "WIPRO": (30, 11, 0.2, -9, 0.4), "ITC": (26, 28, 0.0, 5, 3.4), "LT": (33, 16, 1.1, 16, 0.8),
    "BHARTIARTL": (55, 19, 1.4, 32, 0.5), "HINDUNILVR": (55, 20, 0.0, 3, 1.7), "AXISBANK": (13, 17, None, 14, 0.1),
    "KOTAKBANK": (19, 14, None, 11, 0.1), "MARUTI": (25, 16, 0.0, 15, 1.1), "SUNPHARMA": (36, 17, 0.05, 21, 0.8),
    "ASIANPAINT": (52, 26, 0.1, -8, 1.0), "NTPC": (15, 13, 1.6, 9, 2.3),
}

USERS = [("ops.lead", "Operations Lead", "risk_manager"), ("risk.manager", "Risk Manager", "risk_manager"),
         ("compliance.officer", "Compliance Officer", "compliance_officer"),
         ("analyst", "Market Analyst (read only)", "analyst")]

PORTFOLIO = ("PF-001", "MarketOps Paper Portfolio (simulated)")

STRATEGIES = [
    # id, name, kind, description, capital, max_exposure, max_drawdown_pct, max_concentration_pct, positions
    ("STRAT-MR-01", "Large-Cap Mean Reversion", "mean_reversion",
     "Buys sharp dips in liquid large caps and sells into recoveries.", 1_500_000, 1_000_000, 2.5, 95.0,
     {"RELIANCE": (650, 1270.0), "ITC": (200, 405.0)}),
    ("STRAT-MOM-02", "IT Sector Momentum", "momentum",
     "Trend-following across large IT services names.", 2_000_000, 1_800_000, 4.0, 60.0,
     {"TCS": (200, 3420.0), "INFY": (350, 1500.0), "WIPRO": (1200, 250.0)}),
    ("STRAT-BNK-03", "Banking Basket Rebalance", "rebalance",
     "Keeps an equal-risk basket of large private and public sector banks.", 2_500_000, 2_200_000, 4.0, 50.0,
     {"HDFCBANK": (450, 1630.0), "ICICIBANK": (500, 1240.0), "SBIN": (700, 780.0)}),
    # The rebalancer's model portfolio. It trades only through approved rebalance runs.
    ("STRAT-CORE-04", "Core Equity Model Portfolio", "model_portfolio",
     "Long-only core portfolio of large caps, reviewed by the Portfolio Rebalancer.", 3_000_000, 2_700_000, 5.0, 25.0,
     {"RELIANCE": (250, 1260.0), "TCS": (100, 3400.0), "HDFCBANK": (200, 1610.0), "WIPRO": (1300, 262.0),
      "ITC": (800, 402.0), "NTPC": (900, 352.0), "ASIANPAINT": (140, 2460.0)}),
]

#: Compliance policy (Finflock framework section 6.5, Compliance Agent). Editable by the compliance officer.
COMPLIANCE_DEFAULTS = {
    "pretrade_risk_enabled": True,          # refuse every order when off (hard rule)
    "live_trading_allowed": False,          # the LIVE gate: never on in this POC
    "registered_algos": [],                 # strategies registered through the broker (SEBI retail algo framework)
    "max_orders_per_minute": 12,            # per strategy
    "allow_market_orders": False,           # limit orders only
    "surveillance_slippage_bps": 50,        # post-execution: fill vs limit price
    "profile_bands": {                      # suitability and parameter bands per client risk profile
        "Conservative": {"families": ["rebalance", "model_portfolio"], "max_exposure_pct_capital": 70,
                         "max_drawdown_pct": 3.0, "max_concentration_pct": 40},
        "Moderate": {"families": ["rebalance", "model_portfolio", "momentum", "mean_reversion"],
                     "max_exposure_pct_capital": 90, "max_drawdown_pct": 4.0, "max_concentration_pct": 95},
        "Aggressive": {"families": ["rebalance", "model_portfolio", "momentum", "mean_reversion"],
                       "max_exposure_pct_capital": 150, "max_drawdown_pct": 8.0, "max_concentration_pct": 100},
    },
}


async def seed(sessions: async_sessionmaker[AsyncSession], symbols: list[str] | None = None) -> None:
    symbols = symbols or list(INSTRUMENTS)
    async with sessions() as s, s.begin():
        for username, name, role in USERS:
            await s.execute(insert(User).values(username=username, display_name=name, role=role)
                            .on_conflict_do_nothing(index_elements=["username"]))
        for sym in symbols:
            name, sector, price, _ = INSTRUMENTS[sym]
            p = Decimal(str(price))
            pe, roe, de, growth, dy = FUNDAMENTALS[sym]
            await s.execute(insert(Instrument).values(symbol=sym, name=name, sector=sector, last_price=p, prev_close=p,
                                                      day_high=p, day_low=p, volume=0, pe=pe, roe=roe, debt_equity=de,
                                                      eps_growth=growth, dividend_yield=dy)
                            .on_conflict_do_update(index_elements=["symbol"], set_=dict(  # back-fill on upgrade
                                pe=pe, roe=roe, debt_equity=de, eps_growth=growth, dividend_yield=dy)))
        for key, value in COMPLIANCE_DEFAULTS.items():
            await s.execute(insert(ComplianceSetting).values(key=key, value=value)
                            .on_conflict_do_nothing(index_elements=["key"]))
        await s.execute(insert(Portfolio).values(id=PORTFOLIO[0], name=PORTFOLIO[1]).on_conflict_do_nothing(
            index_elements=["id"]))
        for sid, name, kind, desc, capital, max_exp, max_dd, max_conc, positions in STRATEGIES:
            if (await s.execute(select(Strategy.id).where(Strategy.id == sid))).scalar_one_or_none():
                continue
            s.add(Strategy(id=sid, portfolio_id=PORTFOLIO[0], name=name, kind=kind, description=desc, status="ACTIVE",
                           capital=Decimal(capital), max_exposure=Decimal(max_exp), max_drawdown_pct=max_dd,
                           max_concentration_pct=max_conc, symbols=[x for x in positions if x in symbols]))
            await s.flush()
            for sym, (qty, avg) in positions.items():
                if sym in symbols:
                    s.add(Position(strategy_id=sid, symbol=sym, quantity=qty, avg_price=Decimal(str(avg)), realized_pnl=0))
