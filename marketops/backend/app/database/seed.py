"""Reference data for the simulation: users, instruments, a paper portfolio, strategies and their positions.

Idempotent: running it again never duplicates rows. Every figure is SIMULATED.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Instrument, Portfolio, Position, Strategy, User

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
}

USERS = [("ops.lead", "Operations Lead", "risk_manager"), ("risk.manager", "Risk Manager", "risk_manager"),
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
]


async def seed(sessions: async_sessionmaker[AsyncSession], symbols: list[str] | None = None) -> None:
    symbols = symbols or list(INSTRUMENTS)
    async with sessions() as s, s.begin():
        for username, name, role in USERS:
            await s.execute(insert(User).values(username=username, display_name=name, role=role)
                            .on_conflict_do_nothing(index_elements=["username"]))
        for sym in symbols:
            name, sector, price, _ = INSTRUMENTS[sym]
            p = Decimal(str(price))
            await s.execute(insert(Instrument).values(symbol=sym, name=name, sector=sector, last_price=p, prev_close=p,
                                                      day_high=p, day_low=p, volume=0)
                            .on_conflict_do_nothing(index_elements=["symbol"]))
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
