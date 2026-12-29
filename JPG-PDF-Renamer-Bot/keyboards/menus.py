"""Clean inline keyboards used by the bot."""
from telethon import Button


def home_keyboard(is_admin: bool = False):
    rows = [
        [Button.inline("📸 JPG → PDF", b"pdf:new"), Button.inline("🔀 Merge PDFs", b"merge:start")],
        [Button.inline("✏️ Rename File", b"rename:start"), Button.inline("📊 My Usage", b"usage")],
        [Button.inline("ℹ️ Help", b"help")],
    ]
    if is_admin:
        rows.append([Button.inline("🛡️ Admin Panel", b"admin")])
    return rows


def pdf_job_keyboard(status: str = "collecting"):
    if status == "collecting":
        return [
            [Button.inline("✅ Finish & Name PDF", b"pdf:finish")],
            [Button.inline("🔄 Refresh", b"pdf:refresh"), Button.inline("👀 Details", b"pdf:view"), Button.inline("↩️ Undo Last", b"pdf:undo")],
            [Button.inline("❌ Cancel Job", b"pdf:cancel"), Button.inline("🏠 Home", b"menu:home")],
        ]
    if status == "naming":
        return [
            [Button.inline("⚡ Use Default Name", b"pdf:usedefault")],
            [Button.inline("❌ Cancel Job", b"pdf:cancel"), Button.inline("🏠 Home", b"menu:home")],
        ]
    if status == "failed":
        return [
            [Button.inline("🔁 Retry PDF", b"pdf:retry"), Button.inline("↩️ Remove Last Photo", b"pdf:undo")],
            [Button.inline("❌ Cancel Job", b"pdf:cancel"), Button.inline("🏠 Home", b"menu:home")],
        ]
    if status == "processing":
        return [
            [Button.inline("⏹ Stop", b"pdf:stop")],
            [Button.inline("🏠 Home", b"menu:home")],
        ]
    return [[Button.inline("🏠 Home", b"menu:home")]]


def merge_keyboard(status: str = "collecting"):
    if status == "collecting":
        return [
            [Button.inline("✅ Name & Merge", b"merge:finish")],
            [Button.inline("🔄 Refresh", b"merge:refresh"), Button.inline("👀 Details", b"merge:view"), Button.inline("↩️ Undo Last", b"merge:undo")],
            [Button.inline("❌ Cancel Merge", b"merge:cancel"), Button.inline("🏠 Home", b"menu:home")],
        ]
    if status == "naming":
        return [
            [Button.inline("⚡ Use Default Name", b"merge:usedefault")],
            [Button.inline("❌ Cancel Merge", b"merge:cancel"), Button.inline("🏠 Home", b"menu:home")],
        ]
    if status == "failed":
        return [
            [Button.inline("🔁 Retry Merge", b"merge:retry"), Button.inline("↩️ Remove Last PDF", b"merge:undo")],
            [Button.inline("❌ Cancel Merge", b"merge:cancel"), Button.inline("🏠 Home", b"menu:home")],
        ]
    if status == "processing":
        return [
            [Button.inline("⏹ Stop", b"merge:stop")],
            [Button.inline("🏠 Home", b"menu:home")],
        ]
    return [[Button.inline("🏠 Home", b"menu:home")]]


def rename_cancel_keyboard():
    return [[Button.inline("❌ Cancel Rename", b"rename:cancel"), Button.inline("🏠 Home", b"menu:home")]]


def rename_confirm_keyboard():
    return [
        [Button.inline("✅ Send Renamed File", b"rename:confirm")],
        [Button.inline("✏️ Enter Another Name", b"rename:edit"), Button.inline("❌ Cancel", b"rename:cancel")],
    ]


def admin_keyboard():
    return [
        [Button.inline("📊 Refresh Stats", b"admin"), Button.inline("🧹 Cleanup Old Files", b"admin:cleanup")],
        [Button.inline("🏠 Home", b"menu:home")],
    ]
