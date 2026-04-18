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
        "bio": "Логопед высшей категории, стаж 12 лет. Постановка звуков Р, Л, Ш у детей 4-10 лет, подготовка к школе.",
        "specialties": ["postanovka_r", "postanovka_l", "postanovka_sh", "school_prep"],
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
        "bio": "Логопед-дефектолог, стаж 8 лет. Заикание, дизартрия, работа с подростками и взрослыми.",
        "specialties": ["zaikanie", "dizartria", "adults"],
        "consultation_duration_min": 60,
        "schedule": {
            "mon": [{"from": "12:00", "to": "20:00"}],
            "wed": [{"from": "12:00", "to": "20:00"}],
            "fri": [{"from": "12:00", "to": "20:00"}],
            "sat": [{"from": "10:00", "to": "16:00"}],
        },
        "active": True,
    },
    {
        "name": "Нурлыбаева Айгуль Ермековна",
        "bio": "Логопед, стаж 6 лет. Запуск речи у неговорящих 2-4 лет (алалия, ЗРР), работа с РАС и ЗПР. Русский и казахский.",
        "specialties": ["alalia", "zrr", "rano_razvitie", "autism", "bilingual"],
        "consultation_duration_min": 40,
        "schedule": {
            "tue": [{"from": "10:00", "to": "17:00"}],
            "wed": [{"from": "10:00", "to": "17:00"}],
            "thu": [{"from": "10:00", "to": "17:00"}],
            "fri": [{"from": "10:00", "to": "17:00"}],
            "sat": [{"from": "10:00", "to": "17:00"}],
        },
        "active": True,
    },
    {
        "name": "Ким Евгения Сергеевна",
        "bio": "Логопед-массажист, стаж 5 лет. Логопедический массаж, коррекция дизартрии, работа с артикуляционным аппаратом.",
        "specialties": ["logomassage", "dizartria"],
        "consultation_duration_min": 30,
        "schedule": {
            "mon": [{"from": "11:00", "to": "19:00"}],
            "wed": [{"from": "11:00", "to": "19:00"}],
            "thu": [{"from": "11:00", "to": "19:00"}],
            "fri": [{"from": "11:00", "to": "19:00"}],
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
            found = existing.scalar_one_or_none()
            if found:
                for key, value in doc_data.items():
                    setattr(found, key, value)
                print(f"updated: {doc_data['name']}")
            else:
                doctor = Doctor(**doc_data)
                session.add(doctor)
                print(f"created: {doc_data['name']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
