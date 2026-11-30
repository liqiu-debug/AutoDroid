import unittest
from datetime import datetime, timedelta

from sqlmodel import Session, SQLModel, create_engine, select

from backend.api.reports import get_dashboard_overview
from backend.models import (
    ApiDefinition,
    ApiRun,
    ApiScenario,
    AppPackage,
    CompatibilityRun,
    Device,
    FastbotReport,
    FastbotTask,
    ScheduledTask,
    StartupExecution,
    TestCase,
    TestExecution,
    TestScenario,
)


class DashboardOverviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self._seed_data()

    def tearDown(self) -> None:
        self.session.close()

    def _seed_data(self) -> None:
        scenario_main = TestScenario(name="主链路冒烟")
        scenario_ios = TestScenario(name="iOS 回归")
        self.session.add_all([scenario_main, scenario_ios])
        self.session.commit()
        self.session.refresh(scenario_main)
        self.session.refresh(scenario_ios)

        now = datetime.now()
        executions = [
            # Android - in range
            TestExecution(
                scenario_id=scenario_main.id,
                scenario_name=scenario_main.name,
                status="PASS",
                platform="android",
                device_serial="android-01",
                start_time=now - timedelta(days=1, minutes=30),
                end_time=now - timedelta(days=1, minutes=25),
            ),
            TestExecution(
                scenario_id=scenario_main.id,
                scenario_name=scenario_main.name,
                status="FAIL",
                platform="android",
                device_serial="android-01",
                start_time=now - timedelta(days=2, minutes=10),
                end_time=now - timedelta(days=2, minutes=6),
            ),
            TestExecution(
                scenario_id=scenario_main.id,
                scenario_name=scenario_main.name,
                status="WARNING",
                platform="android",
                device_serial="android-02",
                start_time=now - timedelta(days=3, minutes=40),
                end_time=now - timedelta(days=3, minutes=33),
            ),
            TestExecution(
                scenario_id=scenario_main.id,
                scenario_name=scenario_main.name,
                status="RUNNING",
                platform="android",
                device_serial="android-02",
                start_time=now - timedelta(minutes=5),
            ),
            # Android - out of range for 7d
            TestExecution(
                scenario_id=scenario_main.id,
                scenario_name=scenario_main.name,
                status="PASS",
                platform="android",
                device_serial="android-01",
                start_time=now - timedelta(days=8),
                end_time=now - timedelta(days=8, minutes=-2),
            ),
            # iOS - in range
            TestExecution(
                scenario_id=scenario_ios.id,
                scenario_name=scenario_ios.name,
                status="PASS",
                platform="ios",
                device_serial="ios-01",
                start_time=now - timedelta(hours=8),
                end_time=now - timedelta(hours=7, minutes=56),
            ),
        ]
        self.session.add_all(executions)

        devices = [
            Device(serial="android-01", platform="android", model="Pixel 8", status="IDLE"),
            Device(serial="android-02", platform="android", model="Xiaomi 14", status="OFFLINE"),
            Device(serial="ios-01", platform="ios", model="iPhone 15", status="IDLE"),
            Device(serial="ios-02", platform="ios", model="iPhone 14", status="WDA_DOWN"),
        ]
        self.session.add_all(devices)

        tasks = [
            ScheduledTask(
                name="缺少调度时间任务",
                scenario_id=scenario_main.id,
                strategy="DAILY",
                strategy_config='{"hour": 10, "minute": 0}',
                is_active=True,
                next_run_time=None,
            ),
            ScheduledTask(
                name="超时未触发任务",
                scenario_id=scenario_main.id,
                strategy="INTERVAL",
                strategy_config='{"interval_value": 30, "interval_unit": "minutes"}',
                is_active=True,
                next_run_time=now - timedelta(minutes=12),
            ),
            ScheduledTask(
                name="即将执行任务",
                scenario_id=scenario_main.id,
                strategy="WEEKLY",
                strategy_config='{"days": [0,2,4], "hour": 9, "minute": 0}',
                is_active=True,
                next_run_time=now + timedelta(minutes=40),
            ),
        ]
        self.session.add_all(tasks)
        self.session.commit()

    def test_dashboard_overview_android_7d(self):
        overview = get_dashboard_overview(
            range_key="7d",
            platform="android",
            limit_recent=10,
            limit_tasks=10,
            session=self.session,
        )

        self.assertEqual(overview.kpis.total_executions, 4)
        self.assertAlmostEqual(overview.kpis.pass_rate, 33.3, places=1)
        self.assertEqual(overview.kpis.failed_scenarios, 1)
        self.assertEqual(overview.kpis.running_executions, 1)
        self.assertEqual(overview.kpis.idle_devices, 0)
        self.assertEqual(overview.kpis.active_tasks, 3)

        status_map = {item.status: item.count for item in overview.status_distribution}
        self.assertEqual(status_map["PASS"], 1)
        self.assertEqual(status_map["WARNING"], 1)
        self.assertEqual(status_map["FAIL"], 1)
        self.assertEqual(status_map["RUNNING"], 1)

        self.assertGreaterEqual(len(overview.top_failed_scenarios), 1)
        self.assertEqual(overview.top_failed_scenarios[0].name, "主链路冒烟")
        self.assertEqual(overview.top_failed_scenarios[0].fail_count, 2)
        self.assertEqual(overview.top_failed_scenarios[0].total_count, 3)
        self.assertIsNotNone(overview.top_failed_scenarios[0].latest_failed_execution_id)

        alert_types = {item.type for item in overview.alerts}
        self.assertNotIn("device_offline", alert_types)
        self.assertNotIn("device_wda_down", alert_types)
        self.assertIn("task_missing_next_run", alert_types)
        self.assertIn("task_overdue", alert_types)

        self.assertGreaterEqual(len(overview.recent_executions), 1)
        for item in overview.recent_executions:
            self.assertIsNone(item.device_serial)
            self.assertIsNone(item.device_info)
        self.assertGreaterEqual(len(overview.trend), 7)
        self.assertEqual(len(overview.upcoming_tasks), 1)
        self.assertEqual(overview.upcoming_tasks[0].name, "即将执行任务")
        self.assertEqual(overview.upcoming_tasks[0].task_type, "ui")

    def test_dashboard_overview_ios_filter(self):
        overview = get_dashboard_overview(
            range_key="7d",
            platform="ios",
            limit_recent=10,
            limit_tasks=10,
            session=self.session,
        )

        self.assertEqual(overview.kpis.total_executions, 1)
        self.assertEqual(overview.kpis.pass_rate, 100.0)
        self.assertEqual(overview.kpis.idle_devices, 0)

        alert_types = {item.type for item in overview.alerts}
        self.assertNotIn("device_wda_down", alert_types)
        self.assertNotIn("device_offline", alert_types)

    def test_dashboard_includes_api_automation_in_its_own_block(self):
        now = datetime.now()
        runs = [
            ApiRun(id="api-pass", scenario_id=1, scenario_name="下单回归", env_name="测试", status="PASS",
                   created_at=now - timedelta(days=1), started_at=now - timedelta(days=1), duration_ms=4000),
            ApiRun(id="api-fail", scenario_id=1, scenario_name="下单回归", env_name="测试", status="FAIL",
                   created_at=now - timedelta(hours=3), started_at=now - timedelta(hours=3), duration_ms=2000),
            ApiRun(id="api-running", scenario_id=2, scenario_name="登录链路", env_name="测试", status="RUNNING",
                   created_at=now - timedelta(minutes=2), started_at=now - timedelta(minutes=2)),
            # Out of the 7d window, must not be counted.
            ApiRun(id="api-old", scenario_id=1, scenario_name="下单回归", env_name="测试", status="PASS",
                   created_at=now - timedelta(days=9), started_at=now - timedelta(days=9), duration_ms=1000),
        ]
        self.session.add_all(runs)
        self.session.commit()

        overview = get_dashboard_overview(range_key="7d", platform="android", limit_recent=10, limit_tasks=10, session=self.session)
        block = overview.api_automation
        self.assertIsNotNone(block)
        self.assertEqual(block.total_runs, 3)
        self.assertEqual(block.completed_runs, 2)
        self.assertEqual(block.pass_rate, 50.0)
        self.assertEqual(block.failed_runs, 1)
        self.assertEqual(block.running_runs, 1)
        self.assertEqual(block.avg_duration, 3.0)
        # Device KPIs are untouched: the platform filter and scenario id space
        # are device concepts, so API runs never leak into them.
        self.assertEqual(overview.kpis.total_executions, 4)
        self.assertEqual({item.name for item in overview.top_failed_scenarios}, {"主链路冒烟"})
        self.assertEqual([run.id for run in block.recent_runs], ["api-running", "api-fail", "api-pass"])
        self.assertEqual(block.recent_runs[0].status, "RUNNING")
        self.assertEqual(block.recent_runs[2].duration, 4.0)
        self.assertEqual(sum(point.total for point in block.trend), 3)
        self.assertEqual(sum(point.running_count for point in block.trend), 1)
        self.assertGreaterEqual(len(block.trend), 7)

    def test_dashboard_api_block_is_empty_but_present_without_runs(self):
        overview = get_dashboard_overview(range_key="24h", platform="all", limit_recent=5, limit_tasks=5, session=self.session)
        self.assertEqual(overview.api_automation.total_runs, 0)
        self.assertEqual(overview.api_automation.pass_rate, 0.0)
        self.assertIsNone(overview.api_automation.pass_rate_delta)
        self.assertEqual(overview.api_automation.recent_runs, [])
        self.assertEqual(len(overview.api_automation.trend), 24)

    def test_dashboard_pass_rate_delta_flaky_and_asset_summary(self):
        now = datetime.now()
        # 上一 7d 窗口只有 Android PASS (100%)，本窗口 Android PASS=1/FAIL=1/WARNING=1 (33.3%) -> -66.7
        # 若查 iOS，上一窗口无 iOS 记录 -> pass_rate_delta 为 None
        ios_overview = get_dashboard_overview(range_key="7d", platform="ios", session=self.session)
        self.assertIsNone(ios_overview.kpis.pass_rate_delta)

        # 插入接口上一周期与本周期数据验证接口环比
        self.session.add_all([
            ApiRun(id="api-prev-pass", scenario_id=9, scenario_name="支付", env_name="QA", status="PASS",
                   created_at=now - timedelta(days=9), started_at=now - timedelta(days=9), duration_ms=1000),
            ApiRun(id="api-prev-fail", scenario_id=9, scenario_name="支付", env_name="QA", status="FAIL",
                   created_at=now - timedelta(days=10), started_at=now - timedelta(days=10), duration_ms=1000),
            ApiRun(id="api-curr-pass", scenario_id=9, scenario_name="支付", env_name="QA", status="PASS",
                   created_at=now - timedelta(hours=4), started_at=now - timedelta(hours=4), duration_ms=1500),
        ])

        # 插入 UI 资产、接口资产、安装包以及 Flaky 场景样本（>= 5 次翻转）
        self.session.add(TestCase(name="登录用例", package_name="com.demo.app"))
        self.session.add(ApiDefinition(name="查询订单"))
        api_sc = ApiScenario(name="下单闭环")
        self.session.add(api_sc)
        self.session.add(AppPackage(platform="android", app_name="Demo", package_name="com.demo.app"))

        flaky_sc = TestScenario(name="抖动场景")
        self.session.add(flaky_sc)
        self.session.commit()
        self.session.refresh(flaky_sc)

        for idx, st in enumerate(["PASS", "FAIL", "PASS", "FAIL", "PASS"]):
            t = now - timedelta(days=2, hours=-idx)
            self.session.add(
                TestExecution(
                    scenario_id=flaky_sc.id,
                    scenario_name=flaky_sc.name,
                    status=st,
                    platform="android",
                    start_time=t,
                    end_time=t + timedelta(seconds=30),
                )
            )
        self.session.commit()

        overview = get_dashboard_overview(range_key="7d", platform="android", session=self.session)
        # UI: 上一周期 1/1 PASS (100%)，本周期 1(原PASS)+3(flaky PASS) / 3(原)+5(flaky) = 4/8 = 50% -> delta = -50.0
        self.assertEqual(overview.kpis.pass_rate_delta, -50.0)
        # API: 上一周期 1/2 (50%)，本周期 1/1 (100%) -> delta = +50.0
        self.assertEqual(overview.api_automation.pass_rate_delta, 50.0)

        # 资产摘要（不含任何设备指标）
        self.assertEqual(overview.asset_summary.ui_cases, 1)
        self.assertEqual(overview.asset_summary.ui_scenarios, 3)
        self.assertEqual(overview.asset_summary.api_definitions, 1)
        self.assertEqual(overview.asset_summary.api_scenarios, 1)
        self.assertEqual(overview.asset_summary.packages, 1)
        self.assertEqual(overview.asset_summary.active_tasks, 3)
        self.assertEqual(overview.asset_summary.total_tasks, 3)

        # Flaky 榜单应包含抖动场景及 latest_execution_id，且受 platform 过滤控制
        self.assertGreaterEqual(len(overview.flaky_scenarios), 1)
        self.assertEqual(overview.flaky_scenarios[0].scenario_name, "抖动场景")
        self.assertIsNotNone(overview.flaky_scenarios[0].latest_execution_id)
        ios_after = get_dashboard_overview(range_key="7d", platform="ios", session=self.session)
        self.assertEqual(ios_after.flaky_scenarios, [])

    def test_dashboard_special_tests_running_breakdown_and_alerts(self):
        now = datetime.now()
        # 1. Fastbot 探索任务（含崩溃与运行中） + Fluency 会话
        fb_done = FastbotTask(
            package_name="com.example.shop",
            device_serial="android-01",
            status="COMPLETED",
            total_crashes=2,
            total_anrs=1,
            created_at=now - timedelta(hours=5),
            started_at=now - timedelta(hours=5),
            finished_at=now - timedelta(hours=4, minutes=50),
        )
        fb_running = FastbotTask(
            package_name="com.example.pay",
            device_serial="android-01",
            status="RUNNING",
            created_at=now - timedelta(minutes=3),
            started_at=now - timedelta(minutes=3),
        )
        fb_fluency = FastbotTask(
            package_name="com.example.feed",
            device_serial="android-01",
            status="COMPLETED",
            created_at=now - timedelta(hours=8),
        )
        # 2. Startup 任务：1 条 Android 慢启动已完成，1 条 iOS 运行中
        st_android = FastbotTask(
            package_name="com.example.launch",
            device_serial="android-01",
            status="COMPLETED",
            created_at=now - timedelta(hours=2),
            started_at=now - timedelta(hours=2),
            finished_at=now - timedelta(hours=1, minutes=58),
        )
        st_ios = FastbotTask(
            package_name="com.example.ioslaunch",
            device_serial="ios-01",
            status="RUNNING",
            created_at=now - timedelta(minutes=1),
        )
        self.session.add_all([fb_done, fb_running, fb_fluency, st_android, st_ios])
        self.session.commit()
        for obj in [fb_done, fb_running, fb_fluency, st_android, st_ios]:
            self.session.refresh(obj)

        self.session.add_all([
            FastbotReport(task_id=fb_done.id, summary='{"avg_fps": 55}'),
            FastbotReport(task_id=fb_fluency.id, summary='{"session_type": "fluency_manual"}'),
            FastbotReport(task_id=st_android.id, summary='{"session_type": "startup", "slow_count": 3, "platform": "android"}'),
            StartupExecution(
                task_id=st_android.id,
                run_id="run-st-android",
                request_key="req-st-android",
                owner_id=1,
                node_owner_id=1,
                device_serial="android-01",
                platform="android",
                config_digest="digest-android",
                status="COMPLETED",
                queue_expires_at=now + timedelta(hours=1),
            ),
            StartupExecution(
                task_id=st_ios.id,
                run_id="run-st-ios",
                request_key="req-st-ios",
                owner_id=1,
                node_owner_id=1,
                device_serial="ios-01",
                platform="ios",
                config_digest="digest-ios",
                status="RUNNING",
                queue_expires_at=now + timedelta(hours=1),
            ),
        ])

        # 3. 视觉兼容性任务：1 个异常完成、1 个运行中
        self.session.add_all([
            CompatibilityRun(
                name="首页兼容对比",
                package_name="com.example.shop",
                status="FAIL",
                pass_count=4,
                warning_count=1,
                fail_count=2,
                created_at=now - timedelta(hours=6),
                started_at=now - timedelta(hours=6),
                finished_at=now - timedelta(hours=5, minutes=55),
            ),
            CompatibilityRun(
                name="详情页兼容巡检",
                package_name="com.example.shop",
                status="RUNNING",
                created_at=now - timedelta(minutes=2),
                started_at=now - timedelta(minutes=2),
            ),
        ])

        # 4. 接口连续 3 次失败告警 + 1 条运行中
        for idx in range(3):
            self.session.add(
                ApiRun(
                    id=f"api-streak-{idx}",
                    scenario_id=88,
                    scenario_name="核心下单接口",
                    env_name="测试环境",
                    status="FAIL",
                    created_at=now - timedelta(minutes=30 - idx),
                    started_at=now - timedelta(minutes=30 - idx),
                    duration_ms=500,
                )
            )
        self.session.add(
            ApiRun(
                id="api-active-1",
                scenario_id=89,
                scenario_name="支付查询接口",
                env_name="测试环境",
                status="RUNNING",
                created_at=now - timedelta(minutes=1),
                started_at=now - timedelta(minutes=1),
            )
        )
        self.session.commit()

        overview = get_dashboard_overview(range_key="7d", platform="android", session=self.session)
        # 全平台运行中拆解（android 下 Startup 仅 1 条 android 且已结束，iOS 的 running 不计入）
        self.assertEqual(
            overview.kpis.running_breakdown,
            {"ui": 1, "api": 1, "fastbot": 1, "startup": 0, "compatibility": 1},
        )
        self.assertEqual(overview.kpis.total_running, 4)

        fb = overview.special_tests.fastbot
        self.assertEqual(fb.total_tasks, 3)
        self.assertEqual(fb.running_tasks, 1)
        self.assertEqual(fb.total_crashes, 2)
        self.assertEqual(fb.total_anrs, 1)
        self.assertEqual(fb.issue_tasks, 1)
        self.assertEqual(fb.recent_tasks[0].name, "com.example.pay")
        self.assertEqual(fb.recent_tasks[1].name, "com.example.shop")
        self.assertEqual(fb.recent_tasks[1].route, f"/special/fastbot/report/{fb_done.id}")
        self.assertEqual(fb.recent_tasks[2].name, "com.example.feed")
        self.assertEqual(fb.recent_tasks[2].session_type, "fluency")

        st = overview.special_tests.startup
        self.assertEqual(st.total_tasks, 1)
        self.assertEqual(st.running_tasks, 0)
        self.assertEqual(st.slow_count, 3)
        self.assertEqual(st.slow_tasks, 1)
        self.assertEqual(st.recent_tasks[0].metric_text, "慢启动 3 次")

        cm = overview.special_tests.compatibility
        self.assertEqual(cm.total_runs, 2)
        self.assertEqual(cm.running_runs, 1)
        self.assertEqual(cm.fail_runs, 1)
        self.assertEqual(cm.issue_runs, 1)

        alert_map = {a.type: a for a in overview.alerts}
        self.assertIn("api_scenario_consecutive_fail", alert_map)
        self.assertEqual(alert_map["api_scenario_consecutive_fail"].route, "/execution/reports/api/api-streak-2")
        self.assertIn("fastbot_crash_anr", alert_map)
        self.assertIn("startup_slow", alert_map)
        self.assertIn("compatibility_abnormal", alert_map)
        for alert in overview.alerts:
            self.assertNotIn("android-01", alert.message)
            self.assertNotIn("Pixel", alert.message)
            self.assertNotIn("device_", alert.type)

        # iOS 平台筛选：兼容性为空，Startup 只含 iOS 运行中任务，Fastbot 不混入 Android 默认任务
        ios_overview = get_dashboard_overview(range_key="7d", platform="ios", session=self.session)
        self.assertEqual(ios_overview.special_tests.compatibility.total_runs, 0)
        self.assertEqual(ios_overview.special_tests.compatibility.running_runs, 0)
        self.assertEqual(ios_overview.special_tests.startup.total_tasks, 1)
        self.assertEqual(ios_overview.special_tests.startup.running_tasks, 1)
        self.assertEqual(ios_overview.special_tests.fastbot.total_tasks, 0)

    def test_dashboard_upcoming_tasks_distinguishes_api_and_fastbot(self):
        now = datetime.now()
        api_sc = ApiScenario(name="用户下单接口回归")
        ui_sc = TestScenario(name="登录UI回归")
        self.session.add_all([api_sc, ui_sc])
        self.session.commit()
        self.session.refresh(api_sc)
        self.session.refresh(ui_sc)

        # 清空已有未来任务，便于精确断言
        for old in self.session.exec(select(ScheduledTask)).all():
            self.session.delete(old)
        self.session.commit()

        self.session.add_all([
            ScheduledTask(
                name="夜间接口定时回归",
                scenario_id=None,
                strategy="DAILY",
                strategy_config=f'{{"_task_type": "api", "api_scenario_id": {api_sc.id}, "hour": 2, "minute": 30}}',
                is_active=True,
                next_run_time=now + timedelta(minutes=10),
            ),
            ScheduledTask(
                name="夜间Monkey探索",
                scenario_id=None,
                strategy="DAILY",
                strategy_config='{"_task_type": "fastbot", "package_name": "com.shop.app", "hour": 3, "minute": 0}',
                is_active=True,
                next_run_time=now + timedelta(minutes=20),
            ),
            ScheduledTask(
                name="晨间UI巡检",
                scenario_id=ui_sc.id,
                strategy="DAILY",
                strategy_config='{"_task_type": "ui", "hour": 8, "minute": 0}',
                is_active=True,
                next_run_time=now + timedelta(minutes=30),
            ),
        ])
        self.session.commit()

        overview = get_dashboard_overview(range_key="7d", platform="all", limit_tasks=10, session=self.session)
        self.assertEqual(len(overview.upcoming_tasks), 3)
        self.assertEqual(overview.upcoming_tasks[0].task_type, "api")
        self.assertEqual(overview.upcoming_tasks[0].scenario_name, "用户下单接口回归")
        self.assertEqual(overview.upcoming_tasks[1].task_type, "fastbot")
        self.assertEqual(overview.upcoming_tasks[1].scenario_name, "com.shop.app")
        self.assertEqual(overview.upcoming_tasks[2].task_type, "ui")
        self.assertEqual(overview.upcoming_tasks[2].scenario_name, "登录UI回归")


if __name__ == "__main__":
    unittest.main()
