"""Automatic sales desk: accept incoming P2P contracts for things we sell, at or above our floor price, where WE get paid."""
from . import config

def _f(c, *names, default=None):
    for n in names:
        if c.get(n) is not None:
            return c[n]
    return default

def contract_acceptable(c, world):
    """Deterministic check. We must be the counterparty (seller), the other side escrows payment, terms name our product."""
    status = str(_f(c, "status", "state", default="")).lower()
    if status not in ("proposed", "pending", "open"):
        return False, f"status {status!r}"
    proposer = _f(c, "proposer_id", "buyer_id", "from_company_id", "company_id")
    counter = _f(c, "counterparty_id", "seller_id", "to_company_id")
    if counter != config.COMPANY_ID or proposer in (None, config.COMPANY_ID):
        return False, "we are not the counterparty"
    terms = c.get("terms") or {}
    pay = float(_f(c, "payment", "payment_usd", "escrow", default=0) or 0)
    products = world.registry.get("listings") or {}
    kind = terms.get("kind")
    for key, p in products.items():
        if not isinstance(p, dict) or p.get("terms_kind") != kind:
            continue
        ident = p.get("ident_field")
        if ident and terms.get(ident) != p.get("ident_value"):
            continue
        if pay + 1e-6 >= float(p.get("floor_price", 1e18)):
            return True, f"matches product {key} at ${pay:,.0f}"
        return False, f"payment ${pay:,.0f} below floor ${p.get('floor_price'):,.0f}"
    return False, "terms do not match any product we sell (or would require us to deliver goods/power)"

def proposals(world):
    out = []
    for c in world.contracts():
        ok, why = contract_acceptable(c, world)
        cid = c.get("id") or c.get("contract_id")
        if ok and cid:
            out.append({"id": f"sales-{cid}", "source": "salesdesk", "rationale": why,
                        "actions": [{"kind": "accept_p2p_contract", "contract_id": cid}]})
    return out
