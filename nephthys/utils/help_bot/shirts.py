# Shirt orders are marked fulfilled in Airtable the day the vendor order
# (Printful or Apliiq) is paid, not the day it ships. Every fulfilled shirt row
# has a jamegam.hackclub.com/prizes/track-shirt?order=<id> link in its
# fulfillment note, and that page looks the order up at the vendor. This reads
# the page's SvelteKit data (`__data.json`), which only carries the order's
# stage, carrier, tracking number and ship date: never a name or address.
import re
from dataclasses import dataclass
from datetime import date

from aiohttp import ClientTimeout

from nephthys.utils.env import env
from nephthys.utils.help_bot.airtable import Order

TRACK_LINK = re.compile(
    r"https://jamegam\.hackclub\.com/prizes/track-shirt\?order=([A-Za-z0-9]+)"
)
DATA_URL = "https://jamegam.hackclub.com/prizes/track-shirt/__data.json?order={order}"


@dataclass
class ShirtStatus:
    # ordered | making | shipped | problem | canceled (the site's stages)
    stage: str
    ship_date: date | None = None


def shirt_order_id(order: Order) -> str | None:
    """The vendor order id from a shirt row's track-shirt link, if it has one."""
    m = TRACK_LINK.search(order.info or "")
    return m.group(1) if m else None


def _unflatten(data: list, i: int = 0, depth: int = 0):
    """Decode SvelteKit's devalue format (values referenced by index into one
    flat list). Only plain objects, lists and primitives: anything else raises,
    and the caller treats that as a failed lookup."""
    if depth > 20:
        raise ValueError("too deep")
    value = data[i]
    if isinstance(value, dict):
        return {k: _unflatten(data, v, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        raise ValueError("unsupported devalue value")
    return value


def parse_shirt_data(payload: dict) -> ShirtStatus | None:
    """The page's data response to a ShirtStatus, or None if the order wasn't
    found or the page couldn't reach the vendor."""
    node = next(
        n for n in payload["nodes"] if isinstance(n, dict) and n.get("type") == "data"
    )
    result = _unflatten(node["data"])["result"]
    if not isinstance(result, dict) or not result.get("found") or result.get("error"):
        return None
    stage = str(result.get("stage") or "")
    if not stage:
        return None
    ship_date = None
    raw = str(result.get("shipDate") or "").strip()
    if raw:
        try:
            ship_date = date.fromisoformat(raw[:10])
        except ValueError:
            ship_date = None
    return ShirtStatus(stage=stage, ship_date=ship_date)


async def lookup_shirt(order_id: str) -> ShirtStatus | None:
    """None when the lookup fails for any reason (the bot then only says when
    it was ordered)."""
    try:
        async with env.session.get(
            DATA_URL.format(order=order_id), timeout=ClientTimeout(total=8)
        ) as res:
            res.raise_for_status()
            return parse_shirt_data(await res.json(content_type=None))
    except Exception as e:
        from nephthys.utils.help_bot.report import report

        await report("shirt lookup", f"couldn't look up shirt order {order_id}: {e}")
        return None


async def shirt_statuses(orders: list[Order]) -> dict[str, ShirtStatus | None]:
    """Lookups for every fulfilled shirt order, keyed by Airtable order id."""
    out: dict[str, ShirtStatus | None] = {}
    for order in orders:
        if order.status == "fulfilled" and (oid := shirt_order_id(order)):
            out[order.id] = await lookup_shirt(oid)
    return out
