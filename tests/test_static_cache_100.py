"""Static file cache tests (Issue #100).

Files under /static must not be served with a stale copy left in the
browser cache: every response carries ``Cache-Control: no-cache`` so
the browser revalidates on each load, and revalidation must work --
sending the current etag back as If-None-Match returns 304.

Static files do not touch the database, so these tests build their
own TestClient instead of using the DB-backed ``client`` fixture:
they must fail on the missing header, never be skipped just because
no test database is reachable.
"""
import pytest
from fastapi.testclient import TestClient

from app import main

STATIC_PATHS = ["/static/app.css", "/static/chart.umd.min.js"]


@pytest.fixture()
def static_client():
    return TestClient(main.app)


@pytest.mark.parametrize("path", STATIC_PATHS)
def test_static_files_send_cache_control_no_cache(static_client, path):
    r = static_client.get(path)
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-cache"


@pytest.mark.parametrize("path", STATIC_PATHS)
def test_static_files_revalidation_returns_304(static_client, path):
    first = static_client.get(path)
    assert first.status_code == 200
    etag = first.headers.get("etag")
    assert etag, f"{path} must send an etag for revalidation"
    second = static_client.get(path, headers={"If-None-Match": etag})
    assert second.status_code == 304
