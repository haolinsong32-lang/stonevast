import json, urllib.request, re
urls = [
    ("coingecko", "https://api.coingecko.com/api/v3/coins/kaspa"),
    ("2miners",   "https://api.2miners.com/kas/stats"),
    ("minerstat",  "https://minerstat.com/api/v1/coins/kaspa"),
]
for name, url in urls:
    try:
        req = urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            body = r.read().decode("utf-8","ignore")
        try:
            d = json.loads(body)
            print("[%s] json keys: %s" % (name, list(d.keys())[:15]))
            if name == "2miners" and "networkHashrate" in d:
                print("   >>> networkHashrate:", d["networkHashrate"])
            if name == "minerstat" and isinstance(d, dict):
                # minerstat 结构不同
                for k in ("hashrate","network_hashrate","difficulty","blockReward"):
                    if k in d: print("   >>> %s: %s" % (k, d[k]))
        except Exception as e:
            print("[%s] not json, first 300 chars: %s" % (name, body[:300]))
    except Exception as e:
        print("[%s] FAIL: %s" % (name, e))
