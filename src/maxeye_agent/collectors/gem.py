"""GeM BidPlus public listing collector using Playwright."""

from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from maxeye_agent.config import Settings
from maxeye_agent.models import TenderRecord
from maxeye_agent.temp_store import CrawlCheckpoint, TempCollectionStore

logger = logging.getLogger(__name__)

ALLOWED_HOSTS = {"bidplus.gem.gov.in", "bidplus-global.gem.gov.in"}
BLOCK_PATTERNS = re.compile(
    r"(verify you are human|captcha|access denied|attention required|cloudflare|bot detection|unusual traffic)",
    re.I,
)
TOTAL_RECORDS_RE = re.compile(r"Showing\s+\d+\s*-\s*\d+\s+records?\s+of\s+([\d,]+)\s+records?", re.I)
BID_ID_RE = re.compile(r"GEM/\d{4}/[A-Z]/\d+", re.I)


@dataclass
class CollectionMetrics:
    total_pages_discovered: int = 0
    pages_processed: int = 0
    pages_failed: int = 0
    total_titles_collected: int = 0
    unique_records: int = 0
    duplicates_detected: int = 0
    status: str = "not_started"
    error_details: list[str] = field(default_factory=list)


def parse_gem_datetime(raw: str | None, timezone: str = "Asia/Kolkata") -> datetime | None:
    """Parse GeM date strings like '04-12-2026 12:32 PM (IST)' safely."""
    if not raw:
        return None
    cleaned = re.sub(r"\(IST\)", "", raw, flags=re.I).strip()
    if not cleaned:
        return None
    try:
        dt = date_parser.parse(cleaned, dayfirst=True)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo(timezone))
        return dt
    except (ValueError, TypeError, OverflowError):
        logger.debug("Could not parse GeM datetime: %r", raw)
        return None


class GeMCollector:
    """Systematically crawls GeM BidPlus public tender listing pages via Playwright."""

    source = "gem"

    def __init__(
        self,
        settings: Settings,
        temp_store: TempCollectionStore | None = None,
    ):
        self.settings = settings
        self.temp_store = temp_store
        self.last_status = "not_started"
        self.search_status: dict[str, dict] = {}
        self.metrics = CollectionMetrics()

    def collect(
        self,
        keywords: list[str] | None = None,
        *,
        run_id: str = "",
        resume: bool | None = None,
    ) -> list[TenderRecord]:
        """Collect tender listings from GeM BidPlus public pages.

        Note: `keywords` is accepted for backward compatibility; all accessible
        listing pages are crawled once and matched locally afterwards.
        """
        if not self.settings.gem_enabled:
            logger.info("GeM collection skipped: GEM_ENABLED is false")
            self.last_status = "disabled"
            self.metrics.status = "disabled"
            return []

        listing_url = self.settings.effective_gem_search_url
        parsed = urlparse(listing_url)
        if (parsed.hostname or "").lower() not in ALLOWED_HOSTS or parsed.scheme != "https":
            raise ValueError("Invalid official GeM public listing URL")

        should_resume = self.settings.gem_resume_enabled if resume is None else resume
        return self._crawl_public_listings(listing_url, run_id=run_id, resume=should_resume)

    def _crawl_public_listings(
        self,
        listing_url: str,
        *,
        run_id: str,
        resume: bool,
    ) -> list[TenderRecord]:
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError:
            msg = "Playwright is not installed; run: py -m pip install -e .[browser] && py -m playwright install chromium"
            logger.error(msg)
            self.last_status = "browser_dependency_missing"
            self.metrics.status = "failed"
            self.metrics.error_details.append(msg)
            return []

        start_page = 1
        checkpoint: CrawlCheckpoint | None = None
        if self.temp_store is not None:
            prior = self.temp_store.load_checkpoint() if resume else None
            if (
                prior
                and prior.status in {"running", "partial", "failed"}
                and prior.listing_url == listing_url
                and prior.last_completed_page >= 1
                and self._is_same_day_checkpoint(prior.updated_at, self.settings.timezone)
            ):
                checkpoint = prior
                checkpoint.pages_failed = 0
                checkpoint.status = "running"
                start_page = prior.last_completed_page + 1
                logger.info(
                    "Resuming same-day interrupted GeM crawl from page %d (previous run_id=%s, collected=%d)",
                    start_page,
                    prior.run_id,
                    self.temp_store.count(),
                )
            else:
                if prior and prior.last_completed_page >= 1:
                    logger.info("Clearing prior-day or completed checkpoint (updated_at=%s); starting fresh from page 1", prior.updated_at)
                self.temp_store.clear()
                checkpoint = CrawlCheckpoint(run_id=run_id, listing_url=listing_url)
                self.temp_store.save_checkpoint(checkpoint)
        else:
            checkpoint = CrawlCheckpoint(run_id=run_id, listing_url=listing_url)

        max_pages_cap = max(1, self.settings.gem_max_pages)
        memory_records: dict[str, TenderRecord] = {}
        retries = max(1, self.settings.gem_connection_retries)
        crawl_deadline = (
            time.monotonic() + max(1, self.settings.gem_max_crawl_minutes) * 60
            if self.settings.gem_max_crawl_minutes > 0
            else None
        )

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                context = browser.new_context(
                    viewport={"width": 1366, "height": 900},
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                )
                if self.settings.gem_block_resources:
                    context.route(
                        "**/*",
                        lambda route: route.abort()
                        if route.request.resource_type in {"image", "media", "font"}
                        else route.continue_(),
                    )
                page = context.new_page()
                page.set_default_timeout(self.settings.gem_request_timeout_seconds * 1000)

                if not self._goto_with_retry(page, listing_url, retries=retries):
                    self.last_status = "navigation_failed"
                    self.metrics.status = "failed"
                    self.metrics.error_details.append(f"Failed to load {listing_url}")
                    checkpoint.status = "failed"
                    if self.temp_store:
                        self.temp_store.save_checkpoint(checkpoint)
                    self._safe_close_browser(browser)
                    return self.temp_store.get_all_records() if self.temp_store else []

                # Wait for initial cards to render
                if not self._wait_for_cards(page):
                    if self._is_blocked(page.content()):
                        msg = "Automated access blocked or CAPTCHA detected on GeM portal; stopping safely."
                        logger.error(msg)
                        self.last_status = "blocked"
                        self.metrics.status = "blocked"
                        self.metrics.error_details.append(msg)
                        checkpoint.status = "failed"
                        if self.temp_store:
                            self.temp_store.save_checkpoint(checkpoint)
                        self._safe_close_browser(browser)
                        return self.temp_store.get_all_records() if self.temp_store else []
                    msg = "GeM listing cards did not render on initial page."
                    logger.warning(msg)
                    self.last_status = "no_cards_rendered"
                    self.metrics.status = "failed"
                    self.metrics.error_details.append(msg)
                    checkpoint.status = "failed"
                    if self.temp_store:
                        self.temp_store.save_checkpoint(checkpoint)
                    self._safe_close_browser(browser)
                    return self.temp_store.get_all_records() if self.temp_store else []

                discovered_pages = self._discover_total_pages(page)
                if discovered_pages > 0:
                    checkpoint.total_pages_discovered = discovered_pages
                target_pages = min(discovered_pages, max_pages_cap) if discovered_pages > 0 else max_pages_cap
                logger.info(
                    "GeM listing discovered_pages=%d target_pages=%d start_page=%d",
                    discovered_pages,
                    target_pages,
                    start_page,
                )

                # Advance to start_page if resuming
                current_page = 1
                if start_page > 1:
                    reached = self._advance_to_page(page, start_page)
                    if not reached:
                        msg = f"Could not navigate to resume page {start_page}; stopping safely to avoid duplicates/gaps."
                        logger.warning(msg)
                        self.metrics.error_details.append(msg)
                        checkpoint.status = "partial"
                        if self.temp_store:
                            self.temp_store.save_checkpoint(checkpoint)
                        self._safe_close_browser(browser)
                        return self.temp_store.get_all_records() if self.temp_store else []
                    current_page = start_page

                while current_page <= target_pages:
                    if crawl_deadline is not None and time.monotonic() >= crawl_deadline:
                        msg = f"Crawl time budget ({self.settings.gem_max_crawl_minutes}m) reached at page {current_page - 1}; proceeding to AI matching and Excel sync."
                        logger.warning(msg)
                        self.metrics.error_details.append(msg)
                        checkpoint.status = "partial"
                        if self.temp_store:
                            self.temp_store.save_checkpoint(checkpoint)
                        break
                    html = page.content()
                    if self._is_blocked(html):
                        msg = f"CAPTCHA or access block encountered at page {current_page}; stopping safely."
                        logger.error(msg)
                        self.metrics.error_details.append(msg)
                        checkpoint.status = "partial"
                        if self.temp_store:
                            self.temp_store.record_page_error(current_page, "Blocked", msg)
                            self.temp_store.save_checkpoint(checkpoint)
                        self.last_status = "blocked"
                        break

                    records = self.parse_listing_html(html, base_url=listing_url, timezone=self.settings.timezone)
                    if not records:
                        msg = f"No tender cards parsed on page {current_page}"
                        logger.warning(msg)
                        checkpoint.pages_failed += 1
                        self.metrics.error_details.append(msg)
                        if self.temp_store:
                            self.temp_store.record_page_error(current_page, "ParseEmpty", msg)
                        break

                    checkpoint.total_collected_raw += len(records)
                    if self.temp_store:
                        _, dupes = self.temp_store.add_records(records, current_page)
                        checkpoint.duplicates_detected += dupes
                    else:
                        for r in records:
                            if r.source_tender_id in memory_records:
                                checkpoint.duplicates_detected += 1
                            else:
                                memory_records[r.source_tender_id] = r

                    checkpoint.pages_processed += 1
                    checkpoint.last_completed_page = current_page
                    if checkpoint.pages_processed % 25 == 0 or current_page == 1:
                        logger.info(
                            "Crawl progress: page %d/%d processed (unique=%d, dupes=%d)",
                            current_page,
                            target_pages,
                            self.temp_store.count() if self.temp_store else len(memory_records),
                            checkpoint.duplicates_detected,
                        )
                    if self.temp_store:
                        self.temp_store.save_checkpoint(checkpoint)

                    if current_page >= target_pages:
                        if discovered_pages == 0 or current_page >= discovered_pages:
                            checkpoint.status = "completed"
                        else:
                            checkpoint.status = "partial"
                        break

                    first_id_before = records[0].source_tender_id
                    moved = self._go_next_page(page, first_id_before, next_page_num=current_page + 1, retries=retries)
                    if moved == "end":
                        checkpoint.status = "completed"
                        break
                    if moved == "failed":
                        msg = f"Pagination failed moving from page {current_page} to {current_page + 1}"
                        logger.warning(msg)
                        checkpoint.pages_failed += 1
                        checkpoint.status = "partial"
                        self.metrics.error_details.append(msg)
                        if self.temp_store:
                            self.temp_store.record_page_error(current_page + 1, "PaginationError", msg)
                            self.temp_store.save_checkpoint(checkpoint)
                        break

                    current_page += 1
                    if self.settings.gem_request_delay_seconds > 0:
                        page.wait_for_timeout(int(self.settings.gem_request_delay_seconds * 1000))

                if checkpoint.status == "running":
                    checkpoint.status = "completed" if checkpoint.pages_failed == 0 else "partial"
                if self.temp_store:
                    self.temp_store.save_checkpoint(checkpoint)
                self._safe_close_browser(browser)
        except (PlaywrightError, PlaywrightTimeoutError, Exception) as exc:
            msg = f"Browser crawl interrupted ({type(exc).__name__}): {exc}"
            logger.exception(msg)
            self.metrics.error_details.append(msg)
            if checkpoint:
                checkpoint.status = "partial" if checkpoint.pages_processed > 0 else "failed"
                if self.temp_store:
                    self.temp_store.save_checkpoint(checkpoint)

        final_records = self.temp_store.get_all_records() if self.temp_store else list(memory_records.values())
        self.metrics.total_pages_discovered = checkpoint.total_pages_discovered if checkpoint else 0
        self.metrics.pages_processed = checkpoint.pages_processed if checkpoint else 0
        self.metrics.pages_failed = checkpoint.pages_failed if checkpoint else 0
        self.metrics.total_titles_collected = checkpoint.total_collected_raw if checkpoint else 0
        self.metrics.unique_records = len(final_records)
        self.metrics.duplicates_detected = checkpoint.duplicates_detected if checkpoint else 0

        if self.last_status != "blocked":
            if checkpoint and checkpoint.status == "completed" and checkpoint.pages_failed == 0:
                self.last_status = "collected"
                self.metrics.status = "completed"
            elif final_records:
                self.last_status = "partial"
                self.metrics.status = "partial"
            else:
                self.last_status = "failed"
                self.metrics.status = "failed"

        return final_records

    @staticmethod
    def _is_same_day_checkpoint(updated_at: str, timezone: str = "Asia/Kolkata") -> bool:
        if not updated_at:
            return False
        try:
            tz = ZoneInfo(timezone)
            ckpt_dt = datetime.fromisoformat(updated_at)
            if ckpt_dt.tzinfo is None:
                ckpt_dt = ckpt_dt.replace(tzinfo=tz)
            return ckpt_dt.astimezone(tz).date() == datetime.now(tz).date()
        except ValueError:
            return False

    def _goto_with_retry(self, page, url: str, *, retries: int) -> bool:
        for attempt in range(1, retries + 1):
            try:
                page.goto(url, wait_until="domcontentloaded")
                return True
            except Exception as exc:
                delay = min(16.0, 2.0 ** (attempt - 1))
                logger.warning("Navigation attempt %d/%d failed for %s: %s", attempt, retries, url, exc)
                if attempt < retries:
                    time.sleep(delay)
        return False

    @staticmethod
    def _wait_for_cards(page, timeout_ms: int = 15000) -> bool:
        try:
            page.wait_for_selector("div.card a.bid_no_hover", timeout=timeout_ms)
            return True
        except Exception:
            return False

    @staticmethod
    def _is_blocked(html: str) -> bool:
        soup = BeautifulSoup(html, "html.parser")
        if soup.select("div.card a.bid_no_hover"):
            return False
        text = soup.get_text(" ", strip=True)
        return bool(BLOCK_PATTERNS.search(text))

    @staticmethod
    def _discover_total_pages(page) -> int:
        try:
            total_el = page.locator(".totalRecord").first
            if total_el.count():
                text = total_el.inner_text()
                m = TOTAL_RECORDS_RE.search(text)
                if m:
                    total_records = int(m.group(1).replace(",", ""))
                    return max(1, math.ceil(total_records / 10))
        except Exception:
            pass
        try:
            links = page.locator("#light-pagination a.page-link, .pagination a.page-link")
            max_num = 0
            for i in range(links.count()):
                txt = links.nth(i).inner_text().strip()
                if txt.isdigit():
                    max_num = max(max_num, int(txt))
            return max_num
        except Exception:
            return 0

    def _advance_to_page(self, page, target_page: int) -> bool:
        """Navigate from page 1 to target_page using visible pagination controls."""
        # Try clicking direct page link if visible, otherwise step via Next
        for _ in range(target_page - 1):
            direct = page.locator(f'#light-pagination a.page-link[href="#page-{target_page}"], .pagination a.page-link[href="#page-{target_page}"]')
            if direct.count() and direct.first.is_visible():
                first_before = self._first_bid_id(page)
                direct.first.click()
                if self._wait_for_page_change(page, first_before):
                    return True
            first_before = self._first_bid_id(page)
            moved = self._go_next_page(page, first_before, next_page_num=0, retries=2)
            if moved != "moved":
                return False
            current_el = page.locator("#light-pagination span.current:not(.prev):not(.next), .pagination span.current:not(.prev):not(.next)")
            if current_el.count() and current_el.first.inner_text().strip() == str(target_page):
                return True
        return True

    def _go_next_page(self, page, first_id_before: str, *, next_page_num: int = 0, retries: int = 3) -> str:
        """Click Next (or direct page link) and verify page content changed. Returns 'moved', 'end', or 'failed'."""
        disabled_next = page.locator("#light-pagination span.current.next, .pagination span.current.next")
        next_btn = page.locator("#light-pagination a.page-link.next, .pagination a.page-link.next")
        direct_btn = (
            page.locator(f'#light-pagination a.page-link[href="#page-{next_page_num}"], .pagination a.page-link[href="#page-{next_page_num}"]')
            if next_page_num > 0
            else None
        )

        if (next_btn.count() == 0 or not next_btn.first.is_visible()) and (
            direct_btn is None or direct_btn.count() == 0 or not direct_btn.first.is_visible()
        ):
            if disabled_next.count():
                return "end"
            # Wait briefly in case pagination bar is re-rendering after an AJAX load
            page.wait_for_timeout(3000)
            if disabled_next.count():
                return "end"
            if next_btn.count() == 0 and (direct_btn is None or direct_btn.count() == 0):
                return "failed"

        for attempt in range(1, max(3, retries) + 1):
            try:
                # Prefer direct numbered page link on retry, or Next button on first attempt
                target = None
                if attempt > 1 and direct_btn is not None and direct_btn.count() and direct_btn.first.is_visible():
                    target = direct_btn.first
                elif next_btn.count() and next_btn.first.is_visible():
                    target = next_btn.first
                elif direct_btn is not None and direct_btn.count() and direct_btn.first.is_visible():
                    target = direct_btn.first

                if target is not None:
                    target.scroll_into_view_if_needed(timeout=5000)
                    target.click(timeout=15000)
                    if self._wait_for_page_change(page, first_id_before, timeout_s=20.0):
                        return "moved"

                # Recovery: if AJAX stalled, try clicking Prev then Next or wait longer
                if attempt >= 2:
                    logger.info("Attempting pagination recovery for page %s (attempt %d)", next_page_num or "next", attempt)
                    page.wait_for_timeout(5000)
                    if next_btn.count():
                        next_btn.first.click(timeout=15000, force=True)
                        if self._wait_for_page_change(page, first_id_before, timeout_s=20.0):
                            return "moved"
            except Exception as exc:
                logger.warning("Next page click attempt %d/%d failed: %s", attempt, max(3, retries), exc)
            if attempt < max(3, retries):
                time.sleep(min(20.0, 3.0 * attempt))
        return "failed"

    @staticmethod
    def _first_bid_id(page) -> str:
        el = page.locator("div.card a.bid_no_hover").first
        return el.inner_text().strip() if el.count() else ""

    @staticmethod
    def _safe_close_browser(browser) -> None:
        try:
            browser.close()
        except Exception:
            pass

    @staticmethod
    def _wait_for_page_change(page, previous_first_id: str, timeout_s: float = 12.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            page.wait_for_timeout(300)
            try:
                el = page.locator("div.card a.bid_no_hover").first
                if el.count():
                    current_id = el.inner_text(timeout=3000).strip()
                    if current_id and current_id != previous_first_id:
                        return True
            except Exception:
                continue
        return False

    @classmethod
    def parse_listing_html(
        cls,
        html: str,
        *,
        base_url: str = "https://bidplus-global.gem.gov.in/",
        timezone: str = "Asia/Kolkata",
    ) -> list[TenderRecord]:
        """Parse all tender cards from a GeM BidPlus listing page HTML."""
        soup = BeautifulSoup(html, "html.parser")
        cards = soup.select("div.card")
        records: list[TenderRecord] = []
        for card in cards:
            rec = cls._parse_card(card, base_url=base_url, timezone=timezone)
            if rec is not None:
                records.append(rec)
        return records

    @classmethod
    def _parse_card(
        cls,
        card,
        *,
        base_url: str,
        timezone: str,
    ) -> TenderRecord | None:
        bid_link = card.select_one("a.bid_no_hover")
        if not bid_link:
            return None

        bid_id_text = bid_link.get_text(" ", strip=True)
        m = BID_ID_RE.search(bid_id_text)
        bid_id = m.group(0).upper() if m else bid_id_text.strip()
        if not bid_id:
            return None

        href = (bid_link.get("href") or "").strip()
        canonical_url = urljoin(base_url, href) if href else base_url

        # Extract Bid Title from Items row
        title = ""
        col4 = card.select_one(".card-body .col-md-4")
        if col4:
            for row in col4.select(".row"):
                strong = row.find("strong")
                if strong and "item" in strong.get_text(" ", strip=True).lower():
                    popover = row.select_one("a[data-content], a[data-toggle='popover']")
                    if popover:
                        full_content = (popover.get("data-content") or "").strip()
                        orig_title = (popover.get("data-original-title") or "").strip()
                        link_text = popover.get_text(" ", strip=True)
                        title = full_content or orig_title or link_text
                    else:
                        row_text = row.get_text(" ", strip=True)
                        title = re.sub(r"^Items\s*:\s*", "", row_text, flags=re.I).strip()
                    break
        if not title:
            title = bid_id

        # Extract Department Name
        dept_name = None
        col5 = card.select_one(".card-body .col-md-5")
        if col5:
            dept_parts: list[str] = []
            for row in col5.select(".row"):
                if row.find("strong") and "department" in row.get_text(" ", strip=True).lower():
                    continue
                txt = " ".join(s.strip() for s in row.stripped_strings)
                if txt:
                    dept_parts.append(txt)
            if dept_parts:
                dept_name = " - ".join(dept_parts)

        # Extract Start Date (Open Date) and End Date (Close Date)
        start_el = card.select_one("span.start_date")
        end_el = card.select_one("span.end_date")
        open_raw = start_el.get_text(" ", strip=True) if start_el else None
        close_raw = end_el.get_text(" ", strip=True) if end_el else None
        open_dt = parse_gem_datetime(open_raw, timezone=timezone)
        close_dt = parse_gem_datetime(close_raw, timezone=timezone)

        try:
            return TenderRecord(
                source="gem",
                source_tender_id=bid_id,
                canonical_url=canonical_url,
                title=title,
                department=dept_name,
                published_at=open_dt,
                deadline_at=close_dt,
                status=open_raw,
                description=card.get_text(" ", strip=True),
            )
        except Exception:
            return None
