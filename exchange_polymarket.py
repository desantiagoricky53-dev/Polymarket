"""Polymarket exchange implementation.

Uses Gamma API (market discovery, no auth) and py-clob-client (CLOB trading).

Quirks handled:
- neg-risk markets filtered (unsellable tokens)
- Maker-first strategy: GTC limit at best_bid + 0.01, poll 60 s, cancel + re-post once if unfilled
- FOK taker only when market closes < 5 min AND edge > 2x MIN_EDGE
- Token IDs from Gamma clobTokenIds, not CLOB
- Minimum order: 5 shares
"""

from __future__ import annotations
import logging
import time
from datetime import datetime, timezone
from typing import Optional, Tuple

import requests
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import MarketOrderArgs, OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY

import config
from exchange_base import Exchange, MarketInfo, OrderResult

log = logging.getLogger(__name__)

_TICK_SIZE = 0.01
_FILL_TIMEOUT = 60    # seconds to wait before cancelling
_FILL_POLL = 5        # seconds between get_order polls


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


def _get_book_top(client: ClobClient, token_id: str) -> Tuple[float, float]:
    """Return (best_bid, best_ask) from the order book, or (0.0, 1.0) on failure."""
    try:
        book = client.get_order_book(token_id)
        bids = getattr(book, "bids", []) or []
        asks = getattr(book, "asks", []) or []

        def _prices(levels: list) -> list[float]:
            out = []
            for lvl in levels:
                if isinstance(lvl, (list, tuple)):
                    out.append(float(lvl[0]))
                else:
                    out.append(float(getattr(lvl, "price", 0)))
            return [p for p in out if p > 0]

        bid_prices = _prices(bids)
        ask_prices = _prices(asks)
        best_bid = max(bid_prices) if bid_prices else 0.0
        best_ask = min(ask_prices) if ask_prices else 1.0
        return best_bid, best_ask
    except Exception as exc:
        log.debug("get_book_top failed: %s", exc)
        return 0.0, 1.0


def _wait_for_fill(client: ClobClient, order_id: str) -> bool:
    """Poll get_order() every _FILL_POLL seconds for up to _FILL_TIMEOUT. Returns True if filled."""
    deadline = time.monotonic() + _FILL_TIMEOUT
    while time.monotonic() < deadline:
        try:
            order = client.get_order(order_id)
            status = str(getattr(order, "status", "")).upper()
            if status in ("MATCHED", "FILLED"):
                return True
            if status in ("CANCELED", "CANCELLED"):
                return False
        except Exception as exc:
            log.debug("get_order(%s) error: %s", order_id, exc)
        time.sleep(_FILL_POLL)
    return False


class PolymarketExchange(Exchange):
    def __init__(self):
        self._client: Optional[ClobClient] = None

    @property
    def name(self) -> str:
        return "polymarket"

    def is_configured(self) -> bool:
        return bool(config.POLY_PRIVATE_KEY)

    def _get_client(self) -> ClobClient:
        if self._client is not None:
            return self._client
        if not config.POLY_PRIVATE_KEY:
            raise RuntimeError("POLY_PRIVATE_KEY not set")
        self._client = ClobClient(
            config.POLY_CLOB_HOST,
            key=config.POLY_PRIVATE_KEY,
            chain_id=config.POLY_CHAIN_ID,
            signature_type=config.POLY_SIGNATURE_TYPE,
            funder=config.POLY_FUNDER_ADDRESS or None,
        )
        self._client.set_api_creds(self._client.create_or_derive_api_creds())
        log.info("Polymarket CLOB client initialised")
        return self._client

    def fetch_markets(self, limit: int = 50) -> list[MarketInfo]:
        url = f"{config.POLY_GAMMA_HOST}/markets"
        params = {"active": "true", "limit": str(limit),
                  "order": "volume24hr", "ascending": "false"}
        try:
            resp = requests.get(url, params=params, timeout=15)
            resp.raise_for_status()
        except requests.RequestException as exc:
            log.error("Polymarket Gamma API failed: %s", exc)
            return []

        markets: list[MarketInfo] = []
        for raw in resp.json():
            if not raw.get("enableOrderBook"):
                continue
            if raw.get("negRisk"):
                continue
            tokens = raw.get("clobTokenIds", [])
            prices = raw.get("outcomePrices", [])
            if len(tokens) < 2 or len(prices) < 2:
                continue
            liq = float(raw.get("liquidity", 0))
            if liq < 500:
                continue
            try:
                markets.append(MarketInfo(
                    exchange="polymarket",
                    market_id=raw["conditionId"],
                    question=raw.get("question", ""),
                    description=raw.get("description", ""),
                    yes_price=float(prices[0]),
                    no_price=float(prices[1]),
                    volume_24h=float(raw.get("volume24hr", 0)),
                    liquidity=liq,
                    end_date=raw.get("endDate", ""),
                    yes_token_id=tokens[0],
                    no_token_id=tokens[1],
                    slug=raw.get("slug", ""),
                    tags=[t.get("label", "") for t in raw.get("tags", [])],
                ))
            except (KeyError, ValueError, TypeError):
                continue
        log.info("Polymarket: %d tradeable markets", len(markets))
        return markets

    def get_best_price(self, market: MarketInfo, side: str) -> float:
        tid = market.yes_token_id if side == "YES" else market.no_token_id
        try:
            return float(self._get_client().get_price(tid, side="BUY"))
        except Exception:
            return market.yes_price if side == "YES" else market.no_price

    def place_order(self, market: MarketInfo, side: str,
                    amount_usd: float, dry_run: bool = True,
                    ai_prob: float = 0.0) -> OrderResult:
        tid = market.yes_token_id if side == "YES" else market.no_token_id
        price = market.yes_price if side == "YES" else market.no_price

        if dry_run:
            log.info("[POLY DRY] %s %s @ %.3f ($%.2f)",
                     side, market.question[:50], price, amount_usd)
            return OrderResult(success=True, exchange="polymarket", dry_run=True,
                               filled_price=price,
                               filled_size=amount_usd / price if price > 0 else 0)

        client = self._get_client()

        # Taker (FOK) only when market closes imminently AND edge is very large
        mins_left = _minutes_to_close(market.end_date)
        edge = abs(ai_prob - price) if ai_prob > 0 else 0.0
        if mins_left < 5 and edge > 2 * config.MIN_EDGE:
            log.info("Poly taker FOK: %.1f min to close, edge=%.1f%%",
                     mins_left, edge * 100)
            return self._place_fok(client, tid, amount_usd)

        return self._place_maker(client, tid, amount_usd, price, ai_prob)

    def _place_fok(self, client: ClobClient, token_id: str,
                   amount_usd: float) -> OrderResult:
        try:
            mo = MarketOrderArgs(token_id=token_id, amount=round(amount_usd, 2),
                                 side=BUY, order_type=OrderType.FOK)
            signed = client.create_market_order(mo)
            resp = client.post_order(signed, OrderType.FOK)
            return OrderResult(success=True, exchange="polymarket",
                               order_id=str(resp.get("orderID", "")),
                               raw_response=resp)
        except Exception as exc:
            return OrderResult(success=False, exchange="polymarket", error=str(exc))

    def _place_maker(self, client: ClobClient, token_id: str,
                     amount_usd: float, ref_price: float,
                     ai_prob: float, _is_retry: bool = False) -> OrderResult:
        """Post a GTC maker order at best_bid + tick, poll 60 s, cancel + re-post once if needed."""
        best_bid, best_ask = _get_book_top(client, token_id)
        if best_bid <= 0:
            return OrderResult(success=False, exchange="polymarket",
                               error="Empty order book")

        maker_price = round(best_bid + _TICK_SIZE, 2)
        # Ensure order stays below the ask so it rests as a maker
        if maker_price >= best_ask:
            maker_price = round(best_ask - _TICK_SIZE, 2)
        maker_price = min(max(maker_price, 0.01), 0.99)

        shares = amount_usd / maker_price
        if shares < 5:
            return OrderResult(success=False, exchange="polymarket",
                               error="Below 5-share minimum")

        try:
            order = OrderArgs(token_id=token_id, price=maker_price,
                              size=round(shares, 2), side=BUY)
            signed = client.create_order(order)
            resp = client.post_order(signed, OrderType.GTC)
        except Exception as exc:
            return OrderResult(success=False, exchange="polymarket", error=str(exc))

        order_id = str(resp.get("orderID", ""))
        if not order_id:
            return OrderResult(success=False, exchange="polymarket",
                               error="No order ID returned")

        log.info("Poly GTC maker: %s @ %.3f x %.1f shares", order_id, maker_price, shares)

        if _wait_for_fill(client, order_id):
            log.info("Poly order %s filled", order_id)
            return OrderResult(success=True, exchange="polymarket",
                               order_id=order_id, filled_price=maker_price,
                               filled_size=shares, raw_response=resp)

        # Not filled — cancel
        log.info("Poly order %s unfilled after %ds, cancelling", order_id, _FILL_TIMEOUT)
        try:
            client.cancel(order_id)
        except Exception as exc:
            log.warning("Poly cancel %s failed: %s", order_id, exc)

        if _is_retry:
            return OrderResult(success=False, exchange="polymarket",
                               error="Not filled after re-post")

        # Re-post once only if edge is still present at the updated book price
        fresh_bid, _ = _get_book_top(client, token_id)
        fresh_price = fresh_bid if fresh_bid > 0 else ref_price
        # If ai_prob not provided, assume edge persists (can't verify without it)
        fresh_edge = abs(ai_prob - fresh_price) if ai_prob > 0 else config.MIN_EDGE + 1e-9

        if fresh_edge <= config.MIN_EDGE:
            log.info("Poly edge gone (%.1f%%), walking away", fresh_edge * 100)
            return OrderResult(success=False, exchange="polymarket",
                               error="Edge gone after timeout")

        log.info("Poly re-posting at updated book (edge=%.1f%%)", fresh_edge * 100)
        return self._place_maker(client, token_id, amount_usd, ref_price,
                                 ai_prob, _is_retry=True)

    def cancel_all(self) -> bool:
        if not self.is_configured():
            return True
        try:
            self._get_client().cancel_all()
            return True
        except Exception as exc:
            log.error("Poly cancel_all failed: %s", exc)
            return False
