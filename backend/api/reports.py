from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timedelta
from collections import defaultdict
from types import SimpleNamespace
import json
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_
from sqlmodel import Session, col, select, func, desc
from ..database import get_session
from ..models import (
    ApiDefinition,
    ApiRun,
    ApiScenario,
    AppPackage,
    CompatibilityRun,
    FastbotReport,
    FastbotTask,
    ScheduledTask,
    StartupExecution,
    TestCase,
    TestExecution,
    TestResult,
    TestScenario,
    User,
)
from pydantic import BaseModel, Field
from backend.scheduler_service import SchedulerService

from backend.utils.pydantic_compat import dump_model
from backend.paths import project_path, project_relative_path
from backend.flaky_analysis import (
    DEFAULT_MIN_SAMPLES,
    ExecutionCompareError,
    build_execution_compare,
    compute_flaky_report,
)

router = APIRouter()
REPORT_ASSET_ANCHORS = ("reports", "screenshots", "fastbot")

# --- Schemas for Response ---

class TestResultRead(BaseModel):
    id: int
    step_name: str
    step_order: int
    status: str
    error_message: Optional[str] = None
    screenshot_path: Optional[str] = None
    ui_hierarchy: Optional[str] = None
    report_display: Optional[Dict[str, Any]] = None
    duration: float

class TestExecutionRead(BaseModel):
    id: int
    scenario_id: int
    scenario_name: str
    executor_id: Optional[int] = None
    executor_name: Optional[str] = None
    start_time: datetime
    end_time: Optional[datetime] = None
    status: str
    device_serial: Optional[str] = None
    platform: Optional[str] = None
    device_info: Optional[str] = None
    duration: Optional[float] = None # Calculated duration in seconds
    batch_id: Optional[str] = None
    batch_name: Optional[str] = None
    run_source: Optional[str] = None # app | platform
    env_id: Optional[int] = None

    def __init__(self, **data):
        super().__init__(**data)
        if self.start_time and self.end_time:
            self.duration = (self.end_time - self.start_time).total_seconds()

class TestExecutionDetail(TestExecutionRead):
    steps: List[TestResultRead] = []

class PaginatedTestExecutionRead(BaseModel):
    total: int
    items: List[TestExecutionRead]


class BatchDeleteReportsRequest(BaseModel):
    execution_ids: List[int] = []
    batch_ids: List[str] = []


from sqlalchemy import case

class FailingScenario(BaseModel):
    id: int
    name: str
    fail_count: int
    fail_rate: float
    total_count: int = 0
    latest_failed_execution_id: Optional[int] = None

class DashboardStats(BaseModel):
    total_executions: int
    pass_rate: float
    avg_duration: float # seconds
    top_failed_scenarios: List[FailingScenario] = []


class DashboardKpis(BaseModel):
    total_executions: int
    pass_rate: float
    failed_scenarios: int
    avg_duration: float
    running_executions: int
    idle_devices: int = 0
    active_tasks: int
    pass_rate_delta: Optional[float] = None
    total_running: int = 0
    running_breakdown: Dict[str, int] = Field(default_factory=dict)
    alert_count: int = 0
    issue_count: int = 0
    issue_breakdown: Dict[str, int] = Field(default_factory=dict)


class DashboardTrendPoint(BaseModel):
    date: str
    total: int
    pass_count: int
    fail_count: int
    warning_count: int
    running_count: int


class DashboardStatusDistributionItem(BaseModel):
    status: str
    count: int


class DashboardAlert(BaseModel):
    type: str
    level: str
    title: str
    message: str
    route: Optional[str] = None
    category: Optional[str] = None


class DashboardTaskItem(BaseModel):
    id: int
    name: str
    scenario_name: str
    next_run_time: datetime
    formatted_schedule: str
    task_type: str = "ui"


class DashboardApiRecentRun(BaseModel):
    id: str
    scenario_name: str
    env_name: str
    status: str
    start_time: Optional[datetime] = None
    duration: float  # seconds, same unit as device executions


class DashboardApiAutomation(BaseModel):
    """Interface automation runs are a separate record family (ApiRun), so they
    get their own block rather than being folded into UI KPIs."""
    total_runs: int
    completed_runs: int
    pass_rate: float
    pass_rate_delta: Optional[float] = None
    failed_runs: int
    running_runs: int
    avg_duration: float
    trend: List[DashboardTrendPoint] = []
    recent_runs: List[DashboardApiRecentRun] = []


class DashboardSpecialRecentItem(BaseModel):
    id: int
    name: str
    status: str
    session_type: Optional[str] = None
    metric_text: str = ""
    report_ready: bool = True
    created_at: Optional[datetime] = None
    duration: Optional[float] = None
    route: str


class DashboardFastbotSummary(BaseModel):
    total_tasks: int = 0
    running_tasks: int = 0
    completed_tasks: int = 0
    failed_tasks: int = 0
    total_crashes: int = 0
    total_anrs: int = 0
    issue_tasks: int = 0
    recent_tasks: List[DashboardSpecialRecentItem] = Field(default_factory=list)


class DashboardStartupSummary(BaseModel):
    total_tasks: int = 0
    running_tasks: int = 0
    completed_tasks: int = 0
    failed_tasks: int = 0
    slow_count: int = 0
    slow_tasks: int = 0
    issue_tasks: int = 0
    recent_tasks: List[DashboardSpecialRecentItem] = Field(default_factory=list)


class DashboardCompatibilitySummary(BaseModel):
    total_runs: int = 0
    running_runs: int = 0
    pass_runs: int = 0
    warning_runs: int = 0
    fail_runs: int = 0
    issue_runs: int = 0
    recent_runs: List[DashboardSpecialRecentItem] = Field(default_factory=list)


class DashboardSpecialTests(BaseModel):
    fastbot: DashboardFastbotSummary = Field(default_factory=DashboardFastbotSummary)
    startup: DashboardStartupSummary = Field(default_factory=DashboardStartupSummary)
    compatibility: DashboardCompatibilitySummary = Field(default_factory=DashboardCompatibilitySummary)


class DashboardAssetSummary(BaseModel):
    ui_cases: int = 0
    ui_scenarios: int = 0
    api_definitions: int = 0
    api_scenarios: int = 0
    packages: int = 0
    active_tasks: int = 0
    total_tasks: int = 0


# --- Flaky 分析 / 执行对比 Schemas ---

class FlakyScenarioItem(BaseModel):
    scenario_id: int
    scenario_name: str
    total: int
    pass_count: int
    fail_count: int
    pass_rate: float
    flip_count: int
    flip_rate: float
    score: float
    last_status: str
    last_time: Optional[datetime] = None
    latest_execution_id: Optional[int] = None


class DashboardOverview(BaseModel):
    range: str
    platform: str
    generated_at: datetime
    kpis: DashboardKpis
    trend: List[DashboardTrendPoint] = []
    status_distribution: List[DashboardStatusDistributionItem] = []
    top_failed_scenarios: List[FailingScenario] = []
    flaky_scenarios: List[FlakyScenarioItem] = Field(default_factory=list)
    alerts: List[DashboardAlert] = []
    recent_executions: List[TestExecutionRead] = []
    upcoming_tasks: List[DashboardTaskItem] = []
    api_automation: Optional[DashboardApiAutomation] = None
    special_tests: DashboardSpecialTests = Field(default_factory=DashboardSpecialTests)
    asset_summary: DashboardAssetSummary = Field(default_factory=DashboardAssetSummary)


class FlakyStepItem(BaseModel):
    scenario_id: int
    scenario_name: str
    step_order: int
    step_name: str
    total: int
    pass_count: int
    fail_count: int
    flip_count: int
    score: float
    last_status: str


class FlakyReport(BaseModel):
    days: int
    min_samples: int
    generated_at: datetime
    total_scenarios: int
    items: List[FlakyScenarioItem] = []
    step_items: List[FlakyStepItem] = []


class CompareExecutionMeta(BaseModel):
    id: int
    status: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    duration: Optional[float] = None  # seconds
    device_serial: Optional[str] = None
    device_info: Optional[str] = None
    platform: Optional[str] = None
    executor_name: Optional[str] = None
    batch_name: Optional[str] = None


class CompareStepSide(BaseModel):
    id: Optional[int] = None
    step_name: str
    status: str
    duration: float = 0.0  # milliseconds
    error_message: Optional[str] = None
    error_code: Optional[str] = None
    suggestion: Optional[str] = None
    display_text: Optional[str] = None


class CompareStepRow(BaseModel):
    step_order: int
    step_name: str
    change: str  # regressed | fixed | still-failing | unchanged | added | removed
    name_changed: bool = False
    duration_delta: Optional[float] = None  # milliseconds (target - base)
    base: Optional[CompareStepSide] = None
    target: Optional[CompareStepSide] = None


class CompareSummary(BaseModel):
    regressed: int = 0
    fixed: int = 0
    still_failing: int = 0
    unchanged: int = 0
    added: int = 0
    removed: int = 0


class ExecutionCompareResult(BaseModel):
    scenario_id: int
    scenario_name: str
    base: CompareExecutionMeta
    target: CompareExecutionMeta
    duration_delta: Optional[float] = None  # seconds (target - base)
    summary: CompareSummary
    steps: List[CompareStepRow] = []


# --- API Endpoints ---

ALERT_FAIL_STATUSES = {"FAIL", "WARNING", "ERROR"}
COMPLETED_STATUSES = {"PASS", "FAIL", "WARNING", "ERROR", "ABORTED"}


def _normalize_report_asset_path(path: Optional[str]) -> Optional[str]:
    raw_path = str(path or "").strip()
    if not raw_path:
        return None

    normalized = project_relative_path(raw_path, anchors=REPORT_ASSET_ANCHORS)
    normalized = str(normalized or "").strip().replace("\\", "/").lstrip("/")
    if normalized == "reports":
        return None
    if normalized.startswith("reports/"):
        normalized = normalized[len("reports/") :]
    segments = [segment for segment in normalized.split("/") if segment]
    if any(segment == ".." for segment in segments):
        return None
    return "/".join(segments) or None


def _resolve_report_asset_file(path: Optional[str]) -> Optional[str]:
    normalized = _normalize_report_asset_path(path)
    if not normalized:
        return None

    reports_root = project_path("reports").resolve()
    candidate = (reports_root / normalized).resolve()
    try:
        candidate.relative_to(reports_root)
    except ValueError:
        return None
    return str(candidate)


def _dashboard_window_span(range_key: str) -> timedelta:
    if range_key == "24h":
        return timedelta(hours=24)
    if range_key == "30d":
        return timedelta(days=30)
    # default / 7d
    return timedelta(days=7)


def _dashboard_window_start(range_key: str, now: datetime) -> datetime:
    return now - _dashboard_window_span(range_key)


def _normalize_platform(platform: str) -> str:
    value = (platform or "all").strip().lower()
    return value if value in {"all", "android", "ios"} else "all"


def _calc_pass_rate_delta(
    curr_rate: float,
    has_curr: bool,
    prev_statuses: List[Any],
    completed_statuses: set,
) -> Optional[float]:
    if not has_curr:
        return None
    prev_completed = [
        str(status or "").strip().upper()
        for status in prev_statuses
        if str(status or "").strip().upper() in completed_statuses
    ]
    if not prev_completed:
        return None
    prev_passed = sum(1 for status in prev_completed if status == "PASS")
    prev_rate = round((prev_passed / len(prev_completed)) * 100, 1)
    return round(curr_rate - prev_rate, 1)


def _build_dashboard_trend(
    executions: List[Any],
    range_key: str,
    now: datetime,
) -> List[DashboardTrendPoint]:
    if range_key == "24h":
        total_buckets = 24
        cursor = (now - timedelta(hours=23)).replace(minute=0, second=0, microsecond=0)
        delta = timedelta(hours=1)
        label_fmt = "%m-%d %H:00"
        round_time = lambda dt: dt.replace(minute=0, second=0, microsecond=0)
    else:
        total_days = 30 if range_key == "30d" else 7
        total_buckets = total_days
        cursor = (now - timedelta(days=total_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        delta = timedelta(days=1)
        label_fmt = "%m-%d"
        round_time = lambda dt: dt.replace(hour=0, minute=0, second=0, microsecond=0)

    buckets: Dict[str, Dict[str, int]] = {}
    labels: Dict[str, str] = {}
    for i in range(total_buckets):
        bucket_dt = cursor + i * delta
        key = bucket_dt.isoformat()
        labels[key] = bucket_dt.strftime(label_fmt)
        buckets[key] = {
            "total": 0,
            "pass_count": 0,
            "fail_count": 0,
            "warning_count": 0,
            "running_count": 0,
        }

    for execution in executions:
        if not execution.start_time:
            continue
        rounded = round_time(execution.start_time)
        key = rounded.isoformat()
        if key not in buckets:
            continue
        bucket = buckets[key]
        bucket["total"] += 1
        status = str(execution.status or "").upper()
        if status == "PASS":
            bucket["pass_count"] += 1
        elif status in {"FAIL", "ERROR"}:
            bucket["fail_count"] += 1
        elif status == "WARNING":
            bucket["warning_count"] += 1
        elif status == "RUNNING":
            bucket["running_count"] += 1

    points: List[DashboardTrendPoint] = []
    for key in labels:
        item = buckets[key]
        points.append(
            DashboardTrendPoint(
                date=labels[key],
                total=item["total"],
                pass_count=item["pass_count"],
                fail_count=item["fail_count"],
                warning_count=item["warning_count"],
                running_count=item["running_count"],
            )
        )
    return points


def _build_top_failed_scenarios(executions: List[TestExecution], limit: int = 5) -> List[FailingScenario]:
    stats: Dict[int, Dict[str, Any]] = {}
    ordered = sorted(
        executions,
        key=lambda e: (e.start_time or datetime.min, e.id or 0),
        reverse=True,
    )
    for execution in ordered:
        scenario_id = int(execution.scenario_id)
        item = stats.setdefault(
            scenario_id,
            {
                "name": execution.scenario_name or f"Scenario#{scenario_id}",
                "total": 0,
                "fail_count": 0,
                "latest_failed_execution_id": None,
            },
        )
        status = str(execution.status or "").upper()
        if status in COMPLETED_STATUSES:
            item["total"] = int(item["total"]) + 1
        if status in ALERT_FAIL_STATUSES:
            item["fail_count"] = int(item["fail_count"]) + 1
            if item["latest_failed_execution_id"] is None and execution.id is not None:
                item["latest_failed_execution_id"] = int(execution.id)

    failed_list: List[FailingScenario] = []
    for scenario_id, item in stats.items():
        fail_count = int(item["fail_count"])
        total = int(item["total"])
        if fail_count <= 0:
            continue
        fail_rate = round((fail_count / total) * 100, 1) if total > 0 else 100.0
        failed_list.append(
            FailingScenario(
                id=scenario_id,
                name=str(item["name"]),
                fail_count=fail_count,
                fail_rate=fail_rate,
                total_count=total,
                latest_failed_execution_id=item["latest_failed_execution_id"],
            )
        )

    failed_list.sort(key=lambda x: (x.fail_count, x.fail_rate), reverse=True)
    return failed_list[:limit]


API_RUN_COMPLETED = {"PASS", "FAIL", "ERROR", "ABORTED"}
API_RUN_ACTIVE = {"QUEUED", "RUNNING"}
FASTBOT_ACTIVE_STATUSES = {"PENDING", "RUNNING", "QUEUED", "CLAIMED"}
FASTBOT_FAIL_STATUSES = {"FAILED", "FAIL", "ERROR"}
COMPAT_ACTIVE_STATUSES = {"PENDING", "RUNNING", "QUEUED"}
COMPAT_FAIL_STATUSES = {"FAIL", "ERROR"}


def _safe_json_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _extract_startup_slow_count(summary: Dict[str, Any]) -> int:
    raw = summary.get("slow_count")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return max(0, int(raw))
    aggregate = summary.get("startup_aggregate")
    if not isinstance(aggregate, dict):
        return 0
    total = 0
    for mode_stats in aggregate.values():
        if not isinstance(mode_stats, dict):
            continue
        mode_slow = mode_stats.get("slow_count")
        if isinstance(mode_slow, (int, float)) and not isinstance(mode_slow, bool):
            total += max(0, int(mode_slow))
    return total


def _get_startup_runtime_task_ids() -> set:
    try:
        from backend.api.fastbot import _startup_task_ids
        return set(_startup_task_ids)
    except Exception:
        return set()


def _build_special_tests(
    session: Session,
    window_start: datetime,
    normalized_platform: str,
) -> Tuple[DashboardSpecialTests, Dict[str, Any]]:
    startup_exec_rows = session.exec(
        select(StartupExecution.task_id, StartupExecution.platform, StartupExecution.status)
    ).all()
    startup_exec_map: Dict[int, Tuple[str, str]] = {
        int(task_id): (
            str(plat or "android").strip().lower() or "android",
            str(status or "").strip().upper(),
        )
        for task_id, plat, status in startup_exec_rows
        if task_id is not None
    }
    startup_task_ids = _get_startup_runtime_task_ids()

    fastbot_tasks = session.exec(
        select(FastbotTask)
        .where(
            or_(
                FastbotTask.created_at >= window_start,
                col(FastbotTask.status).in_(FASTBOT_ACTIVE_STATUSES),
            )
        )
        .order_by(desc(FastbotTask.created_at), desc(FastbotTask.id))
    ).all()

    task_ids = [t.id for t in fastbot_tasks if t.id is not None]
    summary_by_task: Dict[int, Optional[str]] = {}
    if task_ids:
        report_rows = session.exec(
            select(FastbotReport.task_id, FastbotReport.summary).where(
                col(FastbotReport.task_id).in_(task_ids)
            )
        ).all()
        summary_by_task = {int(tid): raw_summary for tid, raw_summary in report_rows if tid is not None}

    fastbot_summary = DashboardFastbotSummary()
    startup_summary = DashboardStartupSummary()
    fastbot_crash_samples: List[str] = []
    fastbot_crash_route: Optional[str] = None
    startup_slow_samples: List[str] = []
    startup_slow_route: Optional[str] = None

    for task in fastbot_tasks:
        tid = task.id
        summary_text = summary_by_task.get(tid)
        report_ready = tid in summary_by_task
        summary = _safe_json_dict(summary_text)
        cmd_platform, cmd_status = startup_exec_map.get(tid, (None, ""))
        is_startup = (
            (tid in startup_exec_map)
            or (tid in startup_task_ids)
            or (summary.get("session_type") == "startup")
        )

        if is_startup:
            task_platform = str(
                cmd_platform
                or summary.get("platform")
                or (summary.get("startup_config") or {}).get("platform")
                or "android"
            ).strip().lower() or "android"
        else:
            task_platform = str(summary.get("platform") or "android").strip().lower() or "android"

        if normalized_platform != "all" and task_platform != normalized_platform:
            continue

        effective_status = str(task.status or cmd_status or "PENDING").strip().upper()
        if effective_status == "PENDING" and cmd_status in FASTBOT_ACTIVE_STATUSES:
            effective_status = cmd_status
        is_running = effective_status in FASTBOT_ACTIVE_STATUSES
        in_window = bool(task.created_at and task.created_at >= window_start)
        duration = (
            round((task.finished_at - task.started_at).total_seconds(), 1)
            if task.started_at and task.finished_at
            else None
        )

        if is_startup:
            if is_running:
                startup_summary.running_tasks += 1
            if not in_window:
                continue
            startup_summary.total_tasks += 1
            if effective_status == "COMPLETED":
                startup_summary.completed_tasks += 1
            elif effective_status in FASTBOT_FAIL_STATUSES:
                startup_summary.failed_tasks += 1

            slow_count = _extract_startup_slow_count(summary)
            startup_summary.slow_count += slow_count
            if slow_count > 0:
                startup_summary.slow_tasks += 1
            if effective_status in FASTBOT_FAIL_STATUSES or slow_count > 0:
                startup_summary.issue_tasks += 1

            route = (
                f"/special/fastbot/report/{tid}"
                if (report_ready or effective_status == "COMPLETED" or effective_status in FASTBOT_FAIL_STATUSES or effective_status == "ABORTED")
                else "/execution/reports?tab=startup"
            )
            if slow_count > 0:
                if task.package_name and task.package_name not in startup_slow_samples and len(startup_slow_samples) < 3:
                    startup_slow_samples.append(task.package_name)
                if not startup_slow_route:
                    startup_slow_route = route

            if slow_count > 0:
                metric_text = f"慢启动 {slow_count} 次"
            elif effective_status in FASTBOT_FAIL_STATUSES:
                metric_text = "执行失败"
            elif is_running:
                metric_text = "运行中"
            elif effective_status == "ABORTED":
                metric_text = "已终止"
            else:
                metric_text = "全部达标"

            if len(startup_summary.recent_tasks) < 3 and tid is not None:
                startup_summary.recent_tasks.append(
                    DashboardSpecialRecentItem(
                        id=int(tid),
                        name=task.package_name or "未知应用",
                        status=effective_status,
                        session_type="startup",
                        metric_text=metric_text,
                        report_ready=bool(report_ready),
                        created_at=task.created_at,
                        duration=duration,
                        route=route,
                    )
                )
        else:
            if is_running:
                fastbot_summary.running_tasks += 1
            if not in_window:
                continue
            fastbot_summary.total_tasks += 1
            if effective_status == "COMPLETED":
                fastbot_summary.completed_tasks += 1
            elif effective_status in FASTBOT_FAIL_STATUSES:
                fastbot_summary.failed_tasks += 1

            crashes = int(task.total_crashes or 0)
            anrs = int(task.total_anrs or 0)
            fastbot_summary.total_crashes += crashes
            fastbot_summary.total_anrs += anrs
            if effective_status in FASTBOT_FAIL_STATUSES or crashes > 0 or anrs > 0:
                fastbot_summary.issue_tasks += 1

            raw_session_type = str(summary.get("session_type") or "")
            item_session_type = "fluency" if raw_session_type == "fluency_manual" else "fastbot"
            route = f"/special/fastbot/report/{tid}" if report_ready else "/execution/reports?tab=fastbot"
            if crashes > 0 or anrs > 0:
                if task.package_name and task.package_name not in fastbot_crash_samples and len(fastbot_crash_samples) < 3:
                    fastbot_crash_samples.append(task.package_name)
                if not fastbot_crash_route:
                    fastbot_crash_route = route

            metric_parts = []
            if crashes > 0:
                metric_parts.append(f"{crashes} Crash")
            if anrs > 0:
                metric_parts.append(f"{anrs} ANR")
            if metric_parts:
                metric_text = " · ".join(metric_parts)
            elif effective_status in FASTBOT_FAIL_STATUSES:
                metric_text = "执行失败"
            elif is_running:
                metric_text = "运行中"
            elif effective_status == "ABORTED":
                metric_text = "已终止"
            else:
                metric_text = "无异常"

            if len(fastbot_summary.recent_tasks) < 3 and tid is not None:
                fastbot_summary.recent_tasks.append(
                    DashboardSpecialRecentItem(
                        id=int(tid),
                        name=task.package_name or "未知应用",
                        status=effective_status,
                        session_type=item_session_type,
                        metric_text=metric_text,
                        report_ready=bool(report_ready),
                        created_at=task.created_at,
                        duration=duration,
                        route=route,
                    )
                )

    compat_summary = DashboardCompatibilitySummary()
    compat_issue_samples: List[str] = []
    compat_issue_route: Optional[str] = None
    if normalized_platform != "ios":
        compat_rows = session.exec(
            select(CompatibilityRun)
            .where(
                or_(
                    CompatibilityRun.created_at >= window_start,
                    col(CompatibilityRun.status).in_(COMPAT_ACTIVE_STATUSES),
                )
            )
            .order_by(desc(CompatibilityRun.created_at), desc(CompatibilityRun.id))
        ).all()
        for run in compat_rows:
            status = str(run.status or "PENDING").strip().upper()
            is_running = status in COMPAT_ACTIVE_STATUSES
            if is_running:
                compat_summary.running_runs += 1
            if not run.created_at or run.created_at < window_start:
                continue
            compat_summary.total_runs += 1
            if status == "PASS":
                compat_summary.pass_runs += 1
            elif status == "WARNING":
                compat_summary.warning_runs += 1
            elif status in COMPAT_FAIL_STATUSES:
                compat_summary.fail_runs += 1

            pass_cnt = int(run.pass_count or 0)
            warn_cnt = int(run.warning_count or 0)
            fail_cnt = int(run.fail_count or 0)
            is_issue = status in {"FAIL", "ERROR", "WARNING"} or fail_cnt > 0 or warn_cnt > 0
            route = f"/execution/reports/compatibility/{run.id}"
            if is_issue:
                compat_summary.issue_runs += 1
                if run.name and run.name not in compat_issue_samples and len(compat_issue_samples) < 3:
                    compat_issue_samples.append(run.name)
                if not compat_issue_route:
                    compat_issue_route = route

            duration = (
                round((run.finished_at - run.started_at).total_seconds(), 1)
                if run.started_at and run.finished_at
                else None
            )
            metric_text = "运行中" if is_running else f"通过 {pass_cnt} · 告警 {warn_cnt} · 失败 {fail_cnt}"
            if len(compat_summary.recent_runs) < 3 and run.id is not None:
                compat_summary.recent_runs.append(
                    DashboardSpecialRecentItem(
                        id=int(run.id),
                        name=run.name or f"兼容性任务 #{run.id}",
                        status=status,
                        session_type=run.compare_mode,
                        metric_text=metric_text,
                        report_ready=not is_running,
                        created_at=run.created_at,
                        duration=duration,
                        route=route,
                    )
                )

    return (
        DashboardSpecialTests(
            fastbot=fastbot_summary,
            startup=startup_summary,
            compatibility=compat_summary,
        ),
        {
            "fastbot_crash_samples": fastbot_crash_samples,
            "fastbot_crash_route": fastbot_crash_route,
            "startup_slow_samples": startup_slow_samples,
            "startup_slow_route": startup_slow_route,
            "compat_issue_samples": compat_issue_samples,
            "compat_issue_route": compat_issue_route,
        },
    )


def _build_api_automation(
    session: Session,
    window_start: datetime,
    range_key: str,
    now: datetime,
    limit_recent: int,
) -> Tuple[DashboardApiAutomation, List[ApiRun]]:
    """Summarise ApiRun records for the same window as the UI KPIs.

    The platform filter is a mobile OS concept and does not apply here. ApiRun ids
    live in their own scenario id space, so they are summarized in their own block.
    """
    runs = session.exec(select(ApiRun).where(ApiRun.created_at >= window_start)).all()
    completed = [run for run in runs if run.status in API_RUN_COMPLETED]
    passed = sum(1 for run in completed if run.status == "PASS")
    curr_pass_rate = round(passed / len(completed) * 100, 1) if completed else 0.0
    durations = [run.duration_ms / 1000 for run in completed if run.duration_ms]
    running = int(session.exec(select(func.count(ApiRun.id)).where(ApiRun.status.in_(API_RUN_ACTIVE))).one() or 0)

    prev_start = window_start - _dashboard_window_span(range_key)
    prev_statuses = session.exec(
        select(ApiRun.status).where(
            ApiRun.created_at >= prev_start,
            ApiRun.created_at < window_start,
        )
    ).all()
    pass_rate_delta = _calc_pass_rate_delta(
        curr_pass_rate,
        bool(completed),
        prev_statuses,
        API_RUN_COMPLETED,
    )

    # The trend builder only reads start_time/status, so adapt the runs to that
    # shape instead of duplicating the bucketing logic.
    adapted = [
        SimpleNamespace(
            start_time=run.started_at or run.created_at,
            status="RUNNING" if run.status in API_RUN_ACTIVE else run.status,
        )
        for run in runs
    ]
    recent = sorted(runs, key=lambda run: run.created_at, reverse=True)[:limit_recent]
    block = DashboardApiAutomation(
        total_runs=len(runs),
        completed_runs=len(completed),
        pass_rate=curr_pass_rate,
        pass_rate_delta=pass_rate_delta,
        failed_runs=sum(1 for run in runs if run.status in {"FAIL", "ERROR"}),
        running_runs=running,
        avg_duration=round(sum(durations) / len(durations), 1) if durations else 0.0,
        trend=_build_dashboard_trend(adapted, range_key, now),
        recent_runs=[
            DashboardApiRecentRun(
                id=run.id,
                scenario_name=run.scenario_name,
                env_name=run.env_name,
                status=run.status,
                start_time=run.started_at or run.created_at,
                duration=(run.duration_ms or 0) / 1000,
            )
            for run in recent
        ],
    )
    return block, runs


def _build_dashboard_alerts(
    session: Session,
    executions: List[TestExecution],
    api_runs: List[ApiRun],
    special_tests: DashboardSpecialTests,
    special_alert_meta: Dict[str, Any],
    now: datetime,
) -> List[DashboardAlert]:
    alerts: List[DashboardAlert] = []

    # 1. UI 连续失败场景告警
    per_scenario = defaultdict(list)
    for execution in sorted(executions, key=lambda e: (e.start_time or datetime.min, e.id or 0), reverse=True):
        per_scenario[execution.scenario_id].append(execution)

    consecutive_items = []
    for scenario_id, items in per_scenario.items():
        streak = 0
        for execution in items:
            status = str(execution.status or "").upper()
            if status in ALERT_FAIL_STATUSES:
                streak += 1
            elif status in COMPLETED_STATUSES:
                break
        if streak >= 3:
            scenario_name = items[0].scenario_name if items else f"Scenario#{scenario_id}"
            latest_id = items[0].id if items and items[0].id is not None else None
            consecutive_items.append((streak, scenario_name, latest_id))

    consecutive_items.sort(key=lambda x: x[0], reverse=True)
    for streak, scenario_name, latest_id in consecutive_items[:3]:
        alerts.append(
            DashboardAlert(
                type="scenario_consecutive_fail",
                level="danger",
                category="ui",
                title=f"{scenario_name} 连续失败",
                message=f"近窗口内连续 {streak} 次失败/告警，请优先排查。",
                route=f"/execution/reports/{latest_id}" if latest_id else "/execution/reports",
            )
        )

    # 2. 接口自动化连续失败告警
    per_api_scenario = defaultdict(list)
    for run in sorted(api_runs, key=lambda r: (r.started_at or r.created_at or datetime.min), reverse=True):
        if run.scenario_id is not None:
            per_api_scenario[int(run.scenario_id)].append(run)

    api_consecutive = []
    for scenario_id, items in per_api_scenario.items():
        streak = 0
        for run in items:
            status = str(run.status or "").upper()
            if status in {"FAIL", "ERROR"}:
                streak += 1
            elif status in API_RUN_COMPLETED:
                break
        if streak >= 3:
            scenario_name = items[0].scenario_name if items else f"接口场景#{scenario_id}"
            latest_id = items[0].id if items else None
            api_consecutive.append((streak, scenario_name, latest_id))

    api_consecutive.sort(key=lambda x: x[0], reverse=True)
    for streak, scenario_name, latest_id in api_consecutive[:3]:
        alerts.append(
            DashboardAlert(
                type="api_scenario_consecutive_fail",
                level="danger",
                category="api",
                title=f"接口场景 {scenario_name} 连续失败",
                message=f"近窗口内连续 {streak} 次接口执行失败，请及时排查。",
                route=f"/execution/reports/api/{latest_id}" if latest_id else "/execution/reports?tab=api",
            )
        )

    # 3. 专项测试异常告警（不含任何设备信息）
    fb = special_tests.fastbot
    if fb.total_crashes + fb.total_anrs > 0:
        samples = special_alert_meta.get("fastbot_crash_samples") or []
        sample_text = f"涉及应用：{'、'.join(samples)}，" if samples else ""
        alerts.append(
            DashboardAlert(
                type="fastbot_crash_anr",
                level="danger",
                category="fastbot",
                title=f"智能探索异常（Crash {fb.total_crashes} / ANR {fb.total_anrs}）",
                message=f"{sample_text}近窗口共 {fb.issue_tasks} 个异常任务，建议查看堆栈与回放。",
                route=special_alert_meta.get("fastbot_crash_route") or "/execution/reports?tab=fastbot",
            )
        )

    st = special_tests.startup
    if st.slow_count > 0:
        samples = special_alert_meta.get("startup_slow_samples") or []
        sample_text = f"涉及应用：{'、'.join(samples)}，" if samples else ""
        alerts.append(
            DashboardAlert(
                type="startup_slow",
                level="warning",
                category="startup",
                title=f"冷热启动超阈值 {st.slow_count} 次",
                message=f"{sample_text}共 {st.slow_tasks} 个任务存在慢启动样本。",
                route=special_alert_meta.get("startup_slow_route") or "/execution/reports?tab=startup",
            )
        )

    compat = special_tests.compatibility
    if compat.issue_runs > 0:
        samples = special_alert_meta.get("compat_issue_samples") or []
        sample_text = f"，示例：{'、'.join(samples)}" if samples else ""
        alerts.append(
            DashboardAlert(
                type="compatibility_abnormal",
                level="danger" if compat.fail_runs > 0 else "warning",
                category="compatibility",
                title=f"视觉兼容性异常 {compat.issue_runs} 项",
                message=f"失败 {compat.fail_runs} · 告警 {compat.warning_runs}{sample_text}",
                route=special_alert_meta.get("compat_issue_route") or "/execution/reports?tab=compatibility",
            )
        )

    # 4. 定时任务调度告警
    active_tasks = session.exec(
        select(ScheduledTask).where(ScheduledTask.is_active == True)
    ).all()
    missing_next_run = [t for t in active_tasks if t.next_run_time is None]
    if missing_next_run:
        sample = "、".join([t.name for t in missing_next_run[:3]])
        alerts.append(
            DashboardAlert(
                type="task_missing_next_run",
                level="danger",
                category="schedule",
                title=f"异常任务 {len(missing_next_run)} 个",
                message=f"已启用但无下次触发时间，示例：{sample}",
                route="/execution/tasks",
            )
        )

    overdue_tasks = []
    for task in active_tasks:
        if not task.next_run_time:
            continue
        reference_now = datetime.now(task.next_run_time.tzinfo) if task.next_run_time.tzinfo else now
        overdue_threshold = reference_now - timedelta(minutes=5)
        if task.next_run_time < overdue_threshold:
            overdue_tasks.append(task)
    if overdue_tasks:
        sample = "、".join([t.name for t in overdue_tasks[:3]])
        alerts.append(
            DashboardAlert(
                type="task_overdue",
                level="warning",
                category="schedule",
                title=f"超时未触发任务 {len(overdue_tasks)} 个",
                message=f"下次触发时间已过 5 分钟以上，示例：{sample}",
                route="/execution/tasks",
            )
        )

    severity_rank = {"danger": 0, "warning": 1, "info": 2}
    alerts.sort(key=lambda item: severity_rank.get(item.level, 3))
    return alerts[:8]


def _build_upcoming_tasks(
    session: Session,
    now: datetime,
    limit: int,
) -> List[DashboardTaskItem]:
    tasks = session.exec(
        select(ScheduledTask).where(
            ScheduledTask.is_active == True,
            ScheduledTask.next_run_time != None,
        )
    ).all()
    filtered = []
    for task in tasks:
        next_run = task.next_run_time
        if not next_run:
            continue
        reference_now = datetime.now(next_run.tzinfo) if next_run.tzinfo else now
        if next_run >= reference_now:
            filtered.append(task)
    filtered.sort(key=lambda t: t.next_run_time)
    tasks = filtered[:limit]
    if not tasks:
        return []

    parsed_configs: List[Tuple[ScheduledTask, Dict[str, Any], str]] = []
    ui_scenario_ids: List[int] = []
    api_scenario_ids: List[int] = []

    for task in tasks:
        strategy_config = _safe_json_dict(task.strategy_config)
        default_type = "ui" if task.scenario_id is not None else "fastbot"
        raw_type = str(strategy_config.get("_task_type") or default_type).strip().lower()
        task_type = raw_type if raw_type in {"ui", "api", "fastbot"} else default_type
        parsed_configs.append((task, strategy_config, task_type))

        if task_type == "api":
            raw_api_sid = strategy_config.get("api_scenario_id")
            try:
                if raw_api_sid not in (None, ""):
                    api_scenario_ids.append(int(raw_api_sid))
            except (TypeError, ValueError):
                pass
        elif task.scenario_id is not None:
            ui_scenario_ids.append(int(task.scenario_id))

    scenario_map: Dict[int, str] = {}
    if ui_scenario_ids:
        scenario_rows = session.exec(select(TestScenario).where(col(TestScenario.id).in_(list(set(ui_scenario_ids))))).all()
        scenario_map = {scenario.id: scenario.name for scenario in scenario_rows}

    api_scenario_map: Dict[int, str] = {}
    if api_scenario_ids:
        api_rows = session.exec(select(ApiScenario).where(col(ApiScenario.id).in_(list(set(api_scenario_ids))))).all()
        api_scenario_map = {scenario.id: scenario.name for scenario in api_rows}

    result: List[DashboardTaskItem] = []
    for task, strategy_config, task_type in parsed_configs:
        if task_type == "api":
            raw_api_sid = strategy_config.get("api_scenario_id")
            try:
                api_sid = int(raw_api_sid) if raw_api_sid not in (None, "") else None
            except (TypeError, ValueError):
                api_sid = None
            target_name = api_scenario_map.get(api_sid, "未知接口场景") if api_sid is not None else "未知接口场景"
        elif task_type == "fastbot":
            target_name = str(strategy_config.get("package_name") or "").strip() or "智能探索"
        else:
            target_name = scenario_map.get(task.scenario_id, "未知场景") if task.scenario_id is not None else "未知场景"

        result.append(
            DashboardTaskItem(
                id=task.id,
                name=task.name,
                scenario_name=target_name,
                next_run_time=task.next_run_time,
                formatted_schedule=SchedulerService.format_schedule(task.strategy, strategy_config),
                task_type=task_type,
            )
        )
    return result


def _build_asset_summary(session: Session, active_tasks: int) -> DashboardAssetSummary:
    ui_cases = int(session.exec(select(func.count(TestCase.id))).one() or 0)
    ui_scenarios = int(session.exec(select(func.count(TestScenario.id))).one() or 0)
    api_definitions = int(session.exec(select(func.count(ApiDefinition.id))).one() or 0)
    api_scenarios = int(session.exec(select(func.count(ApiScenario.id))).one() or 0)
    packages = int(session.exec(select(func.count(AppPackage.id))).one() or 0)
    total_tasks = int(session.exec(select(func.count(ScheduledTask.id))).one() or 0)
    return DashboardAssetSummary(
        ui_cases=ui_cases,
        ui_scenarios=ui_scenarios,
        api_definitions=api_definitions,
        api_scenarios=api_scenarios,
        packages=packages,
        active_tasks=active_tasks,
        total_tasks=total_tasks,
    )


@router.get("/dashboard/overview", response_model=DashboardOverview)
def get_dashboard_overview(
    range_key: str = Query(default="7d", alias="range", pattern="^(24h|7d|30d)$"),
    platform: str = Query(default="all", pattern="^(all|android|ios|ALL|ANDROID|IOS)$"),
    limit_recent: int = Query(default=10, ge=1, le=50),
    limit_tasks: int = Query(default=10, ge=1, le=50),
    session: Session = Depends(get_session),
):
    # Keep function directly callable in unit tests where FastAPI Query defaults
    # may be passed as objects instead of validated primitives.
    range_key = range_key if isinstance(range_key, str) else "7d"
    platform = platform if isinstance(platform, str) else "all"
    limit_recent = limit_recent if isinstance(limit_recent, int) else 10
    limit_tasks = limit_tasks if isinstance(limit_tasks, int) else 10

    now = datetime.now()
    normalized_platform = _normalize_platform(platform)
    window_start = _dashboard_window_start(range_key, now)

    execution_query = select(TestExecution).where(TestExecution.start_time >= window_start)
    if normalized_platform != "all":
        execution_query = execution_query.where(TestExecution.platform == normalized_platform)
    executions = session.exec(execution_query).all()

    completed_executions = [e for e in executions if str(e.status or "").upper() in COMPLETED_STATUSES]
    passed_count = sum(1 for e in completed_executions if str(e.status or "").upper() == "PASS")
    pass_rate = round((passed_count / len(completed_executions)) * 100, 1) if completed_executions else 0.0

    prev_start = window_start - _dashboard_window_span(range_key)
    prev_ui_query = select(TestExecution.status).where(
        TestExecution.start_time >= prev_start,
        TestExecution.start_time < window_start,
    )
    if normalized_platform != "all":
        prev_ui_query = prev_ui_query.where(TestExecution.platform == normalized_platform)
    prev_ui_statuses = session.exec(prev_ui_query).all()
    pass_rate_delta = _calc_pass_rate_delta(
        pass_rate,
        bool(completed_executions),
        prev_ui_statuses,
        COMPLETED_STATUSES,
    )

    failed_scenarios = {
        e.scenario_id
        for e in executions
        if str(e.status or "").upper() in ALERT_FAIL_STATUSES
    }

    durations: List[float] = []
    for execution in completed_executions:
        if execution.start_time and execution.end_time:
            durations.append((execution.end_time - execution.start_time).total_seconds())
        elif execution.duration and execution.duration > 0:
            durations.append(float(execution.duration))
    avg_duration = round(sum(durations) / len(durations), 1) if durations else 0.0

    running_query = select(func.count(TestExecution.id)).where(col(TestExecution.status).in_(["RUNNING", "PENDING"]))
    if normalized_platform != "all":
        running_query = running_query.where(TestExecution.platform == normalized_platform)
    running_executions = int(session.exec(running_query).one() or 0)

    active_tasks = int(session.exec(select(func.count(ScheduledTask.id)).where(ScheduledTask.is_active == True)).one() or 0)

    status_order = ["PASS", "WARNING", "FAIL", "ERROR", "ABORTED", "RUNNING"]
    status_counter = {status: 0 for status in status_order}
    for execution in executions:
        status = str(execution.status or "").upper()
        if status in status_counter:
            status_counter[status] += 1

    status_distribution = [
        DashboardStatusDistributionItem(status=status, count=status_counter[status])
        for status in status_order
    ]

    trend = _build_dashboard_trend(executions, range_key, now)
    top_failed_scenarios = _build_top_failed_scenarios(executions, limit=5)

    api_automation, api_runs = _build_api_automation(session, window_start, range_key, now, limit_recent)
    special_tests, special_alert_meta = _build_special_tests(session, window_start, normalized_platform)
    alerts = _build_dashboard_alerts(
        session,
        executions,
        api_runs,
        special_tests,
        special_alert_meta,
        now,
    )

    running_breakdown = {
        "ui": running_executions,
        "api": api_automation.running_runs,
        "fastbot": special_tests.fastbot.running_tasks,
        "startup": special_tests.startup.running_tasks,
        "compatibility": special_tests.compatibility.running_runs,
    }
    total_running = sum(running_breakdown.values())

    special_issue_count = (
        special_tests.fastbot.issue_tasks
        + special_tests.startup.issue_tasks
        + special_tests.compatibility.issue_runs
    )
    issue_breakdown = {
        "ui": len(failed_scenarios),
        "api": api_automation.failed_runs,
        "special": special_issue_count,
        "alerts": len(alerts),
    }
    issue_count = len(failed_scenarios) + api_automation.failed_runs + special_issue_count

    flaky_days = 7 if range_key in {"24h", "7d"} else 30
    flaky_report = compute_flaky_report(
        session,
        days=flaky_days,
        limit=5,
        include_steps=False,
        platform=normalized_platform,
        now=now,
    )
    flaky_scenarios = [FlakyScenarioItem(**item) for item in flaky_report.get("items", [])]

    recent_query = (
        select(TestExecution, User.full_name, User.username)
        .outerjoin(User, TestExecution.executor_id == User.id)
        .where(TestExecution.start_time >= window_start)
    )
    if normalized_platform != "all":
        recent_query = recent_query.where(TestExecution.platform == normalized_platform)
    recent_rows = session.exec(
        recent_query.order_by(desc(TestExecution.start_time)).limit(limit_recent)
    ).all()

    recent_executions: List[TestExecutionRead] = []
    for execution, full_name, username in recent_rows:
        payload = dump_model(execution)
        payload["executor_name"] = full_name or username or execution.executor_name or "System"
        # 大盘不展示任何设备信息
        payload["device_serial"] = None
        payload["device_info"] = None
        recent_executions.append(TestExecutionRead(**payload))

    upcoming_tasks = _build_upcoming_tasks(session, now, limit_tasks)
    asset_summary = _build_asset_summary(session, active_tasks)

    return DashboardOverview(
        range=range_key,
        platform=normalized_platform,
        generated_at=now,
        kpis=DashboardKpis(
            total_executions=len(executions),
            pass_rate=pass_rate,
            failed_scenarios=len(failed_scenarios),
            avg_duration=avg_duration,
            running_executions=running_executions,
            idle_devices=0,
            active_tasks=active_tasks,
            pass_rate_delta=pass_rate_delta,
            total_running=total_running,
            running_breakdown=running_breakdown,
            alert_count=len(alerts),
            issue_count=issue_count,
            issue_breakdown=issue_breakdown,
        ),
        trend=trend,
        status_distribution=status_distribution,
        top_failed_scenarios=top_failed_scenarios,
        flaky_scenarios=flaky_scenarios,
        alerts=alerts,
        recent_executions=recent_executions,
        upcoming_tasks=upcoming_tasks,
        api_automation=api_automation,
        special_tests=special_tests,
        asset_summary=asset_summary,
    )

@router.get("/executions", response_model=PaginatedTestExecutionRead)
def get_reports(
    skip: int = 0,
    limit: int = 20,
    scenario_id: Optional[int] = None,
    status: Optional[str] = None,
    platform: Optional[str] = None,
    device_serial: Optional[str] = None,
    keyword: Optional[str] = None,
    batch_id: Optional[str] = None,
    session: Session = Depends(get_session)
):
    query = select(TestExecution, User.full_name, User.username).outerjoin(User, TestExecution.executor_id == User.id)
    count_query = select(func.count(TestExecution.id))

    conditions = []
    if scenario_id:
        conditions.append(TestExecution.scenario_id == scenario_id)
    if status and str(status).strip().lower() != 'all':
        normalized_status = str(status).strip().upper()
        if normalized_status == "FAIL":
            conditions.append(col(TestExecution.status).in_(["FAIL", "ERROR"]))
        elif normalized_status == "RUNNING":
            conditions.append(col(TestExecution.status).in_(["RUNNING", "PENDING"]))
        else:
            conditions.append(TestExecution.status == normalized_status)
    if platform and platform != "all":
        conditions.append(TestExecution.platform == platform.lower())
    if device_serial:
        conditions.append(TestExecution.device_serial == device_serial)
    if batch_id:
        conditions.append(TestExecution.batch_id == batch_id)
    if keyword:
        conditions.append(
            or_(
                col(TestExecution.scenario_name).contains(keyword),
                col(TestExecution.batch_name).contains(keyword),
                col(TestExecution.device_info).contains(keyword),
            )
        )

    for condition in conditions:
        query = query.where(condition)
        count_query = count_query.where(condition)

    total = session.exec(count_query).one()

    query = query.order_by(desc(TestExecution.start_time))
    results = session.exec(query.offset(skip).limit(limit)).all()

    response = []
    for execution, f_name, u_name in results:
        data = dump_model(execution)
        data['executor_name'] = f_name or u_name or "System"
        response.append(TestExecutionRead(**data))

    return PaginatedTestExecutionRead(total=total, items=response)


@router.get("/flaky", response_model=FlakyReport)
def get_flaky_report(
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=20, ge=1, le=100),
    min_samples: int = Query(default=DEFAULT_MIN_SAMPLES, ge=2, le=100),
    include_steps: bool = Query(default=True),
    session: Session = Depends(get_session),
):
    # Keep function directly callable in unit tests (see get_dashboard_overview).
    days = days if isinstance(days, int) else 30
    limit = limit if isinstance(limit, int) else 20
    min_samples = min_samples if isinstance(min_samples, int) else DEFAULT_MIN_SAMPLES
    include_steps = include_steps if isinstance(include_steps, bool) else True

    report = compute_flaky_report(
        session,
        days=days,
        limit=limit,
        min_samples=min_samples,
        include_steps=include_steps,
    )
    return FlakyReport(**report)


# NOTE: must be registered before "/executions/{execution_id}" so that
# "compare" is not captured as an execution_id path parameter.
@router.get("/executions/compare", response_model=ExecutionCompareResult)
def compare_executions(
    base_id: int = Query(...),
    target_id: int = Query(...),
    session: Session = Depends(get_session),
):
    try:
        payload = build_execution_compare(session, base_id, target_id)
    except ExecutionCompareError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail)
    return ExecutionCompareResult(**payload)


@router.get("/executions/{execution_id}", response_model=TestExecutionDetail)
def get_report_detail(execution_id: int, session: Session = Depends(get_session)):
    execution = session.get(TestExecution, execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="执行记录不存在")
        
    # Get steps
    steps = session.exec(select(TestResult).where(TestResult.execution_id == execution_id).order_by(TestResult.step_order)).all()
    
    steps_read = []
    for step in steps:
        step_data = dump_model(step)
        step_data["screenshot_path"] = _normalize_report_asset_path(step_data.get("screenshot_path"))
        report_display = step_data.get("report_display")
        if isinstance(report_display, dict):
            report_display = dict(report_display)
            if report_display.get("preview_type") == "screenshot":
                report_display["preview_path"] = _normalize_report_asset_path(
                    report_display.get("preview_path") or step_data.get("screenshot_path")
                )
            step_data["report_display"] = report_display
        steps_read.append(TestResultRead(**step_data))
    
    detail = TestExecutionDetail(**dump_model(execution))
    detail.steps = steps_read
    return detail


@router.get("/dashboard/stats", response_model=DashboardStats)
@router.get("/executions/dashboard/stats", response_model=DashboardStats, include_in_schema=False)
def get_dashboard_stats(session: Session = Depends(get_session)):
    # Total Executions
    total = session.exec(select(func.count(TestExecution.id))).one()
    
    if total == 0:
        return DashboardStats(total_executions=0, pass_rate=0.0, avg_duration=0.0, top_failed_scenarios=[])

    # Pass Rate
    passed = session.exec(select(func.count(TestExecution.id)).where(TestExecution.status == 'PASS')).one()
    pass_rate = round((passed / total) * 100, 1) if total > 0 else 0.0
    
    # Avg Duration (only for completed ones)
    completed_executions = session.exec(select(TestExecution).where(TestExecution.end_time != None)).all()
    total_duration = 0
    count_duration = 0
    
    for e in completed_executions:
        if e.start_time and e.end_time:
            total_duration += (e.end_time - e.start_time).total_seconds()
            count_duration += 1
            
    avg_duration = round(total_duration / count_duration, 1) if count_duration > 0 else 0.0
    
    # Top Failing Scenarios
    # Group by scenario_id, count total, count failures
    # Output: (scenario_id, name, total_count, fail_count)
    stats_query = (
        select(
            TestExecution.scenario_id,
            TestScenario.name,
            func.count(TestExecution.id).label("total"),
            func.sum(case((TestExecution.status != "PASS", 1), else_=0)).label("fail_count")
        )
        .join(TestScenario, TestExecution.scenario_id == TestScenario.id)
        .group_by(TestExecution.scenario_id, TestScenario.name)
        .order_by(desc("fail_count"))
        .limit(3)
    )
    
    top_stats = session.exec(stats_query).all()
    
    top_failed = []
    for row in top_stats:
        # row is (scenario_id, name, total, fail_count)
        s_id, s_name, s_total, s_fail = row
        s_fail = s_fail or 0
        if s_fail > 0:
            rate = round((s_fail / s_total) * 100, 1)
            top_failed.append(FailingScenario(
                id=s_id,
                name=s_name,
                fail_count=s_fail,
                fail_rate=rate
            ))
            
    return DashboardStats(
        total_executions=total,
        pass_rate=pass_rate,
        avg_duration=avg_duration,
        top_failed_scenarios=top_failed
    )


from fastapi.responses import FileResponse
from backend.report_generator import report_generator
import os
import base64

@router.get("/executions/{execution_id}/download", response_class=FileResponse)
def download_report(execution_id: int, session: Session = Depends(get_session)):
    execution = session.get(TestExecution, execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="执行记录不存在")

    # 1. Try to serve existing report if linked
    if execution.report_id:
        report_path = report_generator.get_report_path(execution.report_id)
        if report_path:
             return FileResponse(
                path=report_path, 
                filename=execution.report_id, 
                media_type="text/html"
            )

    # 2. Fallback: Generate report from DB records
    steps = session.exec(select(TestResult).where(TestResult.execution_id == execution_id).order_by(TestResult.step_order)).all()

    steps_results = []

    for step in steps:
        # Load screenshot as base64 if exists
        b64_img = None
        if step.screenshot_path:
            full_path = _resolve_report_asset_file(step.screenshot_path)
            
            if full_path and os.path.exists(full_path):
                 try:
                    with open(full_path, "rb") as image_file:
                        encoded_string = base64.b64encode(image_file.read()).decode('utf-8')
                        b64_img = encoded_string
                 except Exception:
                     pass

        steps_results.append({
            "step_name": step.step_name,
            "action": "step",
            "description": step.step_name,
            "report_display": step.report_display,
            "status": "success" if step.status == "PASS" else "failed",
            "duration": (step.duration or 0) / 1000.0,
            "log": step.error_message or "",
            "error": step.error_message,
            "screenshot": b64_img, # Pass base64 image
            "step_order": step.step_order
        })

    # Since we can't easily modify template now, and previously we saw logic for 'screenshot' (base64)
    # The 'generate_report' function calls 'template.render(steps=steps_results...)'.
    # If the template matches what I saw in similar contexts, it uses 'step.screenshot' for base64.
    # But usually improved templates check for 'screenshot_path'. 
    # For now, let's just generate it. Use start_time/end_time.
    
    start_time = execution.start_time
    end_time = execution.end_time or datetime.now()
    
    report_id = report_generator.generate_report(
        case_id=execution.scenario_id, # Use scenario_id as case_id
        case_name=execution.scenario_name,
        steps_results=steps_results,
        start_time=start_time,
        end_time=end_time,
        variables=[] # No variables stored
    )
    
    # Update execution with new report_id
    execution.report_id = report_id
    session.add(execution)
    session.commit()
    
    # Return the new file
    report_path = report_generator.get_report_path(report_id)
    return FileResponse(
        path=report_path,
        filename=report_id,
        media_type="text/html"
    )


def _get_reports_dir():
    current_file = os.path.abspath(__file__)
    project_root = os.path.dirname(os.path.dirname(os.path.dirname(current_file)))
    return os.path.join(project_root, "reports")


def _delete_execution_artifacts(execution: TestExecution, results):
    reports_dir = _get_reports_dir()
    if execution.report_id:
        report_path = os.path.join(reports_dir, execution.report_id)
        if os.path.exists(report_path):
            os.remove(report_path)
    for result in results:
        if result.screenshot_path:
            full_path = os.path.join(reports_dir, result.screenshot_path)
            if os.path.exists(full_path):
                os.remove(full_path)
    # client-runs 用例报告暂存侧车（reports/client_runs/exec_<id>.json）一并清理；
    # retention 定时清理复用本函数，保证保留策略覆盖该产物
    try:
        from backend.api.client_runs import _run_state_path

        state_path = _run_state_path(execution.id)
        if state_path.is_file():
            state_path.unlink()
    except Exception as exc:
        import logging

        logging.getLogger(__name__).warning(
            "client-runs 侧车清理失败: execution=%s error=%s", execution.id, exc
        )


@router.delete("/executions/{execution_id}")
def delete_execution(execution_id: int, session: Session = Depends(get_session)):
    execution = session.get(TestExecution, execution_id)
    if not execution:
        raise HTTPException(status_code=404, detail="执行记录不存在")
    if str(execution.status or "").upper() in {"RUNNING", "PENDING"}:
        raise HTTPException(status_code=400, detail="运行中的记录无法删除")

    results = session.exec(
        select(TestResult).where(TestResult.execution_id == execution_id)
    ).all()
    _delete_execution_artifacts(execution, results)
    for result in results:
        session.delete(result)
    session.delete(execution)
    session.commit()
    return {"success": True}


@router.delete("/batch/{batch_id}")
def delete_batch(batch_id: str, session: Session = Depends(get_session)):
    executions = session.exec(
        select(TestExecution).where(TestExecution.batch_id == batch_id)
    ).all()
    if not executions:
        raise HTTPException(status_code=404, detail="批次不存在")

    running = [e for e in executions if str(e.status or "").upper() in {"RUNNING", "PENDING"}]
    if running:
        raise HTTPException(status_code=400, detail="批次中存在运行中的记录，无法删除")

    for execution in executions:
        results = session.exec(
            select(TestResult).where(TestResult.execution_id == execution.id)
        ).all()
        _delete_execution_artifacts(execution, results)
        for result in results:
            session.delete(result)
        session.delete(execution)

    session.commit()
    return {"success": True}


@router.post("/batch-delete")
def batch_delete_reports(
    payload: BatchDeleteReportsRequest,
    session: Session = Depends(get_session),
):
    execution_ids = [int(eid) for eid in (payload.execution_ids or []) if eid]
    batch_ids = [str(bid).strip() for bid in (payload.batch_ids or []) if str(bid or "").strip()]
    if not execution_ids and not batch_ids:
        raise HTTPException(status_code=400, detail="请至少选择一条报告记录")

    matched: Dict[int, TestExecution] = {}
    if execution_ids:
        for execution in session.exec(
            select(TestExecution).where(col(TestExecution.id).in_(execution_ids))
        ).all():
            matched[execution.id] = execution
    if batch_ids:
        for execution in session.exec(
            select(TestExecution).where(col(TestExecution.batch_id).in_(batch_ids))
        ).all():
            matched[execution.id] = execution

    if not matched:
        raise HTTPException(status_code=404, detail="未找到可删除的报告记录")

    active_states = {"RUNNING", "PENDING"}
    running = [e for e in matched.values() if str(e.status or "").upper() in active_states]
    deletable = [e for e in matched.values() if str(e.status or "").upper() not in active_states]
    if not deletable:
        raise HTTPException(status_code=400, detail="所选报告均在运行中，无法删除")

    deletable_ids = [e.id for e in deletable]
    results_by_exec: Dict[int, List[TestResult]] = {eid: [] for eid in deletable_ids}
    for result in session.exec(
        select(TestResult).where(col(TestResult.execution_id).in_(deletable_ids))
    ).all():
        results_by_exec.setdefault(result.execution_id, []).append(result)

    for execution in deletable:
        exec_results = results_by_exec.get(execution.id, [])
        _delete_execution_artifacts(execution, exec_results)
        for result in exec_results:
            session.delete(result)
        session.delete(execution)

    session.commit()
    return {
        "success": True,
        "deleted_count": len(deletable),
        "skipped_running_count": len(running),
    }
