# HotelsForEmployeesPriceFinder

A Python script that authenticates against **hotelsforemployees.com** and queries hotel room prices for a range of check-in dates and night counts. Provide `--hotel-id`; optional `--es-b64` / `--es-file` improves precision.

## How it works

The script authenticates with your hotelsforemployees.com credentials (email + password), then calls the rooms REST endpoint for each requested check-in date and night-count combination. For each result it shows the cheapest price per room category and verpflegungsart (Nur Zimmer, Frühstück, Halbpension). After the full table it prints two summary sections:

- **Top-10 Bestes Preis/Nacht-Verhältnis** (Nur Zimmer, sorted ascending)
- **Bester Preis/Nacht je Zimmerkategorie** (cheapest CHF/night per room type and verpflegungsart)

---

## Quick start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Set credentials

Pass credentials via CLI flags or environment variables:

```bash
export HFE_EMAIL="your@email.com"
export HFE_PASSWORD="yourpassword"
```

### 3. Run the script

```bash
python find_prices.py \
    --hotel-id 12345 \
    --email your@email.com \
    --password yourpassword \
    --start-date 2026-07-01 \
    --days 30 \
    --min-nights 2 \
    --max-nights 2 \
    --adults 2 \
    --children 0

# Only specific check-in weekdays (e.g. Friday and Saturday):
python find_prices.py \
    --hotel-id 12345 \
    --start-date 2026-07-01 \
    --days 30 \
    --min-nights 2 \
    --max-nights 2 \
    --weekdays fr,sa

# Save results to CSV:
python find_prices.py \
    --hotel-id 12345 \
    --start-date 2026-07-01 \
    --days 30 \
    --min-nights 1 \
    --max-nights 2 \
    --output csv \
    --out-file prices.csv
```

### Example output

```
| Check-in   | Check-out  | Nights | Zimmer          | Nur Zimmer (CHF) | Frühstück (CHF) | Halbpension (CHF) | CHF/Nacht | ... |
|------------|------------|--------|-----------------|------------------|-----------------|-------------------|-----------|-----|
| 2026-07-01 | 2026-07-03 |      2 | Standard Zimmer | 178.00           | 218.00          | -                 | 89.00     | ... |
| ...        | ...        |    ... | ...             | ...              | ...             | ...               | ...       | ... |

=== Top-10 Bestes Preis/Nacht-Verhältnis (Nur Zimmer) ===
...

=== Bester Preis/Nacht je Zimmerkategorie ===
...
```

---

## CLI reference

| Flag | Required | Default | Description |
|------|----------|---------|-------------|
| `--hotel-id ID` | ✓ | — | Hotel ID to query |
| `--search-id ID` | | auto | Optional `searchId` query parameter (auto-generated if omitted) |
| `--es-b64 BASE64` | | — | Base64-encoded `es` payload for precise search context |
| `--es-file FILE` | | — | JSON file with decoded `es` payload for precise search context |
| `--email EMAIL` | ✓* | `HFE_EMAIL` | Login email (or set `HFE_EMAIL` env var) |
| `--password PASSWORD` | ✓* | `HFE_PASSWORD` | Login password (or set `HFE_PASSWORD` env var) |
| `--adults N` | | `2` | Adults per room for generic payload |
| `--children N` | | `0` | Children per room for generic payload |
| `--residency CC` | | `US` | Guest residency country code for generic payload |
| `--start-date YYYY-MM-DD` | ✓ | — | First check-in date |
| `--days N` | ✓ | — | Number of consecutive check-in dates |
| `--min-nights N` | | `1` | Minimum length of stay in nights |
| `--max-nights N` | | `1` | Maximum length of stay in nights |
| `--weekdays DAYS` | | all | Comma-separated weekdays to include as check-in AND check-out, e.g. `fr,sa` or `4,5`. Names: `mo tu we th fr sa su` (German: `di mi do fr sa so`), numbers: 0=Mo…6=So |
| `--delay SECONDS` | | `1.0` | Pause between requests (avoids rate limiting) |
| `--output table\|csv` | | `table` | Print a pretty table or write CSV to stdout |
| `--out-file FILE` | | — | Also save results as a CSV file |

*Required unless the corresponding environment variable is set.

---

## Troubleshooting

| Problem | Solution |
|---------|----------|
| *"Email and password are required"* | Pass `--email` / `--password` or set `HFE_EMAIL` / `HFE_PASSWORD` env vars. |
| No prices returned | Try passing `--es-b64` or `--es-file` from a working search for exact context. |
| HTTP 401 / 403 errors | Wrong or expired credentials — check your email and password. |
| Rate limited (HTTP 429) | Increase `--delay` (e.g. `--delay 3`). |