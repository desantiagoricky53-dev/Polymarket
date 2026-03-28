"""Polymarket exchange implementation.

Uses Gamma API (market discovery, no auth) and py-clob-client (CLOB trading).

Quirks handled:
- neg-risk markets filtered (unsellable tokens)
- FOK fails on thin markets -> fallback to GTC limit crossing spread
- Token IDs from Gamma clobTokenIds, not CLOB
- Minimum order: 5 shares
"""

from __future__ import annotations
import logging
from typing import Optional

import requests
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import MarketOrderArgs, OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY

import config
from exchange_base import Exchange, MarketInfo, OrderResult

log = logging.getLogger(__name__)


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
                    amount_usd: float, dry_run: bool = True) -> OrderResult:
        tid = market.yes_token_id if side == "YES" else market.no_token_id
        price = market.yes_price if side == "YES" else market.no_price

        if dry_run:
            log.info("[POLY DRY] %s %s @ %.3f ($%.2f)",
                     side, market.question[:50], price, amount_usd)
            return OrderResult(success=True, exchange="polymarket", dry_run=True,
                               filled_price=price,
                               filled_size=amount_usd / price if price > 0 else 0)

        client = self._get_client()
        # Try FOK
        try:
            mo = MarketOrderArgs(token_id=tid, amount=round(amount_usd, 2),
                                 side=BUY, order_type=OrderType.FOK)
            signed = client.create_market_order(mo)
            resp = client.post_order(signed, OrderType.FOK)
            return OrderResult(success=True, exchange="polymarket",
                               order_id=str(resp.get("orderID", "")),
                               raw_response=resp)
        except Exception as exc:
            log.warning("Poly FOK failed (%s), trying GTC", exc)

        # Fallback GTC
        try:
            best = self.get_best_price(market, side)
            if best <= 0:
                return OrderResult(success=False, exchange="polymarket",
                                   error="No price")
            cross = min(best + 0.01, 0.99)
            shares = amount_usd / cross
            if shares < 5:
                return OrderResult(success=False, exchange="polymarket",
                                   error="Below 5-share minimum")
            order = OrderArgs(token_id=tid, price=round(cross, 3),
                              size=round(shares, 2), side=BUY)
            signed = client.create_order(order)
            resp = client.post_order(signed, OrderType.GTC)
            return OrderResult(success=True, exchange="polymarket",
                               order_id=str(resp.get("orderID", "")),
                               filled_price=cross, filled_size=shares,
                               raw_response=resp)
        except Exception as exc:
            return OrderResult(success=False, exchange="polymarket", error=str(exc))

    def cancel_all(self) -> bool:
        if not self.is_configured():
            return True
        try:
            self._get_client().cancel_all()
            return True
        except Exception as exc:
            log.error("Poly cancel_all failed: %s", exc)
            return False
