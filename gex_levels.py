#!/usr/bin/env python3
"""
gex_levels.py — build the gamma levels for the "Gamma Levels + Context" TradingView indicator.

Pulls the free (15-min delayed) CBOE options chain, computes dealer gamma exposure (GEX) per strike,
finds Call walls (C1-C3), Put walls (P1-P3), Absolute-gamma strikes (Ab1-Ab3) and the HVL / gamma-flip
(the price where total dealer gamma changes sign), converts everything to futures prices, and prints
one line to paste into the indicator's "Levels" box.

Examples
  python gex_levels.py --symbol NDX --fut 26838.25 --dte0          # 0DTE levels for NQ
  python gex_levels.py --symbol NDX --fut 26838.25 --max-dte 30    # all expiries out to 30 days
  python gex_levels.py --symbol SPX --fut 6712.50 --dte0           # ES
  python gex_levels.py --symbol QQQ --fut 26838.25 --map ratio     # ETF chain mapped by ratio
  python gex_levels.py ... --webhook https://discord.com/api/webhooks/...   # also post to Discord

Assumptions (standard GEX convention): dealers are long call gamma and short put gamma, so
call GEX = +gamma*OI*100*S^2*1%, put GEX = -gamma*OI*100*S^2*1%.
"""
import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import urllib.request
from collections import defaultdict
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CBOE_URL = "https://cdn.cboe.com/api/global/delayed_quotes/options/{}.json"
OPT_RE = re.compile(r"^([A-Z]+)(\d{6})([CP])(\d{8})$")
INDEXES = {"SPX", "NDX", "RUT", "VIX", "XSP", "DJX"}


def load_chain(symbol, path=None):
    if path:
        with open(path) as f:
            return json.load(f)
    sym = ("_" + symbol) if symbol in INDEXES else symbol
    req = urllib.request.Request(CBOE_URL.format(sym), headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def load_yahoo(symbol, today, dte0, max_dte):
    """Backup source: Yahoo Finance options chain (no greeks, so gamma is computed from IV)."""
    import yfinance as yf
    import time
    t = yf.Ticker(("^" + symbol) if symbol in INDEXES else symbol)
    expiries = ()
    for attempt in range(4):
        try:
            expiries = t.options
        except Exception as e:
            print(f"Yahoo error ({e})")
        if expiries:
            break
        wait = 30 * (attempt + 1)
        print(f"Yahoo returned no expiries (likely rate-limited); retrying in {wait}s...")
        time.sleep(wait)
        t = yf.Ticker(("^" + symbol) if symbol in INDEXES else symbol)
    spot = float(t.history(period="5d")["Close"].dropna().iloc[-1])
    rows = []
    for e in expiries:
        exp = dt.date.fromisoformat(e)
        dte = (exp - today).days
        if (dte0 and exp != today) or dte < 0 or dte > max_dte:
            continue
        ch = t.option_chain(e)
        for typ, df in (("C", ch.calls), ("P", ch.puts)):
            for _, r in df.iterrows():
                oi = r.get("openInterest")
                iv = r.get("impliedVolatility")
                rows.append({"exp": exp, "type": typ, "strike": float(r["strike"]), "gamma": 0.0,
                             "iv": float(iv) if iv == iv and iv else 0.0,
                             "oi": float(oi) if oi == oi and oi else 0.0})
    return spot, rows


def parse_options(chain):
    data = chain["data"]
    spot = float(data.get("current_price") or data.get("close"))
    rows = []
    for o in data["options"]:
        m = OPT_RE.match(o["option"])
        if not m:
            continue
        exp = dt.datetime.strptime(m.group(2), "%y%m%d").date()
        rows.append({
            "exp": exp,
            "type": m.group(3),
            "strike": int(m.group(4)) / 1000.0,
            "gamma": float(o.get("gamma") or 0.0),
            "iv": float(o.get("iv") or 0.0),
            "oi": float(o.get("open_interest") or 0.0),
        })
    return spot, rows


def bs_gamma(S, K, iv, T):
    if iv <= 0 or T <= 0 or S <= 0:
        return 0.0
    d1 = (math.log(S / K) + 0.5 * iv * iv * T) / (iv * math.sqrt(T))
    return math.exp(-0.5 * d1 * d1) / (math.sqrt(2 * math.pi) * S * iv * math.sqrt(T))


def years_to_expiry(exp, now):
    close = dt.datetime.combine(exp, dt.time(16, 0), tzinfo=ET)
    return max((close - now).total_seconds(), 15 * 60) / (365.0 * 24 * 3600)


def total_gex_at(S, rows, now):
    tot = 0.0
    for r in rows:
        g = bs_gamma(S, r["strike"], r["iv"], years_to_expiry(r["exp"], now))
        sign = 1.0 if r["type"] == "C" else -1.0
        tot += sign * g * r["oi"] * 100 * S * S * 0.01
    return tot


def find_hvl(spot, rows, now, width=0.06, steps=241):
    """Gamma flip: price where total dealer GEX crosses zero, closest to spot."""
    lo, hi = spot * (1 - width), spot * (1 + width)
    xs = [lo + (hi - lo) * i / (steps - 1) for i in range(steps)]
    ys = [total_gex_at(x, rows, now) for x in xs]
    flips = []
    for i in range(1, steps):
        if ys[i - 1] == 0 or (ys[i - 1] < 0) != (ys[i] < 0):
            x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
            flips.append(x0 if y1 == y0 else x0 - y0 * (x1 - x0) / (y1 - y0))
    return min(flips, key=lambda f: abs(f - spot)) if flips else None


INSTALL = ["📲 **HOW TO INSTALL THE INDICATORS ON TRADINGVIEW**\nDo this on a computer (tradingview.com or the TradingView desktop app). The phone app can't add custom scripts.\n\n**Step 1: Copy the code**\nOpen a link, select all the text, and copy it:\n• **Gamma Levels**: https://raw.githubusercontent.com/RSmalls1848/Gamma_Level/main/indicators/Gamma_Levels.pine\n• **Whale Pivot**: https://raw.githubusercontent.com/RSmalls1848/Gamma_Level/main/indicators/Whale_Pivot.pine\n\n**Step 2: Add it to your chart**\n1. Open any chart and click **Pine Editor** at the bottom of the screen.\n2. Click **Open → New blank indicator**.\n3. Select everything in the editor and delete it.\n4. Paste the code you copied.\n5. Click **Save** (give it a name), then **Add to chart**.\nRepeat for the second indicator.\n\n**Step 3: Find it again later**\nClick **Indicators** at the top of the chart → **My scripts**. Both indicators will be there.", '⚙️ **SETTING THEM UP**\n\n**Gamma Levels**\n• Works on **NQ / MNQ**, **ES / MES** and **IWM** charts.\n• Every morning the bot posts a levels line for each. Copy the line inside the box.\n• On your chart, click the indicator\'s ⚙️ settings and paste it into the matching box: **NQ levels**, **ES levels** or **IWM levels**. Set the expiry tag to what the post says, then click **OK**.\n• Drag the chart left so there\'s empty space to the right of the last candle. The walls and gauge draw there.\n• Some levels sit far from price. Drag the price scale on the right to zoom out if you can\'t see them.\n\n**Whale Pivot**\n• Use it on the **5-minute chart**.\n• Too many gold candles? Raise **Whale size** in settings from 3 to 4 or 5. Too few? Lower it to 2.5.\n\n**Something not showing?**\n• Panel says **"Paste ES levels"** (or NQ/IWM): that box is empty.\n• Panel says **"Not NQ / ES / IWM"**: you\'re on a different chart.\n• Red error when saving: post a screenshot here.\n\nSee the pinned 📖 glossary and color guide for what everything means.\n_Educational only - not financial advice._']

GLOSSARY = ['📖 **GAMMA LEVELS - GLOSSARY**\n\n**C1, C2, C3 - Call walls**: prices *above* the market where the most call-option gamma sits. Options dealers tend to sell into rallies there, so they act like **ceilings**. C1 is the strongest.\n**P1, P2, P3 - Put walls**: prices *below* the market where the most put-option gamma sits. Dealers tend to buy dips there, so they act like **floors**. P1 is the strongest.\n**HVL (gamma flip)**: the price where dealer gamma switches from positive to negative. The most important line of the day.\n**Positive gamma** (price *above* HVL): dealers calm the market down. Expect choppy, back-and-forth trade. Walls usually hold, so you fade them.\n**Negative gamma** (price *below* HVL): dealers speed moves up. Expect fast moves that keep going. Walls break more often, so you trade with the move.\n**Ab1, Ab2, Ab3**: other strikes with a lot of gamma. Smaller magnets and reaction points.\n**0DTE**: options that expire *today*. They drive most of the intraday moves.\n**Strength number** (the last number, e.g. `C1:27406:100`): how big the wall is compared to the others. 100 = biggest. On the chart it is the length of the bar.\n**Pts**: points of distance between price and a level.', "🐋 **WHALE PIVOT - GLOSSARY**\n\n**Whale**: a big trader. The indicator flags a 1-minute slice inside a 5-minute candle with about 3x normal volume.\n**Gold candle**: a candle with a whale inside it. A heads-up, *not* a trade.\n**🐋 in a green bubble (under candle)**: confirmed LONG signal. **🐋 in a red bubble (above candle)**: confirmed SHORT signal.\n**Aggression**: the whale pushed price its way and won. Trade *with* it.\n**Absorption**: the whale pushed, but price closed back against it, so the whale is trapped. Trade *against* it.\n**Delta**: buying volume minus selling volume in the candle. **Delta flip**: delta switches to your side on the signal candle. That's the final confirmation.\n**Whale zone**: a faint box at the price where the whale traded. The **number** on it counts how many times price came back. 0-2 = fresh and strongest. Gray box = broken, ignore it.\n**Entry / Stop / Target**: white line / red dashed line / green dashed line. Target = **3R**, three times what you risk.\n\n**Context levels on the chart**\n**PDH / PDL**: previous day high / low. **PWH / PWL**: previous week high / low. **W OPEN**: this week's opening price.\n**AS.H / AS.L**: Asia session high / low. **LO.H / LO.L**: London session high / low. **NY High / Low**: New York session high / low.\n\n**The setup**: price reaches a gamma wall or key level, then a gold candle with a 🐋 signal fires there. No level, no trade.\n_Educational only - not financial advice._"]


def post(webhook, text):
    req = urllib.request.Request(webhook, data=json.dumps({"content": text}).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": "gex-levels"})
    urllib.request.urlopen(req, timeout=20)


def use_fallback(a):
    """Re-run with the --fallback symbol (mapped by ratio, since it is usually an ETF)."""
    if not a.fallback:
        return
    print(f"Trying {a.fallback.upper()} instead.")
    args, skip = [], False
    for i, x in enumerate(sys.argv[1:]):
        if skip:
            skip = False
            continue
        if x in ("--symbol", "--fallback"):
            skip = True
            continue
        args.append(x)
    if a.fut is not None and "--fut" not in args:
        args += ["--fut", str(a.fut)]
    sys.argv = [sys.argv[0], "--symbol", a.fallback.upper()] + args
    main()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbol", default="NDX", help="Options underlying: NDX (NQ), SPX (ES), QQQ, SPY ...")
    ap.add_argument("--fut", type=float, help="Current futures price to map levels onto (e.g. NQ). Omit = raw strikes")
    ap.add_argument("--map", choices=["basis", "ratio"], help="basis = add (fut-spot); ratio = scale by fut/spot. Default: basis for indexes, ratio for ETFs")
    ap.add_argument("--dte0", action="store_true", help="Only today's expiry (0DTE)")
    ap.add_argument("--max-dte", type=int, default=45, help="Max days to expiry when not --dte0")
    ap.add_argument("--range", type=float, default=0.05, help="Only strikes within +/- this fraction of spot")
    ap.add_argument("--tick", type=float, default=0.25, help="Futures tick size for rounding")
    ap.add_argument("--file", help="Read chain JSON from a file instead of downloading")
    ap.add_argument("--webhook", help="Discord webhook URL to post the levels to")
    ap.add_argument("--now", help="Override current time, ISO format (testing)")
    ap.add_argument("--auto-fut", metavar="TICKER", help="Fetch the futures price from Yahoo (e.g. NQ=F) instead of --fut")
    ap.add_argument("--install", action="store_true", help="Post the TradingView install guide to Discord and exit")
    ap.add_argument("--glossary", action="store_true", help="Post the glossary of terms to Discord and exit")
    ap.add_argument("--fallback", metavar="SYMBOL", help="If no usable options data for --symbol, use this one instead (e.g. SPY for SPX)")
    ap.add_argument("--cron", help="The schedule that fired (from GitHub). Posts only from the run that matches 7:32 AM New York time, however late it starts")
    ap.add_argument("--only-hour", type=int, help="Exit quietly unless the current ET hour equals this (for DST-proof cron)")
    a = ap.parse_args()

    if a.glossary or a.install:
        for part in (INSTALL if a.install else GLOSSARY):
            print(part + "\n")
            if a.webhook:
                post(a.webhook, part)
        print("Posted." if a.webhook else "No webhook set; nothing posted.")
        return
    sym = a.symbol.upper()
    now = dt.datetime.fromisoformat(a.now).replace(tzinfo=ET) if a.now else dt.datetime.now(ET)
    cron = a.cron or os.environ.get("CRON", "")
    if cron:
        est = now.utcoffset() == dt.timedelta(hours=-5)
        want = "32 12 * * 1-5" if est else "32 11 * * 1-5"
        if cron.strip() != want:
            print(f"Schedule '{cron}' is the off-season twin of '{want}' - skipping so it posts once.")
            return
        if now.hour >= 10:
            print(f"Scheduled run started very late ({now:%H:%M} ET) - skipping. Run it by hand if you still want levels.")
            return
    elif a.only_hour is not None and now.hour != a.only_hour:
        print(f"Not {a.only_hour}:00 ET yet (now {now:%H:%M} ET) - skipping.")
        return
    if a.auto_fut and a.fut is None:
        import yfinance as yf
        a.fut = float(yf.Ticker(a.auto_fut).history(period="5d", interval="1m")["Close"].dropna().iloc[-1])
    today = now.date()
    try:
        spot, rows = parse_options(load_chain(sym, a.file))
        source = "CBOE"
    except Exception as e:
        if a.file:
            raise
        print(f"CBOE unavailable ({e}); using Yahoo Finance options instead.")
        spot, rows = load_yahoo(sym, today, False, 7 if a.dte0 else a.max_dte)
        source = "Yahoo"

    if a.dte0:
        future = sorted({r["exp"] for r in rows if r["exp"] >= today})
        if not future:
            print(f"No upcoming {sym} expiries found. Nothing posted.")
            return use_fallback(a)
        start = today if (today in future and now.hour < 16) else next((e for e in future if e > today), future[0])
        use = None
        for e in [x for x in future if x >= start]:
            if any(r["exp"] == e and r["oi"] > 0 and abs(r["strike"] / spot - 1) <= a.range for r in rows):
                use = e
                break
        if use is None:
            print(f"No {sym} expiries with open interest found yet. Nothing posted.")
            return use_fallback(a)
        rows = [r for r in rows if r["exp"] == use]
        exp_tag = f"0DTE ({use:%m/%d})" if use == start else f"next exp ({use:%m/%d})"
    else:
        rows = [r for r in rows if 0 <= (r["exp"] - today).days <= a.max_dte]
        exp_tag = f"≤{a.max_dte}DTE"
    rows = [r for r in rows if r["oi"] > 0 and abs(r["strike"] / spot - 1) <= a.range]
    if not rows:
        print(f"No {sym} options with open interest in range. Nothing posted.")
        return use_fallback(a)

    call_gex, put_gex = defaultdict(float), defaultdict(float)
    for r in rows:
        g = r["gamma"] or bs_gamma(spot, r["strike"], r["iv"], years_to_expiry(r["exp"], now))
        v = g * r["oi"] * 100 * spot * spot * 0.01
        (call_gex if r["type"] == "C" else put_gex)[r["strike"]] += v
    strikes = sorted(set(call_gex) | set(put_gex))
    net = {k: call_gex[k] - put_gex[k] for k in strikes}

    # Call walls = resistance above spot, put walls = support below spot (as on the chart in the video)
    calls = sorted([k for k in call_gex if k >= spot], key=call_gex.get, reverse=True)[:3]
    puts = sorted([k for k in put_gex if k <= spot], key=put_gex.get, reverse=True)[:3]
    used = set(calls) | set(puts)
    absg = [k for k in sorted(net, key=lambda k: abs(net[k]), reverse=True) if k not in used][:3]
    hvl = find_hvl(spot, rows, now)

    mode = a.map or ("basis" if sym in INDEXES else "ratio")

    def conv(px):
        if a.fut is None:
            return px
        out = px + (a.fut - spot) if mode == "basis" else px * (a.fut / spot)
        return round(out / a.tick) * a.tick

    def fmt(px):
        v = conv(px)
        return f"{v:.2f}".rstrip("0").rstrip(".")

    def strength(v, mx):
        return int(round(100 * v / mx)) if mx else 100

    parts = []
    mc = call_gex[calls[0]] if calls else 0
    mp = put_gex[puts[0]] if puts else 0
    ma = abs(net[absg[0]]) if absg else 0
    parts += [f"C{i+1}:{fmt(k)}:{strength(call_gex[k], mc)}" for i, k in enumerate(calls)]
    parts += [f"P{i+1}:{fmt(k)}:{strength(put_gex[k], mp)}" for i, k in enumerate(puts)]
    if hvl is not None:
        parts.append(f"HVL:{fmt(hvl)}")
    parts += [f"Ab{i+1}:{fmt(k)}:{strength(abs(net[k]), ma)}" for i, k in enumerate(absg)]
    line = ", ".join(parts)

    total = sum(net.values())
    if hvl is not None:
        regime = "POSITIVE" if spot >= hvl else "NEGATIVE"
    else:
        regime = "POSITIVE" if total_gex_at(spot, rows, now) >= 0 else "NEGATIVE"
    print(f"[{source}] {sym} spot {spot:,.2f} | {exp_tag} | net GEX ${total/1e9:,.2f}B per 1% | regime {regime}")
    if a.fut is not None:
        print(f"Mapped to futures {a.fut:,.2f} using {mode} ({'+' if a.fut >= spot else ''}{a.fut - spot:,.2f})" if mode == "basis"
              else f"Mapped to futures {a.fut:,.2f} using ratio {a.fut/spot:.4f}")
    print(f"Expiry tag: {exp_tag}")
    print("\nPaste into the indicator:\n" + line)

    if not a.webhook:
        print("WARNING: no Discord webhook set (add the DISCORD_WEBHOOK_GAMMA secret). Nothing posted.")
    if a.webhook:
        fut_name = (a.auto_fut or ("fut" if a.fut is not None else sym)).replace("=F", "")
        px = a.fut if a.fut is not None else spot
        cw = sorted((conv(k), f"C{i+1}") for i, k in enumerate(calls))
        pw = sorted((conv(k), f"P{i+1}") for i, k in enumerate(puts))
        above = next(((v, n) for v, n in cw if v > px), None)
        below = next(((v, n) for v, n in reversed(pw) if v < px), None)
        biggest_c = (conv(calls[0]), "C1") if calls else None
        biggest_p = (conv(puts[0]), "P1") if puts else None
        f = lambda v: f"{v:,.2f}".rstrip("0").rstrip(".")
        dd = (lambda v: f"{v:,.2f}") if px < 1000 else (lambda v: f"{v:,.0f}")
        hv = conv(hvl) if hvl is not None else None
        guide = ["**How to use it today**"]
        if hv is None:
            guide.append(f"\u2022 **Regime {regime}**: no gamma flip (HVL) within 6% of price, so the whole area around price is {regime.lower()} gamma. "
                         + ("Expect choppy, back-and-forth trade. Walls tend to hold." if regime == "POSITIVE" else "Expect fast moves that keep going."))
        if hv is not None:
            d = px - hv
            if regime == "POSITIVE":
                guide.append(f"\u2022 **Regime POSITIVE**: {fut_name} is {dd(abs(d))} pts above the HVL ({f(hv)}). Expect choppy, back-and-forth trade. Walls tend to hold.")
            else:
                guide.append(f"\u2022 **Regime NEGATIVE**: {fut_name} is {dd(abs(d))} pts below the HVL ({f(hv)}). Expect fast moves that keep going, especially down.")
        if above:
            guide.append(f"\u2022 **Ceiling**: {above[1]} at {f(above[0])} is the nearest call wall above (+{dd(above[0]-px)} pts)."
                         + (f" Strongest call wall: C1 {f(biggest_c[0])}." if biggest_c and biggest_c[1] != above[1] else ""))
        else:
            guide.append("\u2022 **Ceiling**: price is above every call wall. Upside is open; don't short just because it's high.")
        if below:
            guide.append(f"\u2022 **Floor**: {below[1]} at {f(below[0])} is the nearest put wall below (-{dd(px-below[0])} pts)."
                         + (f" Strongest put wall: P1 {f(biggest_p[0])}." if biggest_p and biggest_p[1] != below[1] else ""))
        else:
            guide.append("\u2022 **Floor**: price is below every put wall. Downside is open; don't buy just because it's low.")
        if regime == "POSITIVE":
            guide.append("\u2022 **Plan**: fade the walls. Look for a \U0001F40B SHORT at the call wall above and a \U0001F40B LONG at the put wall below, "
                         "best on *absorption* signals. Target the middle of the range or the opposite wall.")
        elif regime == "NEGATIVE":
            guide.append("\u2022 **Plan**: trade with the move, don't fade it. If price breaks a put wall, the next put wall is the target. "
                         "Favor *aggression* \U0001F40B signals in the direction of the move.")
        if hv is not None and abs(px - hv) / px > 0.02:
            guide.append(f"\u26a0\ufe0f **Caution**: the HVL is {abs(px - hv) / px * 100:.1f}% from price, which is unusually far. "
                         "It may be real (a strongly one-sided market), or it may come from weak options data. "
                         "Treat the HVL and regime as rough; the walls are more reliable.")
        if hv is not None:
            guide.append(f"\u2022 **Flip line**: if {fut_name} crosses {f(hv)} (HVL), the regime flips. Switch playbooks.")
        guide.append("\u2022 **Entry rule**: only trade a gold whale candle with a \U0001F40B signal *at* one of these levels. No level, no trade.")
        guide.append("_New here? See the pinned \U0001F4D6 glossary for what every term means._")
        if sym not in INDEXES and fut_name != sym:
            guide.append(f"_Built from {sym} options, scaled to {fut_name}._")
        title = f"{fut_name} ({sym})" if fut_name != sym else sym
        msg = {"content": f"**Gamma levels {title} - {exp_tag}** | regime **{regime}** | {fut_name} {f(px)}\n"
                          f"Paste into GEX Levels > **{ {"NDX": "NQ", "SPX": "ES", "SPY": "ES"}.get(sym, sym) } levels** (expiry tag `{exp_tag}`):\n```{line}```\n" + "\n".join(guide)}
        print("\n--- Discord post ---\n" + msg["content"])
        req = urllib.request.Request(a.webhook, data=json.dumps(msg).encode(),
                                     headers={"Content-Type": "application/json", "User-Agent": "gex-levels"})
        urllib.request.urlopen(req, timeout=20)
        print("Posted to Discord.")


if __name__ == "__main__":
    main()
