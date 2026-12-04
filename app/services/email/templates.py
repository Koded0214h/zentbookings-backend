from __future__ import annotations

from dataclasses import dataclass

_WRAP = (
    '<div style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;max-width:520px;'
    'margin:0 auto;color:#1a1a1a">{body}'
    '<hr style="border:none;border-top:1px solid #eee;margin:32px 0">'
    '<p style="font-size:12px;color:#888">Zent — Crafted for the discerning.</p></div>'
)


@dataclass
class RenderedEmail:
    subject: str
    html: str
    text: str


def email_otp(*, first_name: str | None, code: str, ttl_minutes: int) -> RenderedEmail:
    name = first_name or "there"
    code_html = (
        f'<p style="font:600 32px/1 ui-monospace,Menlo,Consolas,monospace;'
        f'letter-spacing:6px;margin:20px 0">{code}</p>'
    )
    body = (
        f"<h2>Welcome to Zent, {name}.</h2>"
        f"<p>Enter this code to verify your email — it expires in {ttl_minutes} minutes.</p>"
        f"{code_html}"
        '<p style="font-size:13px;color:#888">Didn\'t request this? You can ignore this email.</p>'
    )
    return RenderedEmail(
        subject=f"Your Zent verification code is {code}",
        html=_WRAP.format(body=body),
        text=(
            f"Welcome to Zent, {name}. Your verification code: {code} "
            f"(expires in {ttl_minutes} min)."
        ),
    )


def password_reset(*, first_name: str | None, reset_url: str) -> RenderedEmail:
    name = first_name or "there"
    body = (
        f"<h2>Reset your password</h2><p>Hi {name}, we received a request to reset your "
        "Zent password. This link expires in one hour.</p>"
        f'<p><a href="{reset_url}">Choose a new password</a></p>'
        '<p style="font-size:13px;color:#888">If you didn\'t ask for this, you can ignore '
        "this email.</p>"
    )
    return RenderedEmail(
        subject="Reset your Zent password",
        html=_WRAP.format(body=body),
        text=f"Reset your Zent password: {reset_url}",
    )


def staff_invite(*, first_name: str | None, role: str, set_password_url: str) -> RenderedEmail:
    name = first_name or "there"
    body = (
        f"<h2>You've been added to Zent</h2><p>Hi {name}, an administrator has "
        f"created a Zent <strong>{role}</strong> account for you. Set your password "
        f"to get started — this link expires in one hour.</p>"
        f'<p><a href="{set_password_url}">Set my password</a></p>'
    )
    return RenderedEmail(
        subject="Your Zent staff account",
        html=_WRAP.format(body=body),
        text=f"Hi {name}, set your Zent {role} account password: {set_password_url}",
    )


def _when(scheduled_at) -> str:
    # scheduled_at is UTC; render simply and label it
    return scheduled_at.strftime("%A, %d %B %Y at %H:%M UTC")


def tour_requested(
    *, visitor_name: str, property_title: str, scheduled_at, confirmation_code: str
) -> RenderedEmail:
    when = _when(scheduled_at)
    body = (
        f"<h2>Tour request received</h2><p>Hi {visitor_name}, we've received your request "
        f"to tour <strong>{property_title}</strong> on <strong>{when}</strong>.</p>"
        f"<p>Your reference is <strong>{confirmation_code}</strong>. An advisor will "
        "confirm shortly — you'll get another email once it's locked in.</p>"
    )
    return RenderedEmail(
        subject=f"Tour request received — {confirmation_code}",
        html=_WRAP.format(body=body),
        text=(
            f"Hi {visitor_name}, tour request for {property_title} on {when} received. "
            f"Reference {confirmation_code}. An advisor will confirm shortly."
        ),
    )


def tour_confirmed(
    *, visitor_name: str, property_title: str, scheduled_at, confirmation_code: str
) -> RenderedEmail:
    when = _when(scheduled_at)
    body = (
        f"<h2>Your tour is confirmed</h2><p>Hi {visitor_name}, your tour of "
        f"<strong>{property_title}</strong> is confirmed for <strong>{when}</strong>.</p>"
        f"<p>Show this reference on arrival: <strong>{confirmation_code}</strong>.</p>"
    )
    return RenderedEmail(
        subject=f"Tour confirmed — {confirmation_code}",
        html=_WRAP.format(body=body),
        text=(
            f"Hi {visitor_name}, your tour of {property_title} is confirmed for {when}. "
            f"Reference {confirmation_code}."
        ),
    )


def tour_rescheduled(
    *, visitor_name: str, property_title: str, scheduled_at, confirmation_code: str
) -> RenderedEmail:
    when = _when(scheduled_at)
    body = (
        f"<h2>Your tour has been rescheduled</h2><p>Hi {visitor_name}, your tour of "
        f"<strong>{property_title}</strong> is now set for <strong>{when}</strong>.</p>"
        f"<p>Reference: <strong>{confirmation_code}</strong>.</p>"
    )
    return RenderedEmail(
        subject=f"Tour rescheduled — {confirmation_code}",
        html=_WRAP.format(body=body),
        text=(
            f"Hi {visitor_name}, your tour of {property_title} is now set for {when}. "
            f"Reference {confirmation_code}."
        ),
    )


def tour_cancelled(
    *, visitor_name: str, property_title: str, scheduled_at, confirmation_code: str
) -> RenderedEmail:
    when = _when(scheduled_at)
    body = (
        f"<h2>Tour cancelled</h2><p>Hi {visitor_name}, your tour of "
        f"<strong>{property_title}</strong> scheduled for <strong>{when}</strong> "
        f"({confirmation_code}) has been cancelled.</p>"
        "<p>You're welcome to book another time whenever suits you.</p>"
    )
    return RenderedEmail(
        subject=f"Tour cancelled — {confirmation_code}",
        html=_WRAP.format(body=body),
        text=(
            f"Hi {visitor_name}, your tour of {property_title} on {when} "
            f"({confirmation_code}) has been cancelled."
        ),
    )


def _dates(check_in, check_out) -> str:
    return f"{check_in.strftime('%d %b %Y')} — {check_out.strftime('%d %b %Y')}"


def booking_confirmed(
    *,
    guest_name: str,
    property_title: str,
    check_in,
    check_out,
    total_amount: int,
    confirmation_code: str,
) -> RenderedEmail:
    when = _dates(check_in, check_out)
    body = (
        f"<h2>Your stay is confirmed</h2><p>Hi {guest_name}, your booking at "
        f"<strong>{property_title}</strong> for <strong>{when}</strong> is confirmed. "
        f"Total paid: <strong>₦{total_amount:,}</strong>.</p>"
        f"<p>Reference: <strong>{confirmation_code}</strong>.</p>"
    )
    return RenderedEmail(
        subject=f"Booking confirmed — {confirmation_code}",
        html=_WRAP.format(body=body),
        text=(
            f"Hi {guest_name}, your booking at {property_title} for {when} is "
            f"confirmed. Total paid: NGN {total_amount:,}. Reference {confirmation_code}."
        ),
    )


def booking_cancelled(
    *,
    guest_name: str,
    property_title: str,
    check_in,
    check_out,
    confirmation_code: str,
    refund_note: str | None = None,
) -> RenderedEmail:
    when = _dates(check_in, check_out)
    extra = f"<p>{refund_note}</p>" if refund_note else ""
    body = (
        f"<h2>Booking cancelled</h2><p>Hi {guest_name}, your booking at "
        f"<strong>{property_title}</strong> for <strong>{when}</strong> "
        f"({confirmation_code}) has been cancelled.</p>{extra}"
    )
    return RenderedEmail(
        subject=f"Booking cancelled — {confirmation_code}",
        html=_WRAP.format(body=body),
        text=(
            f"Hi {guest_name}, your booking at {property_title} for {when} "
            f"({confirmation_code}) has been cancelled. {refund_note or ''}"
        ).strip(),
    )


def newsletter_welcome(*, unsubscribe_url: str) -> RenderedEmail:
    body = (
        "<h2>You're subscribed.</h2>"
        "<p>We'll send you a short note with new Zent listings. No spam.</p>"
        f'<p style="font-size:12px;color:#888"><a href="{unsubscribe_url}">Unsubscribe</a> '
        "at any time.</p>"
    )
    return RenderedEmail(
        subject="You're subscribed to Zent updates",
        html=_WRAP.format(body=body),
        text=f"You're subscribed to Zent updates. Unsubscribe any time: {unsubscribe_url}",
    )


def weekly_digest(
    *,
    listings: list[dict],
    site_url: str,
    unsubscribe_url: str,
    intro: str | None = None,
    subject: str | None = None,
) -> RenderedEmail:
    """`listings`: dicts with id, title, location, price, period, image. Everything that
    comes from an agent is escaped; nothing here is invented."""
    from html import escape

    cards, lines = [], []
    for item in listings:
        url = f"{site_url}/properties/{int(item['id'])}"
        price = f"₦{int(item['price']):,} {escape(str(item['period']).lower())}"
        image = str(item.get("image") or "")
        pic = (
            f'<a href="{url}"><img src="{escape(image, quote=True)}" alt="" width="480" '
            'style="width:100%;max-width:480px;border-radius:12px;display:block"></a>'
            if image.startswith("https://")
            else ""
        )
        cards.append(
            f'<div style="margin:0 0 28px">{pic}'
            f'<h3 style="margin:12px 0 4px"><a href="{url}" style="color:#1a1a1a;'
            f'text-decoration:none">{escape(item["title"])}</a></h3>'
            f'<p style="margin:0;color:#555">{escape(item["location"])} · {price}</p>'
            f'<p style="margin:6px 0 0"><a href="{url}">View listing</a></p></div>'
        )
        cost = f"₦{int(item['price']):,} {item['period']}"
        lines.append(f"- {item['title']} ({item['location']}, {cost}): {url}")
    count = len(listings)
    heading = f"{count} new listing{'s' if count != 1 else ''} on Zent"
    note = (
        f"<p>{escape(intro.strip()).replace(chr(10), '<br>')}</p>"
        if intro and intro.strip()
        else ""
    )
    body = (
        f"<h2>{heading}</h2>{note}{''.join(cards)}"
        f'<p><a href="{site_url}/properties">Browse all listings</a></p>'
        f'<p style="font-size:12px;color:#888">You get this because you subscribed at '
        f'zentbookings.com. <a href="{unsubscribe_url}">Unsubscribe</a></p>'
    )
    return RenderedEmail(
        subject=(subject or "").strip()
        or f"New on Zent: {count} new listing{'s' if count != 1 else ''} this week",
        html=_WRAP.format(body=body),
        text=f"{heading}\n\n"
        + (f"{intro.strip()}\n\n" if intro and intro.strip() else "")
        + "\n".join(lines)
        + f"\n\nBrowse all: {site_url}/properties\nUnsubscribe: {unsubscribe_url}",
    )
