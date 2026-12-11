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
