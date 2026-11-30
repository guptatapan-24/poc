"""Deterministic portfolio and strategy risk. Every number an alert carries comes from here, never from an LLM.

Definitions (long-only paper book, INR):
- market value = quantity x last price; gross exposure = sum |market value|; net exposure = sum market value
- unrealised P&L = sum quantity x (last price - average cost)
- equity = capital + realised P&L + unrealised P&L
- drawdown % = (peak equity - equity) / peak equity x 100, peak taken over the session's snapshots
- concentration % = largest |market value| / gross exposure x 100
- utilisation % = gross exposure / exposure limit x 100
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.events.schemas import Severity

EXPOSURE_WARNING_UTILISATION = 95.0


@dataclass
class PositionView:
    symbol: str
    quantity: int
    avg_price: float
    price: float
    realized_pnl: float = 0.0

    @property
    def market_value(self) -> float:
        return self.quantity * self.price

    @property
    def unrealized_pnl(self) -> float:
        return self.quantity * (self.price - self.avg_price)


@dataclass
class StrategyLimits:
    max_exposure: float
    max_drawdown_pct: float
    max_concentration_pct: float


@dataclass
class StrategyRisk:
    gross_exposure: float
    net_exposure: float
    unrealized_pnl: float
    realized_pnl: float
    equity: float
    peak_equity: float
    drawdown_pct: float
    concentration_pct: float
    top_symbol: str | None
    utilization_pct: float
    positions: list[PositionView] = field(default_factory=list)


@dataclass
class Breach:
    alert_type: str
    severity: Severity
    limit_value: float
    current_value: float
    excess_value: float
    excess_percent: float
    description: str


def gross_exposure(positions: list[PositionView]) -> float:
    return sum(abs(p.market_value) for p in positions)


def drawdown_pct(equity: float, peak: float) -> float:
    if peak <= 0:
        return 0.0
    return max(0.0, (peak - equity) / peak * 100.0)


def concentration(positions: list[PositionView]) -> tuple[float, str | None]:
    gross = gross_exposure(positions)
    if gross <= 0:
        return 0.0, None
    top = max(positions, key=lambda p: abs(p.market_value))
    return abs(top.market_value) / gross * 100.0, top.symbol


def compute_strategy_risk(capital: float, positions: list[PositionView], peak_equity: float | None,
                          max_exposure: float) -> StrategyRisk:
    gross = gross_exposure(positions)
    unreal = sum(p.unrealized_pnl for p in positions)
    real = sum(p.realized_pnl for p in positions)
    equity = capital + real + unreal
    peak = max(peak_equity or equity, equity)
    conc, top = concentration(positions)
    return StrategyRisk(gross_exposure=round(gross, 2), net_exposure=round(sum(p.market_value for p in positions), 2),
                        unrealized_pnl=round(unreal, 2), realized_pnl=round(real, 2), equity=round(equity, 2),
                        peak_equity=round(peak, 2), drawdown_pct=round(drawdown_pct(equity, peak), 4),
                        concentration_pct=round(conc, 2), top_symbol=top,
                        utilization_pct=round(gross / max_exposure * 100.0, 2) if max_exposure > 0 else 0.0,
                        positions=positions)


def exposure_severity(excess_percent: float) -> Severity:
    if excess_percent > 15:
        return Severity.CRITICAL
    if excess_percent > 5:
        return Severity.HIGH
    return Severity.MEDIUM


def drawdown_severity(ratio: float) -> Severity:
    if ratio > 1.6:
        return Severity.CRITICAL
    if ratio > 1.2:
        return Severity.HIGH
    return Severity.MEDIUM


def check_limits(risk: StrategyRisk, limits: StrategyLimits) -> list[Breach]:
    out: list[Breach] = []
    if limits.max_exposure > 0 and risk.gross_exposure > limits.max_exposure:
        excess = risk.gross_exposure - limits.max_exposure
        pct = excess / limits.max_exposure * 100
        out.append(Breach("EXPOSURE_LIMIT_BREACH", exposure_severity(pct), limits.max_exposure, risk.gross_exposure,
                          round(excess, 2), round(pct, 2),
                          f"Gross exposure INR {risk.gross_exposure:,.0f} exceeds the limit of INR {limits.max_exposure:,.0f} "
                          f"by INR {excess:,.0f} ({pct:.1f}%)"))
    elif limits.max_exposure > 0 and risk.utilization_pct >= EXPOSURE_WARNING_UTILISATION:
        out.append(Breach("EXPOSURE_WARNING", Severity.LOW, limits.max_exposure, risk.gross_exposure, 0.0, 0.0,
                          f"Gross exposure at {risk.utilization_pct:.1f}% of its limit"))
    if limits.max_drawdown_pct > 0 and risk.drawdown_pct > limits.max_drawdown_pct:
        ratio = risk.drawdown_pct / limits.max_drawdown_pct
        out.append(Breach("DRAWDOWN_BREACH", drawdown_severity(ratio), limits.max_drawdown_pct, risk.drawdown_pct,
                          round(risk.drawdown_pct - limits.max_drawdown_pct, 4), round((ratio - 1) * 100, 2),
                          f"Drawdown {risk.drawdown_pct:.2f}% exceeds the {limits.max_drawdown_pct:.2f}% limit "
                          f"(equity INR {risk.equity:,.0f} vs peak INR {risk.peak_equity:,.0f})"))
    if limits.max_concentration_pct < 100 and risk.concentration_pct > limits.max_concentration_pct:
        over = risk.concentration_pct - limits.max_concentration_pct
        out.append(Breach("CONCENTRATION_BREACH", Severity.HIGH if over > 10 else Severity.MEDIUM,
                          limits.max_concentration_pct, risk.concentration_pct, round(over, 2),
                          round(over / limits.max_concentration_pct * 100, 2),
                          f"{risk.top_symbol} is {risk.concentration_pct:.1f}% of gross exposure "
                          f"(limit {limits.max_concentration_pct:.0f}%)"))
    return out
