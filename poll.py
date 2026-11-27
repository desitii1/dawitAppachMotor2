"""Run the Telegram bot in long-polling mode (for local development)."""
import asyncio
import logging

from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChatAdministrators

from app.bot.admin.handlers import router as admin_router
from app.bot.customer.handlers import router as customer_router
from app.bot.setup import bot, dispatcher
from app.config import settings

logging.basicConfig(level=logging.INFO)

if not getattr(dispatcher, "_dawit_routers_ready", False):
    dispatcher.include_router(customer_router)
    dispatcher.include_router(admin_router)
    dispatcher._dawit_routers_ready = True

# Commands shown to customers in private chat
CUSTOMER_COMMANDS = [
    BotCommand(command="start", description="Show available lottery numbers"),
]

# Commands shown to admins in the group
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


async def setup_commands() -> None:
    # Private chat menu for customers
    await bot.set_my_commands(CUSTOMER_COMMANDS, scope=BotCommandScopeAllPrivateChats())

    # Group menu for admins — scoped to the admin group
    try:
        await bot.set_my_commands(
            ADMIN_COMMANDS,
            scope=BotCommandScopeChatAdministrators(chat_id=settings.admin_group_id),
        )
        logging.info("Admin commands registered for group %s", settings.admin_group_id)
    except Exception:
        logging.exception(
            "Could not register admin commands for group %s — "
            "make sure the bot is a member of that group and ADMIN_GROUP_ID is correct.",
            settings.admin_group_id,
        )


async def main() -> None:
    # Delete any existing webhook so polling works cleanly
    await bot.delete_webhook(drop_pending_updates=True)
    await setup_commands()
    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
