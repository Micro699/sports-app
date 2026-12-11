import os, sqlite3, threading, time, logging, datetime as dt, requests

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
DB = os.getenv("DB_PATH", "football.db")   # point DB_PATH at a persistent disk (e.g. /data/football.db) to keep data across deploys
LEAGUES = {"eng.1": "Premier League", "esp.1": "La Liga", "ger.1": "Bundesliga", "ita.1": "Serie A",
           "fra.1": "Ligue 1", "usa.1": "MLS", "ned.1": "Eredivisie", "por.1": "Primeira Liga",
           "uefa.champions": "Champions League", "uefa.europa": "Europa League",
           "uefa.europa.conf": "Conference League", "eng.2": "Championship", "sco.1": "Scottish Premiership"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS matches(event_id TEXT PRIMARY KEY, league TEXT, date TEXT, state TEXT, clock TEXT,
 home_id TEXT, home TEXT, away_id TEXT, away TEXT, hg INT, ag INT, hth INT, hta INT);
CREATE TABLE IF NOT EXISTS team_stats(event_id TEXT, team_id TEXT, corners REAL, yellow REAL, red REAL,
 fouls REAL, sot REAL, PRIMARY KEY(event_id, team_id));
CREATE TABLE IF NOT EXISTS players(event_id TEXT, team_id TEXT, player TEXT, goals REAL, sot REAL, starter INT,
 PRIMARY KEY(event_id, team_id, player));
CREATE TABLE IF NOT EXISTS done(event_id TEXT PRIMARY KEY);
"""

_LOCK = threading.RLock(); _CONN = None

def _conn():
    global _CONN
    if _CONN is None or _CONN[0] != DB:
        os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
        c = sqlite3.connect(DB, timeout=30, check_same_thread=False); c.row_factory = sqlite3.Row
        try: c.execute("PRAGMA journal_mode=WAL"); c.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.OperationalError: pass
        _CONN = (DB, c)
    return _CONN[1]

class _Res:
    def __init__(self, rows): self.rows = rows
    def fetchall(self): return self.rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def __iter__(self): return iter(self.rows)

class _DB:
    """One shared connection; every statement runs under a lock, so threads can never collide ('database is locked')."""
    def execute(self, sql, params=()):
        with _LOCK:
            cur = _conn().execute(sql, params)
            return _Res(cur.fetchall() if cur.description else [])
    def executescript(self, s):
        with _LOCK: _conn().executescript(s)
    def commit(self):
        with _LOCK: _conn().commit()
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): self.commit()

def db(): return _DB()

def init_db():
    with db() as c: c.executescript(SCHEMA)

def get(url, params=None, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200: return r.json()
            if r.status_code not in (429, 500, 502, 503): return None
        except requests.RequestException: pass
        time.sleep(2 ** i)
    return None

def _num(v):
    try: return float(v)
    except (TypeError, ValueError): return None

def parse_event(league, ev):
    c = ev["competitions"][0]; t = {x["homeAway"]: x for x in c["competitors"]}
    h, a = t["home"], t["away"]; st = ev["status"]["type"]["state"]
    def ht(x):
        ls = x.get("linescores") or []
        return int(ls[0]["value"]) if st == "post" and len(ls) >= 2 else None
    def sc(x):
        v = _num(x.get("score")); return int(v) if v is not None else None
    return (ev["id"], league, ev["date"], st, ev["status"].get("displayClock"), h["team"]["id"],
            h["team"]["displayName"], a["team"]["id"], a["team"]["displayName"], sc(h), sc(a), ht(h), ht(a))

def store_summary(con, eid, js):
    for t in (js.get("boxscore") or {}).get("teams", []):
        s = {x.get("name"): _num(x.get("displayValue")) for x in t.get("statistics", [])}
        con.execute("INSERT OR REPLACE INTO team_stats VALUES(?,?,?,?,?,?,?)", (eid, t["team"]["id"],
                    s.get("wonCorners"), s.get("yellowCards"), s.get("redCards"), s.get("foulsCommitted"), s.get("shotsOnTarget")))
    for r in js.get("rosters", []):
        for p in r.get("roster", []):
            s = {x.get("name"): _num(x.get("value")) for x in p.get("stats", [])}
            g = (s.get("totalGoals") or 0) if s else None   # None = no data (never guessed)
            con.execute("INSERT OR REPLACE INTO players VALUES(?,?,?,?,?,?)", (eid, r["team"]["id"],
                        p["athlete"]["displayName"], g, s.get("shotsOnTarget"), int(bool(p.get("starter")))))

def refresh_league(league, max_summaries=40, back=120, ahead=3, max_backfill=120):
    today = dt.date.today(); con = db()
    con.execute("CREATE TABLE IF NOT EXISTS days(league TEXT, day TEXT, PRIMARY KEY(league, day))")
    have = {r[0] for r in con.execute("SELECT day FROM days WHERE league=?", (league,))}
    recent = [today + dt.timedelta(days=i) for i in range(-1, ahead + 1)]
    old = [today - dt.timedelta(days=i) for i in range(2, back + 1)]
    for day in recent + [d for d in old if d.isoformat() not in have][:max_backfill]:
        js = get(f"{BASE}/{league}/scoreboard", {"dates": f"{day:%Y%m%d}"})
        if js is None: continue
        for ev in js.get("events", []):
            try: con.execute("INSERT OR REPLACE INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", parse_event(league, ev))
            except (KeyError, IndexError, TypeError): continue
        if day <= today - dt.timedelta(days=2): con.execute("INSERT OR IGNORE INTO days VALUES(?,?)", (league, day.isoformat()))
        con.commit(); time.sleep(0.3)
    todo = con.execute("SELECT event_id FROM matches WHERE league=? AND state='post' AND event_id NOT IN "
                       "(SELECT event_id FROM done) ORDER BY date DESC LIMIT ?", (league, max_summaries)).fetchall()
    for r in todo:
        s = get(f"{BASE}/{league}/summary", {"event": r["event_id"]})
        if s:
            try: store_summary(con, r["event_id"], s)
            except (KeyError, TypeError): logging.warning("bad summary %s", r["event_id"])
            con.execute("INSERT OR IGNORE INTO done VALUES(?)", (r["event_id"],)); con.commit()
        time.sleep(0.4)
    con.close()

def fetch_lineup(league, eid):
    out = {}
    for r in (get(f"{BASE}/{league}/summary", {"event": eid}) or {}).get("rosters", []):
        names = [p["athlete"]["displayName"] for p in r.get("roster", []) if p.get("starter")]
        if names: out[r["team"]["id"]] = names
    return out
