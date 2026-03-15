"""
Playwright configuration for E2E tests.
Run: playwright install  (first time)
Run Django server, then: pytest e2e/ -v
Or: python -m pytest e2e/ -v
"""
import os

# Default base URL - override with PLAYWRIGHT_BASE_URL env var
BASE_URL = os.environ.get("PLAYWRIGHT_BASE_URL", "http://127.0.0.1:8000")


def pytest_configure(config):
    """Pytest hook for Playwright pytest plugin."""
    config.addinivalue_line("markers", "playwright: mark test as a Playwright E2E test")
