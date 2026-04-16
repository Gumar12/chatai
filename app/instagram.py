from __future__ import annotations

# Re-export для обратной совместимости.
# Реальная реализация: app/messenger/instagram_official.py
from app.messenger.instagram_official import InstagramOfficialTransport as InstagramAPI

__all__ = ["InstagramAPI"]
