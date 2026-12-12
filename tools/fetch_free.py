"""Read-only fetch of FREE endpoints into research/. Never prints the token."""
import os, sys, json, pathlib, httpx
root = pathlib.Path(__file__).resolve().parent.parent
for line in (root/".env").read_text().splitlines():
    if "=" in line and not line.strip().startswith("#"):
        k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
base = os.environ["SPACERACE_API_URL"].rstrip("/")
H = {"Authorization": "Bearer " + os.environ["SPACERACE_API_TOKEN"]}
eps = sys.argv[1:] or ["/v1/company/whoami","/v1/catalog","/v1/market/macro","/v1/market/orderbook","/v1/rfps","/v1/p2p/listings","/v1/p2p/contracts","/v1/leaderboard","/v1/comms","/v1/event"]
out = root/"research"; out.mkdir(exist_ok=True)
with httpx.Client(verify=os.environ.get("SSL_CERT_FILE") or True, timeout=30, headers=H) as c:
    for ep in eps:
        try:
            r = c.get(base+ep)
            name = ep.strip("/").replace("/","_").replace("?","_").replace("&","_").replace("=","-")
            (out/(name+".json")).write_text(r.text)
            print(ep, r.status_code, len(r.text))
        except Exception as e:
            print(ep, "ERR", type(e).__name__, str(e)[:200])
