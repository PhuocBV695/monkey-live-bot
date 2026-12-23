"""
Lightweight public IPv4 change notifier for Binance API IP Whitelist.
Reads Telegram token & chat_id from user_data/config.json (never hardcoded).
Runs silently via pythonw.exe on a 5-minute Windows Scheduled Task.
"""
import argparse
import ipaddress
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "user_data" / "config.json"
LOG_DIR = ROOT / "user_data" / "logs"
STATE_FILE = LOG_DIR / "last_public_ip.txt"
LOG_FILE = LOG_DIR / "ip_watcher.log"

IP_ENDPOINTS = [
    "https://api.ipify.org",
    "https://ipv4.icanhazip.com",
    "https://checkip.amazonaws.com",
]


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"[{ts}] {msg}\n")


def get_public_ipv4() -> str | None:
    for url in IP_ENDPOINTS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "FreqtradeIPWatcher/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                raw = resp.read().decode("utf-8", errors="ignore").strip()
                ip = str(ipaddress.IPv4Address(raw))
                return ip
        except Exception:
            continue
    return None


def send_telegram(token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode(
        {
            "chat_id": str(chat_id),
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return bool(data.get("ok"))


def load_telegram_cfg() -> tuple[str, str]:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    tg = cfg.get("telegram", {})
    token = str(tg.get("token", "")).strip()
    chat_id = str(tg.get("chat_id", "")).strip()
    return token, chat_id


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--init-notify",
        action="store_true",
        help="Send a one-time confirmation message to Telegram with current IP.",
    )
    args = parser.parse_args()

    current_ip = get_public_ipv4()
    if not current_ip:
        log("WARN: Could not detect public IPv4 (network offline or timeout).")
        return 0

    last_ip = STATE_FILE.read_text(encoding="utf-8").strip() if STATE_FILE.exists() else ""

    if not last_ip:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(current_ip, encoding="utf-8")
        log(f"INIT: Recorded baseline public IPv4 = {current_ip}")
        if args.init_notify:
            token, chat_id = load_telegram_cfg()
            if token and chat_id:
                msg = (
                    "✅ *WiFi public-IP watcher enabled (checks every 5 min)*\n\n"
                    f"Current public IP: `{current_ip}`\n"
                    "_(Tap the IP above to copy it. If your WiFi ever gets a different "
                    "IP, I'll message you right away so you can update the Binance API Whitelist.)_"
                )
                ok = send_telegram(token, chat_id, msg)
                log(f"INIT_NOTIFY: sent={ok}")
        print(f"IP_WATCHER_INIT: {current_ip}")
        return 0

    if current_ip != last_ip:
        token, chat_id = load_telegram_cfg()
        if not token or not chat_id:
            log(f"CHANGE_NO_TG: {last_ip} -> {current_ip} (Telegram token/chat_id missing)")
            return 1
        msg = (
            "⚠️ *ALERT: WiFi public IP has changed!*\n\n"
            f"• Old IP: `{last_ip}`\n"
            f"• New IP: `{current_ip}` _(tap to copy)_\n\n"
            "👉 *Quick fix (15 seconds):*\n"
            "Open the *Binance* app → *API Management* → *Edit* → paste the new IP into "
            "*IP Whitelist* → *Save* so the bot keeps trading normally.\n"
            "_(Note: any open position already has its `-4%` stop-loss placed on Binance.)_"
        )
        try:
            ok = send_telegram(token, chat_id, msg)
            if ok:
                STATE_FILE.write_text(current_ip, encoding="utf-8")
                log(f"CHANGED_NOTIFIED: {last_ip} -> {current_ip}")
                print(f"IP_CHANGED: {last_ip} -> {current_ip}")
                return 0
            log(f"ERROR: Telegram API returned ok=False for {last_ip} -> {current_ip}")
            return 1
        except Exception as exc:
            log(f"ERROR: Failed to notify Telegram ({type(exc).__name__}): {exc}")
            return 1

    if args.init_notify:
        token, chat_id = load_telegram_cfg()
        if token and chat_id:
            msg = (
                "✅ *WiFi public-IP watcher enabled (checks every 5 min)*\n\n"
                f"Current public IP: `{current_ip}`\n"
                "_(Tap the IP above to copy it. If your WiFi ever gets a different "
                "IP, I'll message you right away so you can update the Binance API Whitelist.)_"
            )
            ok = send_telegram(token, chat_id, msg)
            log(f"INIT_NOTIFY: sent={ok}")
    print(f"IP_UNCHANGED: {current_ip}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
