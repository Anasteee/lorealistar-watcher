import json
import os
import random
import sys
import time
import requests
from playwright.sync_api import sync_playwright

CAMPAIGNS_URL = "https://de.lorealistar.com/b2b-brand-campaign/B2B_Brand_Campaign__c/Default"
CARD_SELECTOR = ".card-heading"
STATE_FILE = "seen_campaigns.json"
MAX_RUNTIME_SECONDS = 230  # Runs for ~3m50s so it finishes before the next 5-min trigger

EMAIL = os.environ["LOREAL_EMAIL"]
PASSWORD = os.environ["LOREAL_PASSWORD"]
NTFY_TOPIC = os.environ["NTFY_TOPIC"]


def notify(message: str):
    requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={
            "Title": "New Lorealistar Campaign!",
            "Priority": "high",
            "Click": CAMPAIGNS_URL,
        },
        timeout=10,
    )


def load_seen() -> set:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen: set):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=2)


def dismiss_cookies(page):
    accept_btn = page.locator("#onetrust-accept-btn-handler")
    if accept_btn.is_visible():
        accept_btn.click()
        page.wait_for_timeout(800)
    elif page.locator("#onetrust-consent-sdk").is_visible():
        page.evaluate("document.getElementById('onetrust-consent-sdk')?.remove()")


def login_if_needed(page):
    dismiss_cookies(page)
    pwd_input = page.locator('input[type="password"]')
    if pwd_input.is_visible():
        print("Signing in...")
        email_input = pwd_input.locator("xpath=preceding::input[1]")
        email_input.fill(EMAIL)
        pwd_input.fill(PASSWORD)
        dismiss_cookies(page)
        page.locator("button").filter(has_text="LOGIN").last.click()
        try:
            pwd_input.wait_for(state="detached", timeout=20000)
        except Exception:
            page.wait_for_timeout(8000)
        page.goto(CAMPAIGNS_URL, wait_until="domcontentloaded")


def run_watcher():
    seen = load_seen()
    start_time = time.time()
    check_num = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()

        while time.time() - start_time < MAX_RUNTIME_SECONDS:
            check_num += 1
            try:
                page.goto(CAMPAIGNS_URL, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                login_if_needed(page)

                page.wait_for_selector(CARD_SELECTOR, timeout=20000)
                page.mouse.wheel(0, 2500)
                page.wait_for_timeout(1500)

                titles = page.locator(CARD_SELECTOR).all_inner_texts()
                current = {t.strip() for t in titles if t.strip()}

                if not current:
                    print(f"[Check {check_num}] 0 campaigns found.")
                else:
                    new_campaigns = current - seen
                    if new_campaigns:
                        for name in sorted(new_campaigns):
                            print(f"[Check {check_num}] NEW CAMPAIGN: {name}")
                            notify(name)
                        seen |= current
                        save_seen(seen)
                    else:
                        print(f"[Check {check_num}] No new campaigns ({len(current)} active).")
            except Exception as e:
                print(f"[Check {check_num}] Error: {e}")

            remaining = MAX_RUNTIME_SECONDS - (time.time() - start_time)
            if remaining <= 20:
                break
            time.sleep(random.uniform(15, 20))

        browser.close()


if __name__ == "__main__":
    run_watcher()
