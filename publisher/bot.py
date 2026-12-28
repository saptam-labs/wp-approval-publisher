"""Telegram, long polling only: no webhook, no public port.

The command logic lives in `Commands.handle`, which takes a string and returns a
string, so it can be tested without Telegram. The `run` function is the thin
adapter that connects it to python-telegram-bot.

Only one chat is allowed to drive it: TELEGRAM_CHAT_ID. Anything else is ignored.
"""

from __future__ import annotations

import asyncio
import logging

from . import config, store
from .pipeline import Pipeline

log = logging.getLogger("publisher.bot")

HELP = (
    "publisher commands\n"
    "/queue 3 - find up to 3 same-day stories and queue them\n"
    "/draft <id> - draft a queued story\n"
    "/score <id> <n> - record the AI-detector score\n"
    "/pending - what is waiting on you\n"
    "/show <id> - the draft\n"
    "/approve <id> - approve it\n"
    "/reject <id> [why] - drop it\n"
    "/image <id> <path-or-url> [credit] - attach a photo by hand\n"
    "/publish <id> - publish an approved draft\n"
    "/stats - counts by state"
)


class Commands:
    def __init__(self, pipeline: Pipeline, allowed_chat: str = ""):
        self.pipeline = pipeline
        self.allowed_chat = allowed_chat
        self.paused = False

    def handle(self, text: str, chat_id: str = "") -> str:
        if self.allowed_chat and str(chat_id) != str(self.allowed_chat):
            return ""
        text = (text or "").strip()
        if not text.startswith("/"):
            return ""
        parts = text.split()
        cmd = parts[0].lstrip("/").split("@")[0].lower()
        args = parts[1:]
        try:
            return self._dispatch(cmd, args)
        except KeyError as exc:
            return f"no such job: {exc}"
        except store.InvalidTransition as exc:
            return f"not possible: {exc}"
        except Exception as exc:  # never let a bad command kill the bot
            log.exception("command failed")
            return f"error: {exc}"

    def _dispatch(self, cmd: str, args: list[str]) -> str:
        if cmd in {"start", "help"}:
            return HELP
        if cmd == "stats":
            return self.pipeline.summary()
        if cmd == "queue":
            n = int(args[0]) if args else 1
            jobs = self.pipeline.plan(limit=max(1, min(n, 5)))
            if not jobs:
                return "no same-day candidates right now"
            return "\n".join(f"{j.uid} {j.source_title[:70]}" for j in jobs)
        if cmd == "draft":
            job = self.pipeline.draft(args[0])
            return f"{job.uid} is {job.state}\n{job.headline or ''}"
        if cmd == "score":
            job = self.pipeline.set_score(args[0], int(args[1]))
            return f"{job.uid} is {job.state} (score {job.detector_score})"
        if cmd == "pending":
            rows = self.pipeline.store.list([store.AWAITING_APPROVAL, store.AWAITING_DETECTOR, store.FAILED], limit=20)
            if not rows:
                return "nothing waiting"
            return "\n".join(f"{j.uid} {j.state:<18} {(j.headline or j.source_title or '')[:60]}" for j in rows)
        if cmd == "show":
            job = self.pipeline.store.get(args[0])
            head = f"{job.uid} [{job.state}] score={job.detector_score}\n{job.headline}\n{job.category} | {', '.join(job.tags or [])}\n\n"
            body = job.body or ""
            if len(body) > 1500:
                body = body[:1100] + "\n\n[...]\n\n" + body[-400:]
            return head + body
        if cmd == "approve":
            job = self.pipeline.approve(args[0])
            return f"{job.uid} approved, ready to publish"
        if cmd == "reject":
            job = self.pipeline.reject(args[0], " ".join(args[1:]))
            return f"{job.uid} rejected"
        if cmd == "image":
            uid, path = args[0], args[1]
            credit = " ".join(args[2:])
            job = self.pipeline.attach_image(uid, path, credit)
            return f"{job.uid} image attached, {job.state}"
        if cmd == "publish":
            job = self.pipeline.publish(args[0])
            if job.state == store.PUBLISHED:
                return f"published: {job.published_url}"
            return f"{job.uid} {job.state}: {job.last_error}"
        if cmd == "pause":
            self.paused = True
            return "paused"
        if cmd == "resume":
            self.paused = False
            return "resumed"
        return "unknown command, try /help"


def run(commands: Commands, settings: config.Settings) -> None:
    """Long polling. No webhook, no inbound port."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
    from telegram.ext import Application, CallbackQueryHandler, ContextTypes, MessageHandler, filters

    async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = str(update.effective_chat.id) if update.effective_chat else ""
        reply = commands.handle(update.message.text or "", chat_id)
        if reply:
            await update.message.reply_text(reply[:4000])

    async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        await query.answer()
        chat_id = str(query.message.chat_id)
        action, _, uid = (query.data or "").partition(":")
        text = f"/{action} {uid}"
        reply = commands.handle(text, chat_id)
        if reply:
            await query.message.reply_text(reply[:4000])

    app = Application.builder().token(settings.telegram_token).build()
    app.add_handler(MessageHandler(filters.TEXT, on_message))
    app.add_handler(CallbackQueryHandler(on_button))
    app.run_polling(allowed_updates=["message", "callback_query"])


def approval_keyboard(uid: str):
    """Inline Approve / Reject buttons for a draft message."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Approve", callback_data=f"approve:{uid}"),
          InlineKeyboardButton("Reject", callback_data=f"reject:{uid}")]]
    )
