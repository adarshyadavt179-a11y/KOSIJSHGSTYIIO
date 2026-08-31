from datetime import datetime, timezone
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.console import Group
from rich import box as rich_box

from config import futures_feeds_live, PRICE_PRECISION, SYMBOL_DISPLAY
from core.indicators import QuantitativeEngine
from core.multitimeframe import mtf, master_agent
from core.market_state import market_state


def _fmt_price(v):
    return f"{v:,.{PRICE_PRECISION}f}" if v else "—"


def _build_scalp_box(d, spark) -> Panel:
    """One compact Bloomberg-style scalp box for a single timeframe,
    including a mini sparkline chart of recent closes."""
    direction = d["direction"]
    color = "green" if direction == "LONG" else "red" if direction == "SHORT" else "yellow"
    arrow = "▲" if direction == "LONG" else "▼" if direction == "SHORT" else "●"

    t = Table(expand=True, box=None, pad_edge=False)
    t.add_column(justify="left", ratio=1)
    t.add_column(justify="right", ratio=1)

    price_txt = _fmt_price(d["close"])
    t.add_row("Price", price_txt)
    t.add_row("Entry", _fmt_price(d["entry"]))
    t.add_row("SL", _fmt_price(d["sl"]))
    t.add_row("TP", f"{_fmt_price(d['tp1'])}/{_fmt_price(d['tp2'])}/{_fmt_price(d['tp3'])}")
    t.add_row("RSI", f"{d['rsi']:.0f}  ATR {d['atr']:,.2f}")
    t.add_row(f"Chart ({d['bars']}b)", f"{spark}")

    inner = Group(
        Text(f"{arrow} {direction}\n", style=f"bold {color}"),
        t,
    )

    title = f"[bold {color}]{d['label']:>3s}[/bold {color}] {arrow} {direction} E{price_txt}"
    return Panel(
        inner,
        title=title,
        title_align="left",
        border_style=color,
        box=rich_box.ROUNDED,
        padding=(0, 1),
    )


def render_bloomberg_dashboard() -> Layout:
    layout = Layout()
    layout.split_column(
        Layout(name="header", size=3),
        Layout(name="master", size=9),
        Layout(name="grid", ratio=1),
        Layout(name="footer", size=3)
    )

    utc_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    feed_tag = "MEXC FUTURES" if futures_feeds_live() else "STALE (OFFLINE)"
    micro_price = QuantitativeEngine.calculate_micro_price(market_state.bids, market_state.asks)

    # ---- Header ----
    header_panel = Panel(
        Text(f" 🥇 BLOOMBERG {SYMBOL_DISPLAY} 30-TIMEFRAME SCALP TERMINAL | LIVE {feed_tag} | UTC: {utc_str} | LATENCY: {market_state.network_latency_ms:.1f}ms | PRICE {market_state.last_price:,.{PRICE_PRECISION}f} / MICRO {micro_price:,.{PRICE_PRECISION}f} | CVD {market_state.recent_cvd_5s:+.0f}", style="bold white on dark_blue"),
        style="dark_blue"
    )
    layout["header"].update(header_panel)

    # ---- Refresh all 30 timeframe aggregations + compute signals ----
    try:
        mtf.sync()
    except Exception:
        pass
    snapshots = mtf.snapshots()
    chosen = master_agent.analyze(snapshots)

    # ---- Master Agent: ONE best call (IDEAL ENTRY / SL / TARGET) ----
    if chosen:
        side = chosen["side"]
        color = "green" if side == "LONG" else "red"
        arrow = "▲" if side == "LONG" else "▼"
        m = Table(expand=True, box=None, padding=(0, 2))
        m.add_column("MASTER META", style="bold", justify="left")
        m.add_column("VALUE", style="bold", justify="left")
        m.add_row("🧠 MASTER SIDE", f"[bold {color}]{arrow} {side} (confluence of all 30 TFs)[/bold {color}]")
        m.add_row("IDEAL ENTRY", f"[bold {color}]{_fmt_price(chosen['entry'])}[/bold {color}]")
        m.add_row("IDEAL STOP LOSS", f"[bold red]{_fmt_price(chosen['sl'])}[/bold red]")
        m.add_row("IDEAL TARGET 1/2/3",
                  f"[bold green]{_fmt_price(chosen['tp1'])}[/bold green] / "
                  f"{_fmt_price(chosen['tp2'])} / {_fmt_price(chosen['tp3'])}")
        m.add_row("CONFIDENCE / SCORE / VOTE",
                   f"[bold {color}]{chosen['confidence']}[/bold {color}] / {chosen['score']:.0f} / 100 | "
                   f"[bold green]{chosen['longs']} LONG[/bold green] : [bold red]{chosen['shorts']} SHORT[/bold red] "
                   f"(agreement {chosen['agreement']*100:.0f}%)")

        body = Panel(m, title=f"[bold {color}]🧠 MASTER AGENT CONFLUENCE — ONE BEST CALL: {arrow} {side}[/bold {color}]",
                     border_style=color, box=rich_box.HEAVY)
    else:
        body = Panel(" [dim]No actionable signal across any timeframe — standing by for real MEXC data…[/dim]",
                     title="[bold yellow]🧠 MASTER AGENT — NO CONFLUENCE SIGNAL[/bold yellow]",
                     border_style="yellow")
    layout["master"].update(body)

    # ---- 30 scalp boxes grid (6 cols x 5 rows) + mini sparkline chart ----
    boxes = []
    for d in snapshots:
        boxes.append(_build_scalp_box(d, mtf.sparkline(d["tf"])))

    grid = Table(expand=True, box=None, padding=(0, 0), pad_edge=False)
    cols = 5
    rows = (len(boxes) + cols - 1) // cols
    for _ in range(cols):
        grid.add_column(ratio=1)
    for r in range(rows):
        row_cells = boxes[r * cols:(r + 1) * cols]
        while len(row_cells) < cols:
            row_cells.append("")
        grid.add_row(*row_cells)

    layout["grid"].update(Panel(
        grid,
        title="[bold cyan]30 TIMEFRAME SCALP BOXES — 1M..30M — 100% REAL MEXC XAU/USDT[/bold cyan]",
        border_style="cyan",
        padding=(0, 1),
    ))

    # ---- Footer ----
    feed_status = "MEXC FUTURES ACTIVE" if futures_feeds_live() else "OFFLINE"
    footer_style = "black on green" if futures_feeds_live() else "black on red"
    layout["footer"].update(Panel(
        Text(f" MEXC WEBSOCKETS {feed_status} | ALL 30 TIMEFRAMES AGGREGATED FROM REAL 1M STREAM | "
             f"MASTER AGENT = CONFLUENCE OF ALL 30 | IDEAL ENTRY/SL/TP ABOVE | PRESS CTRL+C TO EXIT ", style=footer_style),
        style="green" if futures_feeds_live() else "red"
    ))

    return layout
