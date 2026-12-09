from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings

HASH_FILE = settings.data_dir / ".login_code_hash"


async def main() -> int:
    if len(sys.argv) < 2:
        print("usage: login_step.py send <phone> | sign <phone> <code> [password]")
        return 2

    if not settings.tg_api_id or not settings.tg_api_hash:
        print("NO_CREDENTIALS: укажи TG_API_ID и TG_API_HASH в .env")
        return 2

    try:
        from telethon import TelegramClient
        from telethon.errors import (
            PasswordHashInvalidError,
            PhoneCodeExpiredError,
            PhoneCodeInvalidError,
            SessionPasswordNeededError,
        )
    except ImportError:
        print("NO_TELETHON: .venv\\Scripts\\python -m pip install telethon")
        return 2

    action = sys.argv[1]
    settings.ensure_dirs()
    client = TelegramClient(
        str(settings.userbot_session),
        settings.tg_api_id,
        settings.tg_api_hash,
        proxy=settings.tg_proxy_tuple,
    )
    await client.connect()
    try:
        if await client.is_user_authorized():
            me = await client.get_me()
            print(f"AUTHORIZED {me.first_name} @{me.username} id={me.id}")
            HASH_FILE.unlink(missing_ok=True)
            return 0

        if action == "send":
            if len(sys.argv) < 3:
                print("NO_PHONE")
                return 2
            phone = sys.argv[2]
            sent = await client.send_code_request(phone)
            HASH_FILE.write_text(
                json.dumps({"phone": phone, "hash": sent.phone_code_hash}),
                encoding="utf-8",
            )
            print(f"CODE_SENT type={type(sent.type).__name__} timeout={sent.timeout}")
            return 0

        if action == "sign":
            if len(sys.argv) < 4:
                print("usage: login_step.py sign <phone> <code> [password]")
                return 2
            phone, code = sys.argv[2], sys.argv[3]
            password = sys.argv[4] if len(sys.argv) > 4 else None
            if not HASH_FILE.exists():
                print("NO_HASH: сначала выполни send")
                return 2
            data = json.loads(HASH_FILE.read_text(encoding="utf-8"))
            try:
                await client.sign_in(
                    phone=phone, code=code, phone_code_hash=data.get("hash")
                )
            except SessionPasswordNeededError:
                if not password:
                    print("NEED_PASSWORD")
                    return 3
                await client.sign_in(password=password)
            me = await client.get_me()
            print(f"AUTHORIZED {me.first_name} @{me.username} id={me.id}")
            HASH_FILE.unlink(missing_ok=True)
            return 0

        print("UNKNOWN_ACTION")
        return 2
    except PhoneCodeInvalidError:
        print("CODE_INVALID")
        return 4
    except PhoneCodeExpiredError:
        print("CODE_EXPIRED: запроси новый код через send")
        return 5
    except PasswordHashInvalidError:
        print("PASSWORD_INVALID")
        return 6
    except Exception as exc:
        print(f"ERROR {type(exc).__name__}: {exc}")
        return 1
    finally:
        await client.disconnect()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
