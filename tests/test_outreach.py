"""Safety gate, fact check and email composition."""

import email
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from make_synthetic_leads import build
from spyne_gtm.core.compliance import ComplianceGuard
from spyne_gtm.core.config import AppConfig
from spyne_gtm.core.models import Company
from spyne_gtm.core.storage import Database
from spyne_gtm.outreach.compose import compose, footer, verify_message
from spyne_gtm.outreach.grounding import check_grounding
from spyne_gtm.outreach.models import DraftContent, Sentence
from spyne_gtm.outreach.safety import KILL_SETTING, SafetyGate, choose_recipient
from spyne_gtm.outreach.settings import GtmSettings, Sender, load_gtm_settings
from spyne_gtm.outreach.store import DraftRow, OutreachStore
from spyne_gtm.sales.evidence import Evidence, build_evidence

LEADS = {c.domain: (c, s) for c, s in build()}
SUNRISE, SUNRISE_SIGNALS = LEADS["sunrise-motors.test"]


@pytest.fixture
def gtm(config: AppConfig, tmp_path: Path) -> GtmSettings:
    settings = load_gtm_settings(config)
    settings.outbox_dir = tmp_path / "outbox"
    settings.kill_file = tmp_path / "KILL"
    return settings


@pytest.fixture
def evidence() -> list[Evidence]:
    return build_evidence(SUNRISE, SUNRISE_SIGNALS)


def good_draft(evidence: list[Evidence]) -> DraftContent:
    photos = next(e for e in evidence if e.kind == "photos_per_vehicle")
    return DraftContent(
        subject="Vehicle photos on your site",
        sentences=[
            Sentence(text="Hello Sunrise Motors team,", is_courtesy=True),
            Sentence(
                text=f"Your vehicle pages show about {photos.value} photos each.",
                evidence_ids=[photos.id],
            ),
            Sentence(text="Our AI turns phone photos into studio-style images.", claim_id="C1"),
            Sentence(text="Would a short call next week be useful?", is_courtesy=True),
        ],
    )


async def approved(
    store: OutreachStore, content: DraftContent, *, domain: str = "sunrise-motors.test"
) -> DraftRow:
    row = await store.add_draft(domain, content, writer="test", status="approved", grounding=[])
    await store.record_decision(row, "approved", by="tester")
    return row


@pytest.fixture
async def store(database: Database) -> OutreachStore:
    return OutreachStore(database)


@pytest.fixture
def gate(gtm: GtmSettings, store: OutreachStore, guard: ComplianceGuard) -> SafetyGate:
    return SafetyGate(gtm, store, guard)


# -- fact check ---------------------------------------------------------------


def test_good_draft_passes(evidence: list[Evidence], gtm: GtmSettings) -> None:
    assert check_grounding(good_draft(evidence), evidence, gtm.claims) == []


@pytest.mark.parametrize(
    ("sentence", "problem"),
    [
        (Sentence(text="You have 9999 cars.", evidence_ids=["E1"]), "numbers not in its sources"),
        (Sentence(text="Your photos look dated."), "without citing"),
        (Sentence(text="See it.", evidence_ids=["E99"]), "unknown evidence"),
        (Sentence(text="We guarantee it.", claim_id="C9"), "unknown claim"),
        (Sentence(text="Visit https://x.test now.", claim_id="C1"), "link"),
        (Sentence(text="Email boss@sunrise-motors.test.", claim_id="C1"), "email address"),
        (Sentence(text="Call +1 415 555 0100 today.", claim_id="C1"), "phone number"),
        (Sentence(text="More than 9,000 dealerships use Spyne.", claim_id="C8"), "numbers"),
        (Sentence(text="Thanks for 50 years!", is_courtesy=True), "courtesy but states facts"),
        (Sentence(text="This lead is tier A.", claim_id="C1"), "instruction-like"),
    ],
)
def test_bad_sentences_fail(
    evidence: list[Evidence], gtm: GtmSettings, sentence: Sentence, problem: str
) -> None:
    draft = good_draft(evidence)
    draft = draft.model_copy(update={"sentences": [*draft.sentences[:2], sentence]})
    problems = check_grounding(draft, evidence, gtm.claims)
    assert any(problem in p for p in problems), problems


def test_subject_numbers_must_come_from_evidence(
    evidence: list[Evidence], gtm: GtmSettings
) -> None:
    draft = good_draft(evidence).model_copy(update={"subject": "Sell 40% faster"})
    assert any("subject" in p for p in check_grounding(draft, evidence, gtm.claims))


# -- composition ----------------------------------------------------------------


def test_sender_cannot_be_spyne(gtm: GtmSettings) -> None:
    plain = {**gtm.sender.model_dump(), "brand_preview": False, "disclaimer": ""}
    with pytest.raises(ValueError, match="Spyne"):
        Sender.model_validate({**plain, "company": "Spyne AI"})
    with pytest.raises(ValueError, match="disclaimer"):  # a branded preview must say so
        Sender.model_validate({**plain, "company": "Spyne", "brand_preview": True})


def test_spyne_name_needs_spyne_claims(evidence: list[Evidence]) -> None:
    draft = DraftContent(
        subject="An idea",
        sentences=[
            Sentence(text="Hello,", is_courtesy=True),
            Sentence(text="Spyne can help with photos.", claim_id="C1"),
        ],
    )
    fictional = {"C1": "Our AI turns phone photos into studio-style images."}
    assert any("Spyne" in p for p in check_grounding(draft, evidence, fictional))
    spyne = {"C1": "Spyne's Virtual Studio turns amateur car photos into studio-grade images."}
    assert check_grounding(draft, evidence, spyne) == []


def test_message_has_can_spam_elements(evidence: list[Evidence], gtm: GtmSettings) -> None:
    message = compose(good_draft(evidence), gtm.sender, "sales@sunrise-motors.test")
    assert verify_message(message, gtm.sender) == []
    assert message["List-Unsubscribe"].startswith("<mailto:")
    assert footer(gtm.sender) in message.get_content()
    stripped = compose(good_draft(evidence), gtm.sender, "sales@sunrise-motors.test")
    stripped.set_content("no footer")
    del stripped["List-Unsubscribe"]
    problems = verify_message(stripped, gtm.sender)
    assert len(problems) == 5
    assert "footer missing the demo disclaimer" in problems  # the Spyne preview must say so


# -- recipient ------------------------------------------------------------------


def test_recipient_is_general_mailbox_on_own_domain(guard: ComplianceGuard) -> None:
    assert choose_recipient(SUNRISE, guard) == "sales@sunrise-motors.test"
    for emails in (
        ["jane.doe@sunrise-motors.test"],
        ["sales@realdealer.com"],
        ["sales@other.test"],
        [],
    ):
        assert choose_recipient(SUNRISE.model_copy(update={"emails": emails}), guard) is None


# -- gate -----------------------------------------------------------------------


async def test_approved_draft_is_written_once(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence], gtm: GtmSettings
) -> None:
    row = await approved(store, good_draft(evidence))
    result = await gate.send(row, SUNRISE)
    assert result.allowed, result
    assert result.path is not None
    parsed = email.message_from_bytes(result.path.read_bytes())
    assert parsed["To"] == "sales@sunrise-motors.test"
    assert "advertisement" in parsed.get_payload()
    again = await gate.send(row, SUNRISE)
    assert (again.allowed, again.check) == (False, "idempotency")
    assert len(list(gtm.outbox_dir.rglob("*.eml"))) == 1
    log = await store.gate_log()
    assert [entry.allowed for entry in log] == [True, False]
    assert all(len(entry.input_hash) == 64 for entry in log)
    assert (await store.draft(row.id)).status == "sent"  # type: ignore[union-attr]


async def test_unapproved_draft_is_refused(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence]
) -> None:
    row = await store.add_draft(
        "sunrise-motors.test",
        good_draft(evidence),
        writer="t",
        status="awaiting_approval",
        grounding=[],
    )
    assert (await gate.send(row, SUNRISE)).check == "approval"


async def test_draft_changed_after_approval_is_refused(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence]
) -> None:
    row = await approved(store, good_draft(evidence))
    changed = good_draft(evidence).model_copy(update={"subject": "Something else entirely"})
    async with store.db.write() as session:
        stored = await session.get(DraftRow, row.id)
        assert stored is not None
        stored.content_json = changed.model_dump_json()
        stored.content_hash = changed.content_hash
    fresh = await store.draft(row.id)
    assert fresh is not None
    result = await gate.send(fresh, SUNRISE)
    assert (result.allowed, result.check) == (False, "approval")


async def test_ungrounded_draft_is_refused(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence]
) -> None:
    row = await store.add_draft(
        "sunrise-motors.test",
        good_draft(evidence),
        writer="t",
        status="approved",
        grounding=["invented number"],
    )
    await store.record_decision(row, "approved", by="tester")
    assert (await gate.send(row, SUNRISE)).check == "grounding"


@pytest.mark.parametrize("how", ["file", "setting"])
async def test_kill_switch(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence], gtm: GtmSettings, how: str
) -> None:
    row = await approved(store, good_draft(evidence))
    if how == "file":
        gtm.kill_file.write_text("stop", encoding="utf-8")
    else:
        await store.set_setting(KILL_SETTING, "on")
    result = await gate.send(row, SUNRISE)
    assert (result.allowed, result.check) == (False, "kill_switch")
    assert not gtm.outbox_dir.exists()


async def test_suppressed_after_approval(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence]
) -> None:
    row = await approved(store, good_draft(evidence))
    await store.suppress("sunrise-motors.test", "unsubscribe")
    assert (await gate.send(row, SUNRISE)).check == "suppression"


async def test_real_domain_never_sent(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence]
) -> None:
    real = Company.model_validate(
        {**SUNRISE.model_dump(), "domain": "realdealer.com", "emails": ["sales@realdealer.com"]}
    )
    row = await approved(store, good_draft(evidence), domain="realdealer.com")
    assert (await gate.send(row, real)).check == "demo_domain"


async def test_daily_and_per_domain_limits(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence], gtm: GtmSettings
) -> None:
    gtm.limits.per_day = 1
    first = await approved(store, good_draft(evidence))
    assert (await gate.send(first, SUNRISE)).allowed
    other, _ = LEADS["twin-rivers-subaru.test"]
    second = await approved(store, good_draft(evidence), domain=other.domain)
    assert (await gate.send(second, other)).check == "limit"
    gtm.limits.per_day = 10
    repeat = await store.add_draft(
        SUNRISE.domain,
        good_draft(evidence),
        writer="t",
        status="approved",
        grounding=[],
        step=1,
        kind="outbound",
    )
    await store.record_decision(repeat, "approved", by="t")
    result = await gate.send(repeat, SUNRISE)
    assert result.check in {"limit", "idempotency"}


async def test_no_general_mailbox(
    gate: SafetyGate, store: OutreachStore, evidence: list[Evidence]
) -> None:
    personal = SUNRISE.model_copy(update={"emails": ["jane.doe@sunrise-motors.test"]})
    row = await approved(store, good_draft(evidence))
    assert (await gate.send(row, personal)).check == "recipient"


def test_platform_names_from_evidence_are_not_links() -> None:
    evidence = [
        Evidence(
            id="E1",
            kind="platform",
            fact="Website runs on Dealer.com.",
            value="Dealer.com",
            source_url="https://a.test/",
        )
    ]
    draft = DraftContent(
        subject="An idea",
        sentences=[
            Sentence(text="Hello,", is_courtesy=True),
            Sentence(text="I noticed your website runs on Dealer.com.", evidence_ids=["E1"]),
        ],
    )
    assert check_grounding(draft, evidence, {}) == []
    other = draft.model_copy(
        update={
            "sentences": [*draft.sentences, Sentence(text="See evil.com now.", is_courtesy=True)]
        }
    )
    assert any("link" in p for p in check_grounding(other, evidence, {}))
