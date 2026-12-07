"""期末專題：對外 REST API（app/api.py）。"""
import pytest

from app import create_app
from app.db import init_db, seed_demo_reports

KEY = {"X-API-Key": "test-key"}
NEW = {"title": "Lamp broken", "location": "Library",
       "category": "Facility", "description": "3F desk lamp"}


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "api.sqlite"),
                      "API_KEYS": {"test-key"}, "API_RATE_LIMIT": 0})
    with app.app_context():
        init_db()
        seed_demo_reports()
    yield app


def test_index_lists_endpoints(client):
    body = client.get("/api/v1").get_json()
    assert body["name"] == "CampusFix API"
    assert "list_reports" in body["endpoints"]


def test_list_reports_has_cors_and_pagination(client):
    resp = client.get("/api/v1/reports?limit=2")
    assert resp.status_code == 200
    assert resp.headers["Access-Control-Allow-Origin"] == "*"
    body = resp.get_json()
    assert body["meta"] == {"total": 6, "limit": 2, "offset": 0}
    assert len(body["data"]) == 2
    assert "next" in body["links"] and "prev" not in body["links"]
    assert resp.headers["X-Total-Count"] == "6"


def test_list_newest_first(client):
    ids = [r["id"] for r in client.get("/api/v1/reports").get_json()["data"]]
    assert ids == sorted(ids, reverse=True)


def test_filters_match_web_search_rules(client):
    data = client.get("/api/v1/reports?q=WI-FI").get_json()["data"]
    assert [r["title"] for r in data] == ["Wi-Fi drops every few minutes"]
    data = client.get("/api/v1/reports?status=Resolved&location=Building B").get_json()["data"]
    assert [r["title"] for r in data] == ["Printer out of toner"]


def test_invalid_filter_returns_400(client):
    resp = client.get("/api/v1/reports?status=Done")
    assert resp.status_code == 400
    assert resp.get_json()["error"]["code"] == "invalid_query"
    assert client.get("/api/v1/reports?limit=500").status_code == 400
    assert client.get("/api/v1/reports?limit=abc").status_code == 400


def test_detail_hides_note_unless_resolved(client):
    reports = client.get("/api/v1/reports").get_json()["data"]
    by_title = {r["title"]: r["id"] for r in reports}
    resolved = client.get(f"/api/v1/reports/{by_title['Broken chair in study room']}").get_json()
    assert resolved["data"]["resolution_note"] == "Chair replaced by the facilities team."
    open_ = client.get(f"/api/v1/reports/{by_title['Projector not turning on']}").get_json()
    assert open_["data"]["resolution_note"] is None
    assert "description" in open_["data"]


def test_detail_not_found_is_json_404(client):
    resp = client.get("/api/v1/reports/99999")
    assert resp.status_code == 404
    assert resp.get_json()["error"]["code"] == "not_found"


def test_post_requires_api_key(client):
    assert client.post("/api/v1/reports", json=NEW).status_code == 401
    assert client.post("/api/v1/reports", json=NEW,
                       headers={"X-API-Key": "wrong"}).status_code == 403


def test_post_creates_report_visible_on_website(client):
    resp = client.post("/api/v1/reports", json=NEW, headers=KEY)
    assert resp.status_code == 201
    report = resp.get_json()["data"]
    assert report["status"] == "Submitted"
    assert resp.headers["Location"].endswith(f"/api/v1/reports/{report['id']}")
    page = client.get(f"/reports/{report['id']}")
    assert page.status_code == 200 and b"Lamp broken" in page.data


def test_post_validation_uses_same_rules_as_form(client):
    resp = client.post("/api/v1/reports", headers=KEY,
                       json={"title": "  ", "location": "Mars", "category": "Facility"})
    assert resp.status_code == 422
    details = resp.get_json()["error"]["details"]
    assert details == {"title": "Title is required",
                       "location": "Please choose a location from the list",
                       "description": "Description is required"}
    assert client.post("/api/v1/reports", headers=KEY, data="nope").status_code == 400


def test_patch_status_rules(client):
    rid = client.post("/api/v1/reports", json=NEW, headers=KEY).get_json()["data"]["id"]
    url = f"/api/v1/reports/{rid}"
    assert client.patch(url, json={"status": "Resolved"}).status_code == 401
    resp = client.patch(url, json={"status": "Resolved"}, headers=KEY)
    assert resp.status_code == 422
    assert "resolution_note" in resp.get_json()["error"]["details"]
    resp = client.patch(url, json={"status": "Resolved", "resolution_note": "Fixed"}, headers=KEY)
    assert resp.status_code == 200
    assert resp.get_json()["data"]["resolution_note"] == "Fixed"
    assert client.patch(url, json={"status": "Done"}, headers=KEY).status_code == 422


def test_stats(client):
    body = client.get("/api/v1/stats").get_json()
    assert body["total"] == 6
    assert body["by_status"] == {"Submitted": 2, "In Progress": 2, "Resolved": 2}
    assert body["open"] == 4
    assert sum(body["by_location"].values()) == 6


def test_csv_export(client):
    resp = client.get("/api/v1/reports.csv?status=Resolved")
    assert resp.mimetype == "text/csv"
    lines = resp.get_data(as_text=True).lstrip("﻿").strip().splitlines()
    assert lines[0].startswith("id,title")
    assert len(lines) == 3


def test_meta_and_openapi(client):
    assert "Library" in client.get("/api/v1/meta").get_json()["locations"]
    spec = client.get("/api/v1/openapi.json").get_json()
    assert spec["openapi"].startswith("3.")
    assert "/api/v1/reports/{id}" in spec["paths"]
    assert client.get("/api/docs").status_code == 200
    assert client.get("/api/demo").status_code == 200


def test_preflight_options(client):
    resp = client.options("/api/v1/reports")
    assert resp.status_code in (200, 204)
    assert "X-API-Key" in resp.headers["Access-Control-Allow-Headers"]


def test_rate_limit_returns_429(tmp_path):
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "rl.sqlite"),
                      "API_RATE_LIMIT": 3})
    with app.app_context():
        init_db()
    c = app.test_client()
    codes = [c.get("/api/v1/meta").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    resp = c.get("/api/v1/meta")
    assert resp.headers["Retry-After"]
    # 網頁版不受 API 限流影響
    assert c.get("/reports/").status_code == 200
