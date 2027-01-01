
import json
import os
import time
from html import escape

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


# ============================================================
# Configuration
# ============================================================

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
EBIRD_API_KEY = os.environ["EBIRD_API_KEY"]

REGION_CODE = "US-MN"
STATE_FILE = "ebird_seen.json"

# Home / target coordinates (Saint Paul, MN)
CENTER_LAT = 44.939710
CENTER_LNG = -93.148206

# Target owl species:
# (eBird species code, maximum radius in miles)
# None = statewide monitoring

TARGET_SPECIES = {
    "Barred Owl": ("brdowl", 30),
    "Great Horned Owl": ("grhowl", 30),

    "Eastern Screech-Owl": ("easowl1", None),
    "Northern Saw-whet Owl": ("nswowl", None),
    "Boreal Owl": ("borowl", None),
    "Great Gray Owl": ("grgowl", None),
    "Burrowing Owl": ("burowl", None),
    "Northern Hawk Owl": ("nohowl", None),
    "Snowy Owl": ("snoowl1", None),
    "Short-eared Owl": ("sheowl", None),
}

# API settings
LOOKBACK_DAYS = 2
MAX_RESULTS = 10000
REQUEST_TIMEOUT = (5, 20)

# Convert miles to kilometers
MILES_TO_KM = 1.609344


# ============================================================
# HTTP Session
# ============================================================

def create_session():

    session = requests.Session()

    retry_strategy = Retry(
        total=4,
        connect=4,
        read=4,
        status=4,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        respect_retry_after_header=True,
    )

    adapter = HTTPAdapter(
        max_retries=retry_strategy,
        pool_connections=5,
        pool_maxsize=5,
    )

    session.mount("https://", adapter)
    session.mount("http://", adapter)

    session.headers.update({
        "X-eBirdApiToken": EBIRD_API_KEY,
        "User-Agent": "Minnesota-Owl-Alert/1.0",
    })

    return session


# ============================================================
# State Management
# ============================================================

def load_seen():

    if not os.path.exists(STATE_FILE):
        return None

    try:
        with open(STATE_FILE, "r") as f:
            return set(json.load(f))

    except (json.JSONDecodeError, OSError) as e:
        print(f"WARNING: Could not load state file: {e}")
        raise


def save_seen(seen_set):

    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w") as f:
        json.dump(list(seen_set), f)

    # Atomic replacement
    os.replace(temp_file, STATE_FILE)


# ============================================================
# eBird API
# ============================================================

def fetch_observations(session, sp_code, max_miles):

    if max_miles is not None:

        # Geographic endpoint:
        # eBird performs the radius filtering.
        url = (
            "https://api.ebird.org/v2/data/obs/"
            f"geo/recent/{sp_code}"
        )

        params = {
            "lat": CENTER_LAT,
            "lng": CENTER_LNG,
            "dist": min(max_miles * MILES_TO_KM, 50),
            "back": LOOKBACK_DAYS,
            "maxResults": MAX_RESULTS,
        }

    else:

        # Statewide endpoint
        url = (
            "https://api.ebird.org/v2/data/obs/"
            f"{REGION_CODE}/recent/{sp_code}"
        )

        params = {
            "back": LOOKBACK_DAYS,
            "maxResults": MAX_RESULTS,
        }

    resp = session.get(
        url,
        params=params,
        timeout=REQUEST_TIMEOUT,
    )

    resp.raise_for_status()

    return resp.json()


# ============================================================
# Telegram Notifications
# ============================================================

def send_telegram(session, message):

    url = (
        f"https://api.telegram.org/"
        f"bot{BOT_TOKEN}/sendMessage"
    )

    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    while True:

        try:

            resp = session.post(
                url,
                json=payload,
                timeout=REQUEST_TIMEOUT,
            )

            if resp.status_code == 429:

                retry_after = (
                    resp.json()
                    .get("parameters", {})
                    .get("retry_after", 5)
                )

                print(
                    f"Telegram rate limit: "
                    f"waiting {retry_after}s..."
                )

                time.sleep(retry_after + 1)
                continue

            resp.raise_for_status()

            result = resp.json()

            if not result.get("ok"):
                raise RuntimeError(
                    f"Telegram API error: {result}"
                )

            # Conservative spacing between messages
            time.sleep(1.1)

            return True

        except requests.RequestException as e:

            print(f"Telegram request failed: {e}")
            return False


# ============================================================
# Notification Formatting
# ============================================================

def format_notification(common_name, obs):

    sub_id = obs.get("subId", "")

    loc = escape(
        str(obs.get("locName") or "Minnesota")
    )

    obs_dt = escape(
        str(obs.get("obsDt") or "Unknown time")
    )

    count = escape(
        str(obs.get("howMany") or "Unknown")
    )

    link = (
        f"https://ebird.org/checklist/{sub_id}"
    )

    message = (
        f"🦅 <b>New eBird Owl Sighting (MN)!</b>\n"
        f"<b>Species:</b> {escape(common_name)} "
        f"(Count: {count})\n"
        f"<b>Location:</b> {loc}\n"
        f"<b>Time:</b> {obs_dt}\n"
        f"<a href='{escape(link, quote=True)}'>"
        f"View Checklist</a>"
    )

    return message


# ============================================================
# Main Monitoring Function
# ============================================================

def check_ebird():

    seen = load_seen()

    first_run = seen is None

    if first_run:
        print("First run detected. Initializing observation history.")
        seen = set()

    new_alerts = 0
    failed_species = []

    print("=" * 55)
    print("Minnesota Owl Monitoring")
    print("=" * 55)

    with create_session() as session:

        for common_name, (sp_code, max_miles) in TARGET_SPECIES.items():

            print(f"\nChecking {common_name}...")

            try:

                data = fetch_observations(
                    session,
                    sp_code,
                    max_miles,
                )

                print(
                    f"  Records returned: {len(data)}"
                )

            except requests.RequestException as e:

                print(
                    f"  API request failed: {e}"
                )

                failed_species.append(common_name)
                continue

            except (ValueError, TypeError) as e:

                print(
                    f"  Invalid API response: {e}"
                )

                failed_species.append(common_name)
                continue

            for obs in data:

                sub_id = obs.get("subId")

                if not sub_id:
                    continue

                uid = f"{sub_id}_{sp_code}"

                # Skip previously processed observations
                if uid in seen:
                    continue

                # For geographic searches, the API has
                # already performed the radius filtering.
                #
                # For statewide species, no distance
                # filtering is necessary.

                if not first_run:

                    message = format_notification(
                        common_name,
                        obs,
                    )

                    sent = send_telegram(
                        session,
                        message,
                    )

                    if not sent:

                        print(
                            f"  Notification failed: "
                            f"{common_name} / {sub_id}"
                        )

                        # Do not mark as seen.
                        # It can be retried next execution.
                        continue

                    new_alerts += 1

                    print(
                        f"  ALERT SENT: "
                        f"{obs.get('locName', 'Unknown location')}"
                    )

                # Mark as processed
                seen.add(uid)

    # Save successfully processed observations.
    # Failed notifications remain eligible for retry.
    save_seen(seen)

    print("\n" + "=" * 55)
    print("Monitoring Complete")
    print("=" * 55)

    print(f"First run: {first_run}")
    print(f"New alerts sent: {new_alerts}")
    print(f"Total tracked observations: {len(seen)}")

    if failed_species:

        print("\nSpecies with API failures:")

        for species in failed_species:
            print(f"  - {species}")

    print("=" * 55)


# ============================================================
# Entry Point
# ============================================================

if __name__ == "__main__":

    try:

        check_ebird()

    except KeyboardInterrupt:

        print("\nMonitoring interrupted.")

    except Exception as e:

        print(f"\nFATAL ERROR: {e}")
        raise
