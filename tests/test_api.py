"""The platform API: read endpoints, approvals through the safety gate, controls and audits."""

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from spyne_gtm.agents.campaign import run_campaign
from spyne_gtm.agents.runtime import agent_runtime
from spyne_gtm.api.app import create_app
from spyne_gtm.core.config import load_config

PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("GTM_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    monkeypatch.setenv("GTM_OUTBOX_DIR", str(tmp_path / "outbox"))
    monkeypatch.setenv("GTM_KILL_FILE", str(tmp_path / "KILL"))
    config = load_config(config_dir)

    async def seed() -> None:
        async with agent_runtime(config, model_mode="fake", local_crm=True) as rt:
            await rt.gtm.leads.load(PROJECT / "data_synthetic" / "leads.jsonl")
            await rt.gtm.leads.score_all(rt.gtm.rules)
            await run_campaign(rt, tiers=("A",), limit=2)

    asyncio.run(seed())
    return TestClient(create_app(config_dir))


def test_read_endpoints(client: TestClient) -> None:
    for path in (
        "/api/health",
        "/api/summary",
        "/api/leads",
        "/api/drafts",
        "/api/replies",
        "/api/alerts",
        "/api/graph",
        "/api/controls",
    ):
        assert client.get(path).status_code == 200, path
    leads = client.get("/api/leads").json()
    assert len(leads) == 25
    top = max(leads, key=lambda row: row["score"] or 0)
    detail = client.get(f"/api/leads/{top['domain']}").json()
    assert detail["scoring"]["reasons"]
    assert detail["evidence"][0]["id"] == "E1"
    assert client.get("/api/leads/nobody.test").status_code == 404


def test_approval_goes_through_the_gate(client: TestClient) -> None:
    waiting = client.get("/api/drafts?status=awaiting_approval").json()
    assert len(waiting) == 2
    draft = client.get(f"/api/drafts/{waiting[0]['id']}").json()
    assert any(s["sources"] for s in draft["sentences"])
    result = client.post(f"/api/drafts/{waiting[0]['id']}/decision", json={"decision": "approved"})
    assert result.json()["status"] == "sent"
    again = client.post(f"/api/drafts/{waiting[0]['id']}/decision", json={"decision": "approved"})
    assert again.status_code == 404  # no longer waiting
    assert client.post("/api/kill", json={"on": True}).json() == {"kill_switch": True}
    blocked = client.post(f"/api/drafts/{waiting[1]['id']}/decision", json={"decision": "approved"})
    assert blocked.json()["status"] == "refused:kill_switch"
    assert client.get("/api/controls").json()["kill_switch"] == "kill switch is on"


def test_bad_edit_is_rejected_by_the_fact_check(client: TestClient) -> None:
    draft_id = client.get("/api/drafts?status=awaiting_approval").json()[0]["id"]
    edit = {
        "subject": "Sell 90% faster",
        "sentences": [
            {"text": "Hello,", "is_courtesy": True},
            {"text": "You will sell 90% faster.", "claim_id": "C1"},
        ],
    }
    result = client.post(
        f"/api/drafts/{draft_id}/decision", json={"decision": "edited", "content": edit}
    )
    assert result.json()["status"] == "rejected"


def test_audit_refusals_and_cors(client: TestClient) -> None:
    assert client.post("/api/audit", json={"url": "not a website"}).status_code == 400
    no_contact = client.post("/api/audit", json={"url": "longmotors.com"})
    assert no_contact.status_code == 400
    assert "contact" in no_contact.json()["detail"]
    assert client.get("/api/jobs/unknown").status_code == 404
    allowed = client.options(
        "/api/leads",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    other = client.options(
        "/api/leads",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert other.headers.get("access-control-allow-origin") is None


def test_one_address_serves_frontend_and_api(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GTM_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    dist = config_dir.parent / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (config_dir.parent / ".env").write_text("SECRET=1\n", encoding="utf-8")
    client = TestClient(create_app(config_dir))
    assert "id=root" in client.get("/").text
    assert "id=root" in client.get("/app/leads").text  # deep links get the app
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/api/nothing-here").status_code == 404
    escaped = client.get("/..%2F..%2F.env")
    assert "SECRET" not in escaped.text


def test_analytics(client: TestClient) -> None:
    data = client.get("/api/analytics").json()
    funnel = {row["stage"]: row["count"] for row in data["funnel"]}
    assert funnel["Scored"] == 22  # 25 leads minus 3 disqualified
    assert funnel["Drafted"] == 2
    assert funnel["Sent"] == 0
    assert sum(b["count"] for b in data["score_bins"]) == 25
    assert {t["tier"] for t in data["tiers"]} == {"A", "B", "C", "D"}
    assert data["kpis"]["positive_reply_rate"] is None  # nothing sent yet
    assert data["models"]
    assert all(m["model"].startswith("fake/") for m in data["models"])


def test_password_protects_the_api(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GTM_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    monkeypatch.setenv("GTM_APP_PASSWORD", "correct horse")
    client = TestClient(create_app(config_dir))
    assert client.get("/api/session").json() == {"required": True, "signed_in": False}
    assert client.get("/api/leads").status_code == 401
    assert client.post("/api/drafts/1/decision", json={"decision": "approved"}).status_code == 401
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    ok = client.post("/api/login", json={"password": "correct horse"})
    assert ok.status_code == 200
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert client.get("/api/leads").status_code == 200
    client.post("/api/logout")
    client.cookies.clear()
    assert client.get("/api/leads").status_code == 401


def test_login_attempts_are_limited() -> None:
    from spyne_gtm.api.auth import MAX_FAILURES, Auth

    auth = Auth("secret", "fixed")
    for _ in range(MAX_FAILURES):
        assert not auth.check_password("1.2.3.4", "nope", now=1000.0)
    with pytest.raises(HTTPException):
        auth.check_password("1.2.3.4", "secret", now=1001.0)
    assert auth.check_password("1.2.3.4", "secret", now=1000.0 + 601)  # window passed
    token = auth.token(now=1000.0)
    assert auth.valid(token, now=1000.0)
    assert not auth.valid(token, now=1000.0 + 13 * 3600)  # expired
    assert not auth.valid(token.replace(".", ".0"), now=1000.0)  # tampered
    assert not Auth("other", "fixed").valid(token, now=1000.0)  # other password


def test_serve_refuses_public_host_without_password(config_dir: Path) -> None:
    from typer.testing import CliRunner

    from spyne_gtm.cli import app

    result = CliRunner().invoke(
        app,
        ["--config-dir", str(config_dir), "serve", "--host", "0.0.0.0"],  # noqa: S104
    )
    assert result.exit_code == 2
    assert "GTM_APP_PASSWORD" in result.output


def test_live_audit_can_be_switched_off(
    config_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GTM_DATABASE_URL", f"sqlite+aiosqlite:///{(tmp_path / 'g.db').as_posix()}")
    monkeypatch.setenv("GTM_LIVE_AUDIT", "off")
    client = TestClient(create_app(config_dir))
    response = client.post("/api/audit", json={"url": "example.com"})
    assert response.status_code == 503
    assert "switched off" in response.json()["detail"]


def test_lead_detail_shows_contacts_photos_and_sending(client: TestClient) -> None:
    leads = client.get("/api/leads").json()
    assert {"has_email", "has_phone", "has_linkedin"} <= set(leads[0])
    domain = next(row["domain"] for row in leads if row["has_email"])
    detail = client.get(f"/api/leads/{domain}").json()
    assert detail["website"] == f"https://{domain}/"
    assert detail["sending"]["allowed"] is True  # invented .test dealers may pass the gate
    assert detail["sending"]["to"] in detail["emails"]
    assert "sample_vdp_urls" in detail["photo_audit"]


def test_personalised_email_for_one_chosen_dealer(client: TestClient) -> None:
    scored = [row for row in client.get("/api/leads").json() if row["stage"] == "scored"]
    # A tier-B dealer: the autopilot's default tiers would not pick it, a chosen draft does.
    target = next(r["domain"] for r in scored if r["tier"] == "B" and not r["group"])
    runs = client.post(
        "/api/campaign", json={"domains": [target], "limit": 1, "model": "fake"}
    ).json()
    assert [(r["domain"], r["status"]) for r in runs] == [(target, "awaiting_approval")]
    again = client.post("/api/campaign", json={"domains": [target], "model": "fake"}).json()
    assert again[0]["status"] == "skipped"  # no longer waiting to be contacted


def test_automation_settings_and_run(client: TestClient) -> None:
    import time

    with client:
        state = client.get("/api/automation").json()
        assert state["settings"]["enabled"] is False
        assert state["last_run"] is None
        saved = {"enabled": True, "tiers": ["A", "B"], "daily_limit": 2, "followups": True}
        assert client.post("/api/automation", json=saved).status_code == 200
        assert client.get("/api/automation").json()["settings"] == saved
        bad = {"enabled": True, "tiers": [], "daily_limit": 99, "followups": True}
        assert client.post("/api/automation", json=bad).status_code == 422
        job = client.post("/api/automation/run").json()["job"]
        for _ in range(120):
            state = client.get(f"/api/jobs/{job}").json()
            if state["status"] != "running":
                break
            time.sleep(0.5)
        assert state["status"] == "done", state
        last = client.get("/api/automation").json()["last_run"]
        assert last["trigger"] == "manual"
        assert last["research"] == "off on this server" or last["research"] == "on"


def test_automation_is_due_once_a_day() -> None:
    from spyne_gtm.agents.automation import AutomationSettings, is_due

    on = AutomationSettings(enabled=True)
    assert is_due(on, None, now=1000.0)
    assert not is_due(on, {"at": 1000.0}, now=1000.0 + 3600)
    assert is_due(on, {"at": 1000.0}, now=1000.0 + 24 * 3600)
    assert not is_due(AutomationSettings(enabled=False), None, now=1000.0)


def test_public_dealer_file_is_valid_and_has_company_mailboxes_only() -> None:
    from spyne_gtm.core.compliance import ComplianceGuard
    from spyne_gtm.sales.store import read_lead_file

    path = PROJECT / "data_public" / "dealers.jsonl"
    config = load_config(PROJECT / "config")
    guard = ComplianceGuard(config.settings.compliance, config.sources)
    rows = list(read_lead_file(path))
    assert len(rows) > 50
    for company, _signals in rows:
        assert not company.domain.endswith(".test")
        assert all(guard.is_generic_email(e) for e in company.emails), company.domain


def _prepared(root: Path, domain: str) -> None:
    folder = root / "data_public"
    folder.mkdir(exist_ok=True)
    row = {
        "domain": domain,
        "subject": "An idea for your photos",
        "body": "Hello,\n\nSpyne creates 360-degree spin views of cars with AI.",
        "sentences": [
            {"text": "Hello,", "sources": []},
            {
                "text": "Spyne creates 360-degree spin views of cars with AI.",
                "sources": [{"id": "C2", "fact": "Spyne creates 360-degree spin views."}],
            },
            {"text": "Best, Archana", "sources": []},
        ],
        "writer": "template",
        "status": "awaiting_approval",
        "fact_check": [],
        "critic": None,
        "strategy": "Gap: no 360 or video",
        "framework": "PAS",
        "why": "No 360 view.",
        "written_at": 1,
    }
    (folder / "emails.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


def test_prepared_emails_and_test_copies(
    client: TestClient, config_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from email.message import EmailMessage

    from spyne_gtm.outreach.transport import SmtpTestDelivery

    domain = "sunrise-motors.test"
    _prepared(config_dir.parent, domain)
    emails = client.get("/api/emails").json()
    assert [m["domain"] for m in emails] == [domain]
    assert client.get(f"/api/leads/{domain}").json()["prepared_email"]["subject"]
    # Without test delivery set up, nothing can be sent.
    assert client.post(f"/api/leads/{domain}/test-send").status_code == 409

    sent: list[EmailMessage] = []
    monkeypatch.setattr(SmtpTestDelivery, "_smtp_send", lambda self, m: sent.append(m))
    monkeypatch.setenv("GTM_DELIVERY_MODE", "smtp_test")
    monkeypatch.setenv("GTM_SMTP_USER", "me@example.com")
    monkeypatch.setenv("GTM_SMTP_PASSWORD", "app password")
    monkeypatch.setenv("GTM_TEST_INBOX", "one@example.com,two@example.com")
    result = client.post(f"/api/leads/{domain}/test-send").json()
    assert result["delivered"], result
    assert result["inboxes"] == 2
    (message,) = sent
    assert message["To"] == "one@example.com, two@example.com"  # only the test inboxes
    assert message["X-GTM-Intended-Recipient"] == "sales@sunrise-motors.test"
    assert "not sent by Spyne" in message.get_content()  # the preview says so
    again = client.post(f"/api/leads/{domain}/test-send")
    assert again.status_code == 429  # not twice in a row
    assert client.post("/api/leads/nobody.test/test-send").status_code in {404, 409}
