from __future__ import annotations

import pytest

from invisibilia import classifier as c

CASES = [
    ("Your personal information has been deleted from our systems.", c.COMPLETED),
    ("We have processed your opt-out request and suppressed your record.", c.COMPLETED),
    ("Your request has been completed. No further action is required.", c.COMPLETED),
    ("We were unable to locate any records matching the information you provided.", c.NO_DATA),
    ("We do not have any personal information about you in our database.", c.NO_DATA),
    (
        "Please verify your identity by replying with a copy of a utility bill.",
        c.NEEDS_VERIFICATION,
    ),
    (
        "In order to process your request we need additional information: your ZIP code.",
        c.NEEDS_VERIFICATION,
    ),
    ("Click the link below to confirm your request within 48 hours.", c.NEEDS_VERIFICATION),
    (
        "We cannot process requests by email. Please submit your request through our privacy portal.",
        c.USE_WEB_FORM,
    ),
    ("To opt out, please complete the web form at our site.", c.USE_WEB_FORM),
    (
        "We are unable to honor your request because the CCPA does not apply to our business.",
        c.REJECTED,
    ),
    ("Your request has been denied.", c.REJECTED),
    (
        "Thank you for contacting us. We have received your request and will respond within 45 days.",
        c.ACKNOWLEDGED,
    ),
    ("Your ticket number: 48213. Our team is currently reviewing it.", c.ACKNOWLEDGED),
    ("Hi, could you tell me a bit more about what prompted this?", c.OTHER),
    (
        "To confirm your identity, please enter the 6-digit verification code on our portal.",
        c.NEEDS_VERIFICATION,
    ),
    (
        "To verify your email address, please click here within 24 hours.",
        c.NEEDS_VERIFICATION,
    ),
    (
        "Please submit your privacy request via our Do Not Sell My Personal Information page.",
        c.USE_WEB_FORM,
    ),
    (
        "We only accept data subject requests through our online portal.",
        c.USE_WEB_FORM,
    ),
    ("Your profile has been added to our suppression list.", c.COMPLETED),
    (
        "Your request to delete your personal information is now closed and fulfilled.",
        c.COMPLETED,
    ),
    (
        "After searching our systems, we found no personal data associated with your email address.",
        c.NO_DATA,
    ),
    ("Your email address was not found in our database.", c.NO_DATA),
    (
        "Because you are not a resident of California, we cannot honor this request.",
        c.REJECTED,
    ),
    (
        "Your privacy request (#DSR-10492) has been logged and assigned to our privacy team.",
        c.ACKNOWLEDGED,
    ),
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_classify(text, expected):
    assert c.classify("Re: your request", text).label == expected


def test_acknowledgement_that_mentions_verification_is_not_an_action():
    text = (
        "Thank you for your request. We have received it and will respond within 45 days. "
        "We may contact you if we are not able to match your details."
    )
    assert c.classify("Re: request", text).label == c.ACKNOWLEDGED


def test_bounces_are_recognised_by_sender_or_subject():
    assert (
        c.classify("Undeliverable: Request", "...", sender="postmaster@x.example").label == c.BOUNCE
    )
    assert (
        c.classify("Delivery Status Notification (Failure)", "550 no such user").label == c.BOUNCE
    )
    assert c.classify("Re: hi", "", is_report=True).label == c.BOUNCE


def test_mixed_outcomes_are_flagged_for_review():
    text = "We have deleted your marketing profile. However, we are unable to delete your request history."
    result = c.classify("Re: request", text)
    assert result.needs_review


def test_unknown_and_refusals_always_need_review():
    assert c.classify("Re:", "Interesting question.").needs_review
    assert c.classify("Re:", "Your request has been denied.").needs_review
    assert not c.classify("Re:", "Your data has been deleted.").needs_review


def test_quoted_text_is_ignored():
    body = "Got it, thanks.\n\nOn Mon, 2 Mar 2026 at 09:00, Alex wrote:\n> Delete all personal information\n> your data has been deleted"
    assert "deleted" not in c.strip_quoted(body)
    outlook = "We received your request.\n\n-----Original Message-----\nFrom: Alex <alex@example.org>\nPlease delete... has been deleted"
    assert "has been deleted" not in c.strip_quoted(outlook)


def test_ambiguous_reply_stays_safe():
    text = "Could you clarify which service or account this relates to?"
    result = c.classify("Re: request", text)
    assert result.label == c.OTHER
    assert result.needs_review
