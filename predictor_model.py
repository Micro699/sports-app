import math, itertools, time
_MC = {}
from datetime import datetime, timezone
import calibration as cal
from data_fetcher import db


def pois(k, l): return math.exp(-l) * l ** k / math.factorial(k)
def _dt(s): return datetime.fromisoformat(s.replace("Z", "+00:00"))
def tau(i, j, l, m, r):
    return {(0, 0): 1 - l * m * r, (0, 1): 1 + l * r, (1, 0): 1 + m * r, (1, 1): 1 - r}.get((i, j), 1.0)

PARAMS = {"hl": 60.0, "k": 4.0, "w": 0.0}   # decay half-life (days), shrinkage (games), shots blend; tuned by backtest.tune()
SOT = {}; CONV = [0.0]

def load_sot():
    """Shots on target per (event, team) plus the league-wide goals-per-shot-on-target rate."""
    rows = db().execute("SELECT s.event_id e, s.team_id t, s.sot v, m.hg, m.ag, m.home_id FROM team_stats s "
                        "JOIN matches m ON m.event_id = s.event_id WHERE s.sot IS NOT NULL AND m.hg IS NOT NULL").fetchall()
    new = {}; g = sh = 0.0
    for r in rows:
        new[(r["e"], r["t"])] = r["v"]; g += r["hg"] if r["t"] == r["home_id"] else r["ag"]; sh += r["v"]
    SOT.clear(); SOT.update(new); CONV[0] = g / sh if sh else 0.0

def build(rows, now, params=None):
    P = params or PARAMS; xi = math.log(2) / P["hl"]; T = {}; sh = sa = sw = 0
    for r in rows:
        w = math.exp(-xi * max((now - _dt(r["date"])).days, 0)); hg, ag = r["hg"], r["ag"]
        if P["w"] > 0 and CONV[0]:   # blend real goals with a shots-on-target estimate (steadier than goals alone)
            s1, s2 = SOT.get((r["event_id"], r["home_id"])), SOT.get((r["event_id"], r["away_id"]))
            if s1 is not None and s2 is not None:
                hg = (1 - P["w"]) * hg + P["w"] * CONV[0] * s1; ag = (1 - P["w"]) * ag + P["w"] * CONV[0] * s2
        sh += w * hg; sa += w * ag; sw += w
        for tid, gf, ga in ((r["home_id"], hg, ag), (r["away_id"], ag, hg)):
            d = T.setdefault(tid, dict(w=0, gf=0, ga=0, n=0)); d["w"] += w; d["gf"] += w * gf; d["ga"] += w * ga; d["n"] += 1
    LH, LA = sh / sw, sa / sw; LG = (LH + LA) / 2
    for d in T.values():
        s = d["n"] / (d["n"] + P["k"])
        d["att"] = 1 + s * (d["gf"] / d["w"] / LG - 1); d["def"] = 1 + s * (d["ga"] / d["w"] / LG - 1)
    return dict(T=T, LG=LG, HA=math.sqrt(LH / LA))

def rates(M, h, a):
    return M["LG"] * h["att"] * a["def"] * M["HA"], M["LG"] * a["att"] * h["def"] / M["HA"]

def fit_rho(rows, M):
    best, bl = 0.0, -1e18
    for rho in [x / 100 for x in range(-20, 6)]:
        ll = 0
        for r in rows:
            l, m = rates(M, M["T"][r["home_id"]], M["T"][r["away_id"]])
            t = tau(r["hg"], r["ag"], l, m, rho)
            if t <= 0: ll = -1e18; break
            ll += math.log(t)
        if ll > bl: best, bl = rho, ll
    return best

def grid(l, m, rho, n=10):
    g = {(i, j): pois(i, l) * pois(j, m) * tau(i, j, l, m, rho) for i in range(n) for j in range(n)}
    s = sum(g.values()); return {k: v / s for k, v in g.items()}

def sample_size(m):
    """Fewest earlier matches among the two teams, from the cached league model (None if no model yet)."""
    hit = _MC.get(m["league"])
    if not hit or time.time() - hit[0] >= 600:
        predict(m["league"], m["event_id"])   # builds and caches the league model
        hit = _MC.get(m["league"])
    if not hit: return None
    T = hit[1][2]["T"]; h, a = T.get(m["home_id"]), T.get(m["away_id"])
    return min(h["n"], a["n"]) if h and a else 0

def mk(p, note): return {"prob": round(100 * p, 1), "odds": round(1 / p, 2) if p > 0 else None, "note": note}
def res(i, j): return "1" if i > j else "2" if i < j else "X"

def team_avgs(con, tid):
    rows = con.execute("""SELECT s.corners c, o.corners ca, s.yellow y, s.red r FROM team_stats s
        JOIN team_stats o ON o.event_id=s.event_id AND o.team_id!=s.team_id JOIN matches m ON m.event_id=s.event_id
        WHERE s.team_id=? ORDER BY m.date DESC LIMIT 10""", (tid,)).fetchall()
    def avg(k):
        v = [r[k] for r in rows if r[k] is not None]; return (sum(v) / len(v)) if len(v) >= 3 else None
    return {k: avg(k) for k in ("c", "ca", "y", "r")}

def form(con, tid):
    out = []
    for r in con.execute("SELECT * FROM matches WHERE state='post' AND hg IS NOT NULL AND (home_id=? OR away_id=?) "
                         "ORDER BY date DESC LIMIT 5", (tid, tid)):
        gf, ga = (r["hg"], r["ag"]) if r["home_id"] == tid else (r["ag"], r["hg"])
        out.append("W" if gf > ga else "L" if gf < ga else "D")
    return "".join(out) or "Data Unavailable"

def scorers(con, tid, lam, d, names):
    note = "Confirmed starting XI"
    if not names:
        names = [r[0] for r in con.execute("SELECT player FROM players WHERE team_id=? AND starter=1 AND event_id=("
            "SELECT event_id FROM matches WHERE state='post' AND (home_id=? OR away_id=?) ORDER BY date DESC LIMIT 1)", (tid, tid, tid))]
        note = "Lineup unconfirmed: projected from last match's starters"
    rows = con.execute("""SELECT player, SUM(goals) g, SUM(sot) s, COUNT(goals) apps FROM players WHERE team_id=? AND event_id IN
        (SELECT event_id FROM matches WHERE state='post' AND (home_id=? OR away_id=?) ORDER BY date DESC LIMIT 10)
        GROUP BY player""", (tid, tid, tid)).fetchall()
    scale = lam / (d["gf"] / d["w"]) if d["gf"] > 0 else None
    c = [(1 - math.exp(-(r["g"] / r["apps"]) * scale), r) for r in rows if scale and r["player"] in names and r["apps"] >= 3 and r["g"]]
    c.sort(key=lambda x: -x[0])
    if not c: return {"status": "Insufficient Data", "players": []}
    return {"status": note, "players": [{"player": r["player"], **mk(p, f"{r['g']:.0f} goals in {r['apps']} apps, "
            f"{(r['s'] or 0) / r['apps']:.2f} SOT/app; opponent-adjusted team xG scale {scale:.2f}.")} for p, r in c[:2]]}

def predict(league, eid, lineup=None):
    con = db(); lineup = lineup or {}
    m = con.execute("SELECT * FROM matches WHERE event_id=?", (eid,)).fetchone()
    if not m: return {"error": "Match not found"}
    info = {"home": m["home"], "away": m["away"], "state": m["state"], "date": m["date"]}
    q = "SELECT * FROM matches WHERE state='post' AND hg IS NOT NULL AND ag IS NOT NULL"
    hit = _MC.get(league)   # cache the fitted league model for 10 minutes (saves lots of CPU on small servers)
    if hit and time.time() - hit[0] < 600: rows, pooled, M, rho = hit[1]
    else:
        rows = con.execute(q + " AND league=?", (league,)).fetchall(); pooled = False
        if len(rows) < 20: rows = con.execute(q).fetchall(); pooled = True
        M = build(rows, datetime.now(timezone.utc)) if len(rows) >= 20 else None
        rho = fit_rho(rows, M) if M else 0.0
        if M: _MC[league] = (time.time(), (rows, pooled, M, rho))
    if M is None: return {**info, "error": "Insufficient Data (no league baseline loaded yet)"}
    unk = {"att": 1.0, "def": 1.0, "n": 0, "w": 0, "gf": 0, "ga": 0}
    h, a = M["T"].get(m["home_id"], unk), M["T"].get(m["away_id"], unk)   # unknown team = league-average team
    n = min(h["n"], a["n"])
    lam, mu = rates(M, h, a); g = grid(lam, mu, rho)
    P = lambda f: sum(p for (i, j), p in g.items() if f(i, j))
    out = {**info, "confidence": "High" if n >= 8 else "Medium" if n >= 5 else "Low", "sample": n, "limited": n < 3, "calibrated": cal.applied(), "pooled": pooled,
           "xg": {"home": round(lam, 2), "away": round(mu, 2)},
           "form": {"home": form(con, m["home_id"]), "away": form(con, m["away_id"])}}
    ev = lambda p: f"Expected goals {lam:.2f}-{mu:.2f} from time-decayed attack/defence ratings."
    c3 = cal.x12([P(lambda i, j: i > j), P(lambda i, j: i == j), P(lambda i, j: i < j)])
    out["x12"] = {k: mk(p, ev(0)) for k, p in zip(("home", "draw", "away"), c3)}
    tot = f"Model total expected goals {lam + mu:.2f}."
    out["goals"] = {}
    for x in (1.5, 2.5, 3.5):
        p = P(lambda i, j, x=x: i + j > x)
        if x == 2.5: p = cal.binary("over", p)   # only the 2.5 line is backtested, so only it is calibrated
        out["goals"][f"over{x}"] = mk(p, tot); out["goals"][f"under{x}"] = mk(1 - p, tot)
    py = cal.binary("btts", P(lambda i, j: i > 0 and j > 0))
    out["btts"] = {"yes": mk(py, "Both attack/defence ratings imply scoring chances for each side."), "no": mk(1 - py, "Complement of BTTS Yes.")}
    out["dc"] = {"1X": mk(c3[0] + c3[1], "Home win or draw (same as Home +0.5 Asian handicap)."),
                 "X2": mk(c3[1] + c3[2], "Away win or draw (same as Away +0.5 Asian handicap)."),
                 "12": mk(c3[0] + c3[2], "Either team wins (no draw).")}
    out["combo"] = {"home_btts": mk(P(lambda i, j: i > j and j > 0), "Home win and both teams score (raw model)."),
                    "away_btts": mk(P(lambda i, j: i < j and i > 0), "Away win and both teams score (raw model).")}
    hts = [r for r in rows if r["hth"] is not None and r["hta"] is not None]
    out["htft"] = "Data Unavailable"
    if len(hts) >= 20:
        f = sum(r["hth"] + r["hta"] for r in hts) / max(1, sum(r["hg"] + r["ag"] for r in hts)); d = {}
        for h1, a1, h2, a2 in itertools.product(range(6), repeat=4):
            k = (res(h1, a1), res(h1 + h2, a1 + a2))
            d[k] = d.get(k, 0) + pois(h1, lam * f) * pois(a1, mu * f) * pois(h2, lam * (1 - f)) * pois(a2, mu * (1 - f))
        s = sum(d.values()); k = max(d, key=d.get); nm = {"1": "Home", "X": "Draw", "2": "Away"}
        out["htft"] = {"label": f"{nm[k[0]]} / {nm[k[1]]}", **mk(d[k] / s, f"League first-half goal share {f:.0%}, applied to both teams' expected goals.")}
        out["htft"]["top"] = [{"label": f"{nm[a]} / {nm[b]}", **mk(v / s, "Half-time/full-time combination.")} for (a, b), v in sorted(d.items(), key=lambda t: -t[1])[:5]]
    A, B = team_avgs(con, m["home_id"]), team_avgs(con, m["away_id"])
    out["corners"] = out["cards"] = "Data Unavailable"
    if None not in (A["c"], A["ca"], B["c"], B["ca"]):
        mean = (A["c"] + B["ca"]) / 2 + (B["c"] + A["ca"]) / 2; sd = math.sqrt(mean)
        out["corners"] = {"mean": round(mean, 1), "low": max(0, round(mean - sd)), "high": round(mean + sd),
                          "note": "Average of each team's corners won and the opponent's corners conceded (last 10)."}
    if None not in (A["y"], B["y"]):
        rr = (A["r"] or 0) + (B["r"] or 0)
        out["cards"] = {"yellows": round(A["y"] + B["y"], 1), "red_risk": round(100 * (1 - math.exp(-rr)), 1),
                        "note": "Sum of both teams' yellow-card rates per match; red risk from Poisson on combined red rate (last 10)."}
    out["scorers"] = {"home": scorers(con, m["home_id"], lam, h, lineup.get(m["home_id"])),
                      "away": scorers(con, m["away_id"], mu, a, lineup.get(m["away_id"]))}
    out["h2h"] = [f"{r['home']} {r['hg']}-{r['ag']} {r['away']}" for r in con.execute(
        "SELECT * FROM matches WHERE state='post' AND hg IS NOT NULL AND ((home_id=? AND away_id=?) OR (home_id=? AND away_id=?)) "
        "ORDER BY date DESC LIMIT 5", (m["home_id"], m["away_id"], m["away_id"], m["home_id"]))] or "Data Unavailable"
    return out
