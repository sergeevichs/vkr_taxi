"""Показать одноразовый код конкретной выдачи в локальном терминале стенда."""

import argparse
import asyncio
import sys

from app.auth.service import console_code
from app.core.errors import ServiceError
from app.db.session import engine, session_factory


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("challenge_id", type=int)
    args = parser.parse_args()
    if not sys.stdout.isatty() or not 1 <= args.challenge_id <= 2_147_483_647:
        parser.error("Нужен локальный терминал и действительный номер выдачи.")
    try:
        async with session_factory() as session:
            code = await console_code(session, args.challenge_id)
        print(f"Код для выдачи № {args.challenge_id} — {code}")
    except ServiceError as error:
        parser.error(error.message)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
