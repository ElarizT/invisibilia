"""Day-to-day pages: overview, requests, outbox, brokers, checklist."""

from __future__ import annotations

import csv
import io
from collections import Counter
from datetime import datetime
from email.message import EmailMessage

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from .. import engine, guided, settings
from ..composer import compose_complaint, compose_initial
from ..models import (
    Broker,
    Event,
    GuidedTaskState,
    Message,
    MessageState,
    Profile,
    RemovalRequest,
    RequestStatus,
    utcnow,
)
from ..registry import EMAIL_RE, FLAG_LABELS, SENSITIVE_FLAGS, source_key
from ..regulations import regulation_by_id, regulation_for
from .common import active_profile, flash, get_db, redirect, render, require_user, safe_next

S = RequestStatus
router = APIRouter(dependencies=[Depends(require_user)])
PAGE_SIZE = 50

FILTERS = {
    "attention": ("Needs you", S.NEEDS_USER),
    "waiting": ("Awaiting reply", S.WAITING),
    "resolved": ("Resolved", S.RESOLVED),
    "unsent": ("Not sent yet", (S.DRAFT, S.QUEUED)),
    "cancelled": ("Cancelled", (S.CANCELLED,)),
}


def _request_or_404(db: Session, request_id: int) -> RemovalRequest:
    found = db.get(RemovalRequest, request_id)
    if found is None:
        raise HTTPException(404, "That request does not exist.")
    return found


def _message_or_404(db: Session, message_id: int) -> Message:
    found = db.get(Message, message_id)
    if found is None:
        raise HTTPException(404, "That email does not exist.")
    return found


# -- overview ----------------------------------------------------------------


@router.get("/")
def overview(request: Request, db: Session = Depends(get_db)):
    profile = active_profile(request, db)
    if profile is None:
        return render(request, db, "welcome.html")

    latest = engine.latest_requests(db, profile.id)
    by_status = Counter(r.status for r in latest.values())
    contacted = sum(1 for r in latest.values() if r.sent_at is not None)
    resolved = by_status[S.COMPLETED] + by_status[S.NO_DATA]
    waiting = by_status[S.SENT] + by_status[S.ACKNOWLEDGED]
    unsent = by_status[S.DRAFT] + by_status[S.QUEUED]
    attention = [
        r
        for r in latest.values()
        if r.status in S.NEEDS_USER or (r.needs_review and r.status != S.CANCELLED)
    ]
    attention.sort(key=lambda r: r.last_activity_at, reverse=True)

    segments = [
        ("good", "Resolved", resolved),
        ("info", "Awaiting reply", waiting),
        ("warn", "Needs you", sum(by_status[s] for s in S.NEEDS_USER)),
        ("muted", "Not sent yet", unsent),
    ]
    total = sum(count for _, _, count in segments)

    events = db.scalars(
        select(Event)
        .join(RemovalRequest)
        .where(RemovalRequest.profile_id == profile.id)
        .options(selectinload(Event.request).selectinload(RemovalRequest.broker))
        .order_by(Event.id.desc())
        .limit(10)
    ).all()

    policy = settings.get(db, "policy")
    queued = db.scalar(
        select(func.count(Message.id)).where(
            Message.direction == "out", Message.state == MessageState.QUEUED
        )
    )
    data = profile.data
    tasks = guided.tasks_for(data.get("country", ""), data.get("region", ""))
    done = {
        t.key
        for t in db.scalars(select(GuidedTaskState).where(GuidedTaskState.profile_id == profile.id))
        if t.status != "todo"
    }
    next_due = min(
        (r.due_at for r in latest.values() if r.status in S.WAITING and r.due_at), default=None
    )
    return render(
        request,
        db,
        "overview.html",
        latest_count=len(latest),
        contacted=contacted,
        resolved=resolved,
        waiting=waiting,
        unsent=unsent,
        by_status=by_status,
        attention=attention[:8],
        attention_total=len(attention),
        segments=segments,
        total=total,
        events=events,
        policy=policy,
        queued=queued or 0,
        eligible=len(engine.eligible_brokers(db, profile)),
        tasks_total=len(tasks),
        tasks_open=sum(1 for t in tasks if t.key not in done),
        next_due=next_due,
        regulation=regulation_for(data.get("country"), data.get("region")),
    )


@router.post("/run-now")
def run_now(request: Request, db: Session = Depends(get_db), next: str = Form("/")):
    summary = engine.tick(db)
    db.commit()
    runtime = settings.get(db, "runtime")
    parts = []
    if summary["sent"]:
        parts.append(f"sent {summary['sent']} email{'s' if summary['sent'] != 1 else ''}")
    if summary["received"]:
        parts.append(
            f"filed {summary['received']} repl{'ies' if summary['received'] != 1 else 'y'}"
        )
    if summary["follow_ups"]:
        parts.append(
            f"wrote {summary['follow_ups']} reminder{'s' if summary['follow_ups'] != 1 else ''}"
        )
    if summary["recurring"]:
        parts.append(
            f"started {summary['recurring']} repeat request{'s' if summary['recurring'] != 1 else ''}"
        )
    if summary["digest"]:
        parts.append("sent your digest")
    if runtime.get("mail_error"):
        flash(request, "Sending failed: " + runtime["mail_error"], "bad")
    elif runtime.get("inbox_error"):
        flash(request, "Could not read the inbox: " + runtime["inbox_error"], "bad")
    else:
        flash(
            request,
            ("Checked: " + ", ".join(parts) + ".") if parts else "Checked. Nothing was due.",
        )
    return redirect(safe_next(next))


# -- starting a campaign ------------------------------------------------------


def _selection(db: Session, profile: Profile, scope: str, limit: int) -> list[Broker]:
    brokers = engine.eligible_brokers(db, profile)
    if scope == "sensitive":
        brokers = [b for b in brokers if set(b.flags) & set(SENSITIVE_FLAGS)]
    elif scope == "sellers":
        brokers = [b for b in brokers if any(f.startswith("sold_to_") for f in b.flags)]
    if limit > 0:
        brokers = brokers[:limit]
    return brokers


@router.get("/campaign")
def campaign_form(request: Request, db: Session = Depends(get_db)):
    profile = active_profile(request, db)
    if profile is None:
        return redirect("/profiles/new")
    eligible = engine.eligible_brokers(db, profile)
    data = profile.data
    reg = regulation_for(data.get("country"), data.get("region"))
    sample = eligible[0] if eligible else db.scalars(select(Broker).limit(1)).first()
    preview = compose_initial(profile, sample, reg, "INV-EXAMPLE1") if sample else ("", "")
    policy = settings.get(db, "policy")
    return render(
        request,
        db,
        "campaign.html",
        eligible=len(eligible),
        sensitive=len(_selection(db, profile, "sensitive", 0)),
        sellers=len(_selection(db, profile, "sellers", 0)),
        regulation=reg,
        preview_subject=preview[0],
        preview_body=preview[1],
        sample=sample,
        policy=policy,
        is_california=data.get("country") == "US" and data.get("region") == "CA",
    )


@router.post("/campaign")
def campaign_start(
    request: Request,
    db: Session = Depends(get_db),
    scope: str = Form("all"),
    limit: int = Form(0),
):
    profile = active_profile(request, db)
    if profile is None:
        return redirect("/profiles/new")
    chosen = _selection(db, profile, scope, max(0, limit))
    created = engine.start_campaign(db, profile, [b.id for b in chosen])
    db.commit()
    if not created:
        flash(request, "There were no new brokers to contact.", "warn")
        return redirect("/campaign")
    auto = settings.get(db, "policy")["approval"] == "auto"
    if auto:
        flash(request, f"{created} requests are queued and will be sent gradually.")
        return redirect("/requests")
    flash(request, f"{created} requests are written and waiting for your approval.")
    return redirect("/outbox")


# -- outbox ------------------------------------------------------------------


@router.get("/outbox")
def outbox(request: Request, db: Session = Depends(get_db), page: int = 1):
    profile = active_profile(request, db)
    if profile is None:
        return redirect("/")
    base = (
        select(Message)
        .join(RemovalRequest)
        .where(RemovalRequest.profile_id == profile.id, Message.direction == "out")
        .options(selectinload(Message.request).selectinload(RemovalRequest.broker))
    )
    drafts_total = db.scalar(
        select(func.count()).select_from(base.where(Message.state == MessageState.DRAFT).subquery())
    )
    page = max(1, page)
    drafts = db.scalars(
        base.where(Message.state == MessageState.DRAFT)
        .order_by(Message.id)
        .limit(PAGE_SIZE)
        .offset((page - 1) * PAGE_SIZE)
    ).all()
    queued = db.scalars(
        base.where(Message.state == MessageState.QUEUED).order_by(Message.id).limit(200)
    ).all()
    queued_total = db.scalar(
        select(func.count()).select_from(
            base.where(Message.state == MessageState.QUEUED).subquery()
        )
    )
    failed = db.scalars(
        base.where(Message.state == MessageState.FAILED).order_by(Message.id.desc()).limit(50)
    ).all()
    return render(
        request,
        db,
        "outbox.html",
        drafts=drafts,
        drafts_total=drafts_total or 0,
        queued=queued,
        queued_total=queued_total or 0,
        failed=failed,
        page=page,
        pages=max(1, -(-(drafts_total or 0) // PAGE_SIZE)),
        policy=settings.get(db, "policy"),
    )


@router.post("/outbox/approve")
async def outbox_approve(request: Request, db: Session = Depends(get_db)):
    profile = active_profile(request, db)
    form = await request.form()
    if form.get("all") and profile is not None:
        ids = list(
            db.scalars(
                select(Message.id)
                .join(RemovalRequest)
                .where(
                    RemovalRequest.profile_id == profile.id,
                    Message.direction == "out",
                    Message.state == MessageState.DRAFT,
                )
            )
        )
    else:
        ids = [int(v) for v in form.getlist("ids") if str(v).isdigit()]
    count = engine.approve_messages(db, ids)
    db.commit()
    if count:
        ready = settings.smtp_ready(settings.get(db, "mail"))
        tail = (
            " They will go out gradually from your mailbox."
            if ready
            else " Connect your mailbox in Settings, or send them yourself from the list below."
        )
        flash(request, f"Approved {count} email{'s' if count != 1 else ''}.{tail}")
    else:
        flash(request, "Nothing was selected.", "warn")
    return redirect("/outbox")


@router.post("/messages/{message_id}/approve")
def message_approve(
    message_id: int, request: Request, db: Session = Depends(get_db), next: str = Form("/outbox")
):
    engine.approve_messages(db, [_message_or_404(db, message_id).id])
    db.commit()
    flash(request, "Approved. It will be sent shortly.")
    return redirect(safe_next(next))


@router.post("/messages/{message_id}/discard")
def message_discard(
    message_id: int, request: Request, db: Session = Depends(get_db), next: str = Form("/outbox")
):
    engine.discard_message(db, _message_or_404(db, message_id))
    db.commit()
    flash(request, "Discarded.")
    return redirect(safe_next(next))


@router.post("/messages/{message_id}/retry")
def message_retry(
    message_id: int, request: Request, db: Session = Depends(get_db), next: str = Form("/outbox")
):
    message = _message_or_404(db, message_id)
    if message.state == MessageState.FAILED:
        message.state = MessageState.QUEUED
        message.attempts = 0
        message.error = ""
        if message.request.status == S.BOUNCED:
            message.request.status = S.QUEUED if message.kind == "initial" else S.SENT
        message.to_addr = message.request.broker.contact_email or message.to_addr
        message.request.recipient = message.to_addr
        engine.log(message.request, "retry", f"Queued again for {message.to_addr}.")
        db.commit()
        flash(request, "Queued to send again.")
    return redirect(safe_next(next))


@router.post("/messages/{message_id}/mark-sent")
def message_mark_sent(
    message_id: int, request: Request, db: Session = Depends(get_db), next: str = Form("/outbox")
):
    engine.mark_sent_manually(db, _message_or_404(db, message_id))
    db.commit()
    flash(request, "Marked as sent. The response deadline is now running.")
    return redirect(safe_next(next))


# -- requests ----------------------------------------------------------------


def _filtered_requests(profile: Profile, show: str, q: str):
    """The profile's requests that match the filter and search, most recent activity first."""
    query = (
        select(RemovalRequest)
        .where(RemovalRequest.profile_id == profile.id)
        .join(Broker)
        .options(selectinload(RemovalRequest.broker))
    )
    if show in FILTERS:
        statuses = FILTERS[show][1]
        if show == "attention":
            query = query.where(
                RemovalRequest.status.in_(statuses)
                | (RemovalRequest.needs_review.is_(True) & (RemovalRequest.status != S.CANCELLED))
            )
        else:
            query = query.where(RemovalRequest.status.in_(statuses))
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.where(
            or_(Broker.name.ilike(like), Broker.dba.ilike(like), RemovalRequest.ref.ilike(like))
        )
    return query.order_by(RemovalRequest.last_activity_at.desc(), RemovalRequest.id.desc())


@router.get("/requests")
def requests_list(
    request: Request, db: Session = Depends(get_db), show: str = "", q: str = "", page: int = 1
):
    profile = active_profile(request, db)
    if profile is None:
        return redirect("/")
    scoped = select(RemovalRequest).where(RemovalRequest.profile_id == profile.id)
    counts = dict(
        db.execute(
            select(RemovalRequest.status, func.count())
            .where(RemovalRequest.profile_id == profile.id)
            .group_by(RemovalRequest.status)
        ).all()
    )
    review_extra = db.scalar(
        select(func.count()).select_from(
            scoped.where(
                RemovalRequest.needs_review.is_(True),
                RemovalRequest.status.not_in((*S.NEEDS_USER, S.CANCELLED)),
            ).subquery()
        )
    )
    chips = [("", "All", sum(counts.values()))]
    for key, (label, statuses) in FILTERS.items():
        number = sum(counts.get(s, 0) for s in statuses)
        if key == "attention":
            number += review_extra or 0
        chips.append((key, label, number))

    query = _filtered_requests(profile, show, q)
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    page = max(1, page)
    rows = db.scalars(query.limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)).all()
    return render(
        request,
        db,
        "requests.html",
        rows=rows,
        chips=chips,
        show=show,
        q=q,
        total=total,
        page=page,
        pages=max(1, -(-total // PAGE_SIZE)),
    )


def _csv_text(value: str) -> str:
    """Keep a spreadsheet from running text that looks like a formula."""
    return f"'{value}" if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


def _csv_date(value: datetime | None) -> str:
    return f"{value:%Y-%m-%d}" if value else ""


@router.get("/requests/export.csv")
def requests_export(request: Request, db: Session = Depends(get_db), show: str = "", q: str = ""):
    profile = active_profile(request, db)
    if profile is None:
        return redirect("/")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        ("Broker", "Recipient", "Law", "Reference", "Round", "Status", "Sent", "Due")
        + ("Completed", "Reminders sent", "Last activity")
    )
    for item in db.scalars(_filtered_requests(profile, show, q)):
        writer.writerow(
            (
                _csv_text(item.broker.name),
                _csv_text(item.recipient),
                item.regulation,
                item.ref,
                item.cycle,
                item.status,
                _csv_date(item.sent_at),
                _csv_date(item.due_at),
                _csv_date(item.completed_at),
                item.follow_ups,
                _csv_date(item.last_activity_at),
            )
        )
    name = f"invisibilia-requests-{utcnow():%Y%m%d}.csv"
    # The byte order mark tells Excel that the file is UTF-8.
    return Response(
        "\ufeff" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/requests/{request_id}")
def request_detail(request_id: int, request: Request, db: Session = Depends(get_db)):
    item = _request_or_404(db, request_id)
    reg = regulation_by_id(item.regulation)
    pending = [
        m
        for m in item.messages
        if m.direction == "out"
        and m.state in (MessageState.DRAFT, MessageState.QUEUED, MessageState.FAILED)
    ]
    show_complaint = item.status in (S.OVERDUE, S.REJECTED)
    return render(
        request,
        db,
        "request.html",
        profile=item.profile,
        item=item,
        broker=item.broker,
        regulation=reg,
        pending=pending,
        complaint=compose_complaint(item) if show_complaint else "",
        history=db.scalars(
            select(RemovalRequest)
            .where(
                RemovalRequest.profile_id == item.profile_id,
                RemovalRequest.broker_id == item.broker_id,
                RemovalRequest.id != item.id,
            )
            .order_by(RemovalRequest.cycle.desc())
        ).all(),
    )


@router.post("/requests/{request_id}/status")
def request_status(
    request_id: int, request: Request, db: Session = Depends(get_db), status: str = Form(...)
):
    item = _request_or_404(db, request_id)
    allowed = (S.COMPLETED, S.NO_DATA, S.ACTION_REQUIRED, S.REJECTED, S.ACKNOWLEDGED, S.CANCELLED)
    if status == "reviewed":
        item.needs_review = False
        engine.log(item, "reviewed", "You confirmed the status is right.")
    elif status in allowed:
        engine.set_status(db, item, status)
    else:
        raise HTTPException(400, "That status cannot be set by hand.")
    db.commit()
    flash(request, "Updated.")
    return redirect(f"/requests/{item.id}")


@router.post("/requests/{request_id}/reply")
def request_reply(
    request_id: int, request: Request, db: Session = Depends(get_db), body: str = Form("")
):
    """Record a reply the user received some other way (pasted text)."""
    item = _request_or_404(db, request_id)
    text = body.strip()
    if not text:
        flash(request, "Paste the text of the reply first.", "warn")
        return redirect(f"/requests/{item.id}")
    now = utcnow()
    email = EmailMessage()
    email["From"] = item.recipient
    email["Subject"] = f"Re: [{item.ref}]"
    email["Message-ID"] = f"<pasted-{item.id}-{int(now.timestamp())}@invisibilia.invalid>"
    email.set_content(text)
    engine.ingest_email(db, email.as_bytes(), now)
    db.commit()
    flash(request, "Reply recorded. Check that the status below is right.")
    return redirect(f"/requests/{item.id}")


@router.post("/requests/{request_id}/remind")
def request_remind(request_id: int, request: Request, db: Session = Depends(get_db)):
    item = _request_or_404(db, request_id)
    if item.status in (*S.WAITING, S.OVERDUE) and item.sent_at:
        now = utcnow()
        if item.status == S.OVERDUE:
            item.status = S.SENT
            item.follow_ups = max(0, settings.get(db, "policy")["max_follow_ups"] - 1)
        item.due_at = now
        engine.schedule_follow_ups(db, now)
        db.commit()
        flash(request, "Reminder written. Review it under “Waiting to be sent” below.")
    return redirect(f"/requests/{item.id}")


@router.post("/requests/{request_id}/again")
def request_again(request_id: int, request: Request, db: Session = Depends(get_db)):
    """Start a fresh request to the same broker."""
    item = _request_or_404(db, request_id)
    latest = engine.latest_requests(db, item.profile_id).get(item.broker_id)
    if latest and latest.status not in (S.DRAFT, S.QUEUED) and item.broker.contact_email:
        if latest.status in S.OPEN:
            engine.set_status(db, latest, S.CANCELLED)
        fresh = engine.create_request(db, item.profile, item.broker, utcnow(), latest.cycle + 1)
        db.commit()
        flash(request, "A new request has been written.")
        return redirect(f"/requests/{fresh.id}")
    return redirect(f"/requests/{item.id}")


# -- brokers -----------------------------------------------------------------


@router.get("/brokers")
def brokers_list(
    request: Request, db: Session = Depends(get_db), q: str = "", flag: str = "", page: int = 1
):
    profile = active_profile(request, db)
    query = select(Broker)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.where(
            or_(Broker.name.ilike(like), Broker.dba.ilike(like), Broker.website.ilike(like))
        )
    if flag == "custom":
        query = query.where(Broker.source == "custom")
    elif flag == "off":
        query = query.where(Broker.enabled.is_(False))
    rows = db.scalars(query.order_by(func.lower(Broker.name))).all()
    if flag in FLAG_LABELS:
        rows = [b for b in rows if flag in b.flags]
    elif flag == "sensitive":
        rows = [b for b in rows if set(b.flags) & set(SENSITIVE_FLAGS)]
    total = len(rows)
    page = max(1, page)
    latest = engine.latest_requests(db, profile.id) if profile else {}
    return render(
        request,
        db,
        "brokers.html",
        rows=rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE],
        total=total,
        all_total=db.scalar(select(func.count(Broker.id))),
        latest=latest,
        q=q,
        flag=flag,
        page=page,
        pages=max(1, -(-total // PAGE_SIZE)),
        registry=settings.get(db, "registry"),
    )


@router.get("/brokers/new")
def broker_new(request: Request, db: Session = Depends(get_db)):
    return render(request, db, "broker_new.html", form={}, errors=[])


@router.post("/brokers/new")
def broker_create(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(""),
    email: str = Form(""),
    website: str = Form(""),
    rights_url: str = Form(""),
):
    form = {
        "name": name.strip(),
        "email": email.strip().lower(),
        "website": website.strip(),
        "rights_url": rights_url.strip(),
    }
    errors = []
    if not form["name"]:
        errors.append("Give the company’s name.")
    if not EMAIL_RE.match(form["email"]):
        errors.append("Give the company’s privacy contact email address.")
    for key in ("website", "rights_url"):
        if form[key] and not form[key].lower().startswith(("http://", "https://")):
            form[key] = "https://" + form[key]
    key = source_key(form["name"])
    if (
        not errors
        and db.scalars(
            select(Broker).where(Broker.source == "custom", Broker.source_key == key)
        ).first()
    ):
        errors.append("You have already added a company with that name.")
    if errors:
        return render(request, db, "broker_new.html", status_code=400, form=form, errors=errors)
    broker = Broker(
        source="custom",
        source_key=key,
        name=form["name"],
        email=form["email"],
        website=form["website"],
        rights_urls=[form["rights_url"]] if form["rights_url"] else [],
        in_registry=False,
    )
    db.add(broker)
    db.commit()
    flash(request, f"Added {broker.name}.")
    return redirect(f"/brokers/{broker.id}")


@router.get("/brokers/{broker_id}")
def broker_detail(broker_id: int, request: Request, db: Session = Depends(get_db)):
    broker = db.get(Broker, broker_id)
    if broker is None:
        raise HTTPException(404, "That broker does not exist.")
    profile = active_profile(request, db)
    mine = []
    if profile:
        mine = db.scalars(
            select(RemovalRequest)
            .where(RemovalRequest.profile_id == profile.id, RemovalRequest.broker_id == broker.id)
            .order_by(RemovalRequest.cycle.desc())
        ).all()
    can_request = bool(
        profile
        and broker.enabled
        and broker.contact_email
        and (not mine or mine[0].status in (S.CANCELLED, S.REJECTED, S.OVERDUE))
    )
    return render(request, db, "broker.html", broker=broker, mine=mine, can_request=can_request)


@router.post("/brokers/{broker_id}")
def broker_update(
    broker_id: int,
    request: Request,
    db: Session = Depends(get_db),
    enabled: str = Form(""),
    email_override: str = Form(""),
    notes: str = Form(""),
):
    broker = db.get(Broker, broker_id)
    if broker is None:
        raise HTTPException(404, "That broker does not exist.")
    override = email_override.strip().lower()
    if override and not EMAIL_RE.match(override):
        flash(request, "That does not look like an email address.", "bad")
        return redirect(f"/brokers/{broker.id}")
    broker.enabled = bool(enabled)
    broker.email_override = override
    broker.notes = notes.strip()[:2000]
    db.commit()
    flash(request, "Saved.")
    return redirect(f"/brokers/{broker.id}")


@router.post("/brokers/{broker_id}/request")
def broker_request(broker_id: int, request: Request, db: Session = Depends(get_db)):
    profile = active_profile(request, db)
    broker = db.get(Broker, broker_id)
    if profile is None or broker is None:
        raise HTTPException(404, "That broker does not exist.")
    created = engine.start_campaign(db, profile, [broker.id])
    db.commit()
    if created:
        flash(request, f"A request to {broker.name} has been written.")
        fresh = engine.latest_requests(db, profile.id)[broker.id]
        return redirect(f"/requests/{fresh.id}")
    flash(request, "There is already a live request to this broker.", "warn")
    return redirect(f"/brokers/{broker.id}")


# -- checklist ---------------------------------------------------------------


@router.get("/checklist")
def checklist(request: Request, db: Session = Depends(get_db)):
    profile = active_profile(request, db)
    if profile is None:
        return redirect("/")
    data = profile.data
    states = {
        t.key: t.status
        for t in db.scalars(select(GuidedTaskState).where(GuidedTaskState.profile_id == profile.id))
    }
    tasks = guided.tasks_for(data.get("country", ""), data.get("region", ""))
    return render(request, db, "checklist.html", tasks=tasks, states=states)


@router.post("/checklist/{key}")
def checklist_set(
    key: str, request: Request, db: Session = Depends(get_db), status: str = Form("done")
):
    profile = active_profile(request, db)
    if (
        profile is None
        or key not in guided.TASKS_BY_KEY
        or status not in ("todo", "done", "skipped")
    ):
        raise HTTPException(404, "That checklist item does not exist.")
    state = db.scalars(
        select(GuidedTaskState).where(
            GuidedTaskState.profile_id == profile.id, GuidedTaskState.key == key
        )
    ).first()
    if state is None:
        state = GuidedTaskState(profile_id=profile.id, key=key)
        db.add(state)
    state.status = status
    state.updated_at = utcnow()
    db.commit()
    return redirect(f"/checklist#{key}")
