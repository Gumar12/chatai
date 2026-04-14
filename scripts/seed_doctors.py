import asyncio
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import Doctor

DOCTORS = [
    {
        "name": "Иванова Анна Петровна",
        "bio": "Логопед высшей категории, стаж 12 лет. Специализация: постановка звуков Р, Л, Ш у детей 4-10 лет.",
        "specialties": ["postanovka_r", "postanovka_l", "postanovka_sh"],
        "consultation_duration_min": 60,
        "schedule": {
            "mon": [{"from": "09:00", "to": "18:00"}],
            "tue": [{"from": "09:00", "to": "18:00"}],
            "wed": [{"from": "09:00", "to": "18:00"}],
            "thu": [{"from": "09:00", "to": "18:00"}],
            "fri": [{"from": "09:00", "to": "14:00"}],
        },
        "active": True,
    },
    {
        "name": "Смирнов Олег Викторович",
        "bio": "Логопед-дефектолог, работа с заиканием и дизартрией. Стаж 8 лет.",
        "specialties": ["zaikanie", "dizartria"],
        "consultation_duration_min": 90,
        "schedule": {
            "mon": [{"from": "12:00", "to": "20:00"}],
            "wed": [{"from": "12:00", "to": "20:00"}],
            "fri": [{"from": "12:00", "to": "20:00"}],
            "sat": [{"from": "10:00", "to": "16:00"}],
        },
        "active": True,
    },
]


async def main():
    init_engine()
    sm = get_sessionmaker()

    async with sm() as session:
        for doc_data in DOCTORS:
            existing = await session.execute(
                select(Doctor).where(Doctor.name == doc_data["name"])
            )
            if existing.scalar_one_or_none():
                print(f"skip (exists): {doc_data['name']}")
                continue

            doctor = Doctor(**doc_data)
            session.add(doctor)
            print(f"created: {doc_data['name']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
