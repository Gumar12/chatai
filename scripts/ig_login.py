"""Первичный логин в Instagram (instagrapi) и сохранение сессии.

Запуск:
    python scripts/ig_login.py

Читает IG_USERNAME / IG_PASSWORD / IG_SESSION_PATH из .env.
Если у аккаунта 2FA/челлендж — instagrapi запросит код в stdin.
После успешного логина сессия сохраняется в IG_SESSION_PATH —
далее worker подхватывает её без логина/пароля.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.messenger.instagram_private import InstagrapiTransport


def main() -> None:
    settings = get_settings()
    if not settings.IG_USERNAME or not settings.IG_PASSWORD:
        print("ERROR: IG_USERNAME / IG_PASSWORD не заданы в .env")
        sys.exit(1)

    transport = InstagrapiTransport(
        username=settings.IG_USERNAME,
        password=settings.IG_PASSWORD,
        session_path=settings.IG_SESSION_PATH,
    )
    transport.login()
    print(f"OK: сессия сохранена в {settings.IG_SESSION_PATH}")


if __name__ == "__main__":
    main()
