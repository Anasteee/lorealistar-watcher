import json
import os
import random
import time
import requests
from playwright.sync_api import sync_playwright

LOREAL_URL = "https://de.lorealistar.com/b2b-brand-campaign/B2B_Brand_Campaign__c/Default"
LOREAL_SELECTOR = ".card-heading"
LOREAL_STATE_FILE = "seen_campaigns.json"

SKEEPERS_URL = "https://creator.im.skeepers.io/campaigns/search"
SKEEPERS_STATE_FILE = "seen_skeepers.json"

MAX_RUNTIME_SECONDS = 275

LOREAL_EMAIL = os.environ["LOREAL_EMAIL"]
LOREAL_PASSWORD = os.environ["LOREAL_PASSWORD"]
SKEEPERS_EMAIL = os.environ["SKEEPERS_EMAIL"]
SKEEPERS_PASSWORD = os.environ["SKEEPERS_PASSWORD"]
NTFY_TOPIC = os.environ["NTFY_TOPIC"]


def notify(title: str, message: str, click_url: str):
    requests.post(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Priority": "high",
            "Click": click_url,
        },
        timeout=10,
    )


def load_seen(filepath: str) -> set:
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(filepath: str, seen: set):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=2)


def load_skeepers_seen(filepath: str) -> dict:
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            return {
                href: "(previously seen)"
                for href in data
                if not href.startswith("/campaigns/search")
            }
    return {}


def save_skeepers_seen(filepath: str, seen: dict):
    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(seen.items())), f, ensure_ascii=False, indent=2)


def dismiss_cookies(page):
    for selector in [
        "#onetrust-accept-btn-handler",
        "#didomi-notice-agree-button",
        'button:has-text("Alle akzeptieren")',
        'button:has-text("Accept all")',
        'button:has-text("Akzeptieren")',
    ]:
        btn = page.locator(selector).first
        if btn.is_visible():
            btn.click()
            page.wait_for_timeout(600)
            break

    if page.locator("#onetrust-consent-sdk").is_visible():
        page.evaluate("document.getElementById('onetrust-consent-sdk')?.remove()")


def check_loreal(page, seen: set, check_num: int) -> set:
    page.goto(LOREAL_URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    dismiss_cookies(page)

    pwd_input = page.locator('input[type="password"]:visible').first
    if pwd_input.is_visible():
        print(f"[Check {check_num}] Signing into L'Oréalistar...")
        email_input = pwd_input.locator("xpath=preceding::input[1]")
        email_input.fill(LOREAL_EMAIL)
        pwd_input.fill(LOREAL_PASSWORD)
        dismiss_cookies(page)
        page.locator("button:visible").filter(has_text="LOGIN").last.click()
        try:
            pwd_input.wait_for(state="hidden", timeout=20000)
        except Exception:
            page.wait_for_timeout(6000)
        page.goto(LOREAL_URL, wait_until="domcontentloaded")

    page.wait_for_selector(LOREAL_SELECTOR, timeout=20000)
    page.mouse.wheel(0, 2500)
    page.wait_for_timeout(1200)

    titles = page.locator(LOREAL_SELECTOR).all_inner_texts()
    current = {t.strip() for t in titles if t.strip()}

    if not current:
        print(f"[Check {check_num}] L'Oréalistar: 0 campaigns found.")
        return seen

    new_campaigns = current - seen
    if new_campaigns:
        for name in sorted(new_campaigns):
            print(f"[Check {check_num}] NEW L'Oréalistar: {name}")
            notify("New Lorealistar Campaign!", name, LOREAL_URL)
        seen |= current
        save_seen(LOREAL_STATE_FILE, seen)
    else:
        print(f"[Check {check_num}] L'Oréalistar: no new ({len(current)} active).")

    return seen


def check_skeepers(page, seen: dict, check_num: int) -> dict:
    card_selector = 'a[href^="/campaigns/"]:not([href^="/campaigns/search"])'
    page.goto(SKEEPERS_URL, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)

    for _ in range(2):
        if "/onboarding" in page.url:
            page.wait_for_timeout(1500)
            page.goto(SKEEPERS_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(1500)

    try:
        page.locator(f'input[type="password"]:visible, {card_selector}:visible').first.wait_for(timeout=12000)
    except Exception:
        pass
    dismiss_cookies(page)

    pwd_input = page.locator('input[type="password"]:visible').first
    if pwd_input.is_visible():
        print(f"[Check {check_num}] Signing into Skeepers...")
        email_input = pwd_input.locator("xpath=preceding::input[1]")
        email_input.fill(SKEEPERS_EMAIL)
        pwd_input.fill(SKEEPERS_PASSWORD)
        dismiss_cookies(page)
        submit_btn = page.locator('button[type="submit"]:visible').first
        if submit_btn.is_visible():
            submit_btn.click()
        else:
            page.locator("button:visible").filter(has_text="Anmelden").first.click()
        try:
            pwd_input.wait_for(state="hidden", timeout=20000)
        except Exception:
            page.wait_for_timeout(6000)
        if "/campaigns" not in page.url:
            page.goto(SKEEPERS_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(1500)

    if "/onboarding" in page.url:
        page.wait_for_timeout(1500)
        page.goto(SKEEPERS_URL, wait_until="domcontentloaded")

    card_links = page.locator(card_selector)
    try:
        card_links.first.wait_for(timeout=12000)
        page.mouse.wheel(0, 2000)
        page.wait_for_timeout(1000)
    except Exception:
        print(f"[Check {check_num}] Skeepers: 0 cards loaded (URL: {page.url}).")
        return seen

    count = card_links.count()
    campaigns = {}
    sold_out_count = 0

    for i in range(count):
        link = card_links.nth(i)
        href = link.get_attribute("href")
        if not href:
            continue
        lines = [line.strip() for line in link.inner_text().splitlines() if line.strip()]
        if any("ausverkauft" in line.lower() or "sold out" in line.lower() for line in lines):
            sold_out_count += 1
        title = " — ".join(lines) if lines else href
        campaigns[href] = title

    new_hrefs = set(campaigns.keys()) - set(seen.keys())
    updated_titles = any(seen.get(href) != title for href, title in campaigns.items())

    if new_hrefs:
        for href in sorted(new_hrefs):
            title = campaigns[href]
            full_url = f"https://creator.im.skeepers.io{href}"
            print(f"[Check {check_num}] NEW Skeepers: {title} ({href})")
            notify("New Skeepers Campaign!", title, full_url)

    open_count = len(campaigns) - sold_out_count
    if check_num == 1:
        print(f"[Check {check_num}] Skeepers: {len(campaigns)} total ({open_count} open, {sold_out_count} sold out):")
        for href, title in sorted(campaigns.items(), key=lambda x: x[1]):
            print(f"  - {title} ({href})")
    elif not new_hrefs:
        print(f"[Check {check_num}] Skeepers: no new ({len(campaigns)} total, {open_count} open).")

    if new_hrefs or updated_titles:
        seen.update(campaigns)
        save_skeepers_seen(SKEEPERS_STATE_FILE, seen)

    return seen


def run_watcher():
    loreal_seen = load_seen(LOREAL_STATE_FILE)
    skeepers_seen = load_skeepers_seen(SKEEPERS_STATE_FILE)
    start_time = time.time()
    check_num = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        loreal_page = browser.new_page()
        skeepers_page = browser.new_page()

        while time.time() - start_time < MAX_RUNTIME_SECONDS:
            check_num += 1
            try:
                loreal_seen = check_loreal(loreal_page, loreal_seen, check_num)
            except Exception as e:
                print(f"[Check {check_num}] L'Oréalistar error: {e}")

            try:
                skeepers_seen = check_skeepers(skeepers_page, skeepers_seen, check_num)
            except Exception as e:
                print(f"[Check {check_num}] Skeepers error: {e}")

            remaining = MAX_RUNTIME_SECONDS - (time.time() - start_time)
            if remaining <= 12:
                break
            time.sleep(random.uniform(6, 9))

        browser.close()


if __name__ == "__main__":
    run_watcher()
