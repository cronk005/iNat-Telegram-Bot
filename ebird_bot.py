import json
import os
import time
import requests

# --- Configuration ---
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
EBIRD_API_KEY = os.environ["EBIRD_API_KEY"]

REGION_CODE = "US-MN"  # Minnesota
STATE_FILE = "ebird_seen.json"

# Target owl species and their 6-letter eBird species codes
TARGET_SPECIES = {
    "Eastern Screech-Owl": "easowl1",
    "Barred Owl": "brdowl",
    "Northern Saw-whet Owl": "nswowl",
    "Boreal Owl": "borowl",
    "Great Gray Owl": "grgowl",
    "Great Horned Owl": "grhowl",
    "Burrowing Owl": "burowl",
    "Northern Hawk Owl": "nohowl",
    "Snowy Owl": "snoowl1",
    "Short-eared Owl": "sheowl",
}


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
        for common_name, sp_code in TARGET_SPECIES.items():
            url = f"https://api.ebird.org/v2/data/obs/{REGION_CODE}/recent/{sp_code}"
            params = {"back": 2}  # Look back 2 days

            resp = requests.get(url, headers=headers, params=params, timeout=15)
            if resp.status_code != 200:
                print(f"Error fetching {common_name}: {resp.status_code}")
                continue

            for obs in resp.json():
                # Unique key: checklist ID + species code
                sub_id = obs.get("subId", "")
                uid = f"{sub_id}_{sp_code}"
                if uid in seen:
                    continue

                if not first_run:
                    loc = obs.get("locName", "Minnesota")
                    obs_dt = obs.get("obsDt", "Unknown time")
                    count = obs.get("howMany", "X")
                    link = f"https://ebird.org/checklist/{sub_id}"

                    msg = (
                        f"🦅 <b>New eBird Owl Sighting (MN)!</b>\n"
                        f"<b>Species:</b> {common_name} (Count: {count})\n"
                        f"<b>Location:</b> {loc}\n"
                        f"<b>Time:</b> {obs_dt}\n"
                        f"<a href='{link}'>View Checklist</a>"
                    )
                    send_telegram(msg)
                    new_alerts += 1

                # Add to seen *after* sending so failed sends aren't permanently skipped
                seen.add(uid)
    finally:
        save_seen(seen)

    print(f"Done. First run: {first_run}. New alerts sent: {new_alerts}.")


if __name__ == "__main__":
    check_ebird()
