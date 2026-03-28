"""Kalshi exchange implementation.

Uses kalshi-python SDK (v2.1.4+) with RSA-PSS auth.
CFTC-regulated, US-legal, USD fiat settlement, zero fees as of 2026.

Key details:
- Auth: RSA-PSS via API key ID + PEM private key file
- Prices: yes_price_dollars decimal 0-1 (March 2026 migration)
- Markets identified by ticker, events by event_ticker
- Demo env at demo-api.kalshi.co for safe testing
- No neg-risk/unsellable token issues (centralized exchange)
"""

from __future__ import annotations
import logging
import uuid
from typing import Optional

import config
from exchange_base import Exchange, MarketInfo, OrderResult

log = logging.getLogger(__name__)


class KalshiExchange(Exchange):
    def __init__(self):
        self._client = None

    @property
    def name(self) -> str:
        return "kalshi"

    def is_configured(self) -> bool:
        return bool(config.KALSHI_API_KEY_ID and config.KALSHI_PRIVATE_KEY_PATH)

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            import kalshi_python
        except ImportError:
            raise RuntimeError("kalshi-python not installed. pip install kalshi-python")

        if not self.is_configured():
            raise RuntimeError("KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH required")

        cfg = kalshi_python.Configuration(host=config.KALSHI_HOST)
        try:
            with open(config.KALSHI_PRIVATE_KEY_PATH, "r") as f:
                private_key = f.read()
        except FileNotFoundError:
            raise RuntimeError(f"Key file not found: {config.KALSHI_PRIVATE_KEY_PATH}")

        cfg.api_key_id = config.KALSHI_API_KEY_ID
        cfg.private_key_pem = private_key
        self._client = kalshi_python.KalshiClient(cfg)
        log.info("Kalshi client initialised (%s)", config.KALSHI_HOST)
        return self._client

    def fetch_markets(self, limit: int = 50) -> list[MarketInfo]:
        client = self._get_client()
        try:
            resp = client.get_markets(limit=min(limit, 200), status="open")
        except Exception as exc:
            log.error("Kalshi get_markets failed: %s", exc)
            return []

        raw_list = getattr(resp, "markets", []) or []
        markets: list[MarketInfo] = []

        for mkt in raw_list:
            try:
                ticker = getattr(mkt, "ticker", "")
                question = getattr(mkt, "title", "") or getattr(mkt, "subtitle", "")
                event_ticker = getattr(mkt, "event_ticker", "")

                # March 2026: decimal prices
                yes_p = float(getattr(mkt, "yes_price_dollars", 0) or 0)
                if yes_p == 0 and hasattr(mkt, "yes_price"):
                    legacy = float(getattr(mkt, "yes_price", 0) or 0)
                    yes_p = legacy / 100.0 if legacy > 1 else legacy

                no_p = float(getattr(mkt, "no_price_dollars", 0) or 0)
                if no_p == 0:
                    no_p = max(0.01, 1.0 - yes_p)

                vol = float(getattr(mkt, "volume_24h", 0)
                            or getattr(mkt, "volume", 0) or 0)
                end = str(getattr(mkt, "close_time", "")
                          or getattr(mkt, "expiration_time", "") or "")

                if yes_p <= 0.01 or yes_p >= 0.99:
                    continue

                markets.append(MarketInfo(
                    exchange="kalshi", market_id=ticker, question=question,
                    description=getattr(mkt, "rules_primary", "") or "",
                    yes_price=yes_p, no_price=no_p,
                    volume_24h=vol, liquidity=0, end_date=end,
                    ticker=ticker, event_ticker=event_ticker,
                ))
            except (ValueError, TypeError, AttributeError):
                continue

        log.info("Kalshi: %d open markets", len(markets))
        return markets

    def get_best_price(self, market: MarketInfo, side: str) -> float:
        try:
            book = self._get_client().get_market_orderbook(market.ticker, depth=1)
            key = "yes" if side == "YES" else "no"
            asks = getattr(book, key, None) or []
            if asks:
                first = asks[0]
                if isinstance(first, (list, tuple)):
                    return float(first[0])
                return float(getattr(first, "price", 0))
        except Exception:
            pass
        return market.yes_price if side == "YES" else market.no_price

    def place_order(self, market: MarketInfo, side: str,
                    amount_usd: float, dry_run: bool = True) -> OrderResult:
        price = market.yes_price if side == "YES" else market.no_price
        contracts = int(amount_usd / price) if price > 0 else 0
        if contracts < 1:
            return OrderResult(success=False, exchange="kalshi",
                               error=f"${amount_usd:.2f} too small for contracts at {price:.2f}")

        if dry_run:
            log.info("[KALSHI DRY] %s %s @ %.3f (%d contracts, $%.2f)",
                     side, market.question[:50], price, contracts, amount_usd)
            return OrderResult(success=True, exchange="kalshi", dry_run=True,
                               filled_price=price, filled_size=contracts)

        try:
            from kalshi_python.models import CreateOrderRequest
            client = self._get_client()
            req = CreateOrderRequest(
                ticker=market.ticker, action="buy", type="limit",
                side="yes" if side == "YES" else "no",
                yes_price=int(price * 100), count=contracts,
                client_order_id=str(uuid.uuid4()),
            )
            resp = client.create_order(req)
            oid = getattr(resp, "order_id", "") or ""
            return OrderResult(success=True, exchange="kalshi",
                               order_id=str(oid), filled_price=price,
                               filled_size=contracts)
        except Exception as exc:
            log.error("Kalshi order failed: %s", exc)
            return OrderResult(success=False, exchange="kalshi", error=str(exc))

    def cancel_all(self) -> bool:
        if not self.is_configured():
            return True
        try:
            client = self._get_client()
            if hasattr(client, "cancel_all_orders"):
                client.cancel_all_orders()
            else:
                orders = client.get_orders(status="resting")
                for o in (getattr(orders, "orders", []) or []):
                    oid = getattr(o, "order_id", None)
                    if oid:
                        client.cancel_order(oid)
            return True
        except Exception as exc:
            log.error("Kalshi cancel_all failed: %s", exc)
            return False
