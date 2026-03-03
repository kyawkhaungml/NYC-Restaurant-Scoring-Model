# East Village Restaurant Buzz Pipeline

Scrapes Reddit, Yelp, Google Places, TikTok, and Instagram to build a
**frequency + composite buzz score** for restaurants in East Village, NYC.

---

## Setup

```bash
pip install praw requests pandas
```
---

## API Keys (get these first)

| Source | Where to get | Cost |
|--------|-------------|------|
| **Reddit** | reddit.com/prefs/apps → "create app" (script type) | Free |
| **Yelp** | yelp.com/developers → "Create App" | Free (500 req/day) |
| **Google Places** | console.cloud.google.com → Enable "Places API" | Free up to $200/mo credit |
| **Apify** *(optional)* | apify.com → Account → API tokens | ~$5-49/mo |

---

## Usage

### Option A — Environment variables (recommended)

```bash
export REDDIT_CLIENT_ID="your_id"
export REDDIT_CLIENT_SECRET="your_secret"
export YELP_API_KEY="your_yelp_key"
export GOOGLE_API_KEY="your_google_key"
export APIFY_API_KEY="your_apify_key"   # optional

python pipeline.py
```

### Option B — Edit CONFIG directly in pipeline.py

Open `pipeline.py` and fill in the `CONFIG` dict at the top:

```python
CONFIG = {
    "REDDIT_CLIENT_ID":     "abc123",
    "REDDIT_CLIENT_SECRET": "xyz789",
    "YELP_API_KEY":         "your_yelp_key",
    "GOOGLE_API_KEY":       "your_google_key",
    "APIFY_API_KEY":        "",  # leave blank to skip TikTok/Instagram
    ...
}
```

### Option C — Run just one step at a time

```python
from pipeline import *

# Just seed from Yelp
restaurants = fetch_yelp_restaurants(CONFIG)

# Just mine Reddit (no other API needed)
reddit_data = mine_reddit(restaurants, CONFIG)

# Score and print
df = compute_scores(restaurants, reddit_data, {}, CONFIG["WEIGHTS"])
print(df[["name", "buzz_score", "reddit_mentions"]].head(20))
```

---

## Output

Running the pipeline produces two files in `./output/`:

- `east_village_restaurants_YYYYMMDD_HHMM.csv` — full ranked list
- `east_village_restaurants_YYYYMMDD_HHMM.json` — same data as JSON

### CSV columns

| Column | Description |
|--------|-------------|
| `rank` | Overall buzz rank |
| `name` | Restaurant name |
| `buzz_score` | Composite score (0–max, higher = more buzz) |
| `reddit_mentions` | Times mentioned in Reddit posts + comments |
| `reddit_score` | Sum of upvotes on posts that mention this place |
| `yelp_rating` | Yelp star rating |
| `yelp_review_count` | Number of Yelp reviews |
| `google_rating` | Google Maps star rating |
| `google_review_count` | Number of Google reviews |
| `tiktok_mentions` | Times named in TikTok captions (via Apify) |
| `instagram_mentions` | Times named in Instagram captions (via Apify) |

---

## How scoring works

Each signal is normalized to [0, 1] via min-max scaling (log-scaled first for review counts since they're skewed). Then a weighted sum is computed:

```
buzz_score =
    reddit_mentions_norm   × 2.5
  + reddit_score_norm      × 0.5
  + yelp_review_norm       × 0.4
  + yelp_rating_norm       × 8.0
  + google_review_norm     × 0.3
  + google_rating_norm     × 6.0
  + tiktok_mentions_norm   × 2.0
  + instagram_mentions_norm × 1.5
```

You can tune the `WEIGHTS` dict in `CONFIG` to prioritize different signals.

---

## Tips

- **Start with Reddit + Yelp only** — zero cost and gets you 70% of the signal
- **Reddit is the richest source** for opinionated "best of" mentions
- If a restaurant doesn't appear in Reddit results, check that its name is in the Yelp seed list
- For TikTok/Instagram, Apify's free tier gives ~$5 of compute/month — usually enough for one run
- Run the pipeline weekly and diff the CSVs to track trending restaurants over time
