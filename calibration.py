"""Platt-style probability calibration learned from walk-forward backtest results (no team-specific inputs)."""
import math

CAL = {"x12": None, "over": None, "btts": None, "n": 0, "at": 0}

def _lg(p): p = min(max(p, 1e-3), 1 - 1e-3); return math.log(p / (1 - p))
def _sg(z): return 1 / (1 + math.exp(-z))

def fit_platt(pairs, lam=1.0):
    """Logistic fit q = sigmoid(a*logit(p) + b), ridge-pulled toward identity (a=1, b=0) so small samples can't overfit."""
    a, b = 1.0, 0.0
    for _ in range(30):
        ga = gb = haa = hab = hbb = 0.0
        for p, o in pairs:
            x = _lg(p); q = _sg(a * x + b); w = q * (1 - q); e = q - o
            ga += e * x; gb += e; haa += w * x * x; hab += w * x; hbb += w
        ga += lam * (a - 1); gb += lam * b; haa += lam; hbb += lam
        det = haa * hbb - hab * hab
        if abs(det) < 1e-12: break
        da, db = (ga * hbb - gb * hab) / det, (gb * haa - ga * hab) / det
        a -= da; b -= db
        if abs(da) + abs(db) < 1e-8: break
    return (a, b)

def _ap(m, p): return p if m is None else _sg(m[0] * _lg(p) + m[1])
def x12_with(maps, p3):
    q = [_ap(m, p) for m, p in zip(maps or [None] * 3, p3)]; s = sum(q); return [v / s for v in q]
def x12(p3): return x12_with(CAL["x12"], p3)
def binary(kind, p): return _ap(CAL[kind], p)

def applied():
    """Markets whose live probabilities are currently being calibrated."""
    return [k for k, v in (("1X2", CAL["x12"]), ("Over 2.5", CAL["over"]), ("BTTS", CAL["btts"])) if v]

def fit_from(recs, min_matches=60):
    """recs: (p3, p_over, p_btts, o3, o_over, o_btts) per evaluated match."""
    if len(recs) < min_matches: return dict(x12=None, over=None, btts=None, n=0)
    return dict(x12=[fit_platt([(r[0][j], r[3][j]) for r in recs]) for j in range(3)],
                over=fit_platt([(r[1], r[4]) for r in recs]), btts=fit_platt([(r[2], r[5]) for r in recs]), n=len(recs))
