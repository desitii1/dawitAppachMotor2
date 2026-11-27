# Dawit Appach Motor

A Telegram-only lottery number purchasing and payment approval application built with FastAPI, aiogram, PostgreSQL, SQLAlchemy, and Alembic.

## Local development

1. Install Python 3.12+ and create a virtual environment.
2. Copy `.env.example` to `.env` and fill in the Telegram and database values.
3. Install dependencies:

   ```sh
   pip install -r requirements.txt
   ```

4. Start PostgreSQL and run migrations:

   ```sh
   alembic upgrade head
   ```

5. Start the application:

   ```sh
   uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

For local Docker development:

```sh
docker compose up --build
```

## Telegram setup

1. Create a bot with BotFather and copy its token.
2. Create a private supergroup for administrators and add the bot.
3. Obtain the group ID and the owner Telegram user ID.
4. Set `BOT_TOKEN`, `ADMIN_GROUP_ID`, `OWNER_TELEGRAM_ID`, `WEBHOOK_BASE_URL`, `WEBHOOK_SECRET`, and `DATABASE_URL`.
5. Deploy over HTTPS. The application registers `WEBHOOK_BASE_URL/telegram/webhook` at startup.

The webhook must receive `X-Telegram-Bot-Api-Secret-Token` matching `WEBHOOK_SECRET`.

## AletCloud deployment

1. Create an AletCloud managed PostgreSQL database and copy its PostgreSQL connection string.
2. Push this repository to GitHub.
3. Create an AletCloud application from the GitHub repository.
4. Configure the Docker deployment and set the environment variables from `.env.example`.
5. Set `DATABASE_URL` to the AletCloud connection URL. The application accepts both `postgresql://` and `postgresql+asyncpg://` formats.
6. Set `WEBHOOK_BASE_URL` to the public HTTPS application URL.
7. Deploy. The Docker command runs `alembic upgrade head` before starting uvicorn.
8. Verify `https://<public-host>/health`.

Use a public HTTPS hostname and no additional workers or services. The application is designed for one Python web process and one PostgreSQL database.

## Tests

```sh
pytest -q
```

PostgreSQL integration/concurrency testing should use the configured `DATABASE_URL` and Alembic migration against a disposable database.
