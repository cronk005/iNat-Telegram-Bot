import os
import time
import requests

# --- Configuration ---
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

# Minnesota, USA
PLACE_ID = 38

# Target owl species and their iNaturalist taxon IDs
TARGET_SPECIES = {
    "Eastern Screech Owl": 19797,
    "Barred Owl": 19896,
    "Northern Saw-whet Owl": 20361,
    "Boreal Owl": 20356,
    "Great Gray Owl": 19838,
    "Great Horned Owl": 20044,
    "Burrowing Owl": 20030,
    "Northern Hawk Owl": 20312,
    "Snowy Owl": 19350,
    "Short-eared Owl": 20315,
}

# Combines IDs into a comma-separated string for the API query
TAXON_IDS = ",".join(str(tid) for tid in TARGET_SPECIES.values())
STATE_FILE = "last_id.txt"

HEADERS = {
    "User-Agent": "MNOwlAlertBot/1.0 (github-actions)"
}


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

    for obs in results:
        obs_id = obs["id"]
        species = obs.get("species_guess") or "Unknown Owl"
        place = obs.get("place_guess") or "Minnesota"
        observer = obs.get("user", {}).get("login", "unknown")
        link = obs.get("uri")

        # On the very first run, just record the latest ID without spamming history
        if last_id is not None:
            msg = (
                f"🦉 <b>New Owl Observation in Minnesota!</b>\n"
                f"<b>Species:</b> {species}\n"
                f"<b>Location:</b> {place}\n"
                f"<b>Observer:</b> {observer}\n"
                f"<a href='{link}'>View Observation</a>"
            )
            send_telegram(msg)

        save_last_id(obs_id)
        last_id = obs_id


if __name__ == "__main__":
    check_observations()
