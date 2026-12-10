import json
import os
import re
from datetime import datetime, timezone
import urllib.request
import urllib.parse

PNR_FILE = "pnrs.json"
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
PNR_API_URL = os.environ.get("PNR_API_URL", "").strip()
PNR_API_KEY = os.environ.get("PNR_API_KEY", "").strip()
PNR_API_HOST = os.environ.get("PNR_API_HOST", "").strip()


def send_notification(title: str, message: str) -> None:
    if not NTFY_TOPIC:
        print("NTFY_TOPIC not set; skipping notification:", title, "-", message)
        return
    url = f"https://ntfy.sh/{urllib.parse.quote(NTFY_TOPIC)}"
    req = urllib.request.Request(
        url,
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": "high",
            "Tags": "train,ticket",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()


def estimate_confirmation_chance(wl: int | None, journey_date_str: str, status_text: str) -> str:
    upper_status = status_text.upper()
    if "CNF" in upper_status or "RAC" in upper_status:
        return "95% (Confirmed / RAC)"
    if wl is None:
        return "Unknown (check raw status)"

    try:
        journey_dt = datetime.strptime(journey_date_str, "%Y-%m-%d").date()
        days_left = max((journey_dt - datetime.now(timezone.utc).date()).days, 0)
    except ValueError:
        days_left = 7

    # Simple rule-of-thumb heuristic: smaller WL + more days left = higher chance
    raw_score = 85 - (wl * 6) + min(days_left * 2, 20)
    chance = max(5, min(92, raw_score))
    return f"~{chance}% (rough estimate, {days_left}d to journey)"


def parse_wl_number(status_text: str) -> int | None:
    match = re.search(r"(?:WL|GNWL|PQWL|RLWL)[^\d]*(\d+)", status_text.upper())
    if match:
        return int(match.group(1))
    return None


def fetch_pnr_status(pnr: str, fallback_status: str) -> str:
    """
    Calls your configured PNR API if PNR_API_URL is set.
    If not configured yet, returns fallback_status so you can test the workflow.
    """
    if not PNR_API_URL:
        return fallback_status

    separator = "&" if "?" in PNR_API_URL else "?"
    url = f"{PNR_API_URL}{separator}pnr={urllib.parse.quote(pnr)}"
    headers = {"Accept": "application/json", "User-Agent": "Mozilla/5.0"}
    if PNR_API_KEY:
        headers["X-RapidAPI-Key"] = PNR_API_KEY
    if PNR_API_HOST:
        headers["X-RapidAPI-Host"] = PNR_API_HOST

    req = urllib.request.Request(url, headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    # Adapt this lookup to match your chosen API response fields
    for key in ("pnrStatus", "status", "currentStatus", "bookingStatus"):
        if isinstance(payload, dict) and payload.get(key):
            return str(payload[key])
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict) and payload["data"].get(key):
            return str(payload["data"][key])

    return fallback_status


def main() -> None:
    with open(PNR_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    changed = False
    for entry in data.get("pnrs", []):
        pnr = entry["pnr"]
        journey_name = entry.get("journey_name", pnr)
        journey_date = entry.get("journey_date", "")
        old_wl = entry.get("last_wl")
        old_status = entry.get("status", "")

        new_status = fetch_pnr_status(pnr, old_status)
        new_wl = parse_wl_number(new_status)
        chance_text = estimate_confirmation_chance(new_wl, journey_date, new_status)

        if new_status != old_status:
            entry["status"] = new_status
            changed = True

        # Notify every time the waiting list number drops (e.g., 4 -> 2) or ticket confirms
        wl_dropped = (
            old_wl is not None
            and new_wl is not None
            and new_wl < old_wl
        )
        just_confirmed = (
            ("CNF" in new_status.upper() or "RAC" in new_status.upper())
            and ("CNF" not in old_status.upper() and "RAC" not in old_status.upper())
        )

        if wl_dropped or just_confirmed:
            old_label = f"WL {old_wl}" if old_wl is not None else old_status
            new_label = f"WL {new_wl}" if new_wl is not None else new_status
            title = f"PNR Update: {journey_name}"
            message = (
                f"PNR {pnr} ({journey_date})\n"
                f"Waitlist dropped: {old_label} -> {new_label}\n"
                f"Current status: {new_status}\n"
                f"Confirmation chance: {chance_text}"
            )
            send_notification(title, message)
            if new_wl is not None:
                entry["last_wl"] = new_wl
            changed = True
        elif new_wl is not None and (old_wl is None or new_wl != old_wl):
            entry["last_wl"] = new_wl
            changed = True

    if changed:
        with open(PNR_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")


if __name__ == "__main__":
    main()
