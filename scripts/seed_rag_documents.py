import asyncio
import re
import sys
from pathlib import Path

from openai import AsyncOpenAI
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings
from app.db.session import init_engine, dispose_engine, get_sessionmaker
from app.db.models import RagDocument


async def embed(client: AsyncOpenAI, text: str) -> list[float]:
    resp = await client.embeddings.create(model="text-embedding-3-small", input=text)
    return resp.data[0].embedding


def parse_sections(md_text: str) -> list[tuple[str, str]]:
    """Разбивает markdown на секции по ## заголовкам. Возвращает [(title, content)]."""
    sections = []
    lines = md_text.split("\n")
    current_title, current_body = None, []
    for line in lines:
        m = re.match(r"^##\s+(.+)$", line)
        if m:
            if current_title:
                sections.append((current_title, "\n".join(current_body).strip()))
            current_title = m.group(1)
            current_body = []
        elif current_title:
            current_body.append(line)
    if current_title:
        sections.append((current_title, "\n".join(current_body).strip()))
    return sections


async def main():
    settings = get_settings()
    if not settings.OPENAI_API_KEY:
        print("ERROR: OPENAI_API_KEY не задан. Пропускаю seed_rag_documents.")
        return

    init_engine()
    sm = get_sessionmaker()
    openai_client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

    rag_dir = Path(__file__).resolve().parent.parent / "data" / "rag"

    async with sm() as session:
        for md_path in sorted(rag_dir.glob("*.md")):
            category = md_path.stem
            sections = parse_sections(md_path.read_text(encoding="utf-8"))

            for title, content in sections:
                existing = await session.execute(
                    select(RagDocument).where(
                        RagDocument.category == category,
                        RagDocument.title == title,
                    )
                )
                found = existing.scalar_one_or_none()
                if found and found.content == content:
                    print(f"skip {category}/{title}")
                    continue

                embedding = await embed(openai_client, f"{title}\n\n{content}")
                if found:
                    found.content = content
                    found.embedding = embedding
                    print(f"updated {category}/{title}")
                else:
                    doc = RagDocument(
                        category=category,
                        title=title,
                        content=content,
                        embedding=embedding,
                        metadata_={},
                    )
                    session.add(doc)
                    print(f"created {category}/{title}")
            await session.commit()

    await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
