"""Telegram notifications. Fails silently if not configured."""

from __future__ import annotations
import logging, requests
import config

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/sendMessage"


def send(message: str) -> bool:
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        return False
    try:
        r = requests.post(
            API.format(token=config.TELEGRAM_BOT_TOKEN),
            json={"chat_id": config.TELEGRAM_CHAT_ID,
                   "text": message, "parse_mode": "HTML"},
            timeout=10,
        )
        return r.status_code == 200
    except requests.RequestException:
        return False


def alert_trade(action, exchange, question, side, price, size_usd, edge, dry_run=False):
    prefix = "DRY" if dry_run else "LIVE"
    send(f"[{prefix}] <b>{action}</b> on {exchange}\n"
         f"{question[:80]}\n{side} @ {price:.3f} | ${size_usd:.2f} | edge={edge:.1%}")


def alert_stop_loss(exchange, question, entry, current):
    send(f"STOP LOSS on {exchange}\n{question[:80]}\n{entry:.3f} -> {current:.3f}")


def alert_arb(question, poly_price, kalshi_price, gap):
    send(f"ARB DETECTED\n{question[:80]}\nPoly={poly_price:.3f} Kalshi={kalshi_price:.3f} gap={gap:.1%}")


def alert_error(error: str):
    send(f"⚠️ <b>ERROR</b>\n{str(error)[:500]}")


def alert_summary(summary: dict):
    send(f"📋 <b>Summary</b>\n"
         f"Positions: {summary.get('open_positions', 0)} | "
         f"Exposure: ${summary.get('total_exposure', 0):.2f} | "
         f"Trades: {summary.get('trade_count', 0)}")
