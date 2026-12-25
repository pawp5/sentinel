from __future__ import annotations

import html
from typing import Any

from sentinel.models import ChangeEvent, Priority

PRIORITY_COLORS: dict[Priority, int] = {
    Priority.P0: 0xFF2D55,
    Priority.P1: 0xFF9500,
    Priority.P2: 0x0A84FF,
    Priority.P3: 0x8E8E93,
}

PRIORITY_ICONS: dict[Priority, str] = {
    Priority.P0: "🚨",
    Priority.P1: "🟠",
    Priority.P2: "🔵",
    Priority.P3: "⚪",
}


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 16] + "\n... (truncated)"


def format_discord_payload(
    event: ChangeEvent, *, role_mention_p0: str = ""
) -> dict[str, Any]:
    """Format ChangeEvent as a Discord Webhook JSON payload respecting embed limits."""
    icon = PRIORITY_ICONS.get(event.priority, "ℹ️")
    color = PRIORITY_COLORS.get(event.priority, 0x0A84FF)

    desc_parts = [event.summary]
    if event.roi_badges:
        desc_parts.append("**Profile:** " + " | ".join(event.roi_badges))
    if event.links:
        links_str = " · ".join(f"[{label}]({url})" for label, url in event.links if url)
        if links_str:
            desc_parts.append(f"**Links:** {links_str}")
    if event.diff_text:
        safe_diff = _truncate(event.diff_text.replace("```", "'''"), 1600)
        desc_parts.append(f"```diff\n{safe_diff}\n```")

    description = _truncate("\n\n".join(p for p in desc_parts if p), 3900)
    embed: dict[str, Any] = {
        "title": _truncate(f"{icon} {event.title}", 250),
        "url": event.program_url,
        "description": description,
        "color": color,
        "footer": {"text": f"Sentinel • {event.platform} • {event.event_type.value} • {event.slug}"},
        "timestamp": event.created_at,
    }

    payload: dict[str, Any] = {"embeds": [embed]}
    if event.priority == Priority.P0 and role_mention_p0:
        payload["content"] = role_mention_p0
    return payload


def format_telegram_html(event: ChangeEvent) -> str:
    """Format ChangeEvent as Telegram Bot API HTML message (<=4096 chars)."""
    icon = PRIORITY_ICONS.get(event.priority, "ℹ️")
    lines = [
        f"{icon} <b>{html.escape(event.title)}</b>",
        html.escape(event.summary),
    ]
    if event.roi_badges:
        lines.append("<i>" + html.escape(" | ".join(event.roi_badges)) + "</i>")
    if event.links:
        anchors = " · ".join(
            f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'
            for label, url in event.links
            if url
        )
        if anchors:
            lines.append(anchors)
    if event.diff_text:
        safe_diff = html.escape(_truncate(event.diff_text, 1400))
        lines.append(f"<pre>{safe_diff}</pre>")

    return _truncate("\n\n".join(lines), 4000)


def format_slack_payload(event: ChangeEvent) -> dict[str, Any]:
    icon = PRIORITY_ICONS.get(event.priority, "ℹ️")
    parts = [f"{icon} *{event.title}*", event.summary]
    if event.roi_badges:
        parts.append("_" + " | ".join(event.roi_badges) + "_")
    if event.links:
        parts.append(" · ".join(f"<{url}|{label}>" for label, url in event.links if url))
    if event.diff_text:
        parts.append(f"```{_truncate(event.diff_text, 1500)}```")
    return {"text": "\n".join(parts)}


def format_terminal_text(event: ChangeEvent) -> str:
    icon = PRIORITY_ICONS.get(event.priority, "ℹ️")
    lines = [f"{icon} {event.title}", f"   URL: {event.program_url}", f"   {event.summary}"]
    if event.roi_badges:
        lines.append("   " + " | ".join(event.roi_badges))
    if event.diff_text:
        lines.append("   --- diff ---")
        lines.extend("   " + ln for ln in event.diff_text.splitlines()[:15])
    return "\n".join(lines)
