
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

# Minnesota, USA
PLACE_ID = 38

# Home / target coordinates (Saint Paul, MN)
CENTER_LAT = 44.939710
CENTER_LNG = -93.148206

# Target owl species:
# (iNaturalist taxon ID, maximum radius in miles)
# None = statewide monitoring

TARGET_SPECIES = {
    "Barred Owl": (19893, 30),
    "Great Horned Owl": (20044, 30),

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
TAXON_RADIUS = {
    tid: max_miles
    for tid, max_miles in TARGET_SPECIES.values()
}

TAXON_NAMES = {
    tid: name
    for name, (tid, _) in TARGET_SPECIES.items()
}

TAXON_IDS = ",".join(
    str(tid) for tid in TAXON_RADIUS
)

# State tracking
STATE_FILE = "last_id.txt"

# API settings
API_URL = "https://api.inaturalist.org/v1/observations"

PER_PAGE = 200
REQUEST_TIMEOUT = (5, 20)

MILES_TO_KM = 1.609344

HEADERS = {
    "User-Agent": "MNOwlAlertBot/2.0 (github-actions)"
}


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
        pool_connections=2,
        pool_maxsize=2,
    )

    session.mount("https://", adapter)
    session.mount("http://", adapter)

    session.headers.update(HEADERS)

    return session


# ============================================================
# Distance Calculation
# ============================================================

def distance_miles(lat1, lng1, lat2, lng2):
    """Calculate great-circle distance using Haversine."""

    from math import radians, sin, cos, asin, sqrt

    R = 3958.8

    dlat = radians(lat2 - lat1)
    dlng = radians(lng2 - lng1)

    a = (
        sin(dlat / 2) ** 2
        + cos(radians(lat1))
        * cos(radians(lat2))
        * sin(dlng / 2) ** 2
    )

    return 2 * R * asin(sqrt(a))


# ============================================================
# Coordinate Extraction
# ============================================================

def extract_coords(obs):
    """Extract latitude and longitude from an observation."""

    geojson = obs.get("geojson")

    if (
        geojson
        and isinstance(geojson.get("coordinates"), list)
        and len(geojson["coordinates"]) == 2
    ):

        try:
            # GeoJSON coordinates are [longitude, latitude]
            lng, lat = geojson["coordinates"]

            return float(lat), float(lng)

        except (ValueError, TypeError):
            pass

    loc_str = obs.get("location")

    if loc_str and "," in loc_str:

        try:

            # iNaturalist location format: latitude,longitude
            parts = loc_str.split(",")

            return float(parts[0]), float(parts[1])

        except (ValueError, TypeError):
            pass

    return None, None


# ============================================================
# State Management
# ============================================================

def get_last_id():

    if not os.path.exists(STATE_FILE):
        return None

    try:

        with open(STATE_FILE, "r") as f:
            content = f.read().strip()

        if content.isdigit():
            return int(content)

        print("WARNING: Invalid state file contents.")
        raise ValueError("Invalid observation ID in state file.")

    except OSError as e:

        print(f"WARNING: Could not read state file: {e}")
        raise


def save_last_id(obs_id):

    temp_file = STATE_FILE + ".tmp"

    with open(temp_file, "w") as f:
        f.write(str(obs_id))

    # Atomic replacement
    os.replace(temp_file, STATE_FILE)


# ============================================================
# iNaturalist API
# ============================================================

def fetch_observations(session, last_id=None):

    params = {
        "taxon_id": TAXON_IDS,
        "place_id": PLACE_ID,
        "order_by": "id",
        "order": "asc",
        "per_page": PER_PAGE,
    }

    if last_id is not None:
        params["id_above"] = last_id

    resp = session.get(
        API_URL,
        params=params,
        timeout=REQUEST_TIMEOUT,
    )

    resp.raise_for_status()

    data = resp.json()

    return data.get("results", [])


def get_latest_observation_id(session):

    params = {
        "taxon_id": TAXON_IDS,
        "place_id": PLACE_ID,
        "order_by": "id",
        "order": "desc",
        "per_page": 1,
    }

    resp = session.get(
        API_URL,
        params=params,
        timeout=REQUEST_TIMEOUT,
    )

    resp.raise_for_status()

    results = resp.json().get("results", [])

    if results:
        return results[0]["id"]

    return None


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

def format_notification(species, obs, dist_str=""):

    obs_id = obs.get("id")

    place = escape(
        str(obs.get("place_guess") or "Minnesota")
    )

    observer = escape(
        str(
            obs.get("user", {}).get("login")
            or "Unknown"
        )
    )

    species = escape(str(species))

    link = (
        obs.get("uri")
        or f"https://www.inaturalist.org/observations/{obs_id}"
    )

    link = escape(str(link), quote=True)

    message = (
        f"🦉 <b>New Owl Observation in Minnesota!</b>\n"
        f"<b>Species:</b> {species}\n"
        f"<b>Location:</b> {place}{dist_str}\n"
        f"<b>Observer:</b> {observer}\n"
        f"<a href='{link}'>View Observation</a>"
    )

    return message


# ============================================================
# Observation Processing
# ============================================================

def process_observation(session, obs):

    obs_id = obs.get("id")

    if not obs_id:
        print("  Skipping observation without ID.")
        return True

    taxon_id = obs.get("taxon", {}).get("id")

    species = (
        TAXON_NAMES.get(taxon_id)
        or obs.get("species_guess")
        or "Unknown Owl"
    )

    max_miles = TAXON_RADIUS.get(taxon_id)

    place = obs.get("place_guess") or "Minnesota"

    # --------------------------------------------------------
    # Radius filtering
    # --------------------------------------------------------

    dist_str = ""

    obs_lat, obs_lng = extract_coords(obs)

    if max_miles is not None:

        if obs_lat is not None and obs_lng is not None:

            dist = distance_miles(
                CENTER_LAT,
                CENTER_LNG,
                obs_lat,
                obs_lng,
            )

            if dist > max_miles:

                print(
                    f"  SKIPPED (radius): {species} at "
                    f"{place} ({dist:.1f} mi > {max_miles} mi)"
                )

                return True

            dist_str = f" ({dist:.1f} mi away)"

        else:

            print(
                f"  SKIPPED (no coordinates): "
                f"{species} at {place}"
            )

            return True

    # --------------------------------------------------------
    # Send notification
    # --------------------------------------------------------

    message = format_notification(
        species,
        obs,
        dist_str,
    )

    sent = send_telegram(
        session,
        message,
    )

    if not sent:

        print(
            f"  Notification failed: "
            f"{species} / {obs_id}"
        )

        # Do not advance the observation ID.
        # This observation will be retried next execution.
        return False

    print(
        f"  ALERT SENT: {species} - {place}"
    )

    return True


# ============================================================
# Main Monitoring Function
# ============================================================

def check_observations():

    last_id = get_last_id()

    first_run = last_id is None

    print("=" * 55)
    print("Minnesota iNaturalist Owl Monitoring")
    print("=" * 55)

    with create_session() as session:

        # ----------------------------------------------------
        # First run: initialize without historical alerts
        # ----------------------------------------------------

        if first_run:

            print(
                "First run detected. "
                "Initializing observation history."
            )

            latest_id = get_latest_observation_id(session)

            if latest_id is None:

                print("No owl observations currently found.")
                return

            save_last_id(latest_id)

            print(
                f"Initialized latest observation ID: "
                f"{latest_id}"
            )

            return

        # ----------------------------------------------------
        # Incremental monitoring
        # ----------------------------------------------------

        print(f"Starting after observation ID: {last_id}")

        new_alerts = 0
        processed = 0
        failed = False

        while True:

            try:

                results = fetch_observations(
                    session,
                    last_id,
                )

            except requests.RequestException as e:

                print(f"iNaturalist API request failed: {e}")
                failed = True
                break

            except (ValueError, TypeError) as e:

                print(f"Invalid API response: {e}")
                failed = True
                break

            print(
                f"iNaturalist returned "
                f"{len(results)} observation(s)"
            )

            if not results:
                break

            for obs in results:

                obs_id = obs.get("id")

                if not obs_id or obs_id <= last_id:
                    continue

                # Process notification or radius exclusion.
                success = process_observation(
                    session,
                    obs,
                )

                if not success:

                    # Stop processing so this observation
                    # and subsequent observations are retried.
                    failed = True
                    break

                # Save progress after EACH observation.
                # This prevents previously successful alerts
                # from being resent after a later failure.
                last_id = obs_id

                save_last_id(last_id)

                processed += 1

                if (
                    obs.get("taxon", {}).get("id")
                    in TAXON_NAMES
                    and (
                        TAXON_RADIUS.get(
                            obs.get("taxon", {}).get("id")
                        ) is None
                        or extract_coords(obs)[0] is not None
                    )
                ):
                    # Count successfully handled observations
                    # that passed the radius check.
                    taxon_id = obs.get("taxon", {}).get("id")
                    max_miles = TAXON_RADIUS.get(taxon_id)

                    if max_miles is None:
                        new_alerts += 1
                    else:
                        lat, lng = extract_coords(obs)

                        if lat is not None and lng is not None:

                            if distance_miles(
                                CENTER_LAT,
                                CENTER_LNG,
                                lat,
                                lng,
                            ) <= max_miles:

                                new_alerts += 1

            if failed:
                break

            # If fewer than PER_PAGE results were returned,
            # there are no additional pages.
            if len(results) < PER_PAGE:
                break

            # Otherwise fetch the next page using the
            # latest successfully processed observation ID.

        # ----------------------------------------------------
        # Summary
        # ----------------------------------------------------

        print("\n" + "=" * 55)
        print("Monitoring Complete")
        print("=" * 55)

        print(f"First run: {first_run}")
        print(f"Observations processed: {processed}")
        print(f"New alerts sent: {new_alerts}")
        print(f"Latest observation ID: {last_id}")

        if failed:

            print(
                "\nWARNING: Processing stopped due to an error."
            )

            print(
                "Remaining observations will be retried "
                "on the next execution."
            )

        print("=" * 55)


# ============================================================
# Entry Point
# ============================================================

if __name__ == "__main__":

    try:

        check_observations()

    except KeyboardInterrupt:

        print("\nMonitoring interrupted.")

    except Exception as e:

        print(f"\nFATAL ERROR: {e}")
        raise
