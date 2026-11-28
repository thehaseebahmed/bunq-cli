"""bunq payment (transaction) commands."""

import json
from decimal import Decimal, InvalidOperation

import click

from ..client import BunqAPIError, request
from ..config import load_state
from .draft_payments import draft_group

_PAGE_SIZE = 10
_DEFAULT_PAGE = 1
_API_MAX_COUNT = 200  # bunq caps the `count` query parameter at 200


# ── helpers ──────────────────────────────────────────────────────────────────

def _require_session(state: dict) -> tuple[str, str, str]:
    missing = [k for k in ("user_id", "session_token", "private_key_pem") if not state.get(k)]
    if missing:
        raise click.ClickException("No active session. Run `bunq session start` first.")
    return str(state["user_id"]), state["session_token"], state["private_key_pem"]


def _unwrap(items: list[dict]) -> list[dict]:
    return [next(iter(item.values())) for item in items if item]


def _older_url(resp: dict) -> str | None:
    """Return the response's `older_url` as a path the client can call.

    bunq hands back pagination cursors already built, and its own docs recommend
    following them instead of assembling `older_id` by hand. They arrive as
    `/v1/...` paths, while `request()` already prefixes the version segment.
    """
    url = (resp.get("Pagination") or {}).get("older_url")
    if not url:
        return None
    if url.startswith("/v1/"):
        url = url[len("/v1"):]
    return url


def _collect(path: str, token: str, private_pem: str, limit: int | None) -> tuple[list[dict], bool]:
    """Fetch up to *limit* payments, newest first.

    Returns (payments, more_available). `limit=None` drains the account's
    history. Payments come back newest first, so the requested slice is a
    prefix of the walk and one page is usually a single request.
    """
    count = _API_MAX_COUNT if limit is None else min(_API_MAX_COUNT, max(1, limit))
    items: list[dict] = []
    url: str | None = f"{path}?count={count}"

    while url is not None and (limit is None or len(items) < limit):
        resp = request("GET", url, token=token, private_pem=private_pem)
        batch = _unwrap(resp.get("Response", []))
        if not batch:
            return items, False
        items.extend(batch)
        url = _older_url(resp)

    if limit is None:
        return items, False
    return items[:limit], url is not None


def _one_line(value: str | None) -> str:
    """Collapse whitespace: bunq puts newlines inside descriptions (FX lines)."""
    return " ".join((value or "").split())


def _truncate(value: str | None, width: int) -> str:
    value = _one_line(value)
    return value if len(value) <= width else value[: width - 1] + "…"


def _counterparty(payment: dict) -> str:
    alias = payment.get("counterparty_alias") or {}
    label = alias.get("display_name")
    if not label:
        nested = alias.get("label_monetary_account")
        if isinstance(nested, dict):
            label = nested.get("display_name")
    return label or alias.get("iban") or alias.get("value") or "—"


def _fmt_amount(payment: dict) -> str:
    amt = payment.get("amount", {})
    try:
        return f"{amt.get('currency', '')} {Decimal(amt.get('value', '0')):,.2f}".strip()
    except InvalidOperation:
        return "—"


def _print_header() -> None:
    header = f"{'ID':<12}  {'Date':<19}  {'Amount':>14}  {'Counterparty':<26}  Description"
    click.echo(header)
    click.echo("-" * len(header))


def _print_row(payment: dict) -> None:
    click.echo(
        f"{payment.get('id', ''):<12}  "
        f"{str(payment.get('created', ''))[:19]:<19}  "
        f"{_fmt_amount(payment):>14}  "
        f"{_truncate(_counterparty(payment), 26):<26}  "
        f"{_truncate(payment.get('description'), 60)}"
    )


# ── command group ─────────────────────────────────────────────────────────────

@click.group("payments")
def payments_group() -> None:
    """Manage bunq payments."""


payments_group.add_command(draft_group)


# ── payments list ────────────────────────────────────────────────────────────

@payments_group.command("list")
@click.option("--account-id", "monetary_account_id", required=True, type=int,
              help="Monetary account ID to list payments for.")
@click.option("--page", default=_DEFAULT_PAGE, show_default=True, metavar="N",
              help="Page number to display.")
@click.option("--page-size", default=_PAGE_SIZE, show_default=True, metavar="N",
              help="Payments per page (1-200).")
@click.option("--all", "all_payments", is_flag=True, default=False,
              help="Print every payment in the account's history.")
@click.option("--json", "as_json", is_flag=True, default=False,
              help="Emit raw Payment objects as JSON instead of a table.")
def payments_list(
    monetary_account_id: int,
    page: int,
    page_size: int,
    all_payments: bool,
    as_json: bool,
) -> None:
    """List payments (transactions) on an account, newest first.

    Payments are paged against the bunq API itself, so displaying a page does
    not walk the whole history. Each page shows 10 payments by default; use
    --page N to navigate, --page-size to widen a page, or --all to print
    everything.

    The API does not support server-side filtering on descriptions, amounts or
    counterparties — pass --json to filter in your own tooling.
    """
    if page < 1:
        raise click.BadParameter("must be 1 or greater", param_hint="--page")
    if not 1 <= page_size <= _API_MAX_COUNT:
        raise click.BadParameter(
            f"must be between 1 and {_API_MAX_COUNT}", param_hint="--page-size"
        )

    state = load_state()
    user_id, token, private_pem = _require_session(state)
    path = f"/user/{user_id}/monetary-account/{monetary_account_id}/payment"

    limit = None if all_payments else page * page_size
    try:
        payments, more = _collect(path, token, private_pem, limit)
    except BunqAPIError as exc:
        raise click.ClickException(str(exc))

    if all_payments:
        visible = payments
    else:
        start = (page - 1) * page_size
        visible = payments[start:start + page_size]

    if as_json:
        click.echo(json.dumps(visible, indent=2))
        return

    if not payments:
        click.echo("No payments found.")
        return

    if all_payments:
        _print_header()
        for payment in payments:
            _print_row(payment)
        click.echo(f"\n  {len(payments)} payment(s)")
        return

    if not more and not visible:
        # The whole history fits in what we fetched, so the page count is exact.
        total_pages = max(1, -(-len(payments) // page_size))  # ceiling division
        raise click.BadParameter(
            f"only {total_pages} page(s) available", param_hint="--page"
        )

    _print_header()
    for payment in visible:
        _print_row(payment)

    if more:
        click.echo(f"\n  Page {page} — older payments available, use --page {page + 1}")
    else:
        total_pages = max(1, -(-len(payments) // page_size))
        click.echo(f"\n  Page {page}/{total_pages}")
