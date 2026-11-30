import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from backend.api import deps, fastbot as fastbot_api
from backend.database import get_session
from backend.models import Device, FastbotReport, FastbotTask, User


class FastbotTaskListPaginationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self._original_startup_ids = set(fastbot_api._startup_task_ids)
        fastbot_api._startup_task_ids.clear()
        self._seed_data()

    def tearDown(self) -> None:
        fastbot_api._startup_task_ids.clear()
        fastbot_api._startup_task_ids.update(self._original_startup_ids)
        self.session.close()

    def _task(self, package_name: str, device_serial: str = "android-001") -> FastbotTask:
        task = FastbotTask(
            package_name=package_name,
            device_serial=device_serial,
            status="COMPLETED",
        )
        self.session.add(task)
        self.session.commit()
        self.session.refresh(task)
        return task

    def _report(self, task_id: int, summary: dict) -> FastbotReport:
        report = FastbotReport(task_id=task_id, summary=json.dumps(summary))
        self.session.add(report)
        self.session.commit()
        self.session.refresh(report)
        return report

    def _seed_data(self) -> None:
        # 三个普通探索任务（其中一个有普通报告）+ 两个冷热启动任务
        self.explore_1 = self._task("com.demo.alpha", "android-001")
        self.explore_2 = self._task("com.demo.beta", "android-002")
        self.explore_3 = self._task("com.demo.gamma", "android-003")
        self._report(self.explore_3.id, {"avg_cpu": 20})

        self.startup_1 = self._task("com.demo.alpha", "android-009")
        self._report(self.startup_1.id, {"session_type": "startup", "slow_count": 1})
        self.startup_2 = self._task("com.demo.delta", "android-010")
        self._report(self.startup_2.id, {"session_type": "startup", "slow_count": 0})

    def test_list_tasks_excludes_startup_and_reports_total(self):
        result = fastbot_api.list_tasks(session=self.session)
        self.assertEqual(result.total, 3)
        self.assertEqual(
            [item.id for item in result.items],
            [self.explore_3.id, self.explore_2.id, self.explore_1.id],
        )

    def test_list_tasks_pagination_keeps_total(self):
        result = fastbot_api.list_tasks(skip=1, limit=1, session=self.session)
        self.assertEqual(result.total, 3)
        self.assertEqual([item.id for item in result.items], [self.explore_2.id])

    def test_list_tasks_keyword_matches_package_or_serial(self):
        by_package = fastbot_api.list_tasks(keyword="beta", session=self.session)
        self.assertEqual(by_package.total, 1)
        self.assertEqual(by_package.items[0].id, self.explore_2.id)

        by_serial = fastbot_api.list_tasks(keyword="android-003", session=self.session)
        self.assertEqual(by_serial.total, 1)
        self.assertEqual(by_serial.items[0].id, self.explore_3.id)

    def test_startup_tasks_only_include_startup_reports(self):
        result = fastbot_api.list_startup_tasks(session=self.session)
        self.assertEqual(result.total, 2)
        self.assertEqual(
            [item.id for item in result.items],
            [self.startup_2.id, self.startup_1.id],
        )
        self.assertTrue(all(item.report_ready for item in result.items))
        self.assertEqual(result.items[1].summary["slow_count"], 1)

    def test_startup_tasks_pagination_and_keyword(self):
        paged = fastbot_api.list_startup_tasks(skip=1, limit=1, session=self.session)
        self.assertEqual(paged.total, 2)
        self.assertEqual([item.id for item in paged.items], [self.startup_1.id])

        keyword = fastbot_api.list_startup_tasks(keyword="delta", session=self.session)
        self.assertEqual(keyword.total, 1)
        self.assertEqual(keyword.items[0].id, self.startup_2.id)

    def test_freshly_launched_startup_task_without_report_is_listed(self):
        pending = self._task("com.demo.pending", "android-011")
        fastbot_api._startup_task_ids.add(pending.id)

        startup = fastbot_api.list_startup_tasks(session=self.session)
        self.assertEqual(startup.total, 3)
        self.assertEqual(startup.items[0].id, pending.id)
        self.assertFalse(startup.items[0].report_ready)

        explore = fastbot_api.list_tasks(session=self.session)
        self.assertEqual(explore.total, 3)
        self.assertNotIn(pending.id, [item.id for item in explore.items])

    def test_list_tasks_filters_status_device_name_and_fluency_metadata(self):
        self.session.add(
            Device(serial="android-002", platform="android", custom_name="测试主测机", market_name="Find X8")
        )
        fluency = self._task("com.demo.fluency", "android-002")
        fluency.status = "ABORTED"
        self.session.add(fluency)
        self.session.commit()
        self._report(fluency.id, {"session_type": "fluency_manual"})

        by_device_name = fastbot_api.list_tasks(keyword="主测机", session=self.session)
        self.assertEqual({item.id for item in by_device_name.items}, {self.explore_2.id, fluency.id})

        aborted = fastbot_api.list_tasks(status="aborted", session=self.session)
        self.assertEqual([item.id for item in aborted.items], [fluency.id])
        self.assertEqual(aborted.items[0].session_type, "fluency_manual")
        self.assertTrue(aborted.items[0].report_ready)

    def test_batch_delete_and_stop_endpoints(self):
        admin = User(username="admin", hashed_password="x", role="admin")
        self.session.add(admin)
        self.session.commit()
        self.session.refresh(admin)

        running = self._task("com.demo.running", "android-088")
        running.status = "RUNNING"
        running.executor_id = admin.id
        self.session.add(running)
        self.session.commit()

        app = FastAPI()
        app.include_router(fastbot_api.router, prefix="/api/fastbot")
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[deps.get_current_user] = lambda: admin
        client = TestClient(app)

        with tempfile.TemporaryDirectory() as tmpdir:
            task_dir = os.path.join(tmpdir, str(self.explore_1.id))
            os.makedirs(task_dir, exist_ok=True)
            with patch("backend.api.fastbot.FASTBOT_REPORTS_DIR", tmpdir):
                resp = client.post(
                    "/api/fastbot/tasks/batch-delete",
                    json={"task_ids": [self.explore_1.id, self.startup_1.id, running.id]},
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertEqual(body["deleted_count"], 2)
            self.assertEqual(body["skipped_running_count"], 1)
            self.assertFalse(os.path.exists(task_dir))
            self.assertIsNone(self.session.get(FastbotTask, self.explore_1.id))
            self.assertIsNone(self.session.get(FastbotTask, self.startup_1.id))
            self.assertIsNotNone(self.session.get(FastbotTask, running.id))

        # 运行中任务：先测在途信号唤醒，再测孤儿残留兜底中止
        loop = asyncio.new_event_loop()
        try:
            cancel_event = asyncio.Event()
            with fastbot_api._fastbot_runtimes_lock:
                fastbot_api._fastbot_runtimes[running.id] = (loop, cancel_event)
            with patch.object(loop, "call_soon_threadsafe", side_effect=lambda fn: fn()):
                stop_live = client.post(f"/api/fastbot/tasks/{running.id}/stop")
            self.assertEqual(stop_live.status_code, 200, stop_live.text)
            self.assertTrue(stop_live.json()["cancel_requested"])
            self.assertTrue(cancel_event.is_set())
        finally:
            with fastbot_api._fastbot_runtimes_lock:
                fastbot_api._fastbot_runtimes.pop(running.id, None)
                fastbot_api._fastbot_cancel_requested.discard(running.id)
            loop.close()

        stop_orphan = client.post(f"/api/fastbot/tasks/{running.id}/stop")
        self.assertEqual(stop_orphan.status_code, 200, stop_orphan.text)
        self.assertEqual(stop_orphan.json()["status"], "ABORTED")
        self.session.refresh(running)
        self.assertEqual(running.status, "ABORTED")


if __name__ == "__main__":
    unittest.main()
