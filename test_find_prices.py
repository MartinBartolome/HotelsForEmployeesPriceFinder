"""
Tests for find_prices.py
"""
from __future__ import annotations

import json
import sys
import os
import tempfile
from datetime import date
from unittest.mock import MagicMock, patch

import pytest

# Make the repo root importable from anywhere
sys.path.insert(0, os.path.join(os.path.dirname(__file__)))

from find_prices import (
    _entry_has_date_param,
    _entry_returns_price,
    _format_date,
    _set_date_in_dict,
    build_request_for_date,
    extract_price,
    extract_request_template,
    find_price_request,
    parse_args,
    render_table,
)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

def _make_har_entry(
    method: str = "POST",
    url: str = "https://example.com/api/search",
    query_params: list[dict] | None = None,
    json_body: dict | None = None,
    response_json: dict | None = None,
) -> dict:
    """Build a minimal HAR entry for testing."""
    entry: dict = {
        "request": {
            "method": method,
            "url": url,
            "headers": [{"name": "Content-Type", "value": "application/json"}],
            "queryString": query_params or [],
            "postData": {},
        },
        "response": {
            "status": 200,
            "content": {},
        },
    }
    if json_body is not None:
        entry["request"]["postData"] = {
            "mimeType": "application/json",
            "text": json.dumps(json_body),
        }
    if response_json is not None:
        entry["response"]["content"] = {
            "mimeType": "application/json",
            "text": json.dumps(response_json),
        }
    return entry


# ---------------------------------------------------------------------------
# _entry_has_date_param
# ---------------------------------------------------------------------------

class TestEntryHasDateParam:
    def test_json_body_checkin_field(self):
        entry = _make_har_entry(
            json_body={"check_in": "2024-07-01", "check_out": "2024-07-02", "adults": 2}
        )
        assert _entry_has_date_param(entry) is True

    def test_query_string_arrival_date(self):
        entry = _make_har_entry(
            query_params=[{"name": "arrival_date", "value": "2024-07-01"}]
        )
        assert _entry_has_date_param(entry) is True

    def test_no_date_fields(self):
        entry = _make_har_entry(json_body={"hotel_id": 123, "adults": 2})
        assert _entry_has_date_param(entry) is False

    def test_empty_entry(self):
        assert _entry_has_date_param({}) is False

    def test_json_body_stayDateBegin(self):
        entry = _make_har_entry(json_body={"stayDateBegin": "2024-07-01"})
        assert _entry_has_date_param(entry) is True


# ---------------------------------------------------------------------------
# _entry_returns_price
# ---------------------------------------------------------------------------

class TestEntryReturnsPrice:
    def test_response_with_price_field(self):
        entry = _make_har_entry(response_json={"price": 89.0, "currency": "EUR"})
        assert _entry_returns_price(entry) is True

    def test_response_with_rate_field(self):
        entry = _make_har_entry(response_json={"rate": 120.5})
        assert _entry_returns_price(entry) is True

    def test_response_without_price_field(self):
        entry = _make_har_entry(response_json={"hotel_name": "Grand Hotel", "stars": 4})
        assert _entry_returns_price(entry) is False

    def test_no_response_content(self):
        entry = _make_har_entry()
        assert _entry_returns_price(entry) is False


# ---------------------------------------------------------------------------
# find_price_request
# ---------------------------------------------------------------------------

class TestFindPriceRequest:
    def test_finds_entry_with_both_date_and_price(self):
        non_matching = _make_har_entry(url="https://example.com/api/hotels")
        best = _make_har_entry(
            json_body={"check_in": "2024-07-01"},
            response_json={"price": 89.0},
        )
        har = {"log": {"entries": [non_matching, best]}}
        assert find_price_request(har) is best

    def test_falls_back_to_date_only_entry(self):
        entry = _make_har_entry(
            json_body={"check_in": "2024-07-01"},
            response_json={"hotel_name": "Test"},
        )
        har = {"log": {"entries": [entry]}}
        assert find_price_request(har) is entry

    def test_returns_none_when_no_match(self):
        har = {"log": {"entries": [_make_har_entry()]}}
        assert find_price_request(har) is None

    def test_empty_har(self):
        assert find_price_request({}) is None


# ---------------------------------------------------------------------------
# extract_request_template
# ---------------------------------------------------------------------------

class TestExtractRequestTemplate:
    def test_basic_post_json(self):
        entry = _make_har_entry(
            method="POST",
            url="https://example.com/search",
            json_body={"check_in": "2024-07-01", "adults": 2},
        )
        tmpl = extract_request_template(entry)
        assert tmpl["method"] == "POST"
        assert tmpl["url"] == "https://example.com/search"
        assert tmpl["json_body"]["check_in"] == "2024-07-01"
        assert tmpl["json_body"]["adults"] == 2

    def test_skips_pseudo_headers(self):
        entry = _make_har_entry()
        entry["request"]["headers"].append({"name": ":method", "value": "GET"})
        entry["request"]["headers"].append({"name": "Authorization", "value": "******"})
        tmpl = extract_request_template(entry)
        assert ":method" not in tmpl["headers"]
        assert "Authorization" in tmpl["headers"]

    def test_query_params_extracted(self):
        entry = _make_har_entry(
            method="GET",
            query_params=[{"name": "check_in", "value": "2024-07-01"}],
        )
        tmpl = extract_request_template(entry)
        assert tmpl["params"]["check_in"] == "2024-07-01"


# ---------------------------------------------------------------------------
# _format_date
# ---------------------------------------------------------------------------

class TestFormatDate:
    def test_iso_format(self):
        result = _format_date("2024-07-01", date(2024, 8, 15))
        assert result == "2024-08-15"

    def test_dd_mm_yyyy(self):
        result = _format_date("01/07/2024", date(2024, 8, 15))
        assert result == "15/08/2024"

    def test_mm_dd_yyyy(self):
        # Use a date where day > 12 so only MM/DD/YYYY can match (not DD/MM/YYYY)
        result = _format_date("12/25/2024", date(2024, 8, 15))
        assert result == "08/15/2024"

    def test_unknown_format_fallback(self):
        result = _format_date("2024.07.01", date(2024, 8, 15))
        assert result == "2024-08-15"


# ---------------------------------------------------------------------------
# _set_date_in_dict
# ---------------------------------------------------------------------------

class TestSetDateInDict:
    def test_replaces_check_in_and_check_out(self):
        body = {"check_in": "2024-07-01", "check_out": "2024-07-02", "adults": 2}
        result = _set_date_in_dict(body, date(2024, 8, 1), date(2024, 8, 2))
        assert result["check_in"] == "2024-08-01"
        assert result["check_out"] == "2024-08-02"
        assert result["adults"] == 2

    def test_nested_dict(self):
        body = {"search": {"checkin": "2024-07-01", "checkout": "2024-07-03"}}
        result = _set_date_in_dict(body, date(2024, 9, 1), date(2024, 9, 3))
        assert result["search"]["checkin"] == "2024-09-01"
        assert result["search"]["checkout"] == "2024-09-03"

    def test_does_not_mutate_original(self):
        body = {"check_in": "2024-07-01"}
        _set_date_in_dict(body, date(2024, 8, 1), date(2024, 8, 2))
        assert body["check_in"] == "2024-07-01"


# ---------------------------------------------------------------------------
# build_request_for_date
# ---------------------------------------------------------------------------

class TestBuildRequestForDate:
    def test_updates_dates_in_json_body(self):
        template = {
            "method": "POST",
            "url": "https://example.com/search",
            "headers": {},
            "params": {},
            "json_body": {"check_in": "2024-07-01", "check_out": "2024-07-02"},
        }
        req = build_request_for_date(template, date(2024, 9, 10), nights=3)
        assert req["json_body"]["check_in"] == "2024-09-10"
        assert req["json_body"]["check_out"] == "2024-09-13"

    def test_updates_dates_in_params(self):
        template = {
            "method": "GET",
            "url": "https://example.com/search",
            "headers": {},
            "params": {"check_in": "2024-07-01", "check_out": "2024-07-02"},
            "json_body": None,
        }
        req = build_request_for_date(template, date(2024, 9, 10), nights=2)
        assert req["params"]["check_in"] == "2024-09-10"
        assert req["params"]["check_out"] == "2024-09-12"

    def test_does_not_mutate_template(self):
        template = {
            "method": "POST",
            "url": "https://example.com/search",
            "headers": {},
            "params": {},
            "json_body": {"check_in": "2024-07-01"},
        }
        build_request_for_date(template, date(2024, 9, 10), nights=1)
        assert template["json_body"]["check_in"] == "2024-07-01"


# ---------------------------------------------------------------------------
# extract_price
# ---------------------------------------------------------------------------

class TestExtractPrice:
    def test_auto_detect_price_field(self):
        data = {"currency": "EUR", "price": 89.0}
        assert extract_price(data) == "89.0"

    def test_auto_detect_rate_field(self):
        data = {"rate": 120.5, "hotel": "Test"}
        assert extract_price(data) == "120.5"

    def test_explicit_path(self):
        data = {"result": {"rooms": [{"rate": 75.0}]}}
        assert extract_price(data, "result.rooms[0].rate") == "75.0"

    def test_explicit_path_not_found(self):
        data = {"result": {}}
        assert extract_price(data, "result.rooms[0].rate") == "N/A"

    def test_nested_auto_detect(self):
        data = {"data": {"totalPrice": 199.99}}
        assert extract_price(data) == "199.99"

    def test_fallback_no_numeric(self):
        data = {"message": "no availability"}
        result = extract_price(data)
        assert "message" in result or "no availability" in result


# ---------------------------------------------------------------------------
# render_table
# ---------------------------------------------------------------------------

class TestRenderTable:
    def test_empty_rows(self, capsys):
        render_table([], "table", None)
        captured = capsys.readouterr()
        assert "No results" in captured.out

    def test_csv_to_stdout(self, capsys):
        rows = [{"Check-in": "2024-07-01", "Price": "89.0", "Status": "OK"}]
        render_table(rows, "csv", None)
        captured = capsys.readouterr()
        assert "Check-in" in captured.out
        assert "89.0" in captured.out

    def test_csv_to_file(self, tmp_path):
        rows = [{"Check-in": "2024-07-01", "Price": "89.0", "Status": "OK"}]
        out = str(tmp_path / "prices.csv")
        render_table(rows, "csv", out)
        with open(out) as fh:
            content = fh.read()
        assert "Check-in" in content
        assert "89.0" in content

    def test_table_fallback(self, capsys):
        rows = [{"Check-in": "2024-07-01", "Price": "89.0", "Status": "OK"}]
        # Force the fallback path by hiding tabulate
        with patch.dict(sys.modules, {"tabulate": None}):
            render_table(rows, "table", None)
        captured = capsys.readouterr()
        assert "89.0" in captured.out


# ---------------------------------------------------------------------------
# parse_args
# ---------------------------------------------------------------------------

class TestParseArgs:
    def test_required_args(self):
        args = parse_args(["--har", "test.txt", "--start-date", "2024-07-01", "--days", "7"])
        assert args.har == "test.txt"
        assert args.start_date == "2024-07-01"
        assert args.days == 7
        assert args.nights == 1  # default
        assert args.delay == 1.0  # default
        assert args.output == "table"  # default

    def test_all_args(self):
        args = parse_args([
            "--har", "file.txt",
            "--start-date", "2024-07-01",
            "--days", "30",
            "--nights", "3",
            "--delay", "2.5",
            "--price-path", "data.rate",
            "--output", "csv",
            "--out-file", "out.csv",
        ])
        assert args.nights == 3
        assert args.delay == 2.5
        assert args.price_path == "data.rate"
        assert args.output == "csv"
        assert args.out_file == "out.csv"

    def test_missing_required_raises(self):
        with pytest.raises(SystemExit):
            parse_args(["--har", "file.txt"])


# ---------------------------------------------------------------------------
# Integration test: full HAR-file flow (mocked HTTP)
# ---------------------------------------------------------------------------

class TestIntegration:
    def _write_har(self, tmp_path, json_body: dict, response_data: dict) -> str:
        entry = _make_har_entry(
            method="POST",
            url="https://example.com/api/search",
            json_body=json_body,
            response_json=response_data,
        )
        har = {"log": {"entries": [entry]}}
        har_file = str(tmp_path / "test.har")
        with open(har_file, "w") as fh:
            json.dump(har, fh)
        return har_file

    def test_full_run_outputs_table(self, tmp_path, capsys):
        har_file = self._write_har(
            tmp_path,
            json_body={"check_in": "2024-07-01", "check_out": "2024-07-02", "adults": 1},
            response_data={"price": 89.0, "currency": "EUR"},
        )
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"price": 99.0}
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.raise_for_status = MagicMock()

        with patch("find_prices.requests.Session") as MockSession:
            MockSession.return_value.request.return_value = mock_resp
            from find_prices import run
            run(
                har_path=har_file,
                start_date=date(2024, 7, 1),
                num_days=3,
                nights=1,
                delay=0,
                price_path=None,
                output_format="table",
                out_file=None,
            )

        captured = capsys.readouterr()
        assert "2024-07-01" in captured.out
        assert "2024-07-02" in captured.out
        assert "2024-07-03" in captured.out
        assert "99.0" in captured.out

    def test_full_run_csv_output(self, tmp_path):
        har_file = self._write_har(
            tmp_path,
            json_body={"check_in": "2024-07-01", "check_out": "2024-07-02"},
            response_data={"rate": 79.0},
        )
        out_file = str(tmp_path / "prices.csv")

        mock_resp = MagicMock()
        mock_resp.json.return_value = {"rate": 79.0}
        mock_resp.headers = {"Content-Type": "application/json"}
        mock_resp.raise_for_status = MagicMock()

        with patch("find_prices.requests.Session") as MockSession:
            MockSession.return_value.request.return_value = mock_resp
            from find_prices import run
            run(
                har_path=har_file,
                start_date=date(2024, 7, 1),
                num_days=2,
                nights=2,
                delay=0,
                price_path=None,
                output_format="csv",
                out_file=out_file,
            )

        with open(out_file) as fh:
            content = fh.read()
        assert "2024-07-01" in content
        assert "79.0" in content
