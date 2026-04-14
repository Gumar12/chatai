import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import Service

SERVICES = [
    {
        "slug": "consultation",
        "name": "Первичная консультация",
        "description": "Диагностика, план коррекции, озвучивание стоимости курса",
        "duration_min": 60,
        "price_amount": 15000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "postanovka_r",
        "name": "Постановка звука Р",
        "description": "Курс занятий по постановке звука Р (обычно 5-15 встреч)",
        "duration_min": 45,
        "price_amount": 8000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "logomassage",
        "name": "Логопедический массаж",
        "description": "Массаж артикуляционных мышц, дополняет постановку звуков",
        "duration_min": 30,
        "price_amount": 6000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
]


async def main():
    init_engine()
    sm = get_sessionmaker()

    async with sm() as session:
        for svc_data in SERVICES:
            existing = await session.execute(
                select(Service).where(Service.slug == svc_data["slug"])
            )
            if existing.scalar_one_or_none():
                print(f"skip (exists): {svc_data['slug']}")
                continue

            service = Service(**svc_data)
            session.add(service)
            print(f"created: {svc_data['slug']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
