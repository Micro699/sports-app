import os, time, logging
from datetime import datetime, timedelta, timezone
from flask import Flask, jsonify, request, send_from_directory
from apscheduler.schedulers.background import BackgroundScheduler
import data_fetcher as df, predictor_model as pm, backtest as bt

app = Flask(__name__, static_folder="static")
df.init_db(); LINEUPS = {}

def refresh_all():
    # pass 1: fixtures only (fast, so every league shows upcoming matches quickly); pass 2: history + stats
    for kw in ({"max_summaries": 0, "max_backfill": 0}, {}):
        for lg in df.LEAGUES:
            try: df.refresh_league(lg, **kw)
            except Exception: logging.exception("refresh failed for %s", lg)
    try: bt.refit()
    except Exception: logging.exception("calibration refit failed")

sched = BackgroundScheduler(daemon=True)
sched.add_job(refresh_all, "interval", minutes=int(os.getenv("REFRESH_MIN", 30)), next_run_time=datetime.now(), max_instances=1)
sched.start()

@app.get("/")
def index(): return send_from_directory("static", "index.html")

BT = {}
@app.get("/backtest")
def backtest_page(): return send_from_directory("static", "backtest.html")

@app.get("/api/backtest")
def backtest_api():
    lg = request.args.get("league", "all"); hit = BT.get(lg)
    if not hit or time.time() - hit[0] > 600: hit = BT[lg] = (time.time(), bt.run(lg))
    return jsonify(hit[1])

@app.get("/api/health")
def health():
    with df.db() as c:
        n, post, done = (c.execute(s).fetchone()[0] for s in ("SELECT COUNT(*) FROM matches", "SELECT COUNT(*) FROM matches WHERE state='post'", "SELECT COUNT(*) FROM done"))
    return jsonify(matches=n, finished=post, summaries=done, calibration_matches=bt.cal.CAL["n"], calibrated=bt.cal.applied(), params=pm.PARAMS)

@app.get("/api/leagues")
def leagues(): return jsonify(df.LEAGUES)

@app.get("/api/matches")
def matches():
    q = request.args; lg = q.get("league", "all")
    page = max(int(q.get("page", 1) or 1), 1); per = min(int(q.get("per_page", 25) or 25), 50)
    start = q.get("from") or (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT00:00Z")
    where, args = ["date>=?"], [start]
    if q.get("to"): where.append("date<?"); args.append(q["to"])
    if lg != "all": where.append("league=?"); args.append(lg)
    w = " AND ".join(where)
    with df.db() as c:
        total = c.execute(f"SELECT COUNT(*) FROM matches WHERE {w}", args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM matches WHERE {w} ORDER BY date, league, event_id LIMIT ? OFFSET ?", args + [per, (page - 1) * per]).fetchall()
    return jsonify(items=[dict(r) for r in rows], total=total, page=page, per_page=per, pages=max(1, -(-total // per)))

HOT = {}
HOT_MIN = float(os.getenv("HOT_MIN", "60"))   # minimum model probability (%) for a Hot Pick; 60-70% was the best-calibrated band in the backtest

def _top(d):
    return max(d["x12"]["home"]["prob"], d["x12"]["draw"]["prob"], d["x12"]["away"]["prob"], d["goals"]["over2.5"]["prob"],
               d["goals"]["under2.5"]["prob"], d["btts"]["yes"]["prob"], d["btts"]["no"]["prob"])

@app.get("/api/hot")
def hot():
    """High-confidence picks for the chosen day: model pick >= HOT_MIN % and both teams have 8+ earlier matches, strongest first."""
    q = request.args; lg = q.get("league", "all"); fmt = "%Y-%m-%dT%H:%MZ"
    start = q.get("from") or datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00Z")
    end = q.get("to") or (datetime.strptime(start, fmt) + timedelta(days=1)).strftime(fmt)
    key = (lg, start, end); hit = HOT.get(key)
    if not hit or time.time() - hit[0] > 300:
        sql, args = "SELECT * FROM matches WHERE state IN ('pre','in') AND date>=? AND date<?", [start, end]
        if lg != "all": sql += " AND league=?"; args.append(lg)
        with df.db() as c: rows = c.execute(sql + " ORDER BY date", args).fetchall()
        ranked = []
        for r in rows:
            n = pm.sample_size(r)
            if n is None or n < 8: continue
            d = pm.predict(r["league"], r["event_id"])
            if "error" not in d and _top(d) >= HOT_MIN: ranked.append((_top(d), dict(r)))
        ranked.sort(key=lambda x: -x[0])
        hit = HOT[key] = (time.time(), [{**r, "rank": i + 1, "hot_prob": p} for i, (p, r) in enumerate(ranked[:25])])
    return jsonify(items=hit[1], total=len(hit[1]), page=1, pages=1, per_page=25, min_prob=HOT_MIN)

@app.get("/api/predict/<league>/<eid>")
def predict(league, eid):
    lu = None
    with df.db() as c:
        st = c.execute("SELECT state FROM matches WHERE event_id=?", (eid,)).fetchone()
    if st and st["state"] != "post" and not request.args.get("lite"):
        hit = LINEUPS.get(eid)
        if not hit or time.time() - hit[0] > 900: hit = LINEUPS[eid] = (time.time(), df.fetch_lineup(league, eid))
        lu = hit[1]
    return jsonify(pm.predict(league, eid, lu))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)))
