import json
import math
import os
import time
import requests

# --- Configuration ---
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
EBIRD_API_KEY = os.environ["EBIRD_API_KEY"]

REGION_CODE = "US-MN"  # Minnesota
STATE_FILE = "ebird_seen.json"

# Your home / target coordinates (Example: Saint Paul, MN)
CENTER_LAT = 44.939710
CENTER_LNG = -93.148206

# Target owl species: (eBird code, max radius in MILES, or None for statewide)
TARGET_SPECIES = {
    # Radius-limited owls
    "Barred Owl": ("brdowl", 30),
    "Great Horned Owl": ("grhowl", 30),

    # Statewide owls (None = anywhere in MN)
    "Eastern Screech-Owl": ("easowl1", None),
    "Northern Saw-whet Owl": ("nswowl", None),
    "Boreal Owl": ("borowl", None),
    "Great Gray Owl": ("grgowl", None),
    "Burrowing Owl": ("burowl", None),
    "Northern Hawk Owl": ("nohowl", None),
    "Snowy Owl": ("snoowl1", None),
    "Short-eared Owl": ("sheowl", None),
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


def load_seen():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r") as f:
            try:
                return set(json.load(f))
            except json.JSONDecodeError:
                return set()
    return None


def save_seen(seen_set):
    # Keep the most recent 1,000 IDs so the file stays small
    trimmed = sorted(seen_set)[-1000:]
    with open(STATE_FILE, "w") as f:
        json.dump(trimmed, f)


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


def check_ebird():
    seen = load_seen()
    first_run = seen is None
    if first_run:
        seen = set()

    headers = {"X-eBirdApiToken": EBIRD_API_KEY}
    new_alerts = 0

    try:
        for common_name, (sp_code, max_miles) in TARGET_SPECIES.items():
            url = f"https://api.ebird.org/v2/data/obs/{REGION_CODE}/recent/{sp_code}"
            params = {"back": 2}  # Look back 2 days

            resp = requests.get(url, headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                print(f"Error fetching {common_name}: {resp.status_code}")
                continue

            # Group unseen observations by location ID for this species
            grouped = {}
            for obs in resp.json():
                sub_id = obs.get("subId", "")
                uid = f"{sub_id}_{sp_code}"
                if uid in seen:
                    continue

                dist_str = ""
                obs_lat = obs.get("lat")
                obs_lng = obs.get("lng")
                if obs_lat is not None and obs_lng is not None:
                    dist = distance_miles(CENTER_LAT, CENTER_LNG, obs_lat, obs_lng)
                    if max_miles is not None and dist > max_miles:
                        # Outside radius: mark seen so we don't re-evaluate it later
                        seen.add(uid)
                        continue
                    dist_str = f" ({dist:.1f} mi away)"

                # Fallback to locName if locId is missing
                loc_id = obs.get("locId") or obs.get("locName", "unknown")
                if loc_id not in grouped:
                    grouped[loc_id] = {
                        "loc": obs.get("locName", "Minnesota"),
                        "dist_str": dist_str,
                        "obs_list": [],
                    }
                grouped[loc_id]["obs_list"].append((uid, obs))

            # Send one message per location
            for loc_data in grouped.values():
                obs_list = loc_data["obs_list"]

                if not first_run:
                    if len(obs_list) == 1:
                        _, obs = obs_list[0]
                        sub_id = obs.get("subId", "")
                        obs_dt = obs.get("obsDt", "Unknown time")
                        count = obs.get("howMany", "X")
                        link = f"https://ebird.org/checklist/{sub_id}"

                        msg = (
                            f"🦅 <b>New eBird Owl Sighting (MN)!</b>\n"
                            f"<b>Species:</b> {common_name} (Count: {count})\n"
                            f"<b>Location:</b> {loc_data['loc']}{loc_data['dist_str']}\n"
                            f"<b>Time:</b> {obs_dt}\n"
                            f"<a href='{link}'>View Checklist</a>"
                        )
                    else:
                        lines = [
                            f"🦅 <b>{len(obs_list)} New Reports: {common_name}</b>",
                            f"<b>Location:</b> {loc_data['loc']}{loc_data['dist_str']}",
                        ]
                        for _, obs in obs_list:
                            sub_id = obs.get("subId", "")
                            obs_dt = obs.get("obsDt", "Unknown time")
                            count = obs.get("howMany", "X")
                            link = f"https://ebird.org/checklist/{sub_id}"
                            lines.append(
                                f"• {obs_dt} (Count: {count}) — <a href='{link}'>Checklist</a>"
                            )
                        msg = "\n".join(lines)

                    send_telegram(msg)
                    new_alerts += 1

                # Add to seen *after* sending so failed sends aren't permanently skipped
                for uid, _ in obs_list:
                    seen.add(uid)
    finally:
        save_seen(seen)

    print(f"Done. First run: {first_run}. New alerts sent: {new_alerts}.")


if __name__ == "__main__":
    check_ebird()
