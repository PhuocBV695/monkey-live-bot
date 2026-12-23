"""
Pre-boot Binance Internet Time Synchronizer.
Fetches exact internet UTC time from Binance Futures API and writes the
RTT-compensated `timeDifference` offset into user_data/config.json so CCXT
uses Binance internet time from the very first signed API request (including
fetch_currencies during load_markets), independent of the local Windows clock.
"""

import json
import statistics
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "user_data" / "config.json"

TIME_URLS = (
    "https://fapi.binance.com/fapi/v1/time",
    "https://api.binance.com/api/v3/time",
)


def fetch_time_diff_ms(samples: int = 3) -> int:
    diffs: list[int] = []
    for _ in range(samples):
        for url in TIME_URLS:
            try:
                t0 = time.time() * 1000.0
                with urllib.request.urlopen(url, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                t1 = time.time() * 1000.0
                if "serverTime" in payload:
                    server_ms = int(payload["serverTime"])
                    local_mid_ms = int((t0 + t1) / 2.0)
                    diffs.append(local_mid_ms - server_ms)
                    break
            except Exception:
                continue
    if not diffs:
        raise RuntimeError("Could not reach Binance internet time endpoint")
    return int(round(statistics.median(diffs)))


def main() -> None:
    diff_ms = fetch_time_diff_ms(samples=3)
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    ex = cfg.setdefault("exchange", {})
    for key in ("ccxt_config", "ccxt_async_config"):
        sub = ex.setdefault(key, {})
        opts = sub.setdefault("options", {})
        opts["adjustForTimeDifference"] = True
        opts["timeDifference"] = diff_ms
        opts["recvWindow"] = 15000

    tmp_path = CONFIG_PATH.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(CONFIG_PATH)
    print(f"Synced Binance internet time offset: {diff_ms:+d} ms (Windows clock drift compensated)")


if __name__ == "__main__":
    main()
