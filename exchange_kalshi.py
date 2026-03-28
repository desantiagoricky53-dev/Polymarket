"""Kalshi exchange implementation.

Uses kalshi-python SDK (v2.1.4+) with RSA-PSS auth.
CFTC-regulated, US-legal, USD fiat settlement, zero fees as of 2026.

Key details:
- Auth: RSA-PSS via API key ID + PEM private key file
- Prices: yes_price_dollars decimal 0-1 (March 2026 migration)
- Markets identified by ticker, events by event_ticker
- Demo env at demo-api.kalshi.co for safe testing
- No neg-risk/unsellable token issues (centralized exchange)
- Maker-first: GTC limit at best_bid + 0.01, poll 60 s, cancel + re-post once if unfilled
- Market order taker only when < 5 min to close AND edge > 2x MIN_EDGE
"""

from __future__ import annotations
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional, Tuple

import config
from exchange_base import Exchange, MarketInfo, OrderResult

log = logging.getLogger(__name__)

_TICK_SIZE = 0.01
_FILL_TIMEOUT = 60   # seconds to wait before cancelling
_FILL_POLL = 5       # seconds between get_order polls


def _minutes_to_close(end_date: str) -> float:
    """Return minutes until market closes; float('inf') if unparseable."""
    if not end_date:
        return float("inf")
    for fmt in (
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%S+00:00",
        "%Y-%m-%d",
    ):
        try:
            close = datetime.strptime(end_date, fmt).replace(tzinfo=timezone.utc)
            return (close - datetime.now(timezone.utc)).total_seconds() / 60.0
        except ValueError:
            continue
    return float("inf")


def _get_kalshi_book_top(client, ticker: str) -> Tuple[float, float]:
    """Return (best_bid, best_ask) for YES side in decimal [0,1], or (0.0, 1.0) on failure.

    Kalshi orderbook: book.yes is a list of [price_in_cents, quantity] pairs
    sorted descending — index 0 is the best (highest) YES bid.
    The best YES ask is approximated as (100 - best_NO_bid) / 100.
    """
    try:
        book = client.get_market_orderbook(ticker, depth=5)

        def _extract_prices(levels) -> list[float]:
            prices = []
            for lvl in (levels or []):
                if isinstance(lvl, (list, tuple)):
                    raw = float(lvl[0])
                else:
                    raw = float(getattr(lvl, "price", 0))
                p = raw / 100.0 if raw > 1 else raw
                if 0 < p < 1:
                    prices.append(p)
            return prices

        yes_prices = _extract_prices(getattr(book, "yes", None))
        no_prices = _extract_prices(getattr(book, "no", None))

        best_bid = max(yes_prices) if yes_prices else 0.0
        # Best YES ask ≈ complement of best NO bid
        best_ask = (1.0 - max(no_prices)) if no_prices else 1.0

        return best_bid, best_ask
    except Exception as exc:
        log.debug("kalshi get_book_top failed: %s", exc)
        return 0.0, 1.0


def _wait_for_kalshi_fill(client, order_id: str) -> bool:
    """Poll get_order() every _FILL_POLL seconds for up to _FILL_TIMEOUT. Returns True if filled."""
    deadline = time.monotonic() + _FILL_TIMEOUT
    while time.monotonic() < deadline:
        try:
            resp = client.get_order(order_id)
            order = getattr(resp, "order", resp)
            status = str(getattr(order, "status", "")).lower()
            if status in ("filled", "matched"):
                return True
            if status in ("canceled", "cancelled"):
                return False
        except Exception as exc:
            log.debug("kalshi get_order(%s) error: %s", order_id, exc)
        time.sleep(_FILL_POLL)
    return False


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
                    amount_usd: float, dry_run: bool = True,
                    ai_prob: float = 0.0) -> OrderResult:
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

        client = self._get_client()

        # Taker (market order) only when market closes imminently AND edge is very large
        mins_left = _minutes_to_close(market.end_date)
        edge = abs(ai_prob - price) if ai_prob > 0 else 0.0
        if mins_left < 5 and edge > 2 * config.MIN_EDGE:
            log.info("Kalshi taker market: %.1f min to close, edge=%.1f%%",
                     mins_left, edge * 100)
            return self._place_taker(client, market, side, amount_usd, price)

        return self._place_maker(client, market, side, amount_usd, price, ai_prob)

    def _place_taker(self, client, market: MarketInfo, side: str,
                     amount_usd: float, ref_price: float) -> OrderResult:
        """Market order taker — crosses the spread immediately."""
        contracts = int(amount_usd / ref_price) if ref_price > 0 else 0
        if contracts < 1:
            return OrderResult(success=False, exchange="kalshi",
                               error="Too small for taker market order")
        try:
            from kalshi_python.models import CreateOrderRequest
            req = CreateOrderRequest(
                ticker=market.ticker,
                action="buy",
                type="market",
                side="yes" if side == "YES" else "no",
                count=contracts,
                client_order_id=str(uuid.uuid4()),
            )
            resp = client.create_order(req)
            oid = str(getattr(resp, "order_id", "") or "")
            return OrderResult(success=True, exchange="kalshi",
                               order_id=oid, filled_price=ref_price,
                               filled_size=contracts)
        except Exception as exc:
            return OrderResult(success=False, exchange="kalshi", error=str(exc))

    def _place_maker(self, client, market: MarketInfo, side: str,
                     amount_usd: float, ref_price: float,
                     ai_prob: float, _is_retry: bool = False) -> OrderResult:
        """Post a GTC maker order at best_bid + tick, poll 60 s, cancel + re-post once if needed."""
        from kalshi_python.models import CreateOrderRequest

        best_bid, best_ask = _get_kalshi_book_top(client, market.ticker)
        if best_bid <= 0:
            # Fall back to stored price if book is empty
            best_bid = ref_price

        maker_price = round(best_bid + _TICK_SIZE, 2)
        # Ensure order stays below the ask so it rests as a maker
        if maker_price >= best_ask:
            maker_price = round(best_ask - _TICK_SIZE, 2)
        maker_price = min(max(maker_price, 0.01), 0.99)

        contracts = int(amount_usd / maker_price)
        if contracts < 1:
            return OrderResult(success=False, exchange="kalshi",
                               error=f"${amount_usd:.2f} too small at maker price {maker_price:.2f}")

        # Kalshi yes_price is in cents (integer 1-99)
        yes_price_cents = int(round(maker_price * 100))

        try:
            req = CreateOrderRequest(
                ticker=market.ticker,
                action="buy",
                type="limit",
                side="yes" if side == "YES" else "no",
                yes_price=yes_price_cents,
                count=contracts,
                client_order_id=str(uuid.uuid4()),
            )
            resp = client.create_order(req)
        except Exception as exc:
            return OrderResult(success=False, exchange="kalshi", error=str(exc))

        order = getattr(resp, "order", resp)
        order_id = str(getattr(order, "order_id", "") or "")
        if not order_id:
            return OrderResult(success=False, exchange="kalshi",
                               error="No order ID returned")

        log.info("Kalshi GTC maker: %s @ %.2f x %d contracts",
                 order_id, maker_price, contracts)

        if _wait_for_kalshi_fill(client, order_id):
            log.info("Kalshi order %s filled", order_id)
            return OrderResult(success=True, exchange="kalshi",
                               order_id=order_id, filled_price=maker_price,
                               filled_size=contracts)

        # Not filled — cancel
        log.info("Kalshi order %s unfilled after %ds, cancelling", order_id, _FILL_TIMEOUT)
        try:
            client.cancel_order(order_id)
        except Exception as exc:
            log.warning("Kalshi cancel %s failed: %s", order_id, exc)

        if _is_retry:
            return OrderResult(success=False, exchange="kalshi",
                               error="Not filled after re-post")

        # Re-post once only if edge is still present at the updated book price
        fresh_bid, _ = _get_kalshi_book_top(client, market.ticker)
        fresh_price = fresh_bid if fresh_bid > 0 else ref_price
        fresh_edge = abs(ai_prob - fresh_price) if ai_prob > 0 else config.MIN_EDGE + 1e-9

        if fresh_edge <= config.MIN_EDGE:
            log.info("Kalshi edge gone (%.1f%%), walking away", fresh_edge * 100)
            return OrderResult(success=False, exchange="kalshi",
                               error="Edge gone after timeout")

        log.info("Kalshi re-posting at updated book (edge=%.1f%%)", fresh_edge * 100)
        return self._place_maker(client, market, side, amount_usd, ref_price,
                                 ai_prob, _is_retry=True)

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
