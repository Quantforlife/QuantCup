"""Round score, rank points, totals, and per-team statements. Pure functions on integers (units)."""


def round_score(pnl, mdd):
    return pnl - mdd / 2                      # PnL - 0.5 x MDD (units; may be .5)


def rank_points(scores, weight):
    """scores: {team: score}. Linear W*(N-r)/(N-1); ties share the average. N=1 -> full weight."""
    n = len(scores)
    if n == 0:
        return {}
    if n == 1:
        return {t: float(weight) for t in scores}
    order = sorted(scores.items(), key=lambda kv: -kv[1])
    out, i = {}, 0
    while i < n:
        j = i
        while j + 1 < n and order[j + 1][1] == order[i][1]:
            j += 1
        pts = sum(weight * (n - (p + 1)) / (n - 1) for p in range(i, j + 1)) / (j - i + 1)
        for k in range(i, j + 1):
            out[order[k][0]] = round(pts, 6)
        i = j + 1
    return out


def statement(team, fills, final_fv, series, fees):
    """fills: [(tick, asset, side, price, qty, fee)] for one team, in order."""
    pos, avg, cash_flow, realised, trades = {}, {}, {}, {}, []
    for tick, a, side, p, q, fee in fills:
        s = 1 if side == "buy" else -1
        cash_flow[a] = cash_flow.get(a, 0) - s * p * q - fee
        cur, av = pos.get(a, 0), avg.get(a, 0.0)
        pnl = 0.0
        if cur and (cur > 0) != (s > 0):                     # closing (part of) a position
            c = min(q, abs(cur))
            pnl = (p - av) * c * (1 if cur > 0 else -1)
        newpos = cur + s * q
        if not cur or (cur > 0) == (s > 0):
            avg[a] = (av * abs(cur) + p * q) / abs(newpos) if newpos else 0.0
        elif (newpos > 0) != (cur > 0) and newpos:
            avg[a] = p
        pos[a] = newpos
        realised[a] = realised.get(a, 0.0) + pnl - fee
        if pnl:
            trades.append({"tick": tick, "asset": a, "pnl": round(pnl - fee, 2)})
    by_asset = {a: cash_flow.get(a, 0) + pos.get(a, 0) * final_fv[a] for a in set(cash_flow) | set(pos)}
    peak, mdd, mt = None, 0, 0
    for t, e in enumerate(series):
        peak = e if peak is None or e > peak else peak
        if peak - e > mdd:
            mdd, mt = peak - e, t
    trades.sort(key=lambda x: x["pnl"])
    return {"team": team, "pnl_by_asset": by_asset, "mdd": mdd, "mdd_tick": mt, "fees": fees,
            "worst_trades": trades[:3], "best_trades": trades[::-1][:3], "n_fills": len(fills)}
