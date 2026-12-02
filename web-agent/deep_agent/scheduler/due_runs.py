"""定时任务到期计算：Cron 命中、misfire 补偿与同分钟去重。

本模块从 `SchedulerService` 中拆出“这一轮扫描有哪些任务到点”的纯计算逻辑。调用方是
`SchedulerService._poll_once_locked`，每轮扫描调用一次 `ScheduledDueRunCollector.collect`，
拿到待入队的 `PendingScheduledRun` 列表；队列治理和执行生命周期仍由服务负责。
去重状态只保存在进程内存中，服务重启后会清空。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from deep_agent.core.config import AppSettings
from deep_agent.core.runtime_logging import get_logger, log_title
from deep_agent.scheduler.cron import CronExpression
from deep_agent.scheduler.models import ScheduledProjectConfig
from deep_agent.scheduler.paths import (
    resolve_scheduler_locations,
    resolve_scheduler_log_path,
    resolve_scheduler_project_dir,
)
from deep_agent.scheduler.runner import PendingScheduledRun

logger = get_logger(__name__)


class ScheduledDueRunCollector:
    """按项目时区计算到点任务，并补偿短暂漏检的分钟。

    由 `SchedulerService` 持有一个实例。它记住每个项目上次检查到的分钟和每个任务上次入队的
    分钟，目的是既不漏掉服务短暂卡顿期间的任务，也不在同一分钟重复入队同一任务。
    """

    def __init__(
        self,
        *,
        settings: AppSettings,
        current_time_factory: Callable[[], datetime],
    ) -> None:
        """保存路径解析所需配置和当前时间来源（测试可注入固定时间）。"""

        self._settings = settings
        self._current_time_factory = current_time_factory
        # 任务键 -> 上次入队的分钟文本，用于同分钟去重。
        self._last_scheduled_minutes: dict[tuple[str, str], str] = {}
        # 项目目录 -> 上次检查到的 UTC 时间轴分钟，用于 misfire 补偿。
        self._last_checked_minutes: dict[str, datetime] = {}

    def collect(
        self,
        projects: list[ScheduledProjectConfig],
        *,
        task_timeout_seconds: int,
        misfire_grace_seconds: int,
    ) -> list[PendingScheduledRun]:
        """根据当前时间计算所有到点且本分钟尚未入队过的任务。

        Args:
            projects: 本轮加载到的调度项目配置。
            task_timeout_seconds: 写入每个待执行任务的单次超时秒数。
            misfire_grace_seconds: 服务暂停或轮询间隔导致漏检时，最多向前补偿的秒数。
        """

        due_runs: list[PendingScheduledRun] = []
        for project_model in projects:
            try:
                resolved_project_dir = resolve_scheduler_project_dir(
                    settings=self._settings,
                    project_name=project_model.project_name,
                    project_dir=project_model.project_dir,
                )
                log_file_path = resolve_scheduler_log_path(
                    settings=self._settings,
                    project_name=project_model.project_name,
                    project_dir=project_model.project_dir,
                    test_root_dir=project_model.test_root_dir,
                )
            except RuntimeError as exc:
                logger.warning(
                    "%s 跳过路径非法的调度项目 project_key=%s error=%s",
                    log_title("执行", "调度服务"),
                    project_model.project_key(),
                    exc,
                )
                continue

            project_timezone = (
                ZoneInfo(project_model.timezone) if project_model.timezone else None
            )
            current_time = self._current_time_factory()
            if project_timezone is not None:
                current_time = current_time.astimezone(project_timezone)
            current_minute = current_time.replace(second=0, microsecond=0)
            resolved_test_root_dir = log_file_path.parent
            scheduled_minutes = self._minutes_to_check(
                project_key=str(resolved_project_dir),
                current_minute=current_minute,
                misfire_grace_seconds=misfire_grace_seconds,
            )
            enabled_tasks = []
            for task_model in project_model.tasks:
                if not task_model.enabled:
                    continue
                try:
                    resolved_locations = resolve_scheduler_locations(
                        project_dir=resolved_project_dir,
                        locations=task_model.locations,
                    )
                except RuntimeError as exc:
                    logger.warning(
                        "%s 跳过路径非法的调度任务 display_name=%s/%s error=%s",
                        log_title("执行", "定时任务"),
                        project_model.project_name or resolved_project_dir.name,
                        task_model.task_id,
                        exc,
                    )
                    continue
                enabled_tasks.append(
                    (
                        task_model,
                        CronExpression.parse(task_model.schedule),
                        resolved_locations,
                    )
                )

            for scheduled_minute in scheduled_minutes:
                for task_model, cron_expression, resolved_locations in enabled_tasks:
                    if not cron_expression.matches(scheduled_minute):
                        continue
                    run_request = PendingScheduledRun(
                        project_name=project_model.project_name
                        or resolved_project_dir.name,
                        project_dir=resolved_project_dir,
                        test_root_dir=resolved_test_root_dir,
                        task_id=task_model.task_id,
                        schedule=task_model.schedule,
                        locations=resolved_locations,
                        headed=task_model.headed
                        if task_model.headed is not None
                        else project_model.headed,
                        timezone=project_model.timezone,
                        scheduled_minute=scheduled_minute,
                        log_file_path=log_file_path,
                        timeout_seconds=task_timeout_seconds,
                    )
                    scheduled_minute_text = run_request.scheduled_minute.isoformat(
                        timespec="minutes"
                    )
                    if (
                        self._last_scheduled_minutes.get(run_request.task_key)
                        == scheduled_minute_text
                    ):
                        continue
                    self._last_scheduled_minutes[run_request.task_key] = (
                        scheduled_minute_text
                    )
                    due_runs.append(run_request)
        return due_runs

    def _minutes_to_check(
        self,
        *,
        project_key: str,
        current_minute: datetime,
        misfire_grace_seconds: int,
    ) -> list[datetime]:
        """返回本轮要检查的分钟，并补偿服务运行期间错过的短暂窗口。"""

        current_timeline_minute = _to_timeline_minute(current_minute)
        previous_timeline_minute = self._last_checked_minutes.get(project_key)
        self._last_checked_minutes[project_key] = current_timeline_minute
        if (
            previous_timeline_minute is None
            or previous_timeline_minute >= current_timeline_minute
        ):
            return [current_minute]

        first_unchecked_minute = previous_timeline_minute + timedelta(minutes=1)
        grace_boundary = current_timeline_minute - timedelta(
            seconds=misfire_grace_seconds
        )
        cursor = max(first_unchecked_minute, grace_boundary).replace(
            second=0, microsecond=0
        )
        result: list[datetime] = []
        while cursor <= current_timeline_minute:
            result.append(_from_timeline_minute(cursor, reference=current_minute))
            cursor += timedelta(minutes=1)
        return result or [current_minute]


def _to_timeline_minute(value: datetime) -> datetime:
    """把带时区时间转成 UTC 时间轴，避免夏令时切换破坏补偿顺序。"""

    if value.tzinfo is None:
        return value
    return value.astimezone(UTC)


def _from_timeline_minute(value: datetime, *, reference: datetime) -> datetime:
    """把 UTC 时间轴上的分钟还原为项目本地时间。"""

    if reference.tzinfo is None:
        return value.replace(tzinfo=None)
    return value.astimezone(reference.tzinfo)


__all__ = ["ScheduledDueRunCollector"]
