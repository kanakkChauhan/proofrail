"""Generic base repository for SQLAlchemy async sessions."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.base import Base


class BaseRepository[ModelT: Base]:
    """Base repository owning SQL operations for a single model type.

    Invariant: repositories never call commit() or rollback(); services own transactions.
    """

    def __init__(self, session: AsyncSession, model: type[ModelT]) -> None:
        self._session = session
        self._model = model

    @property
    def session(self) -> AsyncSession:
        """Return the active AsyncSession."""
        return self._session

    def add(self, instance: ModelT) -> ModelT:
        """Stage a new ORM instance in the current session."""
        self._session.add(instance)
        return instance

    async def get_by_id(self, entity_id: UUID) -> ModelT | None:
        """Fetch an entity by primary key UUID, or return None."""
        return await self._session.get(self._model, entity_id)

    async def flush(self) -> None:
        """Flush pending SQL statements to the database without committing."""
        await self._session.flush()
