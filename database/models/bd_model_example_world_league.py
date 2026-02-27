# infrastructure/database/models/world_league.py
#
# SQLAlchemy 2 model for the World League leaderboard table.
# Tracks per-user season statistics: points, goals, clean sheets.

from sqlalchemy import BIGINT, Integer, ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .base import Base


class WorldLeague(Base):
    __tablename__ = "world_league"

    user_id: Mapped[int] = mapped_column(
        BIGINT,
        ForeignKey("users.tg_id", ondelete="CASCADE"),
        primary_key=True
    )
    points: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    goals_scored: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    goals_conceded: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    clean_sheets: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    user = relationship("User", back_populates="world_league_entry", lazy="joined")

    def __repr__(self):
        return f"<WorldLeague user_id={self.user_id} points={self.points}>"

    def as_dict(self) -> dict:
        """Serialize to dict, safely accessing the related User if loaded."""
        user = self.user if "user" in self.__dict__ else None
        return {
            "user_id": self.user_id,
            "username": getattr(user, "username", None),
            "club_name": getattr(user, "club_name", None),
            "points": self.points,
            "goals_scored": self.goals_scored,
            "goals_conceded": self.goals_conceded,
            "clean_sheets": self.clean_sheets,
        }


# Descending index for fast top-N queries ordered by points
Index("ix_world_league_points_desc", WorldLeague.points.desc())
