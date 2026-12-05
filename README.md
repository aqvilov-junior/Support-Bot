# WMS Telegram support bot

Telegram bot for operators, warehouse staff, and 1C developers/administrators.
It provides role-specific FAQ buttons and forwards questions to human support
operators. It does not connect to 1C or use an LLM.

## Requirements

- Python 3.10+
- A Telegram bot token created with BotFather

## Run locally

1. Create and activate a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. Install dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

3. Copy `.env.example` to `.env` and set `BOT_TOKEN`. Never commit `.env`.
4. Start the bot:

   ```powershell
   python bot.py
   ```

## Support workflow

- `/start` asks the user to select a role.
- Create a Telegram group for operators and add the bot as an administrator.
  A group administrator runs `/bind_support` in that group once. Alternatively,
  set the group's numeric chat ID as `SUPPORT_CHAT_ID` in `.env`.
- A user chooses a role, presses **Написать оператору**, and sends a question.
  The bot forwards its text and attachments to the configured group with a
  ticket number.
- Operators answer in the group with `/reply <ticket_id> <answer>`. The bot
  sends the answer to the user and closes the ticket.
- User follow-ups are forwarded under the same ticket number.
- Open tickets and a support group registered with `/bind_support` are stored
  in the local `support.sqlite3` database and survive bot restarts.

The answers are based on the Hack iN Home 2026 WMS case PDF. They describe the
case requirements and demo workflow, not undocumented 1C implementation
details.
