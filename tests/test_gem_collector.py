from maxeye_agent.collectors.gem import GeMCollector, parse_gem_datetime
from maxeye_agent.config import Settings


SAMPLE_HTML = """
<div class="row row-flex">
  <div class="col-md-6 totalRecord"><span class="pos-bottom">Showing 1 - 10 records of 46 records</span></div>
</div>
<div class="card">
  <div class="block_header">
    <p class="bid_no pull-left">
      <span class="bid_title">BID NO:&nbsp;</span>
      <a class="bid_no_hover" href="/showbidDocument/10255200" target="_blank">GEM/2026/B/8351152</a>
    </p>
  </div>
  <div class="card-body">
    <div class="row">
      <div class="col-md-4">
        <div class="row"><strong>Items:</strong>&nbsp;
          <a data-toggle="popover" data-content="Multi-Constellation GNSS Simulator with RF Signal Generator" data-original-title="GNSS">Multi-Constellation GNSS...</a>
        </div>
        <div class="row"><strong>Quantity:</strong>&nbsp;2</div>
      </div>
      <div class="col-md-5">
        <div class="row"><strong>Department Name And Address:</strong>&nbsp;</div>
        <div class="row">Ministry of Defence<br>Department of Defence Research and Development</div>
      </div>
      <div class="col-md-3">
        <div class="row"><strong>Start Date:</strong>&nbsp;<span class="start_date">04-12-2026 12:32 PM (IST)</span></div>
        <div class="row"><strong>End Date:</strong>&nbsp;<span class="end_date">23-12-2026 3:00 PM (IST)</span></div>
      </div>
    </div>
  </div>
</div>
"""


def test_disabled_collector_returns_no_records():
    collector = GeMCollector(Settings(gem_enabled=False))
    assert collector.collect(["GNSS simulator"]) == []
    assert collector.last_status == "disabled"


def test_non_https_url_override_falls_back_to_public_listing():
    collector = GeMCollector(Settings(gem_enabled=True, gem_search_url="http://bidplus.gem.gov.in/all-bids"))
    assert collector.settings.effective_gem_search_url == "https://bidplus-global.gem.gov.in/"


def test_public_ge_mirror_can_be_selected():
    collector = GeMCollector(Settings(gem_enabled=True, gem_search_url="https://bidplus-global.gem.gov.in/"))
    assert collector.settings.effective_gem_search_url == "https://bidplus-global.gem.gov.in/"


def test_parse_listing_html_extracts_all_five_required_fields():
    records = GeMCollector.parse_listing_html(SAMPLE_HTML, base_url="https://bidplus.gem.gov.in/all-bids")
    assert len(records) == 1
    rec = records[0]
    assert rec.source_tender_id == "GEM/2026/B/8351152"
    assert rec.title == "Multi-Constellation GNSS Simulator with RF Signal Generator"
    assert rec.department == "Ministry of Defence Department of Defence Research and Development"
    assert rec.published_at is not None
    assert rec.published_at.day == 4 and rec.published_at.month == 12 and rec.published_at.year == 2026
    assert rec.deadline_at is not None
    assert rec.deadline_at.day == 23 and rec.deadline_at.month == 12 and rec.deadline_at.year == 2026


def test_parse_gem_datetime_handles_missing_and_invalid():
    assert parse_gem_datetime(None) is None
    assert parse_gem_datetime("not-a-date") is None


def test_block_detection_triggers_on_captcha_page():
    assert GeMCollector._is_blocked("<html><body>Please verify you are human (CAPTCHA)</body></html>") is True
    assert GeMCollector._is_blocked(SAMPLE_HTML) is False
