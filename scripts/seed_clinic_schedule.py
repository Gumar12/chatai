import asyncio
import sys
from datetime import time
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import ClinicSchedule

SCHEDULE = [
    {"weekday": 0, "open_time": time(9, 0), "close_time": time(20, 0), "is_holiday": False, "note": None},
    {"weekday": 1, "open_time": time(9, 0), "close_time": time(20, 0), "is_holiday": False, "note": None},
    {"weekday": 2, "open_time": time(9, 0), "close_time": time(20, 0), "is_holiday": False, "note": None},
    {"weekday": 3, "open_time": time(9, 0), "close_time": time(20, 0), "is_holiday": False, "note": None},
    {"weekday": 4, "open_time": time(9, 0), "close_time": time(20, 0), "is_holiday": False, "note": None},
    {"weekday": 5, "open_time": time(10, 0), "close_time": time(16, 0), "is_holiday": False, "note": None},
    {"weekday": 6, "open_time": None, "close_time": None, "is_holiday": True, "note": "Выходной"},
]


async def main():
    init_engine()
    sm = get_sessionmaker()

    async with sm() as session:
        for row in SCHEDULE:
            existing = await session.execute(
                select(ClinicSchedule).where(ClinicSchedule.weekday == row["weekday"])
            )
            if existing.scalar_one_or_none():
                print(f"skip (exists): weekday={row['weekday']}")
                continue

            entry = ClinicSchedule(**row)
            session.add(entry)
            print(f"created: weekday={row['weekday']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
