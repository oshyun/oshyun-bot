import os
import tempfile
import unittest
from unittest import mock

from bot.core import schedules


class TestScheduleTargetAgent(unittest.TestCase):
    def test_add_and_update_target_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            sched_file = os.path.join(tmp, "schedules.json")
            with mock.patch.object(schedules, "SCHEDULES_FILE", sched_file):
                entry = schedules.add(
                    chat_id=0,
                    cron="0 8 * * *",
                    prompt="스킨케어 요약",
                    description="스킨케어 브리핑",
                    target_agent="__expert_vault__",
                )
                self.assertEqual(entry.get("target_agent"), "__expert_vault__")

                updated = schedules.update_schedule(entry["id"], target_agent="__expert_coding__")
                self.assertIsNotNone(updated)
                self.assertEqual(updated.get("target_agent"), "__expert_coding__")

                items = schedules.list_all()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0].get("target_agent"), "__expert_coding__")
