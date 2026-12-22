"""Read-only compatibility check. No media, paid tools or CAM job claims."""
import os
from app.modules.muse_bridge.jenca_mcp import Jenca, Rejected, request, catalog_price
from app.modules.muse_bridge.jenca_video import MODEL, configured, contract


def check():
    print("Preferred order:", " -> ".join(contract()["order"]))
    print("Paid routing enabled:", configured())
    for ratio in ("9:16", "16:9"):
        cost = catalog_price(request, MODEL, ratio)
        print("catalog", MODEL, "i2v 6s 720p", ratio, cost, "credits per output")
    key = os.environ.get("JENCA_API_KEY")
    if not key:
        try:
            request("POST", "/mcp", {"Content-Type": "application/json",
                                      "Accept": "application/json, text/event-stream"},
                    b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}', 65536)
        except Rejected as exc:
            if exc.status != 401:
                raise
            print("MCP reachable (401). Authenticated checks skipped.")
            return
        raise ValueError("Unexpected anonymous response")
    client = Jenca(key)
    client.connect()
    print("MCP connected. Available credits:", client.balance())
    for ratio in ("9:16", "16:9"):
        _, cost = client.quote(MODEL, ratio)
        print("i2v preflight", ratio, cost, "credits")


if __name__ == "__main__":
    try:
        check()
    except Exception as error:
        raise SystemExit("Jenca preflight failed: " + type(error).__name__) from None
