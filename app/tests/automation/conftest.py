"""
Pytest fixtures for Playwright E2E tests.
"""
import pytest
from playwright.sync_api import sync_playwright, Browser, Page, BrowserContext


@pytest.fixture(scope="session")
def browser():
    """Launch browser once per test session."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        yield browser
        browser.close()


@pytest.fixture
def context(browser: Browser, base_url: str):
    """New browser context per test."""
    ctx = browser.new_context(base_url=base_url)
    yield ctx
    ctx.close()


@pytest.fixture
def page(context: BrowserContext):
    """New page per test."""
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture(scope="session")
def base_url():
    """Base URL for the app. Set PLAYWRIGHT_BASE_URL env var to override."""
    import os
    return os.environ.get("PLAYWRIGHT_BASE_URL", "http://127.0.0.1:8000")
