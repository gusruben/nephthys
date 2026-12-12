# pyright: reportArgumentType=false, reportAttributeAccessIssue=false
# The daily stats post clears the stats posts before it, so only the newest
# one sits in the team channel between the tickets. No database needed.
import unittest
from types import SimpleNamespace
from typing import Any
from unittest import mock

from slack_sdk.errors import SlackApiError

import tests  # noqa: F401 (sets the fake environment first)
from tests.test_flow import FakeSlack


def stats_msg(ts: str, file_id: str) -> dict:
    return {
        "ts": ts,
        "user": "UBOT",
        "text": "um, um, hi there! hope i'm not disturbing you",
        "files": [{"id": file_id, "title": "ticket status"}],
    }


class HistorySlack(FakeSlack):
    """FakeSlack with a channel history, served two messages a page."""

    def __init__(self, history: list[dict]):
        super().__init__()
        self.history = history
        self.fail_delete: set[str] = set()

    def _answer(self, name: str, kwargs: dict) -> dict[str, Any]:
        if name == "conversations_history":
            start = int(kwargs.get("cursor") or 0)
            page = self.history[start : start + 2]
            more = start + 2 < len(self.history)
            return {
                "messages": page,
                "response_metadata": {"next_cursor": str(start + 2) if more else ""},
            }
        if name == "chat_delete" and kwargs["ts"] in self.fail_delete:
            raise SlackApiError("nope", {"error": "cant_delete_message"})
        return super()._answer(name, kwargs)


class DailyStatsCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from nephthys.tasks import daily_stats
        from nephthys.utils.env import env

        self.daily_stats = daily_stats
        self.slack = HistorySlack(
            [
                stats_msg("300.0", "F3"),
                {"ts": "250.0", "user": "UBOT", "text": "New question from <@UKID>"},
                stats_msg("200.0", "F2"),
                # Someone else quoting the bot is not a stats post
                {"ts": "150.0", "user": "UHELPER", "text": "um, um, hi there! lol"},
                # A stats post whose file Slack dropped still counts
                {"ts": "100.0", "user": "UBOT", "text": "\num, um, hi there! hope"},
            ]
        )
        patcher = mock.patch.object(env, "slack_client", self.slack)
        patcher.start()
        self.addCleanup(patcher.stop)

        stats = SimpleNamespace(
            helpers_leaderboard=[],
            new_tickets_total=0,
            closed_today_from_today=0,
            assigned_today_in_progress=0,
            new_tickets_still_open=0,
            closed_today=0,
        )
        self.pie = mock.AsyncMock(return_value=b"png")
        for name, fake in [
            ("calculate_daily_stats", mock.AsyncMock(return_value=stats)),
            ("get_unanswered_tickets", mock.AsyncMock(return_value=[])),
            ("generate_ticket_status_pie_image", self.pie),
            ("send_heartbeat", mock.AsyncMock()),
        ]:
            patcher = mock.patch.object(daily_stats, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def deleted(self) -> list[tuple[str, str]]:
        return [(d["channel"], d["ts"]) for d in self.slack.named("chat_delete")]

    async def test_new_post_clears_the_old_ones(self):
        await self.daily_stats.send_daily_stats()
        self.assertEqual(len(self.slack.named("files_upload_v2")), 1)
        self.assertEqual(
            self.deleted(),
            [
                ("CREALTICKETS", "300.0"),
                ("CREALTICKETS", "200.0"),
                ("CREALTICKETS", "100.0"),
            ],
        )
        self.assertEqual(
            [f["file"] for f in self.slack.named("files_delete")], ["F3", "F2"]
        )
        # The old posts are listed before the new one goes out
        names = [n for n, _ in self.slack.calls]
        self.assertLess(
            names.index("conversations_history"), names.index("files_upload_v2")
        )
        self.assertLess(names.index("files_upload_v2"), names.index("chat_delete"))

    async def test_nothing_is_deleted_when_the_new_post_fails(self):
        self.pie.side_effect = RuntimeError("no chart")
        await self.daily_stats.send_daily_stats()
        self.assertEqual(self.slack.named("files_upload_v2"), [])
        self.assertEqual(self.deleted(), [])

    async def test_one_failed_delete_does_not_stop_the_rest(self):
        self.slack.fail_delete = {"300.0"}
        await self.daily_stats.send_daily_stats()
        self.assertEqual([ts for _, ts in self.deleted()], ["300.0", "200.0", "100.0"])
        # The chart of the post that stayed is kept too
        self.assertEqual([f["file"] for f in self.slack.named("files_delete")], ["F2"])

    async def test_history_failure_still_posts(self):
        async def boom(**kwargs):
            raise SlackApiError("nope", {"error": "missing_scope"})

        self.slack.conversations_history = boom
        await self.daily_stats.send_daily_stats()
        self.assertEqual(len(self.slack.named("files_upload_v2")), 1)
        self.assertEqual(self.deleted(), [])


if __name__ == "__main__":
    unittest.main()
