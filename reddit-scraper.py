"""
East Village Restaurant Buzz Pipeline
======================================
Aggregates restaurant mentions and scores from:
  - Reddit (via PRAW)
  - Yelp Fusion API
  - Google Places API
  - Apify (TikTok/Instagram) [optional]

Output: scored CSV + JSON with frequency + composite score per restaurant
"""

import os
import json
import time
import re
import math
import requests
import pandas as pd
from collections import Counter, defaultdict
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

# ─── CONFIG ───────────────────────────────────────────────────────────────────

CONFIG = {
    # Reddit (get at reddit.com/prefs/apps)
    "REDDIT_CLIENT_ID":     os.getenv("REDDIT_CLIENT_ID", ""),
    "REDDIT_CLIENT_SECRET": os.getenv("REDDIT_CLIENT_SECRET", ""),
    "REDDIT_USER_AGENT":    "ev-restaurant-tracker/1.0",

    # Yelp (get at yelp.com/developers)
    "YELP_API_KEY": os.getenv("YELP_API_KEY", ""),

    # Google Places (console.cloud.google.com)
    "GOOGLE_API_KEY": os.getenv("GOOGLE_API_KEY", ""),

    # Apify (apify.com) — for TikTok/Instagram, optional
    "APIFY_API_KEY": os.getenv("APIFY_API_KEY", ""),

    # Search area
    "LOCATION":   "East Village, New York, NY",
    "LATITUDE":   40.7265,
    "LONGITUDE":  -73.9815,
    "RADIUS_M":   800,  # meters

    # Reddit subreddits to search
    "SUBREDDITS": ["FoodNYC", "nycfood", "AskNYC", "nyc", "eastvillage"],

    # How many Reddit posts to pull per subreddit
    "REDDIT_LIMIT": 500,

    # Score weights (tune these)
    "WEIGHTS": {
        "reddit_mentions":       2.5,
        "reddit_score":          0.5,   # upvote sum
        "yelp_review_count":     0.4,
        "yelp_rating":           8.0,
        "google_review_count":   0.3,
        "google_rating":         6.0,
        "tiktok_mentions":       2.0,
        "instagram_mentions":    1.5,
    },
}

# ─── STEP 1: SEED RESTAURANT LIST FROM YELP ──────────────────────────────────

def fetch_yelp_restaurants(config: dict) -> list[dict]:
    """
    Pull up to 200 restaurants in East Village from Yelp.
    Returns list of dicts with name, alias, yelp_id, address, rating, review_count.
    """
    if not config["YELP_API_KEY"]:
        print("[Yelp] No API key — skipping Yelp seed. Add YELP_API_KEY env var.")
        return []

    url = "https://api.yelp.com/v3/businesses/search"
    headers = {"Authorization": f"Bearer {config['YELP_API_KEY']}"}
    restaurants = []

    for offset in range(0, 200, 50):
        params = {
            "term": "restaurants",
            "location": config["LOCATION"],
            "radius": config["RADIUS_M"],
            "limit": 50,
            "offset": offset,
            "sort_by": "review_count",
        }
        resp = requests.get(url, headers=headers, params=params, timeout=10)
        if resp.status_code != 200:
            print(f"[Yelp] Error {resp.status_code}: {resp.text}")
            break

        data = resp.json()
        businesses = data.get("businesses", [])
        if not businesses:
            break

        for b in businesses:
            restaurants.append({
                "name":              b["name"],
                "yelp_id":           b["id"],
                "alias":             b["alias"],
                "address":           ", ".join(b["location"]["display_address"]),
                "yelp_rating":       b.get("rating", 0),
                "yelp_review_count": b.get("review_count", 0),
                "phone":             b.get("phone", ""),
                "categories":        ", ".join(c["title"] for c in b.get("categories", [])),
                "price":             b.get("price", ""),
                "latitude":          b["coordinates"].get("latitude"),
                "longitude":         b["coordinates"].get("longitude"),
            })

        time.sleep(0.5)

    print(f"[Yelp] Fetched {len(restaurants)} restaurants.")
    return restaurants


# ─── STEP 1b: SEED RESTAURANT LIST FROM GOOGLE PLACES ────────────────────────

def fetch_google_restaurants(config: dict) -> list[dict]:
    """
    Uses the Google Places API (New) Nearby Search to discover the most popular
    restaurants in East Village, sorted by POPULARITY (review count / prominence).
    Returns up to 20 results (max per request for the new API).
    """
    if not config["GOOGLE_API_KEY"]:
        print("[Google Discovery] No API key — cannot fetch restaurant list.")
        return []

    url = "https://places.googleapis.com/v1/places:searchNearby"
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": config["GOOGLE_API_KEY"],
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.formattedAddress,"
            "places.rating,places.userRatingCount,places.priceLevel,"
            "places.types,places.location"
        ),
    }
    body = {
        "includedTypes": ["restaurant"],
        "maxResultCount": 20,
        "rankPreference": "POPULARITY",
        "locationRestriction": {
            "circle": {
                "center": {
                    "latitude":  config["LATITUDE"],
                    "longitude": config["LONGITUDE"],
                },
                "radius": float(config["RADIUS_M"]),
            }
        },
    }

    restaurants = []
    try:
        resp = requests.post(url, headers=headers, json=body, timeout=10)
        data = resp.json()

        if "error" in data:
            print(f"[Google Discovery] API error: {data['error'].get('message', data['error'])}")
            return []

        price_map = {
            "PRICE_LEVEL_FREE": "",
            "PRICE_LEVEL_INEXPENSIVE": "$",
            "PRICE_LEVEL_MODERATE": "$$",
            "PRICE_LEVEL_EXPENSIVE": "$$$",
            "PRICE_LEVEL_VERY_EXPENSIVE": "$$$$",
        }

        for place in data.get("places", []):
            restaurants.append({
                "name":                place.get("displayName", {}).get("text", ""),
                "google_place_id":     place.get("id", ""),
                "address":             place.get("formattedAddress", ""),
                "google_rating":       place.get("rating", 0),
                "google_review_count": place.get("userRatingCount", 0),
                "yelp_rating":         0,
                "yelp_review_count":   0,
                "categories":          ", ".join(t.replace("_", " ").title() for t in place.get("types", [])[:3]),
                "price":               price_map.get(place.get("priceLevel", ""), ""),
                "latitude":            place.get("location", {}).get("latitude"),
                "longitude":           place.get("location", {}).get("longitude"),
            })

    except Exception as e:
        print(f"[Google Discovery] Error: {e}")

    # Sort by review count so most-reviewed appear first
    restaurants.sort(key=lambda r: r["google_review_count"], reverse=True)
    print(f"[Google Discovery] Found {len(restaurants)} restaurants in East Village.")
    return restaurants


# ─── STEP 2: GOOGLE PLACES ENRICHMENT ────────────────────────────────────────

def enrich_with_google(restaurants: list[dict], config: dict) -> list[dict]:
    """
    For each restaurant, look up Google Places to get google_review_count + google_rating.
    Uses Text Search API.
    """
    if not config["GOOGLE_API_KEY"]:
        print("[Google] No API key — skipping Google enrichment.")
        for r in restaurants:
            r["google_rating"] = 0
            r["google_review_count"] = 0
        return restaurants

    base_url = "https://maps.googleapis.com/maps/api/place/findplacefromtext/json"

    for i, r in enumerate(restaurants):
        query = f"{r['name']} {config['LOCATION']}"
        params = {
            "input": query,
            "inputtype": "textquery",
            "fields": "rating,user_ratings_total,place_id",
            "key": config["GOOGLE_API_KEY"],
            "locationbias": f"circle:{config['RADIUS_M']}@{config['LATITUDE']},{config['LONGITUDE']}",
        }
        try:
            resp = requests.get(base_url, params=params, timeout=10)
            data = resp.json()
            candidates = data.get("candidates", [])
            if candidates:
                c = candidates[0]
                r["google_rating"]       = c.get("rating", 0)
                r["google_review_count"] = c.get("user_ratings_total", 0)
                r["google_place_id"]     = c.get("place_id", "")
            else:
                r["google_rating"] = 0
                r["google_review_count"] = 0
        except Exception as e:
            print(f"[Google] Error for {r['name']}: {e}")
            r["google_rating"] = 0
            r["google_review_count"] = 0

        if i % 20 == 0:
            print(f"[Google] Enriched {i}/{len(restaurants)}...")
        time.sleep(0.1)  # stay under rate limit

    return restaurants


# ─── STEP 3: REDDIT MENTION MINING ───────────────────────────────────────────

def mine_reddit(restaurants: list[dict], config: dict) -> dict:
    """
    Searches each subreddit for East Village food posts and counts
    how many times each restaurant name appears.

    Returns: {restaurant_name: {"mentions": int, "score": int}}
    """
    try:
        import praw
    except ImportError:
        print("[Reddit] praw not installed. Run: pip install praw")
        return {}

    if not config["REDDIT_CLIENT_ID"]:
        print("[Reddit] No credentials — skipping Reddit mining.")
        return {}

    reddit = praw.Reddit(
        client_id=config["REDDIT_CLIENT_ID"],
        client_secret=config["REDDIT_CLIENT_SECRET"],
        user_agent=config["REDDIT_USER_AGENT"],
    )

    # Build name lookup: lowercase -> canonical name
    name_lookup = {}
    for r in restaurants:
        name_lookup[r["name"].lower()] = r["name"]
        # Also add common short forms (first word if > 1 word)
        words = r["name"].split()
        if len(words) > 1:
            short = words[0].lower()
            if len(short) > 4:  # skip short words like "the", "le"
                name_lookup.setdefault(short, r["name"])

    reddit_data = defaultdict(lambda: {"mentions": 0, "score": 0})
    search_queries = [
        "east village restaurant",
        "east village food",
        "east village nyc eat",
        "east village brunch lunch dinner",
    ]

    for sub_name in config["SUBREDDITS"]:
        sub = reddit.subreddit(sub_name)
        for query in search_queries:
            try:
                posts = list(sub.search(query, limit=config["REDDIT_LIMIT"], sort="relevance"))
                print(f"[Reddit] r/{sub_name} '{query}' → {len(posts)} posts")

                for post in posts:
                    text = (post.title + " " + (post.selftext or "")).lower()

                    # Also grab top-level comments
                    try:
                        post.comments.replace_more(limit=0)
                        for comment in post.comments.list()[:50]:
                            text += " " + comment.body.lower()
                    except Exception:
                        pass

                    for name_lower, canonical in name_lookup.items():
                        # Use word-boundary matching to avoid partial hits
                        pattern = r'\b' + re.escape(name_lower) + r'\b'
                        matches = re.findall(pattern, text)
                        if matches:
                            reddit_data[canonical]["mentions"] += len(matches)
                            reddit_data[canonical]["score"]    += post.score

                time.sleep(1)  # be polite
            except Exception as e:
                print(f"[Reddit] Error on r/{sub_name}: {e}")

    print(f"[Reddit] Found mentions for {len(reddit_data)} restaurants.")
    return dict(reddit_data)


# ─── STEP 4: TIKTOK / INSTAGRAM VIA APIFY (OPTIONAL) ────────────────────────

def fetch_social_mentions(restaurants: list[dict], config: dict) -> dict:
    """
    Uses Apify's TikTok and Instagram scrapers to count mentions.
    Requires APIFY_API_KEY. If not set, returns empty dict.

    Returns: {restaurant_name: {"tiktok": int, "instagram": int}}
    """
    if not config["APIFY_API_KEY"]:
        print("[Apify] No API key — skipping TikTok/Instagram.")
        return {}

    social_data = defaultdict(lambda: {"tiktok": 0, "instagram": 0})
    headers = {"Content-Type": "application/json"}
    apify_base = "https://api.apify.com/v2"
    token = config["APIFY_API_KEY"]

    # ── TikTok hashtag search ──────────────────────────────────────
    hashtags = ["eastvillagenyc", "eastvillagefood", "nycfood", "nycrestaurant"]
    tiktok_actor = "clockworks/tiktok-scraper"

    tiktok_payload = {
        "hashtags": hashtags,
        "resultsPerPage": 100,
        "maxProfilesPerQuery": 1,
    }
    try:
        run_resp = requests.post(
            f"{apify_base}/acts/{tiktok_actor}/runs?token={token}",
            json=tiktok_payload, headers=headers, timeout=30
        )
        run_id = run_resp.json()["data"]["id"]
        print(f"[Apify/TikTok] Run started: {run_id}")

        # Poll for completion (max 3 min)
        for _ in range(36):
            time.sleep(5)
            status_resp = requests.get(
                f"{apify_base}/actor-runs/{run_id}?token={token}", timeout=10
            )
            status = status_resp.json()["data"]["status"]
            if status in ("SUCCEEDED", "FAILED", "ABORTED"):
                break

        if status == "SUCCEEDED":
            dataset_id = run_resp.json()["data"]["defaultDatasetId"]
            items_resp  = requests.get(
                f"{apify_base}/datasets/{dataset_id}/items?token={token}&limit=1000",
                timeout=30
            )
            for item in items_resp.json():
                text = (item.get("text", "") + " " + item.get("desc", "")).lower()
                for r in restaurants:
                    if r["name"].lower() in text:
                        social_data[r["name"]]["tiktok"] += 1
    except Exception as e:
        print(f"[Apify/TikTok] Error: {e}")

    # ── Instagram hashtag search ───────────────────────────────────
    ig_actor = "apify/instagram-hashtag-scraper"
    ig_hashtags = ["eastvillagenyc", "eastvillagefood", "nycfoodie"]
    ig_payload = {
        "hashtags": ig_hashtags,
        "resultsLimit": 100,
    }
    try:
        run_resp = requests.post(
            f"{apify_base}/acts/{ig_actor}/runs?token={token}",
            json=ig_payload, headers=headers, timeout=30
        )
        run_id = run_resp.json()["data"]["id"]
        print(f"[Apify/Instagram] Run started: {run_id}")

        for _ in range(36):
            time.sleep(5)
            status_resp = requests.get(
                f"{apify_base}/actor-runs/{run_id}?token={token}", timeout=10
            )
            status = status_resp.json()["data"]["status"]
            if status in ("SUCCEEDED", "FAILED", "ABORTED"):
                break

        if status == "SUCCEEDED":
            dataset_id = run_resp.json()["data"]["defaultDatasetId"]
            items_resp  = requests.get(
                f"{apify_base}/datasets/{dataset_id}/items?token={token}&limit=1000",
                timeout=30
            )
            for item in items_resp.json():
                caption = item.get("caption", "").lower()
                for r in restaurants:
                    if r["name"].lower() in caption:
                        social_data[r["name"]]["instagram"] += 1
    except Exception as e:
        print(f"[Apify/Instagram] Error: {e}")

    print(f"[Apify] Social mentions found for {len(social_data)} restaurants.")
    return dict(social_data)


# ─── STEP 5: SCORING ─────────────────────────────────────────────────────────

def minmax_normalize(series: pd.Series) -> pd.Series:
    """Normalize a series to [0, 1]."""
    mn, mx = series.min(), series.max()
    if mx == mn:
        return pd.Series([0.0] * len(series), index=series.index)
    return (series - mn) / (mx - mn)


def compute_scores(restaurants: list[dict], reddit_data: dict, social_data: dict, weights: dict) -> pd.DataFrame:
    """
    Merge all signals and compute a composite buzz score.
    """
    df = pd.DataFrame(restaurants)

    # Attach Reddit data
    df["reddit_mentions"] = df["name"].map(lambda n: reddit_data.get(n, {}).get("mentions", 0))
    df["reddit_score"]    = df["name"].map(lambda n: reddit_data.get(n, {}).get("score", 0))

    # Attach social data
    df["tiktok_mentions"]    = df["name"].map(lambda n: social_data.get(n, {}).get("tiktok", 0))
    df["instagram_mentions"] = df["name"].map(lambda n: social_data.get(n, {}).get("instagram", 0))

    # Log-scale review counts (they're very skewed)
    for col in ["yelp_review_count", "google_review_count"]:
        df[col] = df[col].fillna(0).apply(lambda x: math.log1p(x))

    # Normalize each signal
    signal_cols = [
        "reddit_mentions", "reddit_score",
        "yelp_review_count", "yelp_rating",
        "google_review_count", "google_rating",
        "tiktok_mentions", "instagram_mentions",
    ]
    for col in signal_cols:
        if col not in df.columns:
            df[col] = 0
        df[col] = df[col].fillna(0)
        df[f"{col}_norm"] = minmax_normalize(df[col])

    # Weighted composite score
    df["buzz_score"] = sum(
        df[f"{col}_norm"] * weights.get(col, 1.0)
        for col in signal_cols
    )

    # Round for readability
    df["buzz_score"] = df["buzz_score"].round(4)

    # Sort by buzz score
    df = df.sort_values("buzz_score", ascending=False).reset_index(drop=True)
    df.index += 1  # rank starts at 1

    return df


# ─── STEP 6: OUTPUT ───────────────────────────────────────────────────────────

def save_outputs(df: pd.DataFrame, out_dir: str = "."):
    os.makedirs(out_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M")

    # ── CSV ──
    csv_cols = [
        "name", "address", "categories", "price",
        "yelp_rating", "yelp_review_count",
        "google_rating", "google_review_count",
        "reddit_mentions", "reddit_score",
        "tiktok_mentions", "instagram_mentions",
        "buzz_score",
    ]
    csv_cols = [c for c in csv_cols if c in df.columns]
    csv_path = os.path.join(out_dir, f"east_village_restaurants_{timestamp}.csv")
    df[csv_cols].to_csv(csv_path, index_label="rank")
    print(f"[Output] CSV saved: {csv_path}")

    # ── JSON ──
    json_path = os.path.join(out_dir, f"east_village_restaurants_{timestamp}.json")
    records = df[csv_cols].reset_index().rename(columns={"index": "rank"}).to_dict(orient="records")
    with open(json_path, "w") as f:
        json.dump(records, f, indent=2)
    print(f"[Output] JSON saved: {json_path}")

    # ── Pretty top-20 print ──
    print("\n" + "═" * 70)
    print(f"  TOP 20 MOST-BUZZED EAST VILLAGE RESTAURANTS")
    print("═" * 70)
    top = df.head(20)
    for rank, row in top.iterrows():
        price = row.get("price", "") or ""
        print(f"  #{rank:>2}  {row['name']:<35} score={row['buzz_score']:.3f}  {price}")
    print("═" * 70 + "\n")

    return csv_path, json_path


# ─── MAIN ─────────────────────────────────────────────────────────────────────

def run_pipeline(config: dict = CONFIG, out_dir: str = "output"):
    print("\n🍜  East Village Restaurant Buzz Pipeline")
    print("=" * 50)

    # 1. Seed list from Yelp — TEMPORARILY DISABLED (maintenance)
    # restaurants = fetch_yelp_restaurants(config)

    # 1b. Discover restaurants from Google Places (most reviewed / most prominent)
    restaurants = fetch_google_restaurants(config)
    if not restaurants:
        print("[Pipeline] Google discovery returned no results. Check your API key.")
        return None, None, None

    # 2. Google enrichment — skipped (data already fetched in step 1b)
    # restaurants = enrich_with_google(restaurants, config)
    print(f"[Google] Using {len(restaurants)} restaurants discovered via Google Places.")

    # 3. Reddit mining — TEMPORARILY DISABLED (pending API approval)
    # reddit_data = mine_reddit(restaurants, config)
    print("[Reddit] Skipped — pending API approval.")
    reddit_data = {}

    # 4. TikTok/Instagram — TEMPORARILY DISABLED
    # social_data = fetch_social_mentions(restaurants, config)
    print("[Social] Skipped — Apify not configured.")
    social_data = {}

    # 5. Score
    df = compute_scores(restaurants, reddit_data, social_data, config["WEIGHTS"])

    # 6. Save
    csv_path, json_path = save_outputs(df, out_dir)

    return df, csv_path, json_path


if __name__ == "__main__":
    run_pipeline()