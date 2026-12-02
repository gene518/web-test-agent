"""Generator 阶段成功后的测试计划文件迁移。

Plan 阶段把计划保存在 `test_case/aaaplanning_<plan>/aaa_<plan>.md`；Generator 校验所有脚本
真实落盘后，由 `GeneratorRuntimeHelper.build_stage_artifact` 在线程池中调用
`finalize_generated_plan_files`，把计划迁到正式脚本目录 `test_case/<plan>/aaa_<plan>.md`
并删除旧的 planning 目录。失败路径不会调用本模块，保证原计划保留、可修复环境后重试。
"""

from __future__ import annotations

import shutil
from pathlib import Path

_PLANNING_DIR_PREFIX = "aaaplanning_"
_PLAN_FILE_PREFIX = "aaa_"


def finalize_generated_plan_files(workspace_dir: Path, input_files: list[str]) -> list[str]:
    """把 aaaplanning 计划文件迁移到正式脚本目录，并返回去重后的项目内相对路径。

    Args:
        workspace_dir: 当前自动化项目目录。
        input_files: 本次 Generator 消费的计划文件（相对项目目录或绝对路径）。

    Raises:
        RuntimeError: 计划文件不在项目目录内，或源文件与目标文件都不存在。
    """

    finalized_files: list[str] = []
    for input_file in input_files:
        relative_plan_file = _resolve_relative_plan_file(workspace_dir, input_file)
        finalized_files.append(
            _finalize_single_generated_plan_file(
                workspace_dir=workspace_dir,
                relative_plan_file=relative_plan_file,
            )
        )
    return list(dict.fromkeys(finalized_files))


def _resolve_relative_plan_file(workspace_dir: Path, input_file: str) -> Path:
    """把计划文件规范化为项目内相对路径，拒绝逃逸出项目目录的路径。"""

    candidate = Path(input_file).expanduser()
    if not candidate.is_absolute():
        candidate = workspace_dir / candidate

    resolved_workspace = workspace_dir.resolve()
    resolved_candidate = candidate.resolve()
    try:
        return resolved_candidate.relative_to(resolved_workspace)
    except ValueError as exc:
        raise RuntimeError(
            f"Generator 阶段计划文件 `{resolved_candidate}` 不在项目目录 `{resolved_workspace}` 下，无法迁移。"
        ) from exc


def _finalize_single_generated_plan_file(
    *,
    workspace_dir: Path,
    relative_plan_file: Path,
) -> str:
    """迁移单个计划文件；不符合 planning 目录约定的文件原样返回。

    已经迁移过（源文件不在、目标文件存在）时直接返回目标路径，保证重复收尾是幂等的。
    """

    parts = relative_plan_file.parts
    if (
        len(parts) != 3
        or parts[0] != "test_case"
        or not parts[1].startswith(_PLANNING_DIR_PREFIX)
    ):
        return relative_plan_file.as_posix()

    plan_name = parts[1].removeprefix(_PLANNING_DIR_PREFIX)
    expected_plan_file_name = f"{_PLAN_FILE_PREFIX}{plan_name}.md"
    if not plan_name or parts[2] != expected_plan_file_name:
        return relative_plan_file.as_posix()

    source_file = workspace_dir / relative_plan_file
    target_relative_file = Path("test_case") / plan_name / expected_plan_file_name
    target_file = workspace_dir / target_relative_file
    if source_file.is_file():
        target_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target_file)
        shutil.rmtree(source_file.parent)
        return target_relative_file.as_posix()

    if target_file.is_file():
        return target_relative_file.as_posix()

    raise RuntimeError(
        f"Generator 阶段无法迁移测试计划：源文件 `{relative_plan_file.as_posix()}` 和目标文件 "
        f"`{target_relative_file.as_posix()}` 都不存在。"
    )


__all__ = ["finalize_generated_plan_files"]
