"""Walk-forward backtest: every match is predicted using ONLY matches played before it (raw, uncalibrated model)."""
import math, time
import predictor_model as pm, calibration as cal
from data_fetcher import db

Q = "SELECT * FROM matches WHERE state='post' AND hg IS NOT NULL AND ag IS NOT NULL ORDER BY date"
def _res(r): return 0 if r["hg"] > r["ag"] else 1 if r["hg"] == r["ag"] else 2
def _ll(p): return -math.log(max(p, 1e-9))

def _walk(league, limit, params=None):
    by = {}
    for r in db().execute(Q): by.setdefault(r["league"], []).append(r)
    ev = sorted((r["date"], lg, i) for lg, rs in by.items() if league in ("all", lg) for i, r in enumerate(rs) if i >= 20)[-limit:]
    A = {k: dict(n=0, hit=0, br=0.0, bb=0.0, ll=0.0, lb=0.0) for k in ("1X2", "Over 2.5", "BTTS")}
    cb = [[0, 0.0, 0] for _ in range(10)]; rho_c = {}; skipped = 0; recs = []
    def add(name, ps, bs, os_, hit, ll, lb):
        s = A[name]; s["n"] += 1; s["hit"] += hit; s["ll"] += ll; s["lb"] += lb
        s["br"] += sum((p - o) ** 2 for p, o in zip(ps, os_)); s["bb"] += sum((p - o) ** 2 for p, o in zip(bs, os_))
    for _, lg, i in ev:
        rs = by[lg]; r = rs[i]; tr = [x for x in rs[:i] if x["date"] < r["date"]]
        if len(tr) < 20: skipped += 1; continue
        M = pm.build(tr, pm._dt(r["date"]), params); h, a = M["T"].get(r["home_id"]), M["T"].get(r["away_id"])
        if not h or not a or min(h["n"], a["n"]) < 3: skipped += 1; continue
        if lg not in rho_c or i - rho_c[lg][1] >= 25: rho_c[lg] = (pm.fit_rho(tr, M), i)
        lam, mu = pm.rates(M, h, a); g = pm.grid(lam, mu, rho_c[lg][0])
        P = lambda f: sum(p for (x, y), p in g.items() if f(x, y))
        p3 = [P(lambda x, y: x > y), P(lambda x, y: x == y), P(lambda x, y: x < y)]
        po, pb = P(lambda x, y: x + y > 2), P(lambda x, y: x > 0 and y > 0)
        n = len(tr); b3 = [sum(_res(x) == j for x in tr) / n for j in range(3)]
        bo = sum(x["hg"] + x["ag"] > 2 for x in tr) / n; bbt = sum(x["hg"] > 0 and x["ag"] > 0 for x in tr) / n
        k = _res(r); o3 = [int(k == j) for j in range(3)]; oo = int(r["hg"] + r["ag"] > 2); ob = int(r["hg"] > 0 and r["ag"] > 0)
        add("1X2", p3, b3, o3, int(p3.index(max(p3)) == k), _ll(p3[k]), _ll(b3[k]))
        add("Over 2.5", [po], [bo], [oo], int((po > .5) == bool(oo)), _ll(po if oo else 1 - po), _ll(bo if oo else 1 - bo))
        add("BTTS", [pb], [bbt], [ob], int((pb > .5) == bool(ob)), _ll(pb if ob else 1 - pb), _ll(bbt if ob else 1 - bbt))
        for p, o in zip(p3 + [po, pb], o3 + [oo, ob]):
            c = cb[min(int(p * 10), 9)]; c[0] += 1; c[1] += p; c[2] += o
        recs.append((p3, po, pb, o3, oo, ob))
    return A, cb, skipped, recs

_T = {"at": 0.0, "info": None}

def tune(limit=250):
    """Choose decay half-life, shrinkage and shots-blend by walk-forward Brier score; keep defaults unless clearly better (>0.5%)."""
    pm.load_sot(); default = dict(hl=60.0, k=4.0, w=0.0); best = bs = ds = None
    for w in (0.0, 0.5):
        for hl in (30.0, 60.0, 120.0):
            for k in (2.0, 4.0, 8.0):
                p = dict(hl=hl, k=k, w=w); A, _, _, recs = _walk("all", limit, p)
                if len(recs) < 150: return False
                s = sum(A[x]["br"] / A[x]["n"] for x in A)
                if p == default: ds = s
                if bs is None or s < bs: best, bs = p, s
    use = best if ds and bs < ds * 0.995 else default
    pm.PARAMS.update(use); pm._MC.clear()
    _T["info"] = {"params": use, "improvement_pct": round(100 * (1 - bs / ds), 2) if ds else 0.0}
    return True

def refit():
    """Retune the model (at most every 12h), then learn calibration maps and keep ONLY those that help on held-out matches."""
    if time.time() - _T["at"] > 12 * 3600 and tune(): _T["at"] = time.time()   # retry every refresh until there is enough data
    pm.load_sot()
    recs = _walk("all", 800)[3]; m = cal.fit_from(recs); c1, c2 = _check(recs, 0.7), _check(recs, 0.5)
    ok = {} if "error" in c1 or "error" in c2 else {a["market"]: a["gain"] > 0.5 and b["gain"] > 0.5 for a, b in zip(c1["markets"], c2["markets"])}
    for market, key in (("1X2", "x12"), ("Over 2.5", "over"), ("BTTS", "btts")):
        if not ok.get(market): m[key] = None
    cal.CAL.update(m); cal.CAL["at"] = time.time(); pm._MC.clear()

def _check(recs, frac=0.7):
    if len(recs) < 100: return {"error": "Needs at least 100 evaluated matches to test calibration. It stays off until then."}
    k = int(len(recs) * frac); m = cal.fit_from(recs[:k], 1); te = recs[k:]; raw = [0.0] * 3; cl = [0.0] * 3
    bs = lambda ps, os_: sum((p - o) ** 2 for p, o in zip(ps, os_))
    for r in te:
        c3 = cal.x12_with(m["x12"], r[0]); raw[0] += bs(r[0], r[3]); cl[0] += bs(c3, r[3])
        raw[1] += (r[1] - r[4]) ** 2; cl[1] += (cal._ap(m["over"], r[1]) - r[4]) ** 2
        raw[2] += (r[2] - r[5]) ** 2; cl[2] += (cal._ap(m["btts"], r[2]) - r[5]) ** 2
    nm = ("1X2", "Over 2.5", "BTTS")
    return {"train_n": k, "test_n": len(te), "markets": [{"market": nm[j], "raw": round(raw[j] / len(te), 4), "cal": round(cl[j] / len(te), 4),
            "gain": round(100 * (1 - cl[j] / raw[j]), 1)} for j in range(3)]}

def run(league="all", limit=400):
    A, cb, skipped, recs = _walk(league, limit); N = A["1X2"]["n"]
    if not N: return {"evaluated": 0, "skipped": skipped, "error": "Not enough stored history yet. Let the app run a few refresh cycles."}
    mk = [{"market": k, "accuracy": round(100 * s["hit"] / s["n"], 1), "brier": round(s["br"] / s["n"], 4), "brier_base": round(s["bb"] / s["n"], 4),
           "skill": round(100 * (1 - s["br"] / s["bb"]), 1) if s["bb"] else None, "logloss": round(s["ll"] / s["n"], 4),
           "logloss_base": round(s["lb"] / s["n"], 4)} for k, s in A.items()]
    sk = mk[0]["skill"] or 0
    verdict = ("Sample too small to judge (under 100 matches)." if N < 100 else "Beats the naive league-average baseline." if sk > 1 else
               "About equal to the naive league-average baseline." if sk > -1 else "Worse than the naive league-average baseline.")
    return {"evaluated": N, "skipped": skipped, "markets": mk, "verdict": verdict, "calcheck": _check(recs), "applied": cal.applied(), "params": dict(pm.PARAMS), "tuned": _T["info"],
            "calibration": [{"bin": f"{10*j}-{10*j+10}%", "n": c[0], "pred": round(100 * c[1] / c[0], 1) if c[0] else None,
                             "obs": round(100 * c[2] / c[0], 1) if c[0] else None} for j, c in enumerate(cb)]}
