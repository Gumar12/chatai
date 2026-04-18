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
        "slug": "postanovka_l",
        "name": "Постановка звука Л",
        "description": "Курс занятий по постановке звука Л (обычно 4-10 встреч)",
        "duration_min": 45,
        "price_amount": 8000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "postanovka_sh",
        "name": "Постановка шипящих",
        "description": "Коррекция Ш/Щ/Ж/Ч — комплексно или по одному звуку (6-12 встреч)",
        "duration_min": 45,
        "price_amount": 8000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "zaikanie",
        "name": "Работа с заиканием",
        "description": "Индивидуальная программа с дыхательной гимнастикой, 3-6 месяцев",
        "duration_min": 60,
        "price_amount": 12000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "dizartria",
        "name": "Коррекция дизартрии",
        "description": "Работа по артикуляции и моторике речи, часто с логомассажем",
        "duration_min": 60,
        "price_amount": 12000,
        "price_currency": "KZT",
        "doctor_id": None,
        "active": True,
    },
    {
        "slug": "alalia",
        "name": "Запуск речи (алалия, ЗРР)",
        "description": "Работа с неговорящими детьми 2-5 лет, 2-3 раза в неделю",
        "duration_min": 40,
        "price_amount": 9000,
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
    {
        "slug": "school_prep",
        "name": "Подготовка к школе (логопедическая)",
        "description": "Связная речь, фонематический слух, чтение и письмо (15-25 занятий)",
        "duration_min": 50,
        "price_amount": 9000,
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
            found = existing.scalar_one_or_none()
            if found:
                for key, value in svc_data.items():
                    setattr(found, key, value)
                print(f"updated: {svc_data['slug']}")
            else:
                service = Service(**svc_data)
                session.add(service)
                print(f"created: {svc_data['slug']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
