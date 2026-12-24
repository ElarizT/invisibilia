"""Works out what a broker's reply means.

This is a deliberately simple, local, rule-based classifier: replies never
leave your machine. It reads only the new text of a reply (not the quoted
original) and returns a label with a confidence. Anything it is unsure about
is flagged for the user to review rather than acted on silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

BOUNCE = "bounce"
COMPLETED = "completed"
NO_DATA = "no_data"
NEEDS_VERIFICATION = "needs_verification"
USE_WEB_FORM = "use_web_form"
REJECTED = "rejected"
ACKNOWLEDGED = "acknowledged"
OTHER = "other"

LABELS = {
    BOUNCE: "Delivery failure",
    COMPLETED: "Confirms deletion",
    NO_DATA: "Says it holds no data",
    NEEDS_VERIFICATION: "Asks you for more information",
    USE_WEB_FORM: "Asks you to use a web form",
    REJECTED: "Refuses the request",
    ACKNOWLEDGED: "Acknowledges receipt",
    OTHER: "Unclear, please read",
}


@dataclass(frozen=True)
class Classification:
    label: str
    confidence: float
    matched: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        return self.confidence < 0.7 or self.label in (REJECTED, OTHER)


def _rx(*patterns: str) -> list[re.Pattern[str]]:
    return [re.compile(p, re.I | re.S) for p in patterns]


_BOUNCE_SENDER = re.compile(r"mailer-daemon|postmaster|mail delivery (sub)?system", re.I)
_BOUNCE_SUBJECT = re.compile(
    r"undeliver|delivery status notification|returned to sender|delivery (has )?fail"
    r"|failure notice|could not be delivered|mail delivery failed|address not found",
    re.I,
)

_RULES: list[tuple[str, list[re.Pattern[str]]]] = [
    (
        NEEDS_VERIFICATION,
        _rx(
            r"(please|kindly|you (will |would )?need to|we (will |would )?need you to|you must|"
            r"in order to (proceed|continue|process)[^.]{0,40})[^.]{0,80}"
            r"(verify|confirm|validate)[^.]{0,30}(your )?(identity|email|request|residency)",
            r"(please|kindly)[^.]{0,20}(provide|send|supply|reply with|share)[^.]{0,120}"
            r"(information|details|address|identification|proof|date of birth|phone|"
            r"state of residence|full name|documents?)",
            r"(we|i) (need|require)[^.]{0,40}(additional|more|further|following) (information|details)",
            r"(additional|more|further) (information|details) (is|are) (needed|required)",
            r"click[^.]{0,40}(link|button)[^.]{0,60}(confirm|verify|validate)",
            r"(confirm|verify) (your|this) (request|email address)[^.]{0,40}(by|within|clicking)",
            r"(unable|not able|could not|cannot|can't) (to )?verify your identity",
            r"(enter|use|provide)[^.]{0,40}verification code",
            r"(confirm|verify|validate)[^.]{0,30}(your )?(identity|email( address)?|request)"
            r"[^.]{0,60}(verification code|click here)",
        ),
    ),
    (
        USE_WEB_FORM,
        _rx(
            r"(submit|complete|fill (out|in)|use|visit|through|via)[^.]{0,80}"
            r"(web ?form|online form|request form|privacy (portal|center|centre)|"
            r"online portal|dsar portal|do not sell[^.]{0,40}page|your privacy choices|"
            r"opt[- ]?out (page|form|portal|tool)|our (form|portal))",
            r"(do not|don't|cannot|can't|unable to) (accept|process|action)[^.]{0,60}"
            r"(by|via|through|over|sent to this) e-?mail",
            r"this (mailbox|inbox|email address) is (not|un)(monitored| monitored)",
        ),
    ),
    (
        COMPLETED,
        _rx(
            r"(has|have) been (permanently |successfully |now )?"
            r"(deleted|removed|erased|suppressed|opted[- ]out|purged)",
            r"we(’ve|'ve| have)? (now |successfully )?"
            r"(deleted|removed|erased|suppressed|purged|opted you out)",
            r"we(’ve|'ve| have) (now |successfully )?"
            r"(processed|completed|honou?red|fulfilled|actioned) your",
            r"your (deletion |opt[- ]out |erasure |removal )?request[^.]{0,60}(has been|was|is now) "
            r"(completed|processed|fulfilled|honou?red|actioned|closed and fulfilled)",
            r"successfully (deleted|removed|opted|processed|suppressed)",
            r"(deletion|removal|erasure|opt[- ]out) (is|has been|was) (now )?(complete|completed|processed)",
            r"you have been (opted[- ]out|removed|unsubscribed|suppressed)",
            r"(has|have) been added to (our|the) "
            r"(suppression|opt[- ]?out|do[- ]?not[- ]?sell) list",
        ),
    ),
    (
        NO_DATA,
        _rx(
            r"(do|did|does|could|were|are|was) not (have|hold|find|locate|identify|possess|"
            r"able to (find|locate|identify))[^.]{0,80}"
            r"(record|information|data|match|profile|you in)",
            r"(don't|didn't|couldn't|can't|cannot) (have|hold|find|locate|identify)[^.]{0,80}"
            r"(record|information|data|match|profile|you in)",
            r"no (record|data|information|match|profile|personal (data|information))(s|es)? "
            r"[^.]{0,40}(found|associated|on file|exists?|held|located|in our)",
            r"unable to (locate|find|identify)[^.]{0,80}(record|information|data|profile)",
            r"(have|hold|holds|has) no (personal )?(data|information|record)s?",
            r"found no (personal )?(data|information|record|profile|match)(s|es)?",
            r"(was|were) not found in (our|the) (database|system|records?)",
        ),
    ),
    (
        REJECTED,
        _rx(
            r"(unable|not able|cannot|can't|will not|won't|decline|declining|declined)"
            r"[^.]{0,60}(to )?(process|comply|honou?r|fulfil|fulfill|complete|action|delete)"
            r"[^.]{0,40}(your |this )?(request|data|information)",
            r"your request (has been|is|was) (denied|rejected|declined)",
            r"(we|i) (must |have to )?(deny|reject|decline) your request",
            r"(is|are) (exempt|not subject to|not covered by)",
            r"(law|regulation|ccpa|gdpr) does not apply",
            r"only (applies|available) to (residents|consumers) of",
        ),
    ),
    (
        ACKNOWLEDGED,
        _rx(
            r"(we|i)(’ve|'ve| have)? (have )?received your (request|email|message|inquiry|enquiry|submission)",
            r"thank(s| you) for (contacting|reaching out|writing|your (email|request|message|inquiry|enquiry))",
            r"(ticket|case|request|reference) (number|id|no\.?|#)\s*[:#]?\s*\w+",
            r"(ticket|case|request|reference)\s*\(#?[A-Z0-9-]+\)",
            r"(we|i)(’ve|'ve| have)? logged your (request|inquiry|enquiry)",
            r"will (respond|reply|get back|be in touch|process|review|action)[^.]{0,60}"
            r"(within|shortly|soon|as soon as)",
            r"(is|are) (being|currently) (processed|reviewed|handled)",
            r"out of (the )?office|automatic reply|auto[- ]?reply|autoreply",
            r"this is an automated (message|response|reply)",
        ),
    ),
]

_BASE_CONFIDENCE = {
    NEEDS_VERIFICATION: 0.75,
    USE_WEB_FORM: 0.75,
    COMPLETED: 0.85,
    NO_DATA: 0.85,
    REJECTED: 0.7,
    ACKNOWLEDGED: 0.8,
}

_QUOTE_START = _rx(
    r"^on .{5,120} wrote:\s*$",
    r"^-{2,}\s*(original|forwarded) message\s*-{2,}",
    r"^from:\s.+@",
    r"^(sent|date):\s.+\d{4}",
    r"^_{10,}\s*$",
)


def strip_quoted(text: str) -> str:
    """Drop the quoted original message so we classify only what the broker wrote."""
    kept: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith(">"):
            continue
        if any(rx.match(stripped) for rx in _QUOTE_START):
            break
        kept.append(line)
    return "\n".join(kept).strip()


def classify(
    subject: str,
    body: str,
    *,
    sender: str = "",
    auto_submitted: bool = False,
    is_report: bool = False,
) -> Classification:
    if is_report or _BOUNCE_SENDER.search(sender) or _BOUNCE_SUBJECT.search(subject):
        return Classification(BOUNCE, 0.95, ("delivery report",))

    fresh = strip_quoted(body)
    text = re.sub(r"\s+", " ", f"{subject}\n{fresh}")
    hits: dict[str, list[str]] = {}
    for label, patterns in _RULES:
        for rx in patterns:
            match = rx.search(text)
            if match:
                hits.setdefault(label, []).append(match.group(0)[:80])
                break

    if not hits:
        if auto_submitted:
            return Classification(ACKNOWLEDGED, 0.7, ("auto-submitted header",))
        return Classification(OTHER, 0.3)

    # An acknowledgement alongside something more specific is just politeness.
    substantive = [label for label in hits if label != ACKNOWLEDGED]
    if not substantive:
        return Classification(
            ACKNOWLEDGED, _BASE_CONFIDENCE[ACKNOWLEDGED], tuple(hits[ACKNOWLEDGED])
        )

    # "We can't do this by email, use our form" is a request for action, not a refusal.
    if any(label in (NEEDS_VERIFICATION, USE_WEB_FORM) for label in substantive):
        substantive = [label for label in substantive if label != REJECTED]
    label = substantive[0]  # rules are listed in priority order
    confidence = _BASE_CONFIDENCE[label]
    outcomes = {COMPLETED, NO_DATA, REJECTED} & set(substantive)
    asks = {NEEDS_VERIFICATION, USE_WEB_FORM} & set(substantive)
    if len(outcomes) > 1 or (outcomes and asks):
        # Mixed signals ("we deleted X but cannot delete Y"): let the user decide.
        confidence = 0.5
    if auto_submitted and label in (COMPLETED, NO_DATA, REJECTED):
        # Autoresponders describing the process often sound like outcomes.
        confidence = min(confidence, 0.6)
    return Classification(label, confidence, tuple(m for lab in substantive for m in hits[lab]))
