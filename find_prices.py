#!/usr/bin/env python3
"""
HotelsForEmployees Price Finder
================================
Authenticates against hotelsforemployees.com and fetches hotel room prices for
every check-in date and night-count combination in the requested range.

Usage
-----
    python find_prices.py \\
        --hotel-id 12345 \\
        --start-date 2026-06-20 \\
        --days 10 \\
        --min-nights 1 \\
        --max-nights 7 \\
        [--output table|csv] \\
        [--out-file prices.csv]

Credentials
-----------
Pass credentials via CLI flags or environment variables:
    --email / HFE_EMAIL
    --password / HFE_PASSWORD
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import os
import secrets
import sys
import time
import urllib.parse
from datetime import date, timedelta

import requests

AUTH_URL = "https://api.brandsforemployees.ch/api/v2/shop/authentication-token"
ROOMS_URL = "https://entravel.com/api/v2/hotel/{hotel_id}/rooms"
MAX_POLL_ATTEMPTS = 10
POLL_INTERVAL = 2.0


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------

def _load_json(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def build_query_search_id() -> str:
    """Build the short numeric searchId used as the rooms endpoint query parameter."""
    return f"{secrets.randbelow(100_000_000):08d}"


def build_generic_es_payload(hotel_id: str, adults: int, children: int, residency: str) -> dict:
    """Build a generic 'es' payload for HAR-free mode when none is provided."""
    children_ages = [7] * max(children, 0)
    return {
        "SearchId": secrets.token_hex(32),
        "PropertyId": str(hotel_id),
        "MarketingData": {
            "hotel_id": str(hotel_id),
        },
        "Query": {
            "Residency": residency,
            "CheckInAt": "1970-01-01",
            "CheckOutAt": "1970-01-02",
            "Occupancies": [
                {
                    "AdultCount": max(1, adults),
                    "ChildrenAges": children_ages,
                }
            ],
            "TravelPurpose": None,
        },
    }


def normalize_es_payload(payload: dict, hotel_id: str, adults: int, children: int, residency: str) -> dict:
    """Ensure payload has the keys the script updates before sending it."""
    out = json.loads(json.dumps(payload))
    out.setdefault("SearchId", secrets.token_hex(32))
    out.setdefault("PropertyId", str(hotel_id))
    marketing = out.setdefault("MarketingData", {})
    marketing.setdefault("hotel_id", str(hotel_id))
    query = out.setdefault("Query", {})
    query.setdefault("Residency", residency)
    query.setdefault("CheckInAt", "1970-01-01")
    query.setdefault("CheckOutAt", "1970-01-02")
    query.setdefault("TravelPurpose", None)
    if "Occupancies" not in query:
        children_ages = [7] * max(children, 0)
        query["Occupancies"] = [
            {
                "AdultCount": max(1, adults),
                "ChildrenAges": children_ages,
            }
        ]
    else:
        for occupancy in query["Occupancies"]:
            if "AdultCount" not in occupancy:
                adult_count = occupancy.pop("Adults", None)
                occupancy["AdultCount"] = max(1, adult_count or adults)
            occupancy.pop("Children", None)
            occupancy.setdefault("ChildrenAges", [7] * max(children, 0))
    return out


# ---------------------------------------------------------------------------
# es parameter encode / decode
# ---------------------------------------------------------------------------

def decode_es(es: str) -> dict:
    """URL-decode then base64-decode the es parameter into a dict."""
    es = urllib.parse.unquote(es)
    # Fix missing base64 padding
    es += "=" * (-len(es) % 4)
    return json.loads(base64.b64decode(es).decode("utf-8"))


def encode_es(payload: dict) -> str:
    """Encode a dict back to a base64 es string (requests will URL-encode it)."""
    return base64.b64encode(json.dumps(payload).encode()).decode()


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def authenticate(email: str, password: str) -> str:
    """POST credentials and return the bearer token."""
    resp = requests.post(
        AUTH_URL,
        json={
            "email": email,
            "password": password,
            "remember_me": True,
            "subscribedToNewsletter": True,
        },
        timeout=30,
    )
    resp.raise_for_status()
    token = resp.json().get("token")
    if not token:
        raise SystemExit("ERROR: No token returned by authentication endpoint.")
    return token


# ---------------------------------------------------------------------------
# Rooms API
# ---------------------------------------------------------------------------

def fetch_rooms(
    hotel_id: str,
    search_id: str,
    es_payload: dict,
    token: str,
    session: requests.Session,
) -> dict | None:
    """Fetch rooms data, polling until isFinished or MAX_POLL_ATTEMPTS reached."""
    url = ROOMS_URL.format(hotel_id=hotel_id)
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "de",
        "Origin": "https://hotelsforemployees.ch",
        "Referer": "https://hotelsforemployees.ch/",
        "whitelabel-name": "EBP",
        "Authorization": f"Bearer {token}",
    }
    params = {
        "hotelId": hotel_id,
        "searchId": search_id,
        "es": encode_es(es_payload),
    }

    data = None
    for attempt in range(MAX_POLL_ATTEMPTS):
        resp = session.get(url, params=params, headers=headers, timeout=30)
        if resp.status_code != 200:
            snippet = resp.text.strip().replace("\n", " ")[:300]
            raise RuntimeError(f"HTTP {resp.status_code}: {snippet or 'empty response body'}")
        data = resp.json()
        if data.get("isFinished"):
            return data
        if attempt < MAX_POLL_ATTEMPTS - 1:
            time.sleep(POLL_INTERVAL)

    return data


# Boarding type codes returned by the API
_BOARDING_LABELS: dict[int, str] = {
    0: "Nur Zimmer",
    2: "Frühstück",
    5: "Halbpension",
}


def _group_price(group: dict) -> float | None:
    """
    Return the display price for a group.
    Prefers targetPricing.price (CHF, as shown on the website) and falls back
    to price.price (USD raw value) when targetPricing is not available.
    """
    price_obj = group.get("price") or {}
    target = price_obj.get("targetPricing") or {}
    tp = target.get("price")
    if tp is not None:
        return tp
    return price_obj.get("price")


def extract_room_prices(data: dict) -> list[dict]:
    """
    Return one dict per room with the cheapest price for each boarding type.
    Keys: 'Zimmer', 'Nur Zimmer (CHF)', 'Frühstück (CHF)', 'Halbpension (CHF)'
    """
    results = []
    for room in data.get("hotelDetails", {}).get("rooms", []):
        # Collect min price per boarding code for this room
        by_boarding: dict[int, float] = {}
        for group in room.get("groups", []):
            code = group.get("boarding")
            price = _group_price(group)
            if code is not None and price is not None:
                if code not in by_boarding or price < by_boarding[code]:
                    by_boarding[code] = price

        if not by_boarding:
            continue

        row: dict = {"Zimmer": room.get("name", "?")}
        for code, label in _BOARDING_LABELS.items():
            col = f"{label} (CHF)"
            row[col] = f"{by_boarding[code]:.2f}" if code in by_boarding else "-"
        results.append(row)
    return results


# ---------------------------------------------------------------------------
# Best-value analysis
# ---------------------------------------------------------------------------

_PER_NIGHT_COLS: list[tuple[str, str]] = [
    ("Nur Zimmer (CHF)", "Nur Zimmer (CHF/N)"),
    ("Frühstück (CHF)", "Frühstück (CHF/N)"),
    ("Halbpension (CHF)", "Halbpension (CHF/N)"),
]


def render_best_per_category(rows: list[dict]) -> None:
    """Print the best CHF/Nacht per boarding type and room category."""
    # best[zimmer][col] = (min_val, row)
    best: dict[str, dict[str, tuple[float, dict]]] = {}
    for row in rows:
        zimmer = row.get("Zimmer", "")
        for src_col, display_col in _PER_NIGHT_COLS:
            pn_col = display_col  # per-night column stored in row
            try:
                val = float(row[pn_col])
            except (KeyError, ValueError, TypeError):
                continue
            if zimmer not in best:
                best[zimmer] = {}
            if pn_col not in best[zimmer] or val < best[zimmer][pn_col][0]:
                best[zimmer][pn_col] = (val, row)

    if not best:
        print("Keine auswertbaren Preise für die Kategorieanalyse.")
        return

    def _sort_key(z: str) -> float:
        entry = best[z].get("Nur Zimmer (CHF/N)")
        return entry[0] if entry else float("inf")

    summary = []
    for zimmer in sorted(best.keys(), key=_sort_key):
        row_out: dict = {"Zimmer": zimmer}
        for _, display_col in _PER_NIGHT_COLS:
            entry = best[zimmer].get(display_col)
            if entry:
                val, best_row = entry
                row_out[display_col] = f"{val:.2f} ({best_row['Check-in']}, {best_row['Nights']}N)"
            else:
                row_out[display_col] = "-"
        summary.append(row_out)

    print("=== Bester Preis/Nacht je Zimmerkategorie ===")
    try:
        from tabulate import tabulate
        print(tabulate(summary, headers="keys", tablefmt="github"))
    except ImportError:
        fieldnames = list(summary[0].keys())
        col_w = {h: max(len(h), max(len(str(r.get(h, ""))) for r in summary)) for h in fieldnames}
        sep = "+-" + "-+-".join("-" * col_w[h] for h in fieldnames) + "-+"
        print(sep)
        print("| " + " | ".join(h.ljust(col_w[h]) for h in fieldnames) + " |")
        print(sep)
        for row in summary:
            print("| " + " | ".join(str(row.get(h, "")).ljust(col_w[h]) for h in fieldnames) + " |")
        print(sep)


def render_best_value(rows: list[dict]) -> None:
    """
    Print the top-10 combinations ranked by CHF/Nacht (Nur Zimmer) ascending.
    Only considers rows that have a valid numeric CHF/Nacht value.
    """
    scored: list[tuple[float, dict]] = []
    for row in rows:
        try:
            scored.append((float(row["CHF/Nacht"]), row))
        except (KeyError, ValueError, TypeError):
            pass

    if not scored:
        print("Keine auswertbaren Preise für die Bestpreisanalyse.")
        return

    scored.sort(key=lambda x: x[0])
    best = [r for _, r in scored[:10]]

    print("=== Top-10 Bestes Preis/Nacht-Verhältnis (Nur Zimmer) ===")
    try:
        from tabulate import tabulate
        print(tabulate(best, headers="keys", tablefmt="github"))
    except ImportError:
        fieldnames = list(best[0].keys())
        col_w = {h: max(len(h), max(len(str(r.get(h, ""))) for r in best)) for h in fieldnames}
        sep = "+-" + "-+-".join("-" * col_w[h] for h in fieldnames) + "-+"
        print(sep)
        print("| " + " | ".join(h.ljust(col_w[h]) for h in fieldnames) + " |")
        print(sep)
        for row in best:
            print("| " + " | ".join(str(row.get(h, "")).ljust(col_w[h]) for h in fieldnames) + " |")
        print(sep)

    winner = scored[0][1]
    print(f"\n→ Bestes Angebot: {winner['Zimmer']} | {winner['Check-in']} – {winner['Check-out']} "
          f"({winner['Nights']} Nächte) | {winner['Nur Zimmer (CHF)']} CHF total | "
          f"{winner['CHF/Nacht']} CHF/Nacht")


# ---------------------------------------------------------------------------
# Table rendering
# ---------------------------------------------------------------------------

def render_table(rows: list[dict], output_format: str, out_file: str | None) -> None:
    if not rows:
        print("No results to display.")
        return

    fieldnames = list(rows[0].keys())

    if output_format == "csv":
        target = open(out_file, "w", newline="", encoding="utf-8") if out_file else sys.stdout
        writer = csv.DictWriter(target, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        if out_file:
            target.close()
            print(f"Results saved to {out_file}")
    else:
        try:
            from tabulate import tabulate
            print(tabulate(rows, headers="keys", tablefmt="github"))
        except ImportError:
            col_w = {h: max(len(h), max(len(str(r.get(h, ""))) for r in rows)) for h in fieldnames}
            sep = "+-" + "-+-".join("-" * col_w[h] for h in fieldnames) + "-+"
            print(sep)
            print("| " + " | ".join(h.ljust(col_w[h]) for h in fieldnames) + " |")
            print(sep)
            for row in rows:
                print("| " + " | ".join(str(row.get(h, "")).ljust(col_w[h]) for h in fieldnames) + " |")
            print(sep)

        if out_file:
            with open(out_file, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(rows)
            print(f"\nResults also saved to {out_file}")


# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------

_WEEKDAY_MAP: dict[str, int] = {
    "mo": 0, "mon": 0, "montag": 0, "monday": 0,
    "tu": 1, "di": 1, "tue": 1, "dienstag": 1, "tuesday": 1,
    "we": 2, "mi": 2, "wed": 2, "mittwoch": 2, "wednesday": 2,
    "th": 3, "do": 3, "thu": 3, "donnerstag": 3, "thursday": 3,
    "fr": 4, "fri": 4, "freitag": 4, "friday": 4,
    "sa": 5, "sat": 5, "samstag": 5, "saturday": 5,
    "su": 6, "so": 6, "sun": 6, "sonntag": 6, "sunday": 6,
}


def parse_weekdays(raw: str) -> set[int]:
    """Parse a comma-separated weekday string into a set of weekday ints (0=Mon…6=Sun)."""
    result: set[int] = set()
    for token in raw.split(","):
        token = token.strip().lower()
        if not token:
            continue
        if token.isdigit() and 0 <= int(token) <= 6:
            result.add(int(token))
        elif token in _WEEKDAY_MAP:
            result.add(_WEEKDAY_MAP[token])
        else:
            raise SystemExit(
                f"ERROR: Unknown weekday '{token}'. "
                "Use names like mo,tu,we,th,fr,sa,su or numbers 0-6."
            )
    return result


def resolve_search_context(
    hotel_id: str | None,
    search_id: str | None,
    es_b64: str | None,
    es_file: str | None,
    adults: int,
    children: int,
    residency: str,
) -> tuple[str, str, dict]:
    """
    Build (hotel_id, search_id, es_payload) from explicit args.
    Optionally provide --es-b64 or --es-file for a precise search context.
    """
    if not hotel_id:
        raise SystemExit("ERROR: --hotel-id is required.")

    if es_b64 and es_file:
        raise SystemExit("ERROR: Use only one of --es-b64 or --es-file.")

    if es_b64:
        payload = normalize_es_payload(
            decode_es(es_b64),
            hotel_id=hotel_id,
            adults=adults,
            children=children,
            residency=residency,
        )
    elif es_file:
        payload = normalize_es_payload(
            _load_json(es_file),
            hotel_id=hotel_id,
            adults=adults,
            children=children,
            residency=residency,
        )
    else:
        payload = build_generic_es_payload(
            hotel_id=hotel_id,
            adults=adults,
            children=children,
            residency=residency,
        )
        print("Using generic search payload (no --es-b64/--es-file provided).")

    resolved_search_id = search_id or build_query_search_id()
    return hotel_id, resolved_search_id, payload


def run(
    hotel_id: str,
    search_id: str,
    base_payload: dict,
    email: str,
    password: str,
    start_date: date,
    num_days: int,
    min_nights: int,
    max_nights: int,
    delay: float,
    output_format: str,
    out_file: str | None,
    allowed_weekdays: set[int] | None = None,
) -> None:
    print(f"Hotel ID: {hotel_id}  Search ID: {search_id}")

    print("Authenticating...")
    token = authenticate(email, password)
    print("Authenticated successfully.")

    session = requests.Session()
    rows: list[dict] = []

    for day_offset in range(num_days):
        check_in = start_date + timedelta(days=day_offset)
        for nights in range(min_nights, max_nights + 1):
            check_out = check_in + timedelta(days=nights)
            if allowed_weekdays is not None and (
                check_in.weekday() not in allowed_weekdays
                or check_out.weekday() not in allowed_weekdays
            ):
                continue

            payload = json.loads(json.dumps(base_payload))
            payload["Query"]["CheckInAt"] = check_in.strftime("%Y-%m-%d")
            payload["Query"]["CheckOutAt"] = check_out.strftime("%Y-%m-%d")

            try:
                MAX_RETRIES = 1
                data = None
                for _retry in range(MAX_RETRIES):
                    payload["SearchId"] = secrets.token_hex(32)  # fresh ID per attempt
                    data = fetch_rooms(hotel_id, search_id, payload, token, session)
                    if data and data.get("isFinished") and data["hotelDetails"]["rooms"]:
                        break  # got results
                    if _retry < MAX_RETRIES - 1:
                        time.sleep(POLL_INTERVAL)
                if data is None:
                    rows.append({"Check-in": check_in.isoformat(), "Check-out": check_out.isoformat(), "Nights": nights, "Zimmer": "No data", "Nur Zimmer (CHF)": "-", "Frühstück (CHF)": "-", "Halbpension (CHF)": "-", "CHF/Nacht": "-", "Nur Zimmer (CHF/N)": "-", "Frühstück (CHF/N)": "-", "Halbpension (CHF/N)": "-"})
                    print(f"  {check_in.isoformat()} +{nights}n → No data")
                else:
                    if not data.get("isFinished"):
                        print(f"  {check_in.isoformat()} +{nights}n → Warning: search timed out, partial results")
                    room_rows = extract_room_prices(data)
                    if not room_rows:
                        rows.append({"Check-in": check_in.isoformat(), "Check-out": check_out.isoformat(), "Nights": nights, "Zimmer": "No price", "Nur Zimmer (CHF)": "-", "Frühstück (CHF)": "-", "Halbpension (CHF)": "-", "CHF/Nacht": "-", "Nur Zimmer (CHF/N)": "-", "Frühstück (CHF/N)": "-", "Halbpension (CHF/N)": "-"})
                        print(f"  {check_in.isoformat()} +{nights}n → No price")
                    else:
                        for rr in room_rows:
                            pn: dict = {}
                            for src_col, display_col in _PER_NIGHT_COLS:
                                try:
                                    pn[display_col] = f"{float(rr.get(src_col, '-')) / nights:.2f}"
                                except (ValueError, ZeroDivisionError):
                                    pn[display_col] = "-"
                            rows.append({"Check-in": check_in.isoformat(), "Check-out": check_out.isoformat(), "Nights": nights, **rr, "CHF/Nacht": pn["Nur Zimmer (CHF/N)"], **pn})
                        prices_summary = ", ".join(f"{rr['Zimmer']}: {rr.get('Nur Zimmer (CHF)', '-')}" for rr in room_rows)
                        print(f"  {check_in.isoformat()} +{nights}n → {prices_summary}")
            except Exception as exc:
                rows.append({"Check-in": check_in.isoformat(), "Check-out": check_out.isoformat(), "Nights": nights, "Zimmer": f"Error: {exc}", "Nur Zimmer (CHF)": "-", "Frühstück (CHF)": "-", "Halbpension (CHF)": "-", "CHF/Nacht": "-", "Nur Zimmer (CHF/N)": "-", "Frühstück (CHF/N)": "-", "Halbpension (CHF/N)": "-"})
                print(f"  {check_in.isoformat()} +{nights}n → Error: {exc}")

            if delay > 0:
                time.sleep(delay)

    print()
    render_table(rows, output_format, out_file)
    print()
    render_best_value(rows)
    print()
    render_best_per_category(rows)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fetch hotel prices from hotelsforemployees.com for a range of dates.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--hotel-id", default=None, metavar="ID",
                        help="Hotel ID to query.")
    parser.add_argument("--search-id", default=None, metavar="ID",
                        help="Search ID for the rooms endpoint query parameter (optional).")
    parser.add_argument("--es-b64", default=None, metavar="BASE64",
                        help="Base64-encoded 'es' payload for HAR-free mode.")
    parser.add_argument("--es-file", default=None, metavar="FILE",
                        help="JSON file containing decoded 'es' payload for HAR-free mode.")
    parser.add_argument("--adults", type=int, default=2, metavar="N",
                        help="Adults per room for generic HAR-free payload (default: 2).")
    parser.add_argument("--children", type=int, default=0, metavar="N",
                        help="Children per room for generic HAR-free payload (default: 0).")
    parser.add_argument("--residency", default="US", metavar="CC",
                        help="Guest residency country code for generic HAR-free payload (default: US).")
    parser.add_argument("--email", default=os.environ.get("HFE_EMAIL"), metavar="EMAIL",
                        help="Login email (or set HFE_EMAIL env var).")
    parser.add_argument("--password", default=os.environ.get("HFE_PASSWORD"), metavar="PASSWORD",
                        help="Login password (or set HFE_PASSWORD env var).")
    parser.add_argument("--start-date", required=True, metavar="YYYY-MM-DD",
                        help="First check-in date to query.")
    parser.add_argument("--days", type=int, required=True, metavar="N",
                        help="Number of consecutive check-in dates to query.")
    parser.add_argument("--min-nights", type=int, default=1, metavar="N",
                        help="Minimum nights per stay (default: 1).")
    parser.add_argument("--max-nights", type=int, default=1, metavar="N",
                        help="Maximum nights per stay (default: 1).")
    parser.add_argument("--delay", type=float, default=1.0, metavar="SECONDS",
                        help="Seconds between requests to avoid rate limiting (default: 1).")
    parser.add_argument("--output", choices=["table", "csv"], default="table",
                        help="Output format: pretty table (default) or CSV.")
    parser.add_argument("--out-file", metavar="FILE", default=None,
                        help="Optional file path to save results as CSV.")
    parser.add_argument("--weekdays", metavar="DAYS", default=None,
                        help="Comma-separated weekdays to include as check-in dates, e.g. "
                             "'fr,sa' or '4,5'. Names: mo tu we th fr sa su (or German: "
                             "di mi do fr sa so). Numbers: 0=Mo … 6=So. Default: all days.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)

    if not args.email or not args.password:
        sys.exit(
            "ERROR: Email and password are required.\n"
            "Use --email / --password or set HFE_EMAIL / HFE_PASSWORD env vars."
        )

    try:
        start = date.fromisoformat(args.start_date)
    except ValueError:
        sys.exit(f"ERROR: Invalid date format '{args.start_date}'. Use YYYY-MM-DD.")

    allowed_weekdays = parse_weekdays(args.weekdays) if args.weekdays else None
    hotel_id, search_id, base_payload = resolve_search_context(
        hotel_id=args.hotel_id,
        search_id=args.search_id,
        es_b64=args.es_b64,
        es_file=args.es_file,
        adults=args.adults,
        children=args.children,
        residency=args.residency,
    )

    run(
        hotel_id=hotel_id,
        search_id=search_id,
        base_payload=base_payload,
        email=args.email,
        password=args.password,
        start_date=start,
        num_days=args.days,
        min_nights=args.min_nights,
        max_nights=args.max_nights,
        delay=args.delay,
        output_format=args.output,
        out_file=args.out_file,
        allowed_weekdays=allowed_weekdays,
    )


if __name__ == "__main__":
    main()
