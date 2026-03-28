"""Streamlit dashboard for the multi-exchange AI Sniper bot.

    streamlit run dashboard.py --server.port 8501
"""

from __future__ import annotations
import time
import pandas as pd
import plotly.express as px
import streamlit as st

import config
import state_store

st.set_page_config(page_title="AI Sniper", page_icon="🎯", layout="wide")


def main():
    st.title("🎯 Prediction Market AI Sniper")

    bot_state = state_store.get("bot_state") or {}
    trade_log = state_store.get("trade_log") or []

    mode = "🧪 DRY RUN" if bot_state.get("dry_run", True) else "🔥 LIVE"
    exchanges = ", ".join(bot_state.get("exchanges", ["—"]))

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Mode", mode)
    c2.metric("Exchanges", exchanges)
    c3.metric("Open Positions", bot_state.get("open_positions", 0))
    c4.metric("Exposure", f"${bot_state.get('total_exposure', 0):.2f}")
    c5.metric("Total Trades", bot_state.get("trade_count", 0))

    st.caption(f"Last updated: {bot_state.get('last_update', 'Never')}")
    st.divider()

    # --- Open Positions ---
    st.subheader("Open Positions")
    positions = bot_state.get("positions", [])
    if positions:
        df = pd.DataFrame(positions)
        for col in ["edge"]:
            if col in df.columns:
                df[col] = df[col].apply(lambda x: f"{x:.1%}")
        for col in ["entry_price"]:
            if col in df.columns:
                df[col] = df[col].apply(lambda x: f"{x:.3f}")
        st.dataframe(df, use_container_width=True, hide_index=True)
    else:
        st.info("No open positions.")

    st.divider()

    # --- Trade Log ---
    st.subheader("Trade Log")
    if trade_log:
        df_all = pd.DataFrame(trade_log)

        # PnL curve
        with_pnl = [t for t in trade_log if "pnl" in t]
        if with_pnl:
            df_pnl = pd.DataFrame(with_pnl)
            df_pnl["cumulative_pnl"] = df_pnl["pnl"].cumsum()
            fig = px.line(df_pnl, x="timestamp", y="cumulative_pnl",
                          title="Cumulative PnL", color="exchange" if "exchange" in df_pnl.columns else None)
            fig.update_layout(height=300)
            st.plotly_chart(fig, use_container_width=True)

        # Edge + size distributions
        entries = [t for t in trade_log if t.get("action") == "BUY" and "edge" in t]
        if entries:
            df_e = pd.DataFrame(entries)
            ca, cb = st.columns(2)
            with ca:
                fig_edge = px.histogram(df_e, x="edge", nbins=20,
                                        color="exchange" if "exchange" in df_e.columns else None,
                                        title="Edge Distribution")
                fig_edge.update_layout(height=280)
                st.plotly_chart(fig_edge, use_container_width=True)
            with cb:
                fig_sz = px.histogram(df_e, x="size_usd", nbins=15,
                                       color="exchange" if "exchange" in df_e.columns else None,
                                       title="Position Sizes")
                fig_sz.update_layout(height=280)
                st.plotly_chart(fig_sz, use_container_width=True)

        # Recent trades table
        show_cols = [c for c in ["timestamp", "action", "exchange", "question",
                                  "side", "price", "size_usd", "edge"]
                     if c in df_all.columns]
        st.dataframe(df_all[show_cols].tail(30).iloc[::-1],
                     use_container_width=True, hide_index=True)
    else:
        st.info("No trades recorded yet.")

    st.divider()

    # --- Cross-platform arbs ---
    arbs = state_store.get("arb_alerts") or []
    if arbs:
        st.subheader("Cross-Platform Arbitrage Opportunities")
        df_arb = pd.DataFrame(arbs)
        for col in ["gap", "similarity"]:
            if col in df_arb.columns:
                df_arb[col] = df_arb[col].apply(lambda x: f"{x:.1%}" if isinstance(x, float) else x)
        st.dataframe(df_arb, use_container_width=True, hide_index=True)
        st.divider()

    with st.expander("Configuration"):
        st.json({
            "dry_run": config.DRY_RUN,
            "enabled_exchanges": config.ENABLED_EXCHANGES,
            "max_bet_size": config.MAX_BET_SIZE,
            "max_total_exposure": config.MAX_TOTAL_EXPOSURE,
            "min_edge": config.MIN_EDGE,
            "scan_limit": config.SCAN_LIMIT,
            "scan_interval": config.SCAN_INTERVAL,
            "stop_loss": config.STOP_LOSS,
        })

    time.sleep(15)
    st.rerun()


if __name__ == "__main__":
    main()
