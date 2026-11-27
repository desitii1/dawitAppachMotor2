from contextlib import asynccontextmanager

from fastapi import FastAPI
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChatAdministrators

from app.api.health import router as health_router
from app.api.webhook import router as webhook_router
from app.bot.admin.handlers import router as admin_router
from app.bot.customer.handlers import router as customer_router
from app.bot.setup import bot, dispatcher
from app.config import settings

import logging

logger = logging.getLogger(__name__)

if not getattr(dispatcher, "_dawit_routers_ready", False):
    dispatcher.include_router(customer_router)
    dispatcher.include_router(admin_router)
    dispatcher._dawit_routers_ready = True

CUSTOMER_COMMANDS = [
    BotCommand(command="start", description="Show available lottery numbers"),
]

ADMIN_COMMANDS = [
    BotCommand(command="dashboard",   description="Show lottery dashboard"),
    BotCommand(command="newlottery",  description="Create lottery: Name|Price|Start|End"),
    BotCommand(command="open",        description="Open lottery sales"),
    BotCommand(command="close",       description="Close lottery sales"),
    BotCommand(command="payments",    description="View pending payments"),
    BotCommand(command="numbers",     description="Manage numbers"),
    BotCommand(command="editnumber",  description="Edit number: 25|0912345678|SOLD"),
    BotCommand(command="customers",   description="Search customer by phone/reference"),
    BotCommand(command="reports",     description="Show sales report"),
    BotCommand(command="help",        description="Show all commands"),
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.webhook_base_url:
        await bot.set_webhook(
            f"{settings.webhook_base_url.rstrip('/')}/telegram/webhook",
            secret_token=settings.webhook_secret,
            drop_pending_updates=True,
        )
    await bot.set_my_commands(CUSTOMER_COMMANDS, scope=BotCommandScopeAllPrivateChats())
    try:
        await bot.set_my_commands(
            ADMIN_COMMANDS,
            scope=BotCommandScopeChatAdministrators(chat_id=settings.admin_group_id),
        )
    except Exception:
        logger.exception("Could not register admin commands for group %s", settings.admin_group_id)
    yield
    await bot.session.close()


app = FastAPI(title="Dawit Appach Motor", lifespan=lifespan)
app.include_router(health_router)
app.include_router(webhook_router)
