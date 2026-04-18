import asyncio
import sys
from pathlib import Path

import yaml
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import Character


async def main():
    init_engine()
    sm = get_sessionmaker()
    data_dir = Path(__file__).resolve().parent.parent / "data" / "characters"

    async with sm() as session:
        for yaml_path in sorted(data_dir.glob("*.yaml")):
            with yaml_path.open(encoding="utf-8") as f:
                raw = yaml.safe_load(f)

            existing = await session.execute(
                select(Character).where(Character.slug == raw["slug"])
            )
            found = existing.scalar_one_or_none()
            if found:
                for key, value in raw.items():
                    setattr(found, key, value)
                print(f"updated: {raw['slug']}")
            else:
                character = Character(**raw)
                session.add(character)
                print(f"created: {raw['slug']}")
        await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
