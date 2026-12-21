import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.users.models import User


@pytest.mark.parametrize("path", ["/api/v1/users", "/api/v1/users/"])
async def test_user_listing_is_not_public(client: AsyncClient, path: str) -> None:
    response = await client.get(path)

    assert response.status_code == 404


async def test_user_listing_is_not_documented(client: AsyncClient) -> None:
    response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert "/api/v1/users" not in response.json()["paths"]


async def test_user_can_be_read_after_commit(
    test_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with test_session_factory() as session:
        user = User(name="Анна", phone="+70000000001")
        session.add(user)
        await session.commit()

    assert isinstance(user.id, int)
    async with test_session_factory() as session:
        saved = await session.get(User, user.id)
        assert saved is not None
        assert saved.name == "Анна"
