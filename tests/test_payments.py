"""Tests for `bunq payments list` (paginated transaction listing)."""

import json

from click.testing import CliRunner

import bunq_cli.commands.payments as pm
from bunq_cli.client import BunqAPIError
from bunq_cli.main import cli

FAKE_STATE = {"user_id": "1", "session_token": "tok", "private_key_pem": "pem"}
PAYMENT_PATH = "/user/1/monetary-account/123/payment"


def _payment(pid: int, created: str = "2026-01-01 10:00:00.000000") -> dict:
    return {
        "Payment": {
            "id": pid,
            "created": created,
            "amount": {"value": "-12.50", "currency": "EUR"},
            "counterparty_alias": {"display_name": f"Shop {pid}", "iban": "NL00BUNQ0123456789"},
            "description": f"payment {pid}",
            "type": "BUNQ",
            "sub_type": "PAYMENT",
        }
    }


def _invoke(monkeypatch, fake_request, args, state=FAKE_STATE):
    monkeypatch.setattr(pm, "load_state", lambda: state)
    monkeypatch.setattr(pm, "request", fake_request)
    return CliRunner().invoke(cli, args)


class _Pager:
    """Fake bunq API that serves a fixed, newest-first list of payments."""

    def __init__(self, ids):
        self.ids = list(ids)
        self.calls = []

    def __call__(self, method, path, *, body=None, token=None, private_pem=None):
        self.calls.append(path)
        assert method == "GET"
        base, _, query = path.partition("?")
        assert base == PAYMENT_PATH, base
        params = dict(
            part.split("=", 1) for part in query.split("&") if part
        )
        count = int(params.get("count", 10))
        start = 0
        if "older_id" in params:
            start = self.ids.index(int(params["older_id"])) + 1
        chunk = self.ids[start : start + count]
        older = chunk[-1] if chunk and start + count < len(self.ids) else None
        return {
            "Response": [_payment(pid) for pid in chunk],
            "Pagination": {
                "future_url": None,
                "newer_url": None,
                "older_url": f"/v1{PAYMENT_PATH}?count={count}&older_id={older}" if older else None,
            },
        }


def test_list_first_page_requests_one_page(monkeypatch):
    pager = _Pager(range(1, 101))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123",
    ])

    assert result.exit_code == 0, result.output
    assert pager.calls == [f"{PAYMENT_PATH}?count=10"]
    assert "payment 1" in result.output
    assert "payment 10" in result.output
    assert "payment 11" not in result.output
    assert "Page 1 — older payments available" in result.output


def test_list_second_page_slices_second_ten(monkeypatch):
    pager = _Pager(range(1, 101))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--page", "2",
    ])

    assert result.exit_code == 0, result.output
    # One request wide enough for both pages, then sliced locally.
    assert pager.calls == [f"{PAYMENT_PATH}?count=20"]
    assert "payment 11" in result.output
    assert "payment 20" in result.output
    assert "payment 10" not in result.output


def test_list_last_page_reports_total_pages(monkeypatch):
    pager = _Pager(range(1, 16))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--page", "2",
    ])

    assert result.exit_code == 0, result.output
    assert "payment 11" in result.output
    assert "payment 15" in result.output
    assert "Page 2/2" in result.output


def test_list_page_beyond_end(monkeypatch):
    pager = _Pager(range(1, 6))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--page", "2",
    ])

    assert result.exit_code != 0
    assert "only 1 page(s) available" in result.output


def test_list_deep_page_walks_pagination(monkeypatch):
    pager = _Pager(range(1, 501))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--page", "25",
    ])

    assert result.exit_code == 0, result.output
    # 250 needed: a full 200-item API page, then a second call for the rest.
    assert pager.calls[0] == f"{PAYMENT_PATH}?count=200"
    assert len(pager.calls) == 2
    assert "older_id=" in pager.calls[1]
    assert "payment 241" in result.output
    assert "payment 250" in result.output
    assert "payment 251" not in result.output


def test_list_all_walks_every_page(monkeypatch):
    pager = _Pager(range(1, 251))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--all",
    ])

    assert result.exit_code == 0, result.output
    assert len(pager.calls) == 2
    assert "payment 250" in result.output
    assert "250 payment(s)" in result.output


def test_list_empty(monkeypatch):
    result = _invoke(monkeypatch, lambda *a, **k: {"Response": [], "Pagination": {}}, [
        "payments", "list", "--account-id", "123",
    ])

    assert result.exit_code == 0
    assert "No payments found." in result.output


def test_list_page_size(monkeypatch):
    pager = _Pager(range(1, 101))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--page-size", "5", "--page", "3",
    ])

    assert result.exit_code == 0, result.output
    assert pager.calls == [f"{PAYMENT_PATH}?count=15"]
    assert "payment 11" in result.output
    assert "payment 15" in result.output
    assert "payment 16" not in result.output


def test_list_rejects_bad_page_size(monkeypatch):
    for bad in ("0", "201"):
        result = _invoke(monkeypatch, lambda *a, **k: None, [
            "payments", "list", "--account-id", "123", "--page-size", bad,
        ])
        assert result.exit_code != 0
        assert "--page-size" in result.output


def test_list_rejects_bad_page(monkeypatch):
    result = _invoke(monkeypatch, lambda *a, **k: None, [
        "payments", "list", "--account-id", "123", "--page", "0",
    ])
    assert result.exit_code != 0
    assert "--page" in result.output


def test_list_json_emits_page(monkeypatch):
    pager = _Pager(range(1, 101))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--page", "2", "--json",
    ])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert [p["id"] for p in payload] == list(range(11, 21))
    assert payload[0]["amount"] == {"value": "-12.50", "currency": "EUR"}


def test_list_empty_json_is_an_empty_array(monkeypatch):
    result = _invoke(monkeypatch, lambda *a, **k: {"Response": [], "Pagination": {}}, [
        "payments", "list", "--account-id", "123", "--json",
    ])

    assert result.exit_code == 0
    assert json.loads(result.output) == []


def test_list_all_json(monkeypatch):
    pager = _Pager(range(1, 251))

    result = _invoke(monkeypatch, pager, [
        "payments", "list", "--account-id", "123", "--all", "--json",
    ])

    assert result.exit_code == 0, result.output
    assert len(json.loads(result.output)) == 250


def test_list_collapses_newlines_in_descriptions(monkeypatch):
    def fake_request(method, path, *, body=None, token=None, private_pem=None):
        payment = _payment(7)["Payment"]
        payment["description"] = "Shop, EG\n12.10 USD, 1 USD = 0.92397 EUR"
        return {"Response": [{"Payment": payment}], "Pagination": {}}

    result = _invoke(monkeypatch, fake_request, [
        "payments", "list", "--account-id", "123",
    ])

    assert result.exit_code == 0, result.output
    # One row per payment: the FX line is joined onto the row, not wrapped.
    assert "Shop, EG 12.10 USD" in result.output
    assert "\n12.10 USD" not in result.output


def test_list_api_error(monkeypatch):
    def fake_request(*a, **k):
        raise BunqAPIError(["Insufficient authorisation."], 401)

    result = _invoke(monkeypatch, fake_request, [
        "payments", "list", "--account-id", "123",
    ])

    assert result.exit_code != 0
    assert "Insufficient authorisation" in result.output


def test_list_no_active_session(monkeypatch):
    result = _invoke(monkeypatch, lambda *a, **k: None, [
        "payments", "list", "--account-id", "123",
    ], state={})

    assert result.exit_code != 0
    assert "No active session" in result.output


def test_draft_commands_still_reachable(monkeypatch):
    """The draft group is registered under the payments group payments.py owns."""
    import bunq_cli.commands.draft_payments as dp

    monkeypatch.setattr(dp, "load_state", lambda: {})
    result = CliRunner().invoke(cli, ["payments", "draft", "list", "--account-id", "123"])

    assert result.exit_code != 0
    assert "No active session" in result.output
