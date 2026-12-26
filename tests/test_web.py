"""The dashboard, driven the way a browser would."""

from __future__ import annotations

import csv
import io
import json
import re

import pytest
from fastapi.testclient import TestClient

from invisibilia import settings
from invisibilia.config import Config
from invisibilia.web.app import create_app

PASSWORD = "correct horse battery"

PROFILE_FORM = {
    "who": "self",
    "label": "Me",
    "full_name": "Alex Example",
    "emails": "alex@example.org\nold@example.org",
    "country": "DE",
    "line1": "Musterstr. 1",
    "city": "Berlin",
    "postal_code": "10115",
    "disclose_address": "1",
}


class Browser:
    def __init__(self, client: TestClient):
        self.client = client
        self.csrf = ""

    def get(self, url: str, **kwargs):
        response = self.client.get(url, **kwargs)
        found = re.search(r'name="csrf" value="([^"]+)"', response.text)
        if found:
            self.csrf = found.group(1)
        return response

    def post(self, url: str, data: dict | None = None, **kwargs):
        return self.client.post(url, data={"csrf": self.csrf, **(data or {})}, **kwargs)


@pytest.fixture
def browser(tmp_path):
    config = Config(data_dir=tmp_path, scheduler_enabled=False)
    with TestClient(create_app(config), follow_redirects=True) as client:
        yield Browser(client)


@pytest.fixture
def signed_in(browser):
    browser.get("/setup")
    assert browser.post("/setup", {"password": PASSWORD, "confirm": PASSWORD}).status_code == 200
    return browser


def test_first_run_requires_setup_then_login(browser):
    response = browser.get("/")
    assert response.url.path == "/setup"
    assert browser.post("/setup", {"password": "short", "confirm": "short"}).status_code == 400
    response = browser.post("/setup", {"password": PASSWORD, "confirm": PASSWORD})
    assert response.url.path == "/" and "Take your data back" in response.text

    browser.post("/logout")
    assert browser.get("/requests").url.path == "/login"
    assert browser.get("/requests/export.csv").url.path == "/login"
    assert browser.post("/login", {"password": "wrong password"}).status_code == 401
    response = browser.post("/login", {"password": PASSWORD, "next": "/brokers"})
    assert response.url.path == "/brokers"
    # Setup cannot be run a second time to take over the instance.
    assert browser.get("/setup").url.path == "/"


def test_login_locks_after_repeated_failures(signed_in):
    signed_in.post("/logout")
    signed_in.get("/login")
    for _ in range(5):
        assert signed_in.post("/login", {"password": "nope nope nope"}).status_code == 401
    assert signed_in.post("/login", {"password": PASSWORD}).status_code == 429


def test_posts_without_csrf_token_are_rejected(signed_in):
    response = signed_in.client.post("/profiles/new", data=PROFILE_FORM)
    assert response.status_code == 403


def test_pages_send_strict_security_headers(signed_in):
    response = signed_in.get("/")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"


def test_bundled_registry_is_loaded(signed_in):
    response = signed_in.get("/brokers?q=acxiom")
    assert "Acxiom LLC" in response.text
    assert "California Data Broker Registry" in response.text


def test_profile_validation(signed_in):
    signed_in.get("/profiles/new")
    bad = {**PROFILE_FORM, "full_name": "", "emails": "not-an-email", "country": "US"}
    response = signed_in.post("/profiles/new", bad)
    assert response.status_code == 400
    assert "Enter the full name" in response.text
    assert "does not look like an email address" in response.text
    assert "Choose the US state" in response.text

    other = {**PROFILE_FORM, "who": "other"}
    response = signed_in.post("/profiles/new", other)
    assert response.status_code == 400 and "authorised you" in response.text


def test_whole_journey_without_a_mailbox(signed_in):
    b = signed_in
    b.get("/profiles/new")
    response = b.post("/profiles/new", PROFILE_FORM)
    assert response.url.path == "/campaign"
    assert "GDPR" in response.text and "Article 17" in response.text

    response = b.post("/campaign", {"scope": "all", "limit": "3"})
    assert response.url.path == "/outbox" and "3 requests are written" in response.text
    assert "No mailbox connected" in response.text

    response = b.post("/outbox/approve", {"all": "1"})
    assert "Approved 3 emails" in response.text and "mailto:" in response.text

    # Open the first request and send it by hand.
    listing = b.get("/requests")
    request_path = re.search(r'href="(/requests/\d+)"', listing.text).group(1)
    page = b.get(request_path)
    assert "Musterstr. 1" in page.text and "old@example.org" in page.text
    mark = re.search(r'action="(/messages/\d+/mark-sent)"', page.text).group(1)
    response = b.post(mark, {"next": request_path})
    assert "Sent, awaiting reply" in response.text and "Reply due" in response.text

    # The broker answers by some other channel; paste it in.
    response = b.post(request_path + "/reply", {"body": "We have deleted your personal data."})
    assert "Removal confirmed" in response.text and "Confirms deletion" in response.text

    overview = b.get("/")
    assert "1 deleted" in overview.text

    # Editing the profile rewrites letters that have not gone out yet.
    edit = b.get("/profiles/1")
    assert 'value="Alex Example"' in edit.text
    response = b.post("/profiles/1", {**PROFILE_FORM, "full_name": "Alex Q. Example"})
    assert "2 unsent emails were rewritten" in response.text

    export = json.loads(b.get("/settings/export").text)
    statuses = sorted(r["status"] for r in export["profiles"][0]["requests"])
    assert statuses == ["completed", "queued", "queued"]
    unsent = [r for r in export["profiles"][0]["requests"] if r["status"] == "queued"]
    assert "Alex Q. Example" in unsent[0]["messages"][0]["body"]


def test_requests_export_as_csv(signed_in):
    b = signed_in
    b.get("/profiles/new")
    b.post("/profiles/new", PROFILE_FORM)
    names = ('Shady "Lists", Inc.', "=HYPERLINK(1)", "Zürich Data")
    for number, name in enumerate(names):
        b.get("/brokers/new")
        b.post("/brokers/new", {"name": name, "email": f"privacy{number}@shady.example"})
    b.get("/campaign")
    b.post("/campaign", {"scope": "all"})

    def export(query=""):
        response = b.get(f"/requests/export.csv{query}")
        assert response.headers["content-type"] == "text/csv; charset=utf-8"
        assert re.search(
            r'^attachment; filename="invisibilia-requests-\d{8}\.csv"$',
            response.headers["content-disposition"],
        )
        return response, list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))

    response, rows = export()
    total = len(json.loads(b.get("/settings/export").text)["profiles"][0]["requests"])
    assert len(rows) == total > 50  # more than one page of the list
    assert list(rows[0]) == [
        "Broker",
        "Recipient",
        "Law",
        "Reference",
        "Round",
        "Status",
        "Sent",
        "Due",
        "Completed",
        "Reminders sent",
        "Last activity",
    ]
    brokers = [row["Broker"] for row in rows]
    assert 'Shady "Lists", Inc.' in brokers and "Zürich Data" in brokers
    assert "'=HYPERLINK(1)" in brokers and "=HYPERLINK(1)" not in brokers
    assert "Alex Example" not in response.text and "alex@example.org" not in response.text

    # The link on the page keeps the filter and the search.
    page = b.get("/requests?show=unsent&q=shady")
    link = "/requests/export.csv?show=unsent&amp;q=shady"
    assert link in page.text
    assert [row["Broker"] for row in export("?show=unsent&q=shady")[1]] == ['Shady "Lists", Inc.']
    assert export("?show=resolved")[1] == []


def test_personal_data_is_encrypted_on_disk(signed_in, tmp_path):
    signed_in.get("/profiles/new")
    signed_in.post("/profiles/new", PROFILE_FORM)
    signed_in.post("/campaign", {"scope": "all", "limit": "2"})
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("invisibilia.db*"))
    assert b"Alex Example" not in raw and b"alex@example.org" not in raw
    assert b"Musterstr" not in raw
    assert (tmp_path / "secret.key").stat().st_mode & 0o777 == 0o600


def test_custom_broker_and_single_request(signed_in):
    b = signed_in
    b.get("/profiles/new")
    b.post("/profiles/new", PROFILE_FORM)
    b.get("/brokers/new")
    assert b.post("/brokers/new", {"name": "Shady Lists", "email": "nope"}).status_code == 400
    response = b.post(
        "/brokers/new",
        {"name": "Shady Lists", "email": "privacy@shady.example", "website": "shady.example"},
    )
    assert "Added Shady Lists" in response.text and "https://shady.example" in response.text
    response = b.post(response.url.path + "/request")
    assert "/requests/" in response.url.path and "privacy@shady.example" in response.text


def test_checklist_matches_residence(signed_in):
    b = signed_in
    b.get("/profiles/new")
    b.post("/profiles/new", PROFILE_FORM)  # Germany
    page = b.get("/checklist")
    assert "data protection authority" in page.text
    assert "DROP" not in page.text and "Do Not Call" not in page.text
    response = b.post("/checklist/gpc", {"status": "done"})
    assert "Reopen" in response.text


def test_erase_everything(signed_in):
    b = signed_in
    b.get("/profiles/new")
    b.post("/profiles/new", PROFILE_FORM)
    b.get("/settings")
    assert "Type “delete everything”" in b.post("/settings/erase", {"confirm": "no"}).text
    response = b.post("/settings/erase", {"confirm": "delete everything"})
    assert "Take your data back" in response.text


def test_deleting_a_profile_removes_its_requests(signed_in):
    b = signed_in
    b.get("/profiles/new")
    b.post("/profiles/new", PROFILE_FORM)
    b.post("/campaign", {"scope": "all", "limit": "2"})
    b.get("/profiles/1")
    assert "Type the profile" in b.post("/profiles/1/delete", {"confirm": "wrong"}).text
    b.post("/profiles/1/delete", {"confirm": "Me"})
    assert json.loads(b.get("/settings/export").text)["profiles"] == []


def test_unknown_pages_get_the_styled_error_page(signed_in):
    response = signed_in.get("/nope")
    assert response.status_code == 404
    assert "There is no page at this address" in response.text and "Invisibilia" in response.text
    assert signed_in.get("/requests/99999").status_code == 404


def test_digest_settings_are_saved_and_checked(signed_in):
    signed_in.get("/settings")
    form = {
        "approval": "review",
        "daily_limit": "40",
        "min_interval_seconds": "60",
        "max_follow_ups": "2",
        "follow_up_grace_days": "14",
        "recurrence_days": "90",
        "digest": "weekly",
        "dashboard_url": " https://invisibilia.home.example ",
    }
    page = signed_in.post("/settings/policy", form)
    assert "Sending rules saved" in page.text
    assert '<option value="weekly" selected>' in page.text
    assert 'value="https://invisibilia.home.example"' in page.text

    page = signed_in.post(
        "/settings/policy", {**form, "digest": "hourly", "dashboard_url": "javascript:alert(1)"}
    )
    assert '<option value="off" selected>' in page.text
    assert "javascript:" not in page.text


@pytest.mark.parametrize(
    ("url", "form"),
    [
        ("/settings/mail", {"from_email": "alex@example.org"}),
        ("/settings/policy", {"digest": "off"}),
    ],
)
def test_a_refused_digest_is_shown_until_it_is_dealt_with(signed_in, url, form):
    with signed_in.client.app.state.session_factory() as db:
        settings.update(
            db,
            "runtime",
            digest_refused_at="2026-03-01T09:00:00",
            digest_error="550 no such user",
        )
        db.commit()
    assert "The digest was refused for your own address: 550 no such user" in (
        signed_in.get("/settings").text
    )
    signed_in.post("/settings/policy", {"digest": "daily"})
    assert "The digest was refused" in signed_in.get("/settings").text
    signed_in.post(url, form)
    assert "The digest was refused" not in signed_in.get("/settings").text
    with signed_in.client.app.state.session_factory() as db:
        assert settings.get(db, "runtime")["digest_refused_at"] == ""
