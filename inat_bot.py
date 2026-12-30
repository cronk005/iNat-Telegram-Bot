import math
import os
import time
import requests

# --- Configuration ---
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

# Minnesota, USA
PLACE_ID = 38

# Your home / target coordinates (Example: Saint Paul, MN)
CENTER_LAT = 44.939710
CENTER_LNG = -93.148206

# Target owl species: (iNaturalist taxon ID, max radius in MILES, or None for statewide)
TARGET_SPECIES = {
    # Radius-limited owls
    "Barred Owl": (19893, 30),
    "Great Horned Owl": (20044, 30),

    # Statewide owls (None = anywhere in MN)
    "Eastern Screech Owl": (19765, None),
    "Northern Saw-whet Owl": (20356, None),
    "Boreal Owl": (20359, None),
    "Great Gray Owl": (19890, None),
    "Burrowing Owl": (19975, None),
    "Northern Hawk Owl": (20372, None),
    "Snowy Owl": (144594, None),
    "Short-eared Owl": (20315, None),
    "American Barn Owl": (1578502, None),
}

# Build helper lookups
TAXON_RADIUS = {tid: max_miles for tid, max_miles in TARGET_SPECIES.values()}
TAXON_NAMES = {tid: name for name, (tid, _) in TARGET_SPECIES.items()}
TAXON_IDS = ",".join(str(tid) for tid in TAXON_RADIUS.keys())

STATE_FILE = "last_id.txt"

HEADERS = {
    "User-Agent": "MNOwlAlertBot/1.0 (github-actions)"
}


def distance_miles(lat1, lng1, lat2, lng2):
    """Calculate great-circle distance in miles using the Haversine formula."""
    R = 3958.8  # Earth's radius in miles (use 6371.0 for kilometers)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1))
        * math.cos(math.radians(lat2))
        * math.sin(dlng / 2) ** 2
    )
    return 2 * R * math.asin(math.sqrt(a))


def extract_coords(obs):
    """Extract (lat, lng) from an iNaturalist observation, or (None, None)."""
    geojson = obs.get("geojson")
    if geojson and isinstance(geojson.get("coordinates"), list) and len(geojson["coordinates"]) == 2:
        # GeoJSON is [lng, lat]
        lng, lat = geojson["coordinates"]
        return float(lat), float(lng)

    loc_str = obs.get("location")
    if loc_str and "," in loc_str:
        parts = loc_str.split(",")
        try:
            # iNat 'location' string is "lat,lng"
            return float(parts[0]), float(parts[1])
        except ValueError:
            pass

    return None, None


def get_last_id():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            content = f.read().strip()
            if content.isdigit():
                return int(content)
    return None


def save_last_id(obs_id):
    with open(STATE_FILE, "w") as f:
        f.write(str(obs_id))


def send_telegram(text):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    while True:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 429:
            retry_after = resp.json().get("parameters", {}).get("retry_after", 5)
            print(f"Telegram 429: waiting {retry_after}s before retrying...")
            time.sleep(retry_after + 1)
            continue
        resp.raise_for_status()
        # Use 3.1 instead of 1.1 if sending to a group chat (20 msgs/min limit)
        time.sleep(1.1)
        return resp


def check_observations():
    last_id = get_last_id()
    params = {
        "taxon_id": TAXON_IDS,
        "place_id": PLACE_ID,
        "order_by": "id",
        "order": "desc",
        "per_page": 20,
    }
    if last_id:
        params["id_above"] = last_id

    resp = requests.get(
        "https://api.inaturalist.org/v1/observations",
        params=params,
        headers=HEADERS,
        timeout=15,
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])

    if not results:
        print("No new owl observations found.")
        return

    # Reverse so alerts post oldest-to-newest and finish with the highest ID
    results.reverse()
    max_seen_id = max(obs["id"] for obs in results)

    # On the very first run, just record the latest ID without spamming history
    if last_id is None:
        save_last_id(max_seen_id)
        print(f"First run: saved latest observation ID {max_seen_id}.")
        return

    # Group observations by (species_name, normalized_place_guess)
    grouped = {}
    for obs in results:
        taxon_id = obs.get("taxon", {}).get("id")
        species = (
            TAXON_NAMES.get(taxon_id)
            or obs.get("species_guess")
            or "Unknown Owl"
        )
        max_miles = TAXON_RADIUS.get(taxon_id)

        # Check distance if this species has a radius limit
        dist_str = ""
        obs_lat, obs_lng = extract_coords(obs)
        if obs_lat is not None and obs_lng is not None:
            dist = distance_miles(CENTER_LAT, CENTER_LNG, obs_lat, obs_lng)
            if max_miles is not None and dist > max_miles:
                continue
            dist_str = f" ({dist:.1f} mi away)"
        elif max_miles is not None:
            # No coordinates (e.g., private location) — skip if species is radius-limited
            continue

        place = (obs.get("place_guess") or "Minnesota").strip()
        group_key = (species, place.lower())

        if group_key not in grouped:
            grouped[group_key] = {
                "species": species,
                "place": place,
                "dist_str": dist_str,
                "obs_list": [],
            }
        grouped[group_key]["obs_list"].append(obs)

    # Send one Telegram message per (species, location) group
    new_alerts = 0
    for data in grouped.values():
        obs_list = data["obs_list"]

        if len(obs_list) == 1:
            obs = obs_list[0]
            observer = obs.get("user", {}).get("login", "unknown")
            link = obs.get("uri")
            msg = (
                f"🦉 <b>New Owl Observation in Minnesota!</b>\n"
                f"<b>Species:</b> {data['species']}\n"
                f"<b>Location:</b> {data['place']}{data['dist_str']}\n"
                f"<b>Observer:</b> {observer}\n"
                f"<a href='{link}'>View Observation</a>"
            )
        else:
            lines = [
                f"🦉 <b>{len(obs_list)} New Reports: {data['species']}</b>",
                f"<b>Location:</b> {data['place']}{data['dist_str']}",
            ]
            for obs in obs_list:
                observer = obs.get("user", {}).get("login", "unknown")
                link = obs.get("uri")
                lines.append(f"• @{observer} — <a href='{link}'>View Observation</a>")
            msg = "\n".join(lines)

        send_telegram(msg)
        new_alerts += 1

    # Save highest ID *after* all sends succeed
    save_last_id(max_seen_id)
    print(f"Done. New alerts sent: {new_alerts}. Latest ID: {max_seen_id}.")


if __name__ == "__main__":
    check_observations()
