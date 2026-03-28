"""Main bot loop: scan -> predict -> size -> trade -> monitor.

Run with:  python bot.py

Iterates over all enabled exchanges each cycle.  The core logic is
exchange-agnostic -- the Exchange interface handles platform specifics.
"""

from __future__ import annotations

import logging
import signal
import sys
import time
from datetime import datetime, timezone

import config
import ai_predictor
import telegram_alerts
import state_store
from exchange_base import Exchange, MarketInfo, OrderResult
from exchange_polymarket import PolymarketExchange
from exchange_kalshi import KalshiExchange
from risk_manager import RiskManager, Position
from arbitrage import find_cross_platform_arbs

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("bot")

risk = RiskManager()
_shutdown = False


def _handle_signal(signum, _frame):
    global _shutdown
    log.info("Signal %d received, shutting down...", signum)
    _shutdown = True


signal.signal(signal.SIGINT, _handle_signal)
signal.signal(signal.SIGTERM, _handle_signal)


def build_exchanges() -> list[Exchange]:
    registry: dict[str, type[Exchange]] = {
        "polymarket": PolymarketExchange,
        "kalshi": KalshiExchange,
    }
    exchanges: list[Exchange] = []
    for name in config.ENABLED_EXCHANGES:
        cls = registry.get(name)
        if cls is None:
            log.warning("Unknown exchange '%s', skipping", name)
            continue
        ex = cls()
        if not ex.is_configured():
            log.warning("%s enabled but credentials missing, skipping", name)
            continue
        exchanges.append(ex)
        log.info("Exchange enabled: %s", name)
    return exchanges


def scan_and_evaluate(exchange: Exchange) -> list[dict]:
    markets = exchange.fetch_markets(limit=config.SCAN_LIMIT)
    if not markets:
        return []

    opportunities = []
    for mkt in markets:
        if mkt.market_id in risk.positions:
            continue

        ai_prob, reasoning = ai_predictor.estimate_probability(
            question=mkt.question,
            description=mkt.description,
            current_yes_price=mkt.yes_price,
        )

        yes_edge = ai_prob - mkt.yes_price
        no_edge = (1 - ai_prob) - mkt.no_price

        if yes_edge > config.MIN_EDGE:
            opportunities.append({
                "market": mkt, "side": "YES", "ai_prob": ai_prob,
                "market_prob": mkt.yes_price, "edge": yes_edge,
                "reasoning": reasoning,
            })
        elif no_edge > config.MIN_EDGE:
            opportunities.append({
                "market": mkt, "side": "NO", "ai_prob": 1 - ai_prob,
                "market_prob": mkt.no_price, "edge": no_edge,
                "reasoning": reasoning,
            })

    opportunities.sort(key=lambda x: x["edge"], reverse=True)
    log.info("[%s] %d opportunities above %.0f%% edge",
             exchange.name, len(opportunities), config.MIN_EDGE * 100)
    return opportunities


def execute_trades(exchange: Exchange, opportunities: list[dict]) -> int:
    placed = 0
    for opp in opportunities:
        mkt: MarketInfo = opp["market"]
        side = opp["side"]
        edge = opp["edge"]

        size_usd = risk.compute_position_size(opp["ai_prob"], opp["market_prob"])
        if size_usd < 1.0:
            continue

        allowed, reason = risk.can_trade(edge, size_usd)
        if not allowed:
            continue

        price = mkt.yes_price if side == "YES" else mkt.no_price
        log.info("[%s] %s '%s' edge=%.1f%% $%.2f",
                 exchange.name, side, mkt.question[:55], edge * 100, size_usd)

        result: OrderResult = exchange.place_order(
            mkt, side, size_usd, dry_run=config.DRY_RUN,
            ai_prob=opp["ai_prob"],
        )

        if result.success:
            shares = size_usd / price if price > 0 else 0
            token = mkt.yes_token_id if side == "YES" else mkt.no_token_id
            if not token:
                token = mkt.ticker
            pos = Position(
                exchange=exchange.name, market_question=mkt.question,
                market_id=mkt.market_id, token_id=token,
                side=side, entry_price=price, size_usd=size_usd,
                shares=shares, ai_prob=opp["ai_prob"],
                market_prob=opp["market_prob"], edge=edge,
            )
            risk.record_entry(pos)
            telegram_alerts.alert_trade(
                "BUY", exchange.name, mkt.question, side,
                price, size_usd, edge, dry_run=config.DRY_RUN,
            )
            state_store.append_to_list("trade_log", {
                "action": "BUY", "exchange": exchange.name,
                "question": mkt.question, "side": side,
                "price": price, "size_usd": size_usd,
                "edge": edge, "ai_prob": opp["ai_prob"],
                "reasoning": opp["reasoning"],
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            placed += 1
    return placed


def monitor_positions(exchanges: list[Exchange]) -> None:
    if not risk.positions:
        return

    ex_map = {ex.name: ex for ex in exchanges}
    price_lookup: dict[str, float] = {}

    for mid, pos in risk.positions.items():
        ex = ex_map.get(pos.exchange)
        if not ex:
            continue
        try:
            dummy = MarketInfo(
                exchange=pos.exchange, market_id=mid,
                question=pos.market_question,
                yes_token_id=pos.token_id if pos.exchange == "polymarket" else "",
                ticker=pos.token_id if pos.exchange == "kalshi" else "",
            )
            bp = ex.get_best_price(dummy, pos.side)
            if bp > 0:
                price_lookup[mid] = bp
        except Exception:
            pass

    for mid in risk.check_stop_losses(price_lookup):
        pos = risk.positions.get(mid)
        if not pos:
            continue
        current = price_lookup.get(mid, pos.entry_price)
        risk.record_exit(mid, current, "stop_loss")
        telegram_alerts.alert_stop_loss(
            pos.exchange, pos.market_question, pos.entry_price, current,
        )


def check_arbs(exchanges: list[Exchange]) -> None:
    ex_map = {ex.name: ex for ex in exchanges}
    poly = ex_map.get("polymarket")
    kalshi = ex_map.get("kalshi")
    if not (poly and kalshi):
        return
    try:
        arbs = find_cross_platform_arbs(
            poly.fetch_markets(30), kalshi.fetch_markets(30),
        )
        for arb in arbs[:5]:
            telegram_alerts.alert_arb(
                arb["poly_question"], arb["poly_yes"],
                arb["kalshi_yes"], arb["gap"],
            )
            state_store.append_to_list("arb_alerts", arb)
    except Exception as exc:
        log.warning("Arb scan failed: %s", exc)


def push_state() -> None:
    summary = risk.get_summary()
    summary["last_update"] = datetime.now(timezone.utc).isoformat()
    summary["dry_run"] = config.DRY_RUN
    summary["exchanges"] = config.ENABLED_EXCHANGES
    state_store.put("bot_state", summary, ttl=300)


def main() -> None:
    mode = "DRY RUN" if config.DRY_RUN else "LIVE"
    log.info("=" * 60)
    log.info("AI Sniper starting -- %s", mode)
    log.info("Exchanges: %s", ", ".join(config.ENABLED_EXCHANGES))
    log.info("Max bet $%.0f | Min edge %.0f%% | Max exposure $%.0f",
             config.MAX_BET_SIZE, config.MIN_EDGE * 100, config.MAX_TOTAL_EXPOSURE)
    log.info("=" * 60)

    exchanges = build_exchanges()
    if not exchanges:
        log.error("No exchanges configured. Check credentials + ENABLED_EXCHANGES.")
        sys.exit(1)

    telegram_alerts.send(
        f"<b>Bot started</b> ({mode})\n"
        f"Exchanges: {', '.join(e.name for e in exchanges)}"
    )

    cycle = 0
    while not _shutdown:
        cycle += 1
        log.info("--- Cycle %d ---", cycle)
        try:
            total = 0
            for ex in exchanges:
                opps = scan_and_evaluate(ex)
                total += execute_trades(ex, opps)

            monitor_positions(exchanges)

            if len(exchanges) > 1 and cycle % 5 == 0:
                check_arbs(exchanges)

            push_state()
            log.info("Cycle %d: %d trades", cycle, total)

            if cycle % 10 == 0:
                s = risk.get_summary()
                telegram_alerts.send(
                    f"<b>Cycle {cycle}</b> | "
                    f"Positions: {s['open_positions']} | "
                    f"Exposure: ${s['total_exposure']:.2f}"
                )
        except Exception as exc:
            log.exception("Error in cycle %d", cycle)
            telegram_alerts.send(f"<b>ERROR</b> cycle {cycle}: {str(exc)[:200]}")

        for _ in range(config.SCAN_INTERVAL):
            if _shutdown:
                break
            time.sleep(1)

    log.info("Shutting down...")
    for ex in exchanges:
        ex.cancel_all()
    telegram_alerts.send("<b>Bot stopped</b>")


if __name__ == "__main__":
    main()
