# Football Quant Predictor

## Run locally
    python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
    pip install -r requirements.txt
    python main.py            # http://localhost:5000

The first refresh runs on start-up. It pulls 90 days of results per league and fetches match summaries
(25 per league per cycle, to respect rate limits), so predictions get richer over the first few cycles.

## Deploy on Render
Push to GitHub -> New Web Service -> it reads render.yaml. Keep ONE worker (one scheduler).
SQLite lives on ephemeral disk and rebuilds itself after a restart (attach a disk to keep it).

## Model notes
- Goals: Dixon-Coles style. Time-decayed (60-day half-life) attack/defence ratings relative to league mean,
  shrunk toward 1 by n/(n+4), home advantage = sqrt(league home goals / away goals), rho fitted by max likelihood.
- HT/FT: first-half goal share measured from league data; enumerated with independent Poisson halves.
- Corners/cards: last-10 team averages (for/against) from ESPN box scores.
- Scorers: goals per appearance (>=3 apps; ESPN gives no minutes), scaled by opponent-adjusted team xG proxy.
- Probabilities are model outputs, not back-calibrated against outcomes. No odds, reputation or hardcoded team weights are used.
