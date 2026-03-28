"""Risk management: position sizing, stop-loss, exposure limits."""

from __future__ import annotations
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
import config

log = logging.getLogger(__name__)


@dataclass
class Position:
    exchange: str
    market_question: str
    market_id: str
    token_id: str
    side: str
    entry_price: float
    size_usd: float
    shares: float
    ai_prob: float
    market_prob: float
    edge: float
    timestamp: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class RiskManager:
    def __init__(self):
        self.positions: dict[str, Position] = {}
        self.total_exposure: float = 0.0
        self.trade_log: list[dict] = []

    def can_trade(self, edge: float, amount_usd: float) -> tuple[bool, str]:
        if edge < config.MIN_EDGE:
            return False, f"Edge {edge:.3f} < {config.MIN_EDGE}"
        if amount_usd > config.MAX_BET_SIZE:
            return False, f"${amount_usd:.2f} > max ${config.MAX_BET_SIZE}"
        if self.total_exposure + amount_usd > config.MAX_TOTAL_EXPOSURE:
            return False, f"Would exceed ${config.MAX_TOTAL_EXPOSURE} exposure"
        return True, "OK"

    def compute_position_size(self, ai_prob: float, market_prob: float) -> float:
        """Half-Kelly criterion, capped at MAX_BET_SIZE."""
        if ai_prob <= market_prob:
            return 0.0
        b = (1.0 / market_prob) - 1.0 if market_prob > 0 else 0.0
        if b <= 0:
            return 0.0
        kelly = (ai_prob * b - (1 - ai_prob)) / b
        kelly = max(0.0, kelly)
        size = kelly * 0.5 * config.MAX_BET_SIZE
        return round(min(size, config.MAX_BET_SIZE), 2)

    def record_entry(self, pos: Position) -> None:
        self.positions[pos.market_id] = pos
        self.total_exposure += pos.size_usd
        self.trade_log.append({
            "action": "ENTRY", "exchange": pos.exchange,
            "question": pos.market_question, "side": pos.side,
            "price": pos.entry_price, "size_usd": pos.size_usd,
            "edge": pos.edge, "timestamp": pos.timestamp,
        })

    def record_exit(self, market_id: str, exit_price: float, reason: str) -> None:
        pos = self.positions.pop(market_id, None)
        if pos is None:
            return
        self.total_exposure = max(0, self.total_exposure - pos.size_usd)
        pnl = (exit_price - pos.entry_price) * pos.shares
        self.trade_log.append({
            "action": "EXIT", "exchange": pos.exchange,
            "question": pos.market_question, "pnl": round(pnl, 4),
            "reason": reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

    def check_stop_losses(self, price_lookup: dict[str, float]) -> list[str]:
        exits = []
        for mid, pos in self.positions.items():
            current = price_lookup.get(mid)
            if current is None:
                continue
            if pos.side == "YES":
                drop = (pos.entry_price - current) / pos.entry_price
            else:
                drop = (current - pos.entry_price) / (1.0 - pos.entry_price) \
                    if pos.entry_price < 1 else 0
            if drop >= config.STOP_LOSS:
                exits.append(mid)
        return exits

    def get_summary(self) -> dict:
        return {
            "open_positions": len(self.positions),
            "total_exposure": round(self.total_exposure, 2),
            "positions": [
                {"exchange": p.exchange, "question": p.market_question,
                 "side": p.side, "entry_price": p.entry_price,
                 "size_usd": p.size_usd, "edge": p.edge,
                 "timestamp": p.timestamp}
                for p in self.positions.values()
            ],
            "trade_count": len(self.trade_log),
            "trade_log": self.trade_log[-50:],
        }
