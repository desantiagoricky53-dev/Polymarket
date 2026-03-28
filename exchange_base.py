"""Exchange abstraction layer.

Both Polymarket and Kalshi implement this interface so the bot can trade
on either (or both) without caring about platform-specific API details.

Key differences this abstraction hides:
    Polymarket: EIP-712 wallet sigs, USDC on Polygon,
                Gamma API for discovery + CLOB for trading, token_ids
    Kalshi:     RSA-PSS signed requests, USD fiat,
                single REST API, market tickers, zero fees
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class MarketInfo:
    """Platform-agnostic market representation.

    All prices are decimals in [0, 1] representing probability.
    """
    exchange: str           # "polymarket" or "kalshi"
    market_id: str          # condition_id (Poly) or ticker (Kalshi)
    question: str
    description: str = ""
    yes_price: float = 0.5
    no_price: float = 0.5
    volume_24h: float = 0.0
    liquidity: float = 0.0
    end_date: str = ""
    # Platform-specific identifiers needed for order placement
    yes_token_id: str = ""  # Polymarket only
    no_token_id: str = ""   # Polymarket only
    ticker: str = ""        # Kalshi only
    event_ticker: str = ""  # Kalshi only
    slug: str = ""
    tags: list[str] = field(default_factory=list)
    neg_risk: bool = False


@dataclass
class OrderResult:
    """Normalised result of an order attempt."""
    success: bool
    exchange: str
    order_id: str = ""
    filled_price: float = 0.0
    filled_size: float = 0.0
    raw_response: Optional[dict] = None
    error: str = ""
    dry_run: bool = False


class Exchange(ABC):
    """Abstract base for prediction market exchanges."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Short identifier: 'polymarket' or 'kalshi'."""

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if credentials are present and the exchange can be used."""

    @abstractmethod
    def fetch_markets(self, limit: int = 50) -> list[MarketInfo]:
        """Fetch active, tradeable markets sorted by volume."""

    @abstractmethod
    def get_best_price(self, market: MarketInfo, side: str) -> float:
        """Get the best available price for a side ('YES' or 'NO')."""

    @abstractmethod
    def place_order(
        self,
        market: MarketInfo,
        side: str,
        amount_usd: float,
        dry_run: bool = True,
        ai_prob: float = 0.0,
    ) -> OrderResult:
        """Place a buy order.  side is 'YES' or 'NO'.

        ai_prob: AI-estimated probability [0,1]; used to re-check edge after
        a maker order times out before deciding whether to re-post or walk away.
        """

    @abstractmethod
    def cancel_all(self) -> bool:
        """Cancel all open orders.  Returns True on success."""
