from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from casino.discord_bot.presentation.table import COMPLETED_RESUME_WINDOW, GameTablePresenter


class _ResumeGames:
    def __init__(self) -> None:
        self.completed_since: list[datetime] = []

    async def finalize_awaiting_coinflips(self) -> list[object]:
        return []

    async def list_live_games(self) -> list[object]:
        return []

    async def list_completed_since(self, since: datetime) -> list[object]:
        self.completed_since.append(since)
        return []


@pytest.mark.asyncio
async def test_reconnect_resume_skips_redrawing_completed_games() -> None:
    games = _ResumeGames()
    presenter = GameTablePresenter(SimpleNamespace(), SimpleNamespace(games=games))  # type: ignore[arg-type]

    before = datetime.now(UTC)
    await presenter.resume()
    await presenter.resume()
    after = datetime.now(UTC)

    assert len(games.completed_since) == 1
    window_start = games.completed_since[0]
    assert before - COMPLETED_RESUME_WINDOW - timedelta(seconds=1) <= window_start
    assert window_start <= after - COMPLETED_RESUME_WINDOW + timedelta(seconds=1)
