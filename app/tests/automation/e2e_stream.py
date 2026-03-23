"""
Playwright E2E tests for Stream, Explore, and login (not run by `manage.py test`).

Django only auto-discovers files named test_*.py; this file is e2e_*.py on purpose.

Run manually:
  1. python manage.py runserver
  2. pytest app/tests/automation/ -v

Requires: pip install pytest pytest-playwright && playwright install chromium
"""
import pytest
from playwright.sync_api import Page


@pytest.mark.playwright
def test_stream_page_loads(page: Page, base_url: str):
    """Stream page loads: either shows stream (when logged in) or redirects to login."""
    page.goto(f"{base_url}/")
    page.wait_for_load_state("networkidle")
    assert page.locator("body").count() > 0
    # Either stream layout (sidebar/main-content) or login page (redirect when not authenticated)
    has_stream = page.locator(".sidebar, .main-content").count() > 0
    has_login_page = "/login" in page.url or page.locator('input[name="username"], input[name="password"]').count() > 0
    assert has_stream or has_login_page


@pytest.mark.playwright
def test_explore_page_loads(page: Page, base_url: str):
    """Explore page loads."""
    page.goto(f"{base_url}/public/")
    page.wait_for_load_state("networkidle")
    assert page.locator("body").count() > 0


@pytest.mark.playwright
def test_login_page_loads(page: Page, base_url: str):
    """Login page loads and has form."""
    page.goto(f"{base_url}/login/")
    page.wait_for_load_state("networkidle")
    assert page.locator('input[name="username"], input[type="text"]').count() > 0
    assert page.locator('input[name="password"], input[type="password"]').count() > 0
