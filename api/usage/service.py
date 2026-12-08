#!/usr/bin/env python3
"""
Developed by @edyatl <edyatl@yandex.ru> April 2026
https://github.com/edyatl

"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import sqlalchemy as sa
from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from api.config import config as settings
from api.logger import get_cls_logger
from api.models import Users
from api.usage.schemas import DayStats, PeakDay, Period, SummaryStats, UsageStats

_DEFAULT_DAILY_LIMIT: int = 30
_MIN_DAYS: int = 1
_MAX_DAYS: int = 90

_USAGE_EVENTS = sa.table(
    "daily_usage_events",
    sa.column("user_id", sa.Integer()),
    sa.column("date_key", sa.String()),
    sa.column("committed_at", sa.DateTime()),
)


class UsageService:
    """Compute usage statistics for a single user over a rolling date window."""

    def __init__(self) -> None:
        self.logger = get_cls_logger(self.__class__.__name__)

    async def get_usage_stats(
        self,
        user_id: int,
        session: AsyncSession,
        days: int | None = None,
        reference_date: date | None = None,
    ) -> UsageStats:
        """Return usage statistics for *user_id* over the last *days* calendar days.

        Args:
            user_id: Primary key of the user.
            session:  Injected async DB session.
            days:     Window length in days [1, 90]; defaults to 7.

        Returns:
            A fully populated UsageStats response model.

        Raises:
            sqlalchemy.exc.SQLAlchemyError: Propagated on DB failure after logging.
        """
        days = max(_MIN_DAYS, min(_MAX_DAYS, days if days is not None else 7))

        date_to: date = reference_date if reference_date is not None else datetime.now(UTC).date()
        date_from: date = date_to - timedelta(days=days - 1)

        self.logger.info(
            "Fetching usage stats: user_id=%s days=%s range=[%s, %s]",
            user_id,
            days,
            date_from,
            date_to,
        )

        plan_tier, daily_limit = await self._resolve_plan(user_id, session)

        days_list = await self._fetch_daily_stats(
            user_id=user_id,
            date_from=date_from,
            date_to=date_to,
            daily_limit=daily_limit,
            session=session,
        )

        summary = self._compute_summary(days_list, days)

        return UsageStats(
            plan=plan_tier,
            daily_limit=daily_limit,
            period=Period(from_date=str(date_from), to_date=str(date_to)),
            days=days_list,
            summary=summary,
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _resolve_plan(self, user_id: int, session: AsyncSession) -> tuple[str, int]:
        """Return (plan_tier, daily_limit) for *user_id*.

        Returns ("unknown", default_limit) when the user row is absent.
        """
        user: Users | None = (
            (await session.execute(select(Users).where(Users.id == user_id))).scalars().first()
        )

        if user is None:
            self.logger.warning("User not found: user_id=%s", user_id)
            default_limit: int = settings.TARIFF_MAP.get("unknown", _DEFAULT_DAILY_LIMIT)
            return "unknown", default_limit

        plan_tier: str = user.plan_tier
        daily_limit: int = settings.TARIFF_MAP.get(plan_tier, _DEFAULT_DAILY_LIMIT)
        return plan_tier, daily_limit

    async def _fetch_daily_stats(
        self,
        *,
        user_id: int,
        date_from: date,
        date_to: date,
        daily_limit: int,
        session: AsyncSession,
    ) -> list[DayStats]:
        """Fetch and transform daily usage statistics.

        Args:
            user_id:     Primary key of the user.
            date_from:   Start date (inclusive).
            date_to:     End date (inclusive).
            daily_limit: Daily limit for the user.
            session:     Injected async DB session.

        Returns:
            A list of DayStats for the given date range.
        """
        query = self._build_daily_stats_query(
            user_id=user_id,
            date_from=date_from,
            date_to=date_to,
        )

        rows = (await session.execute(query)).all()

        return self._transform_daily_stats_rows(rows, daily_limit)

    def _build_daily_stats_query(
        self,
        *,
        user_id: int,
        date_from: date,
        date_to: date,
    ) -> sa.Select[tuple[date, int, int]]:
        """Build the SQL query for daily usage statistics.

        Args:
            user_id:   Primary key of the user.
            date_from: Start date (inclusive).
            date_to:   End date (inclusive).

        Returns:
            A SQLAlchemy query object.
        """
        date_spine = sa.select(
            sa.cast(
                func.generate_series(
                    sa.cast(date_from, sa.Date),
                    sa.cast(date_to, sa.Date),
                    sa.cast(sa.literal("1 day"), sa.Interval),
                ),
                sa.Date,
            ).label("day")
        ).cte("date_spine")

        date_key_expr = sa.cast(date_spine.c.day, sa.String)

        committed_expr = self._committed_expr()
        reserved_expr = self._reserved_expr()

        query = (
            sa.select(date_spine.c.day, committed_expr, reserved_expr)
            .select_from(date_spine)
            .outerjoin(
                _USAGE_EVENTS,
                sa.and_(
                    _USAGE_EVENTS.c.date_key == date_key_expr,
                    _USAGE_EVENTS.c.user_id == user_id,
                ),
            )
            .group_by(date_spine.c.day)
            .order_by(date_spine.c.day)
        )

        return query

    @staticmethod
    def _committed_expr() -> sa.ColumnElement[int]:
        """Expression for committed events."""
        return func.coalesce(
            func.sum(
                sa.case(
                    (
                        sa.and_(
                            _USAGE_EVENTS.c.user_id.is_not(None),
                            _USAGE_EVENTS.c.committed_at.is_not(None),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ).label("committed")

    @staticmethod
    def _reserved_expr() -> sa.ColumnElement[int]:
        """Expression for reserved events."""
        return func.coalesce(
            func.sum(
                sa.case(
                    (
                        sa.and_(
                            _USAGE_EVENTS.c.user_id.is_not(None),
                            _USAGE_EVENTS.c.committed_at.is_(None),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ).label("reserved")

    @staticmethod
    def _transform_daily_stats_rows(
        rows: Sequence[sa.Row[tuple[date, int, int]]], daily_limit: int
    ) -> list[DayStats]:
        """Transform raw query rows into DayStats.

        Args:
            rows:        Raw query rows.
            daily_limit: Daily limit for the user.

        Returns:
            A list of DayStats.
        """
        return [
            DayStats(
                date=str(row.day),  # date object → 'YYYY-MM-DD'
                committed=row.committed,
                reserved=row.reserved,
                limit=daily_limit,
                utilization=(0.0 if daily_limit == 0 else round(row.committed / daily_limit, 4)),
            )
            for row in rows
        ]

    @staticmethod
    def _compute_summary(days_list: list[DayStats], window: int) -> SummaryStats:
        """Derive summary scalars from the fully populated days list.

        Peak search is decoupled from streak calculation so neither
        corrupts the other.
        """
        if not days_list:
            empty_date = str(datetime.now(UTC).date())
            return SummaryStats(
                total_committed=0,
                avg_daily=0.0,
                peak_day=PeakDay(date=empty_date, count=0),
                current_streak=0,
            )

        total_committed: int = sum(d.committed for d in days_list)

        # Peak: full scan, no early exit.
        peak = max(days_list, key=lambda d: d.committed)
        peak_day = PeakDay(date=peak.date, count=peak.committed)

        # Streak: count consecutive non-zero days backwards from today.
        current_streak: int = 0
        for day in reversed(days_list):
            if day.committed > 0:
                current_streak += 1
            else:
                break

        avg_daily: float = round(total_committed / window, 2) if window > 0 else 0.0

        return SummaryStats(
            total_committed=total_committed,
            avg_daily=avg_daily,
            peak_day=peak_day,
            current_streak=current_streak,
        )
