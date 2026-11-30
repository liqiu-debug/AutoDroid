"""
Fastbot 智能探索 API 路由

提供：
- 任务 CRUD
- 设备排他锁
- 异步执行引擎调度
- 报告查询
"""
import json
import asyncio
import logging
import os
import re
import shutil
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from datetime import datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import update
from sqlmodel import Session, select

from backend.database import get_session, engine
from backend.device_execution_lease import DeviceExecutionLease
from backend.device_sorting import sort_devices_for_display
from backend.models import FastbotTask, FastbotReport, User, Device, StartupExecution
from backend.schemas import (
    FastbotTaskCreate,
    FastbotTaskRead,
    FastbotReportRead,
    FluencySessionRead,
    FluencySessionStartRequest,
    FluencyMarkerCreate,
    PaginatedFastbotTaskRead,
    PaginatedStartupTaskRead,
    StartupRunRequest,
    StartupTaskRead,
    DeviceRead,
    DeviceStatusRead,
    JankAiSummaryRequest,
    JankAiSummaryResponse,
)
from backend.api import deps
from backend.device_stream.manager import device_manager
from backend.device_stream.recorder import transcode_h264_to_mp4
from backend.fastbot.reporting import FASTBOT_REPORTS_DIR
from backend.jank_ai_service import summarize_jank_analysis
from backend.utils.pydantic_compat import dump_model

logger = logging.getLogger(__name__)

router = APIRouter()

# 内存级设备锁，记录哪些设备正在跑 Fastbot
_device_locks: Dict[str, int] = {}  # serial -> task_id


@dataclass
class _FluencyRuntime:
    task_id: int
    package_name: str
    device_serial: str
    capture_log: bool
    enable_performance_monitor: bool
    enable_jank_frame_monitor: bool
    auto_launch_app: bool
    loop: Optional[asyncio.AbstractEventLoop] = None
    stop_event: Optional[asyncio.Event] = None
    ready_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    markers: List[Dict[str, Any]] = field(default_factory=list)
    markers_lock: threading.Lock = field(default_factory=threading.Lock)
    error: str = ""

    def add_marker(self, marker: Dict[str, Any]) -> None:
        with self.markers_lock:
            self.markers.append(marker)

    def snapshot_markers(self) -> List[Dict[str, Any]]:
        with self.markers_lock:
            return [dict(item) for item in self.markers]


_fluency_runtimes: Dict[int, _FluencyRuntime] = {}
_startup_task_ids: set[int] = set()
_fastbot_runtimes: Dict[int, tuple] = {}
_fastbot_cancel_requested: set[int] = set()
_fastbot_runtimes_lock = threading.Lock()
ACTIVE_FASTBOT_DELETE_STATUSES = {"RUNNING", "QUEUED", "PENDING", "CLAIMED"}


def _is_desktop_usb_ios_device(device: Device) -> bool:
    """桌面客户端经 USB 登记的 iOS 真机（裸 UDID，非 App 形态 ios: 前缀）。

    iOS 稳定性测试只在桌面客户端本机执行（主机驱动 WDA），云端不直接跑。
    """
    from backend.api.devices import is_client_managed_device

    return (
        str(device.platform or "").strip().lower() == "ios"
        and not str(device.serial or "").startswith("ios:")
        and is_client_managed_device(device)
    )


def _fastbot_device_visible(device: Device, include_ios: bool) -> bool:
    if str(device.platform or "android").strip().lower() == "android":
        return True
    return include_ios and _is_desktop_usb_ios_device(device)


def _ensure_fastbot_android_device(device: Device) -> None:
    platform = str(device.platform or "android").strip().lower()
    if platform == "ios" and _is_desktop_usb_ios_device(device):
        raise HTTPException(
            status_code=400,
            detail="P3001_FASTBOT_ANDROID_ONLY: iOS 稳定性测试需在桌面客户端中发起（设备需 USB 连接在客户端所在电脑）。",
        )
    if platform != "android":
        raise HTTPException(
            status_code=400,
            detail="P3001_FASTBOT_ANDROID_ONLY: Fastbot 仅支持 Android 设备。",
        )


def _artifact_needs_trace_analysis(artifact: Dict) -> bool:
    if not artifact.get("path"):
        return False
    analysis = artifact.get("analysis") or {}
    if (artifact.get("analysis_level") in {"startup", "startup_evidence"}
            or analysis.get("analysis_level") == "startup_evidence"):
        # Original-sample startup evidence has its own bounded SQL queries and
        # metric contract. Legacy jank repair must never replace this payload.
        return False
    if not artifact.get("analysis_status"):
        return True

    frame_stats = analysis.get("frame_stats") or {}
    frame_timeline_series = analysis.get("frame_timeline_series") or []
    return (
        analysis.get("analysis_level") == "full"
        and (
            not frame_stats.get("effective_fps")
            or not isinstance(frame_timeline_series, list)
            or len(frame_timeline_series) == 0
        )
    )


def _ensure_report_trace_analysis(
    task_id: int,
    report: FastbotReport,
    session: Session,
):
    from backend.startup_dispatch import execution_for_task, TERMINAL
    jank_events = json.loads(report.jank_events) if report.jank_events else []
    trace_artifacts = json.loads(report.trace_artifacts) if report.trace_artifacts else []
    summary = json.loads(report.summary) if report.summary else {}
    startup_command = execution_for_task(session, task_id) if summary.get("session_type") == "startup" else None
    # Live startup snapshots belong to the running executor. Read-side analysis
    # must not replace a newer heartbeat report while trace processing blocks.
    if startup_command and startup_command.status not in TERMINAL:
        return jank_events, trace_artifacts, summary
    original_traces, original_jank = report.trace_artifacts, report.jank_events

    needs_trace_analysis = any(_artifact_needs_trace_analysis(artifact) for artifact in trace_artifacts)
    if needs_trace_analysis:
        task = session.get(FastbotTask, task_id)
        if task and task.package_name:
            try:
                from backend.fastbot.perfetto import _analyze_exported_traces

                _analyze_exported_traces(task.package_name, trace_artifacts, jank_events)
                if startup_command:
                    # A terminal interrupted run may still recover local
                    # evidence. Merge into its newest summary and use a CAS so
                    # slow analysis never overwrites that recovered snapshot.
                    session.refresh(report)
                    latest_summary = report.summary
                    if report.trace_artifacts != original_traces or report.jank_events != original_jank:
                        return (json.loads(report.jank_events or "[]"),
                                json.loads(report.trace_artifacts or "[]"),
                                json.loads(report.summary or "{}"))
                    summary = json.loads(latest_summary or "{}")
                    summary["analyzed_trace_count"] = sum(
                        1 for artifact in trace_artifacts if artifact.get("analysis_status") == "ANALYZED"
                    )
                    session.exec(update(FastbotReport).where(
                        FastbotReport.id == report.id,
                        FastbotReport.trace_artifacts == original_traces,
                        FastbotReport.jank_events == original_jank,
                        FastbotReport.summary == latest_summary,
                    ).values(jank_events=json.dumps(jank_events), trace_artifacts=json.dumps(trace_artifacts),
                             summary=json.dumps(summary)).execution_options(synchronize_session=False))
                    session.commit()
                    session.refresh(report)
                    return (json.loads(report.jank_events or "[]"),
                            json.loads(report.trace_artifacts or "[]"),
                            json.loads(report.summary or "{}"))
                summary["analyzed_trace_count"] = sum(
                    1 for artifact in trace_artifacts if artifact.get("analysis_status") == "ANALYZED"
                )
                report.jank_events = json.dumps(jank_events)
                report.trace_artifacts = json.dumps(trace_artifacts)
                report.summary = json.dumps(summary)
                session.add(report)
                session.commit()
                session.refresh(report)
            except Exception:
                session.rollback()

    return jank_events, trace_artifacts, summary


# ADB 异步工具函数
async def _run_adb_command(*args: str, timeout: int = 15) -> bytes:
    """异步执行 ADB 命令并返回 stdout 字节流"""
    import subprocess
    cmd = ["adb"] + list(args)
    logger.info(f"执行 ADB 命令: {' '.join(cmd)}")
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="replace").strip()
            logger.warning(f"ADB 命令失败 (rc={proc.returncode}): {err_msg}")
            return b""
        return stdout
    except asyncio.TimeoutError:
        logger.error(f"ADB 命令超时: {' '.join(cmd)}")
        return b""
    except Exception as e:
        logger.warning(f"ADB 命令执行异常: {e}")
        return b""

async def _get_online_devices() -> set:
    """获取当前在线设备 serial 列表"""
    try:
        raw = await _run_adb_command("devices")
        if not raw:
            return set()
        lines = raw.decode("utf-8", errors="replace").strip().splitlines()
        online_serials = set()
        for line in lines[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                online_serials.add(parts[0])
        return online_serials
    except Exception as e:
        logger.warning(f"获取在线设备失败: {e}")
        return set()


def _is_device_busy(serial: str) -> bool:
    return serial in _device_locks


def _has_external_device_lease(device: Device) -> bool:
    return bool(
        str(device.status or "").strip().upper() != "IDLE"
        or device.lease_task_id
    )


def _lock_device(serial: str, task_id: int):
    _device_locks[serial] = task_id


def _unlock_device(serial: str):
    _device_locks.pop(serial, None)


def _extract_marker_payload(summary: Dict[str, Any]) -> List[Dict[str, Any]]:
    markers = summary.get("manual_markers") or []
    if not isinstance(markers, list):
        return []
    result = []
    for item in markers:
        if isinstance(item, dict) and item.get("label") and item.get("time"):
            result.append({
                "label": str(item.get("label")),
                "time": str(item.get("time")),
                "activity": str(item.get("activity") or ""),
            })
    return result


def _build_marker_segments(
    markers: List[Dict[str, Any]],
    started_at: Optional[datetime],
    finished_at: Optional[datetime],
) -> List[Dict[str, Any]]:
    if not started_at or not finished_at or not markers:
        return []

    timeline = []
    for marker in markers:
        time_text = str(marker.get("time") or "")
        try:
            hour, minute, second = [int(part) for part in time_text.split(":")]
        except Exception:
            continue
        timestamp = started_at.replace(hour=hour, minute=minute, second=second, microsecond=0)
        if timestamp < started_at:
            timestamp = timestamp + timedelta(days=1)
        timeline.append((timestamp, marker))

    timeline.sort(key=lambda item: item[0])
    segments = []
    for index, (segment_start, marker) in enumerate(timeline):
        segment_end = timeline[index + 1][0] if index + 1 < len(timeline) else finished_at
        if segment_end <= segment_start:
            continue
        segments.append({
            "label": marker.get("label"),
            "activity": marker.get("activity") or "",
            "start_time": segment_start.strftime("%H:%M:%S"),
            "end_time": segment_end.strftime("%H:%M:%S"),
            "duration_sec": int((segment_end - segment_start).total_seconds()),
        })
    return segments


def _delete_fastbot_artifacts_dir(task_id: int) -> None:
    report_dir = os.path.join(FASTBOT_REPORTS_DIR, str(task_id))
    if not os.path.isdir(report_dir):
        return
    shutil.rmtree(report_dir, ignore_errors=True)


def _upgrade_replay_payload_to_mp4(task_id: int, replay: Dict[str, Any]) -> bool:
    def _mark_upgrade_failed(error: str) -> bool:
        replay["status"] = "FAILED"
        replay["error"] = error
        replay["filename"] = ""
        replay["path"] = ""
        return True

    filename = str(replay.get("filename") or "")
    path = str(replay.get("path") or "")
    current_name = filename or (path.split("/")[-1] if path else "")
    if not current_name or not current_name.lower().endswith(".h264"):
        return False

    replay_dir = os.path.join(FASTBOT_REPORTS_DIR, str(task_id), "replays")
    source_path = os.path.join(replay_dir, current_name)
    if not os.path.isfile(source_path):
        return _mark_upgrade_failed("历史回放文件不存在，无法升级为 MP4")

    mp4_name = f"{os.path.splitext(current_name)[0]}.mp4"
    mp4_path = os.path.join(replay_dir, mp4_name)
    if not os.path.isfile(mp4_path):
        try:
            transcode_h264_to_mp4(source_path, mp4_path)
        except Exception:
            logger.exception("升级历史回放为 mp4 失败: task_id=%s file=%s", task_id, current_name)
            return _mark_upgrade_failed("历史回放升级为 MP4 失败")

    replay["status"] = "READY"
    replay["error"] = ""
    replay["filename"] = mp4_name
    replay["path"] = f"reports/fastbot/{task_id}/replays/{mp4_name}"
    return True


def _normalize_report_replays(task_id: int, crash_events: List[Dict[str, Any]]) -> bool:
    changed = False
    for event in crash_events:
        replay = event.get("replay")
        if not isinstance(replay, dict):
            continue
        if _upgrade_replay_payload_to_mp4(task_id, replay):
            changed = True
    return changed


async def _get_current_activity(device_serial: str) -> str:
    raw = await _run_adb_command("-s", device_serial, "shell", "dumpsys", "activity", "activities")
    if not raw:
        return ""
    text = raw.decode("utf-8", errors="replace")
    match = None
    for pattern in [
        r"mResumedActivity:.*?\s([A-Za-z0-9_.$]+/[A-Za-z0-9_.$]+)",
        r"topResumedActivity=.*?\s([A-Za-z0-9_.$]+/[A-Za-z0-9_.$]+)",
    ]:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return ""


def _build_fluency_session_read(
    task: FastbotTask,
    report: Optional[FastbotReport] = None,
    runtime: Optional[_FluencyRuntime] = None,
) -> Dict[str, Any]:
    summary = json.loads(report.summary) if report and report.summary else {}
    markers = _extract_marker_payload(summary)
    if runtime is not None:
        markers = runtime.snapshot_markers()

    return {
        "task_id": task.id,
        "package_name": task.package_name,
        "device_serial": task.device_serial,
        "status": task.status,
        "executor_name": task.executor_name,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        "report_ready": bool(report),
        "marker_count": len(markers),
        "markers": markers,
        "summary": summary if summary else None,
    }


def _safe_load_summary(report: Optional[FastbotReport]) -> Dict[str, Any]:
    if not report or not report.summary:
        return {}
    return _safe_load_summary_text(report.summary)


def _safe_load_summary_text(summary_text: Optional[str]) -> Dict[str, Any]:
    if not summary_text:
        return {}
    try:
        loaded = json.loads(summary_text)
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _is_startup_report(report: Optional[FastbotReport]) -> bool:
    return _safe_load_summary(report).get("session_type") == "startup"


def _is_startup_summary_text(summary_text: Optional[str]) -> bool:
    return _safe_load_summary_text(summary_text).get("session_type") == "startup"


def _load_report_summary_map(session: Session) -> Dict[int, Optional[str]]:
    """加载 task_id -> report summary 文本映射（只取 summary 列，避免加载大字段）。"""
    rows = session.exec(
        select(FastbotReport.task_id, FastbotReport.summary)
    ).all()
    return {task_id: summary for task_id, summary in rows}


def _load_device_name_map(session: Session) -> Dict[str, str]:
    devices = session.exec(select(Device)).all()
    names: Dict[str, str] = {}
    for dev in devices:
        parts = [
            str(getattr(dev, "custom_name", "") or "").strip(),
            str(getattr(dev, "market_name", "") or "").strip(),
            str(getattr(dev, "model", "") or "").strip(),
            str(getattr(dev, "serial", "") or "").strip(),
        ]
        names[dev.serial] = " ".join(part for part in parts if part)
    return names


def _task_matches_keyword(
    task: FastbotTask,
    keyword: str,
    device_names: Optional[Dict[str, str]] = None,
) -> bool:
    lowered = keyword.lower()
    if lowered in str(task.package_name or "").lower():
        return True
    if lowered in str(task.device_serial or "").lower():
        return True
    if device_names:
        resolved = device_names.get(task.device_serial, "")
        if lowered in resolved.lower():
            return True
    return False


def _task_matches_status(task_status: Optional[str], filter_status: Optional[str]) -> bool:
    normalized_filter = str(filter_status or "").strip().upper()
    if not normalized_filter or normalized_filter == "ALL":
        return True
    normalized_status = str(task_status or "").strip().upper()
    if normalized_filter in {"COMPLETED", "PASS"}:
        return normalized_status == "COMPLETED"
    if normalized_filter in {"FAILED", "FAIL"}:
        return normalized_status in {"FAILED", "FAIL", "ERROR"}
    if normalized_filter in {"ABORTED", "CANCELLED"}:
        return normalized_status in {"ABORTED", "CANCELLED"}
    if normalized_filter == "RUNNING":
        return normalized_status in {"RUNNING", "PENDING", "QUEUED", "CLAIMED"}
    return normalized_status == normalized_filter


def _build_fastbot_task_read(
    task: FastbotTask,
    summary_text: Optional[str],
    *,
    report_ready: bool,
) -> Dict[str, Any]:
    summary = _safe_load_summary_text(summary_text)
    with _fastbot_runtimes_lock:
        cancel_requested = task.id in _fastbot_cancel_requested
    data = dump_model(task)
    data["report_ready"] = report_ready
    data["session_type"] = summary.get("session_type")
    data["cancel_requested"] = cancel_requested
    return data


def _build_startup_task_read(
    task: FastbotTask,
    summary: Optional[Dict[str, Any]] = None,
    report_ready: bool = False,
) -> Dict[str, Any]:
    summary = summary or {}
    return {
        "id": task.id,
        "package_name": task.package_name,
        "duration": task.duration,
        "throttle": task.throttle,
        "ignore_crashes": task.ignore_crashes,
        "capture_log": task.capture_log,
        "device_serial": task.device_serial,
        "status": task.status,
        "total_crashes": task.total_crashes,
        "total_anrs": task.total_anrs,
        "executor_name": task.executor_name,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        "report_ready": report_ready,
        "summary": summary if summary else None,
    }


@router.get("/tasks", response_model=PaginatedFastbotTaskRead)
def list_tasks(
    skip: int = 0,
    limit: int = 50,
    keyword: Optional[str] = None,
    status: Optional[str] = None,
    session: Session = Depends(get_session),
):
    """分页获取智能探索任务历史（排除冷热启动任务），keyword 匹配包名/设备序列号/设备名称"""
    tasks = session.exec(select(FastbotTask).order_by(FastbotTask.id.desc())).all()
    summary_by_task = _load_report_summary_map(session)
    device_names = _load_device_name_map(session) if keyword else None

    filtered = [
        task for task in tasks
        if task.id not in _startup_task_ids
        and not _is_startup_summary_text(summary_by_task.get(task.id))
        and _task_matches_status(task.status, status)
        and (not keyword or _task_matches_keyword(task, keyword, device_names))
    ]
    page_items = [
        _build_fastbot_task_read(
            task,
            summary_by_task.get(task.id),
            report_ready=task.id in summary_by_task,
        )
        for task in filtered[skip:skip + limit]
    ]
    return PaginatedFastbotTaskRead(
        total=len(filtered),
        items=page_items,
    )


class BatchDeleteFastbotTasksRequest(BaseModel):
    task_ids: List[int] = []


def _delete_fastbot_task_record(
    session: Session,
    task: FastbotTask,
    startup_command: Any,
) -> None:
    report = session.exec(
        select(FastbotReport).where(FastbotReport.task_id == task.id)
    ).first()
    if report:
        session.delete(report)
    if startup_command:
        session.delete(startup_command)
        session.flush()
    session.delete(task)


@router.post("/tasks/batch-delete")
def batch_delete_tasks(
    payload: BatchDeleteFastbotTasksRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    from backend.startup_dispatch import execution_for_task

    task_ids = list(dict.fromkeys(int(tid) for tid in (payload.task_ids or []) if tid))
    if not task_ids:
        raise HTTPException(status_code=400, detail="请至少选择一条报告记录")

    tasks = session.exec(select(FastbotTask).where(FastbotTask.id.in_(task_ids))).all()
    if not tasks:
        raise HTTPException(status_code=404, detail="未找到可删除的报告记录")

    deletable = []
    skipped_running = 0
    skipped_forbidden = 0
    for task in tasks:
        startup_command = execution_for_task(session, task.id)
        if startup_command:
            if current_user.role != "admin" and startup_command.owner_id != current_user.id:
                skipped_forbidden += 1
                continue
            reserved = session.exec(
                select(Device).where(Device.lease_task_id == f"startup:{task.id}")
            ).first()
            if reserved:
                skipped_running += 1
                continue
        if str(task.status or "").upper() in ACTIVE_FASTBOT_DELETE_STATUSES:
            skipped_running += 1
            continue
        deletable.append((task, startup_command))

    if not deletable:
        if skipped_forbidden and not skipped_running:
            raise HTTPException(status_code=403, detail="没有权限删除所选报告")
        raise HTTPException(status_code=400, detail="所选报告均在运行中或暂无法删除")

    deleted_ids = []
    for task, startup_command in deletable:
        _delete_fastbot_task_record(session, task, startup_command)
        deleted_ids.append(task.id)
    session.commit()

    for tid in deleted_ids:
        _delete_fastbot_artifacts_dir(tid)

    return {
        "success": True,
        "deleted_count": len(deleted_ids),
        "skipped_running_count": skipped_running,
        "skipped_forbidden_count": skipped_forbidden,
    }


@router.get("/tasks/{task_id}", response_model=FastbotTaskRead)
def get_task(task_id: int, session: Session = Depends(get_session)):
    task = session.get(FastbotTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    from backend import startup_dispatch as dispatch
    command = dispatch.execution_for_task(session, task_id)
    if command:
        return {**FastbotTaskRead.model_validate(task).model_dump(),
                **dispatch.command_read(command, task),
                "summary": dispatch._summary(session, task_id)}
    return task


@router.delete("/tasks/{task_id}")
def delete_task(
    task_id: int,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    task = session.get(FastbotTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    from backend.startup_dispatch import execution_for_task
    startup_command = execution_for_task(session, task_id)
    if startup_command:
        deps.ensure_owner_or_admin(startup_command.owner_id, current_user)
        reserved = session.exec(select(Device).where(Device.lease_task_id == f"startup:{task_id}")).first()
        if reserved:
            raise HTTPException(409, "执行节点尚未确认停止，请恢复客户端同步后再删除")
    if str(task.status or "").upper() in ACTIVE_FASTBOT_DELETE_STATUSES:
        raise HTTPException(status_code=400, detail="运行中的任务无法删除")

    _delete_fastbot_task_record(session, task, startup_command)
    session.commit()
    _delete_fastbot_artifacts_dir(task_id)
    return {"success": True}


@router.post("/tasks/{task_id}/stop")
def stop_fastbot_task(
    task_id: int,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    from backend import startup_dispatch as dispatch

    task = session.get(FastbotTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    startup_command = dispatch.execution_for_task(session, task_id)
    if startup_command:
        dispatch.cancel_command(session, startup_command, current_user)
        return {
            "success": True,
            "id": task.id,
            "status": task.status,
            "cancel_requested": True,
            "message": "已发送取消信号",
        }

    deps.ensure_owner_or_admin(task.executor_id, current_user, "仅执行人或管理员可以中止任务")

    runtime = _fluency_runtimes.get(task_id)
    if runtime and runtime.loop and runtime.stop_event:
        runtime.loop.call_soon_threadsafe(runtime.stop_event.set)
        return {
            "success": True,
            "id": task.id,
            "status": task.status,
            "cancel_requested": True,
            "message": "已发送结束录制信号",
        }

    normalized_status = str(task.status or "").upper()
    if normalized_status not in ACTIVE_FASTBOT_DELETE_STATUSES:
        return {
            "success": True,
            "id": task.id,
            "status": task.status,
            "cancel_requested": False,
        }

    with _fastbot_runtimes_lock:
        live = _fastbot_runtimes.get(task_id)
        if live:
            _fastbot_cancel_requested.add(task_id)
    if live:
        loop, cancel_event = live
        loop.call_soon_threadsafe(cancel_event.set)
        return {
            "success": True,
            "id": task.id,
            "status": task.status,
            "cancel_requested": True,
            "message": "已发送中止信号，正在回收设备与已采集数据",
        }

    task.status = "ABORTED"
    task.finished_at = task.finished_at or datetime.now()
    session.add(task)
    _unlock_device(task.device_serial)
    leased_device = session.exec(
        select(Device).where(Device.lease_task_id == f"fastbot:{task_id}")
    ).first()
    if leased_device:
        leased_device.lease_task_id = None
        leased_device.lease_kind = None
        leased_device.lease_acquired_at = None
        if str(leased_device.status or "").upper() in {"BUSY", "FASTBOT_RUNNING"}:
            leased_device.status = "IDLE"
        leased_device.updated_at = datetime.now()
        session.add(leased_device)
    session.commit()
    return {
        "success": True,
        "id": task.id,
        "status": "ABORTED",
        "cancel_requested": False,
        "message": "已中止任务并释放设备",
    }


@router.get("/reports/{task_id}", response_model=FastbotReportRead)
def get_report(task_id: int, session: Session = Depends(get_session)):
    """获取指定任务的性能报告"""
    report = session.exec(
        select(FastbotReport).where(FastbotReport.task_id == task_id)
    ).first()
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在")

    from backend.startup_dispatch import execution_for_task, TERMINAL
    startup_command = execution_for_task(session, task_id) if _is_startup_report(report) else None
    if not startup_command or startup_command.status in TERMINAL:
        _ensure_report_trace_analysis(task_id, report, session)

    crash_events = json.loads(report.crash_events) if report.crash_events else []
    if _normalize_report_replays(task_id, crash_events):
        report.crash_events = json.dumps(crash_events)
        session.add(report)
        session.commit()
        session.refresh(report)

    result = {
        "id": report.id,
        "task_id": report.task_id,
        "performance_data": json.loads(report.performance_data) if report.performance_data else [],
        "jank_data": json.loads(report.jank_data) if report.jank_data else [],
        "jank_events": json.loads(report.jank_events) if report.jank_events else [],
        "trace_artifacts": json.loads(report.trace_artifacts) if report.trace_artifacts else [],
        "crash_events": crash_events,
        "summary": json.loads(report.summary) if report.summary else {},
        "created_at": report.created_at,
    }
    return result


@router.get("/fluency/sessions", response_model=List[FluencySessionRead])
def list_fluency_sessions(
    limit: int = 20,
    session: Session = Depends(get_session),
):
    tasks = session.exec(
        select(FastbotTask).order_by(FastbotTask.id.desc()).limit(max(limit * 4, 20))
    ).all()
    reports = session.exec(
        select(FastbotReport).order_by(FastbotReport.id.desc()).limit(max(limit * 4, 20))
    ).all()
    report_by_task = {report.task_id: report for report in reports}

    results: List[Dict[str, Any]] = []
    for task in tasks:
        report = report_by_task.get(task.id)
        runtime = _fluency_runtimes.get(task.id)
        summary = json.loads(report.summary) if report and report.summary else {}
        is_manual = bool(runtime) or str(summary.get("session_type") or "") == "fluency_manual"
        if not is_manual:
            continue
        results.append(_build_fluency_session_read(task, report=report, runtime=runtime))
        if len(results) >= limit:
            break
    return results


@router.post("/fluency/start", response_model=FluencySessionRead)
async def start_fluency_session(
    data: FluencySessionStartRequest,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    device = session.exec(select(Device).where(Device.serial == data.device_serial)).first()
    if not device:
        raise HTTPException(status_code=404, detail="设备不存在")

    _ensure_fastbot_android_device(device)

    if _is_device_busy(data.device_serial) or _has_external_device_lease(device):
        raise HTTPException(status_code=400, detail="设备正忙，请稍后再试")

    online_serials = await _get_online_devices()
    if data.device_serial not in online_serials:
        raise HTTPException(status_code=400, detail="设备不在线或未就绪")

    task = FastbotTask(
        package_name=data.package_name,
        duration=0,
        throttle=0,
        ignore_crashes=True,
        capture_log=data.capture_log,
        device_serial=data.device_serial,
        status="RUNNING",
        executor_id=current_user.id,
        executor_name=current_user.full_name or current_user.username,
        started_at=datetime.now(),
    )
    session.add(task)
    session.commit()
    session.refresh(task)

    runtime = _FluencyRuntime(
        task_id=task.id,
        package_name=data.package_name,
        device_serial=data.device_serial,
        capture_log=data.capture_log,
        enable_performance_monitor=data.enable_performance_monitor,
        enable_jank_frame_monitor=data.enable_jank_frame_monitor,
        auto_launch_app=data.auto_launch_app,
    )
    _fluency_runtimes[task.id] = runtime
    _lock_device(data.device_serial, task.id)

    thread = threading.Thread(
        target=_execute_fluency_background,
        args=(task.id,),
        daemon=True,
    )
    thread.start()
    await asyncio.to_thread(runtime.ready_event.wait, 3)

    return _build_fluency_session_read(task, runtime=runtime)


@router.post("/fluency/{task_id}/markers", response_model=FluencySessionRead)
async def add_fluency_marker(
    task_id: int,
    data: FluencyMarkerCreate,
    session: Session = Depends(get_session),
):
    runtime = _fluency_runtimes.get(task_id)
    if not runtime or not runtime.loop:
        raise HTTPException(status_code=404, detail="当前录制会话不存在或已结束")

    task = session.get(FastbotTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    label = (data.label or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="打点标签不能为空")

    activity = await _get_current_activity(runtime.device_serial)
    runtime.add_marker({
        "label": label,
        "time": datetime.now().strftime("%H:%M:%S"),
        "activity": activity,
    })
    return _build_fluency_session_read(task, runtime=runtime)


@router.post("/fluency/{task_id}/stop", response_model=FluencySessionRead)
async def stop_fluency_session(
    task_id: int,
    session: Session = Depends(get_session),
):
    runtime = _fluency_runtimes.get(task_id)
    task = session.get(FastbotTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if not runtime or not runtime.loop or not runtime.stop_event:
        report = session.exec(select(FastbotReport).where(FastbotReport.task_id == task_id)).first()
        return _build_fluency_session_read(task, report=report)

    runtime.loop.call_soon_threadsafe(runtime.stop_event.set)
    completed = await asyncio.to_thread(runtime.done_event.wait, 30)
    if not completed:
        raise HTTPException(status_code=504, detail="录制正在收尾，请稍后刷新会话列表查看结果")

    session.refresh(task)
    report = session.exec(select(FastbotReport).where(FastbotReport.task_id == task_id)).first()
    if runtime.error:
        raise HTTPException(status_code=500, detail=f"录制结束失败: {runtime.error}")
    return _build_fluency_session_read(task, report=report)


@router.post("/reports/{task_id}/trace_ai_summary", response_model=JankAiSummaryResponse)
async def analyze_trace_ai_summary(
    task_id: int,
    req: JankAiSummaryRequest,
    session: Session = Depends(get_session),
):
    report = session.exec(
        select(FastbotReport).where(FastbotReport.task_id == task_id)
    ).first()
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在")

    task = session.get(FastbotTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    from backend.startup_dispatch import execution_for_task, TERMINAL
    startup_command = execution_for_task(session, task_id) if _is_startup_report(report) else None
    if startup_command and startup_command.status not in TERMINAL:
        raise HTTPException(status_code=409, detail="启动测试仍在采集，请在任务结束后分析 trace")
    _ensure_report_trace_analysis(task_id, report, session)

    trace_artifacts = json.loads(report.trace_artifacts) if report.trace_artifacts else []
    trace_path = (req.trace_path or "").strip()
    artifact = next((item for item in trace_artifacts if str(item.get("path") or "") == trace_path), None)
    if not artifact:
        raise HTTPException(status_code=404, detail="指定 trace 不存在")

    if not artifact.get("analysis"):
        raise HTTPException(status_code=400, detail="当前 trace 还没有可用的结构化分析结果。")
    if (artifact.get("analysis_level") == "startup_evidence"
            or artifact["analysis"].get("analysis_level") == "startup_evidence"):
        raise HTTPException(status_code=400, detail="启动 Trace 已提供原轮次主线程与调度证据；当前 AI 分析仅支持流畅度 Trace")

    result = await summarize_jank_analysis(
        artifact=artifact,
        package_name=task.package_name,
        device_info=task.device_serial,
        session=session,
        force_refresh=req.force_refresh,
    )

    if startup_command:
        # LLM work can take minutes. Preserve artifacts recovered during that
        # wait and never write the old report array back over them.
        session.refresh(report)
        current_traces = report.trace_artifacts
        trace_artifacts = json.loads(current_traces or "[]")
        artifact = next((item for item in trace_artifacts if str(item.get("path") or "") == trace_path), None)
        if artifact is None:
            raise HTTPException(status_code=409, detail="trace 产物已更新，请刷新后重试")
        artifact["ai_summary"] = result["analysis_result"]
        artifact["ai_summary_cached"] = bool(result.get("cached"))
        updated = session.exec(update(FastbotReport).where(
            FastbotReport.id == report.id, FastbotReport.trace_artifacts == current_traces,
        ).values(trace_artifacts=json.dumps(trace_artifacts)).execution_options(synchronize_session=False))
        session.commit()
        if updated.rowcount != 1:
            raise HTTPException(status_code=409, detail="trace 产物已更新，请刷新后重试")
    else:
        artifact["ai_summary"] = result["analysis_result"]
        artifact["ai_summary_cached"] = bool(result.get("cached"))
        report.trace_artifacts = json.dumps(trace_artifacts)
        session.add(report)
        session.commit()

    return JankAiSummaryResponse(
        success=True,
        analysis_result=result["analysis_result"],
        token_usage=int(result.get("token_usage") or 0),
        cached=bool(result.get("cached")),
    )


@router.get("/replays/{task_id}/{filename}")
def get_fastbot_replay_file(task_id: int, filename: str):
    if not filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="非法文件名")

    replay_path = os.path.join(FASTBOT_REPORTS_DIR, str(task_id), "replays", filename)
    replay_path = os.path.abspath(replay_path)
    expected_prefix = os.path.abspath(os.path.join(FASTBOT_REPORTS_DIR, str(task_id), "replays"))
    if not replay_path.startswith(expected_prefix):
        raise HTTPException(status_code=400, detail="非法文件路径")
    if not os.path.isfile(replay_path):
        raise HTTPException(status_code=404, detail="回放文件不存在")

    media_type = "video/mp4" if filename.lower().endswith(".mp4") else "application/octet-stream"
    return FileResponse(replay_path, media_type=media_type, filename=filename)

@router.get("/devices", response_model=List[DeviceRead])
async def list_devices_with_status(
    include_ios: bool = False,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    """获取所有设备，包含下线设备并动态附加 Fastbot 占用状态，实时检查设备在线状态。

    归属过滤与 GET /api/devices/ 同口径（admin 全量，普通用户仅本人设备）；
    客户端注册设备（client_instance_id）不参与 adb 翻转，按心跳超时判定。
    """
    from backend.api.devices import (
        apply_client_presence_status,
        filter_devices_for_user,
        is_client_managed_device,
    )

    devices = sort_devices_for_display(session.exec(select(Device)).all())
    devices = filter_devices_for_user(devices, current_user)
    devices = [d for d in devices if _fastbot_device_visible(d, include_ios)]

    # 实时检查哪些设备在线
    try:
        online_serials = await _get_online_devices()

        # 更新设备状态
        status_updated = False
        for device in devices:
            if is_client_managed_device(device):
                if apply_client_presence_status(device):
                    session.add(device)
                    status_updated = True
                continue
            if device.serial in online_serials:
                if device.status == "OFFLINE":
                    device.status = "IDLE"
                    device.updated_at = datetime.now()
                    session.add(device)
                    status_updated = True
            else:
                if device.status != "OFFLINE":
                    device.status = "OFFLINE"
                    device.updated_at = datetime.now()
                    session.add(device)
                    status_updated = True

        if status_updated:
            session.commit()
            # 重新查询以获取最新状态（重新应用归属过滤）
            devices = sort_devices_for_display(session.exec(select(Device)).all())
            devices = filter_devices_for_user(devices, current_user)
            devices = [d for d in devices if _fastbot_device_visible(d, include_ios)]
    except Exception as e:
        logger.warning(f"检查设备在线状态失败: {e}")
    
    result = []
    for d in devices:
        # Convert to dict to override status if necessary without persisting
        d_dict = dump_model(d)
        d_dict["ready"] = (d.status != "OFFLINE")
        
        if _is_device_busy(d.serial):
            d_dict["status"] = "FASTBOT_RUNNING"
        
        # Keep native FASTBOT_RUNNING status if it got stuck from a previous session
        if d.status == "FASTBOT_RUNNING" and not _is_device_busy(d.serial):
             d_dict["status"] = "IDLE"

        result.append(d_dict)
    return sort_devices_for_display(result)


@router.get("/startup/tasks", response_model=PaginatedStartupTaskRead)
def list_startup_tasks(
    skip: int = 0,
    limit: int = 20,
    keyword: Optional[str] = None,
    status: Optional[str] = None,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    """分页获取冷热启动任务，keyword 匹配包名/设备序列号/设备名称"""
    from backend import startup_dispatch as dispatch
    dispatch.reap_commands(session)
    tasks = session.exec(select(FastbotTask).order_by(FastbotTask.id.desc())).all()
    summary_by_task = _load_report_summary_map(session)
    device_names = _load_device_name_map(session) if keyword else None

    matched: List[FastbotTask] = []
    for task in tasks:
        if isinstance(current_user, User) and current_user.role != "admin" and task.executor_id != current_user.id:
            continue
        is_startup = task.id in _startup_task_ids or _is_startup_summary_text(
            summary_by_task.get(task.id)
        )
        if not is_startup:
            continue
        if not _task_matches_status(task.status, status):
            continue
        if keyword and not _task_matches_keyword(task, keyword, device_names):
            continue
        matched.append(task)

    items = [
        _build_startup_task_read(
            task,
            summary=_safe_load_summary_text(summary_by_task.get(task.id)),
            report_ready=task.id in summary_by_task,
        )
        for task in matched[skip:skip + limit]
    ]
    for item in items:
        command = dispatch.execution_for_task(session, item["id"])
        if command:
            item.update(dispatch.command_read(command, session.get(FastbotTask, item["id"])))
    return PaginatedStartupTaskRead(total=len(matched), items=items)


@router.get("/startup/devices")
async def list_startup_devices(
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    from backend import startup_dispatch as dispatch
    from backend.api.devices import _build_device_reads
    dispatch.reap_commands(session)
    devices = session.exec(select(Device)).all()
    devices = [device for device in devices if dispatch.can_control(device, current_user)]
    reads = {item.serial: dump_model(item) for item in _build_device_reads(session, devices)}
    result = []
    server_android = [device for device in devices if not device.client_instance_id and device.last_seen_at is None and device.platform == "android"]
    online_android = await _get_online_devices() if server_android else set()
    for device in devices:
        kind, node, reason = dispatch.node_for_device(session, device)
        caps = node.startup_capabilities if node else dispatch.default_capabilities(device.platform)
        if device.platform not in {"android", "ios"} or str(device.serial).startswith(("ios:", "autojs6:")):
            reason = "请选择通过 ADB 或 WDA 连接的物理设备"
        elif not reason and (device.status != "IDLE" or device.lease_task_id or _is_device_busy(device.serial)):
            reason = "设备正忙" if device.status != "OFFLINE" else "设备已离线"
        elif not reason and kind == "server":
            if device.platform == "android" and device.serial not in online_android:
                reason = "服务端 ADB 未连接此设备或尚未授权"
            elif device.platform == "ios":
                from backend.cross_platform_execution import check_wda_health, resolve_ios_wda_url
                try:
                    await asyncio.to_thread(check_wda_health, resolve_ios_wda_url(session, device.serial))
                except Exception as exc:
                    reason = f"WDA 不可用: {exc}"
        result.append({**reads.get(device.serial, {}), "serial": device.serial,
            "platform": device.platform, "executor_kind": kind,
            "client_instance_id": device.client_instance_id,
            "available": not bool(reason), "unavailable_reason": reason,
            "capabilities": caps})
    return {"items": sort_devices_for_display(result)}


@router.post("/startup/run", response_model=List[StartupTaskRead])
async def run_startup_test(
    data: StartupRunRequest,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    from backend import startup_dispatch as dispatch
    dispatch.reap_commands(session)
    config = dump_model(data)
    devices_by_serial = {device.serial: device for device in session.exec(
        select(Device).where(Device.serial.in_(data.device_serials))).all()}
    missing = [serial for serial in data.device_serials if serial not in devices_by_serial]
    if missing:
        raise HTTPException(status_code=404, detail=f"设备不存在: {', '.join(missing)}")
    devices = [devices_by_serial[serial] for serial in data.device_serials]
    platforms = {device.platform for device in devices}
    if len(platforms) != 1:
        raise HTTPException(400, "一次启动测试只能选择同一平台设备")
    # Idempotent retry must return an already running task before busy preflight.
    request_key = f"{current_user.id}:{config.get('request_id')}"
    previous = session.exec(select(StartupExecution).where(StartupExecution.request_key == request_key)).all() if config.get("request_id") else []
    if not previous:
        for device in devices:
            if not dispatch.can_control(device, current_user):
                raise HTTPException(403, f"无权控制设备 {device.serial}")
            kind, node, reason = dispatch.node_for_device(session, device)
            if reason:
                raise HTTPException(400, reason)
            dispatch.validate_device_config(device, config, node.startup_capabilities if node else dispatch.default_capabilities(device.platform))
            if device.status != "IDLE" or device.lease_task_id or _is_device_busy(device.serial):
                raise HTTPException(409, f"设备正忙，请稍后再试: {device.serial}")
    commands = dispatch.submit_commands(session, current_user, config, devices)
    server_ids = [item.task_id for item in commands if item.executor_kind == "server" and item.status == "QUEUED"]
    if server_ids:
        # A daemon owns the async loop; the HTTP request returns without waiting
        # for measurement and server restarts are recovered from durable rows.
        background_tasks.add_task(_start_startup_worker, server_ids)
    return [_startup_command_read(session, item) for item in commands]


def _start_startup_worker(task_ids):
    from backend.startup_dispatch import execute_server_batch
    threading.Thread(target=execute_server_batch, args=(task_ids,), daemon=True).start()


def _startup_command_read(session, command):
    from backend import startup_dispatch as dispatch
    task = session.get(FastbotTask, command.task_id)
    return {**_build_startup_task_read(task, dispatch._summary(session, task.id), True),
            **dispatch.command_read(command, task)}


@router.post("/startup/tasks/{task_id}/stop", response_model=StartupTaskRead)
def stop_startup_task(task_id: int, session: Session = Depends(get_session),
                      current_user: User = Depends(deps.get_current_user)):
    from backend import startup_dispatch as dispatch
    command = dispatch.execution_for_task(session, task_id)
    if not command:
        raise HTTPException(404, "冷热启动任务不存在或为不支持取消的历史记录")
    dispatch.cancel_command(session, command, current_user)
    return _startup_command_read(session, command)


@router.post("/run", response_model=FastbotTaskRead)
async def run_fastbot(
    data: FastbotTaskCreate,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    current_user: User = Depends(deps.get_current_user),
):
    """
    提交 Fastbot 运行任务。
    
    排他锁逻辑：若设备非空闲则拒绝。
    """
    device = session.exec(select(Device).where(Device.serial == data.device_serial)).first()
    if not device:
        raise HTTPException(status_code=404, detail="设备不存在")

    _ensure_fastbot_android_device(device)

    if _is_device_busy(data.device_serial) or _has_external_device_lease(device):
        raise HTTPException(status_code=400, detail="设备正忙，请稍后再试")

    devices = device_manager.get_devices_list()
    device_found = any(d["serial"] == data.device_serial and d.get("ready") for d in devices)
    if not device_found:
        raise HTTPException(status_code=400, detail="设备不在线或未就绪")

    task = FastbotTask(
        package_name=data.package_name,
        duration=data.duration,
        throttle=data.throttle,
        ignore_crashes=data.ignore_crashes,
        capture_log=data.capture_log,
        device_serial=data.device_serial,
        status="RUNNING",
        executor_id=current_user.id,
        executor_name=current_user.full_name or current_user.username,
        started_at=datetime.now(),
    )
    event_weights = {
        "enable": data.enable_custom_event_weights,
        "pct_touch": data.pct_touch,
        "pct_motion": data.pct_motion,
        "pct_syskeys": data.pct_syskeys,
        "pct_majornav": data.pct_majornav,
    }
    session.add(task)
    session.commit()
    session.refresh(task)

    _lock_device(data.device_serial, task.id)

    monitor_options = {
        "enable_performance_monitor": data.enable_performance_monitor,
        "enable_jank_frame_monitor": data.enable_jank_frame_monitor,
        "enable_local_replay": data.enable_local_replay,
    }

    background_tasks.add_task(_execute_fastbot_background, task.id, event_weights, monitor_options)

    return task


def _execute_fastbot_background(
    task_id: int,
    event_weights: Dict = None,
    monitor_options: Dict = None,
):
    """后台线程入口：跑 asyncio 事件循环执行 Fastbot"""
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(_execute_fastbot_async(task_id, event_weights, monitor_options))
    finally:
        loop.close()


async def _execute_fastbot_async(
    task_id: int,
    event_weights: Dict = None,
    monitor_options: Dict = None,
):
    """异步执行 Fastbot，使用 try...finally 确保设备锁释放"""
    from backend.fastbot.runner import run_fastbot_task
    from sqlmodel import Session as SQLSession

    lease: Optional[DeviceExecutionLease] = None
    with SQLSession(engine) as session:
        task = session.get(FastbotTask, task_id)
        if not task:
            return
        serial = task.device_serial
        if str(task.status or "").upper() == "ABORTED":
            _unlock_device(serial)
            return
        pkg = task.package_name
        dur = task.duration
        throt = task.throttle
        ign_crash = task.ignore_crashes
        cap_log = task.capture_log
        executor_id = int(task.executor_id or 0)
        if not task.started_at:
            task.started_at = datetime.now()
        if task.status != "RUNNING":
            task.status = "RUNNING"
        session.add(task)
        session.commit()

    cancel_event = asyncio.Event()
    with _fastbot_runtimes_lock:
        _fastbot_runtimes[task_id] = (asyncio.get_running_loop(), cancel_event)
        if task_id in _fastbot_cancel_requested:
            cancel_event.set()

    try:
        lease = await asyncio.to_thread(
            DeviceExecutionLease.acquire,
            user_id=executor_id,
            serial=serial,
            task_id=f"fastbot:{task_id}",
            kind="fastbot",
            check_legacy_fastbot=False,
        )
        ew = event_weights or {}
        mo = monitor_options or {}
        result = await run_fastbot_task(
            device_serial=serial,
            package_name=pkg,
            duration=dur,
            throttle=throt,
            ignore_crashes=ign_crash,
            capture_log=cap_log,
            task_id=task_id,
            enable_performance_monitor=mo.get("enable_performance_monitor", True),
            enable_jank_frame_monitor=mo.get("enable_jank_frame_monitor", False),
            enable_local_replay=mo.get("enable_local_replay", True),
            enable_custom_event_weights=ew.get("enable", False),
            pct_touch=ew.get("pct_touch", 40),
            pct_motion=ew.get("pct_motion", 30),
            pct_syskeys=ew.get("pct_syskeys", 5),
            pct_majornav=ew.get("pct_majornav", 15),
            cancel_event=cancel_event,
        )

        with SQLSession(engine) as session:
            task = session.get(FastbotTask, task_id)
            if not task:
                return

            summary = result.get("summary", {})
            with _fastbot_runtimes_lock:
                was_cancelled = bool(
                    result.get("cancelled")
                    or cancel_event.is_set()
                    or task_id in _fastbot_cancel_requested
                )
            task.status = "ABORTED" if was_cancelled else "COMPLETED"
            task.finished_at = datetime.now()
            task.total_crashes = summary.get("total_crashes", 0)
            task.total_anrs = summary.get("total_anrs", 0)
            session.add(task)

            report = FastbotReport(
                task_id=task_id,
                performance_data=json.dumps(result.get("performance_data", [])),
                jank_data=json.dumps(result.get("jank_data", [])),
                jank_events=json.dumps(result.get("jank_events", [])),
                trace_artifacts=json.dumps(result.get("trace_artifacts", [])),
                crash_events=json.dumps(result.get("crash_events", [])),
                summary=json.dumps(summary),
            )
            session.add(report)
            session.commit()

        logger.info(f"Fastbot 任务 #{task_id} 执行完成 (status={task.status})")

    except Exception as e:
        logger.error(f"Fastbot 任务 #{task_id} 执行失败: {e}")
        with SQLSession(engine) as session:
            task = session.get(FastbotTask, task_id)
            if task:
                task.status = "FAILED"
                task.finished_at = datetime.now()
                session.add(task)
                session.commit()
    finally:
        with _fastbot_runtimes_lock:
            _fastbot_runtimes.pop(task_id, None)
            _fastbot_cancel_requested.discard(task_id)
        if lease:
            try:
                await asyncio.to_thread(lease.release)
            except Exception:
                logger.exception("Fastbot 设备租约释放失败: %s", serial)
        _unlock_device(serial)


def _execute_startup_batch_background(task_ids: List[int], config: Dict[str, Any]):
    from backend.startup_dispatch import execute_server_batch
    execute_server_batch(task_ids)


async def _execute_startup_task_async(task_id: int, config: Dict[str, Any]):
    from backend.startup_dispatch import execute_server_command
    await execute_server_command(task_id)


def _execute_fluency_background(task_id: int):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_execute_fluency_async(task_id))
    finally:
        loop.close()


async def _execute_fluency_async(task_id: int):
    from backend.fastbot.runner import run_manual_fluency_session
    from sqlmodel import Session as SQLSession

    runtime = _fluency_runtimes.get(task_id)
    if not runtime:
        return

    runtime.loop = asyncio.get_running_loop()
    runtime.stop_event = asyncio.Event()
    runtime.ready_event.set()

    serial = runtime.device_serial
    lease: Optional[DeviceExecutionLease] = None
    try:
        with SQLSession(engine) as session:
            task = session.get(FastbotTask, task_id)
            if not task:
                return

            if not task.started_at:
                task.started_at = datetime.now()
            if task.status != "RUNNING":
                task.status = "RUNNING"
            executor_id = int(task.executor_id or 0)
            session.add(task)
            session.commit()

        lease = await asyncio.to_thread(
            DeviceExecutionLease.acquire,
            user_id=executor_id,
            serial=serial,
            task_id=f"fastbot-fluency:{task_id}",
            kind="fastbot",
            check_legacy_fastbot=False,
        )
        result = await run_manual_fluency_session(
            device_serial=runtime.device_serial,
            package_name=runtime.package_name,
            stop_event=runtime.stop_event,
            task_id=task_id,
            enable_performance_monitor=runtime.enable_performance_monitor,
            enable_jank_frame_monitor=runtime.enable_jank_frame_monitor,
            capture_log=runtime.capture_log,
            auto_launch_app=runtime.auto_launch_app,
        )

        with SQLSession(engine) as session:
            task = session.get(FastbotTask, task_id)
            if not task:
                return

            finished_at = datetime.now()
            summary = result.get("summary", {})
            markers = runtime.snapshot_markers()
            summary["session_type"] = "fluency_manual"
            summary["session_label"] = "手动流畅度录制"
            summary["manual_markers"] = markers
            summary["marker_count"] = len(markers)
            summary["marker_segments"] = _build_marker_segments(markers, task.started_at, finished_at)

            task.status = "COMPLETED"
            task.finished_at = finished_at
            task.total_crashes = summary.get("total_crashes", 0)
            task.total_anrs = summary.get("total_anrs", 0)
            session.add(task)

            report = FastbotReport(
                task_id=task_id,
                performance_data=json.dumps(result.get("performance_data", [])),
                jank_data=json.dumps(result.get("jank_data", [])),
                jank_events=json.dumps(result.get("jank_events", [])),
                trace_artifacts=json.dumps(result.get("trace_artifacts", [])),
                crash_events=json.dumps(result.get("crash_events", [])),
                summary=json.dumps(summary),
            )
            session.add(report)
            session.commit()
    except Exception as exc:
        runtime.error = str(exc)
        logger.error("手动流畅度会话 #%s 执行失败: %s", task_id, exc)
        with SQLSession(engine) as session:
            task = session.get(FastbotTask, task_id)
            if task:
                task.status = "FAILED"
                task.finished_at = datetime.now()
                session.add(task)
                session.commit()
    finally:
        if lease:
            try:
                await asyncio.to_thread(lease.release)
            except Exception:
                logger.exception("流畅度设备租约释放失败: %s", serial)
        _unlock_device(serial)
        runtime.done_event.set()
        _fluency_runtimes.pop(task_id, None)
