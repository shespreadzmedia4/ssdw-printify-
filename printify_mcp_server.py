"""SSDW Printify MCP server — the bridge between ChatGPT (as a plugin) and
Edna's EXISTING Printify store, SSDW KINGDOM KREATIONZ.

This does NOT create a new store and does NOT duplicate merchandise. Every
tool is locked to her one shop (PRINTIFY_SHOP_ID, default 29917477) and only
reads or changes products that already exist there.

The Printify API token is NEVER in this file. It is read from the
PRINTIFY_API_TOKEN environment variable at runtime.

Run:  PRINTIFY_API_TOKEN=... python3 printify_mcp_server.py
Then ChatGPT connects to it as a custom MCP server at <public-url>/mcp.
"""
import json
import os
import urllib.request
import urllib.error

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings


def _transport_security() -> TransportSecuritySettings:
    """Host allow-list for the MCP HTTP transport.

    mcp 1.30.0 auto-enables DNS-rebinding protection with localhost-only
    allowed hosts. That is fine for local testing, but on a public host
    (e.g. Render) ChatGPT calls the service by its public name and the SDK
    would answer HTTP 421 to every request. The public host(s) are given
    with MCP_ALLOWED_HOSTS (comma-separated, e.g.
    "ssdw-printify.onrender.com,ssdw-printify.onrender.com:*"); localhost
    stays allowed so local testing and the tunnel path keep working.
    ChatGPT calls server-to-server, so it normally sends no Origin header
    (which passes); https://chatgpt.com is allowed in case it does.
    """
    hosts = [h.strip() for h in os.environ.get(
        "MCP_ALLOWED_HOSTS",
        "127.0.0.1:*,localhost:*,[::1]:*").split(",") if h.strip()]
    origins = [o.strip() for o in os.environ.get(
        "MCP_ALLOWED_ORIGINS",
        "http://127.0.0.1:*,http://localhost:*,http://[::1]:*,"
        "https://chatgpt.com,https://chat.openai.com").split(",")
        if o.strip()]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


mcp = FastMCP("ssdw-printify", transport_security=_transport_security())

SHOP_ID = os.environ.get("PRINTIFY_SHOP_ID", "29917477")
BASE = "https://api.printify.com/v1"

# Edna's standing rules, so the plugin behaves like her helper.
SEVEN_COLORS = ["Black", "White", "Royal Purple", "Pink", "True Royal",
                "Athletic Heather", "Navy"]
PRICE_CENTS = {"S": 2800, "M": 2800, "L": 2800, "XL": 2800,
               "2XL": 3000, "3XL": 3100, "4XL": 3400, "5XL": 3600}


def _token():
    tok = os.environ.get("PRINTIFY_API_TOKEN", "")
    if not tok:
        raise RuntimeError("PRINTIFY_API_TOKEN is not set on the server.")
    return tok


def _call(method, path, body=None):
    req = urllib.request.Request(
        BASE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": "Bearer " + _token(),
            "Content-Type": "application/json",
            "User-Agent": "SSDW-Printify-MCP/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode()[:500]
        raise RuntimeError(f"Printify {method} {path} failed ({e.code}): {detail}")


@mcp.tool()
def list_shops() -> str:
    """List the Printify shops on this account. Use it to confirm you are
    looking at Edna's shop, SSDW KINGDOM KREATIONZ."""
    return json.dumps(_call("GET", "/shops.json"))


@mcp.tool()
def list_products(page: int = 1, limit: int = 50) -> str:
    """List the products in Edna's existing Printify shop. Returns each
    product's id, title, and how many variants are enabled."""
    data = _call("GET", f"/shops/{SHOP_ID}/products.json?page={page}&limit={limit}")
    out = []
    for p in (data or {}).get("data", []):
        enabled = [v for v in p.get("variants", []) if v.get("is_enabled")]
        colors = sorted({(v.get("title") or "").rsplit(" / ", 1)[0]
                         for v in enabled})
        out.append({
            "product_id": p.get("id"),
            "title": p.get("title"),
            "enabled_variants": len(enabled),
            "colors": colors,
            "shopify_id": (p.get("external") or {}).get("id"),
        })
    return json.dumps({"total": (data or {}).get("total"), "products": out})


@mcp.tool()
def get_product(product_id: str) -> str:
    """Get one product in full: its title, variants, colors, prices, and
    artwork. Use this before changing anything, and to check a product
    against Edna's rules."""
    p = _call("GET", f"/shops/{SHOP_ID}/products/{product_id}.json")
    variants = []
    for v in p.get("variants", []):
        variants.append({
            "id": v.get("id"), "title": v.get("title"),
            "price_cents": v.get("price"), "enabled": bool(v.get("is_enabled")),
        })
    return json.dumps({
        "product_id": p.get("id"), "title": p.get("title"),
        "shopify_id": (p.get("external") or {}).get("id"),
        "variants": variants,
    })


@mcp.tool()
def set_product_to_seven_colors(product_id: str) -> str:
    """Set one EXISTING product to exactly Edna's 7 colors (Black, White,
    Royal Purple, Pink, True Royal, Athletic Heather, Navy) at her prices
    ($28 S-XL, $30 2XL, $31 3XL, $34 4XL, $36 5XL), sizes S-5XL, no XS.
    Removes any other colors. Does not create a product and does not change
    the design, title, or artwork. Ask Edna first before using it."""
    cur = _call("GET", f"/shops/{SHOP_ID}/products/{product_id}.json")
    placeholders = []
    for pa in cur.get("print_areas", []):
        for ph in pa.get("placeholders", []):
            imgs = ph.get("images") or []
            if not imgs:
                continue
            img = imgs[0]
            placeholders.append({"position": ph["position"], "images": [{
                "id": img["id"], "x": img.get("x", 0.5), "y": img.get("y", 0.5),
                "scale": img.get("scale", 1.0), "angle": img.get("angle", 0)}]})
    # variant id lookup: color -> size -> id
    by_color_size = {}
    for v in cur["variants"]:
        t = v.get("title", "") or ""
        if " / " in t:
            c, s = t.rsplit(" / ", 1)
            by_color_size[(c, s)] = v["id"]
    # Build the full variant list: enable only the 7 colors at her prices.
    target_ids = set()
    for c in SEVEN_COLORS:
        for s, vid in ((s, by_color_size.get((c, s))) for s in PRICE_CENTS):
            if vid is not None:
                target_ids.add(vid)
    new_variants = []
    for v in cur["variants"]:
        is_enabled = v["id"] in target_ids
        price = v.get("price")
        if is_enabled:
            t = v.get("title", "") or ""
            size = t.rsplit(" / ", 1)[1] if " / " in t else "?"
            price = PRICE_CENTS.get(size, price)
        new_variants.append({"id": v["id"], "price": price,
                             "is_enabled": is_enabled})
    variant_ids = [v["id"] for v in cur["variants"]]
    body = {
        "title": cur["title"],
        "description": cur.get("description", ""),
        "tags": cur.get("tags", []),
        "variants": new_variants,
        "print_areas": [{"variant_ids": variant_ids,
                         "placeholders": placeholders}],
    }
    _call("PUT", f"/shops/{SHOP_ID}/products/{product_id}.json", body)
    return json.dumps({
        "product_id": product_id, "title": cur.get("title"),
        "enabled_variants": len(target_ids),
        "colors": SEVEN_COLORS,
        "note": "Republish the product for the change to reach Shopify.",
    })


@mcp.tool()
def publish_product(product_id: str) -> str:
    """Publish one product's changes so they go live to the connected
    Shopify store. Use after an update, and wait before checking Shopify."""
    _call("POST", f"/shops/{SHOP_ID}/products/{product_id}/publish.json",
          {"title": True, "description": True, "images": True,
           "variants": True, "tags": True})
    _call("POST",
          f"/shops/{SHOP_ID}/products/{product_id}/publishing_succeeded.json", {})
    return json.dumps({"product_id": product_id, "published": True})


@mcp.tool()
def list_orders(page: int = 1, limit: int = 20) -> str:
    """List recent orders for Edna's shop."""
    return json.dumps(
        _call("GET", f"/shops/{SHOP_ID}/orders.json?page={page}&limit={limit}"))


if __name__ == "__main__":
    # Streamable HTTP transport: ChatGPT connects to <public-url>/mcp
    port = int(os.environ.get("PORT", "8080"))
    mcp.settings.host = "0.0.0.0"
    mcp.settings.port = port
    mcp.settings.streamable_http_path = "/mcp"
    mcp.run(transport="streamable-http")
