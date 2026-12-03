from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, field_validator

Text = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
]
Short = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
]


class Clarification(BaseModel):
    question: Text
    answer: str = Field(default="", max_length=8000)


class Goal(BaseModel):
    goal: Text
    acceptance: list[Text] = Field(min_length=1, max_length=30)
    non_goals: list[Text] = Field(default_factory=list, max_length=30)
    clarifications: list[Clarification] = Field(default_factory=list, max_length=15)


class Environment(BaseModel):
    model_config = {"extra": "forbid"}
    python_version: Literal["3.11", "3.12"] | None = None
    node_version: Literal["20", "22"] | None = None
    browser: Literal["chromium", "firefox", "webkit"] | None = None
    viewport: Literal["desktop", "narrow"] | None = None
    database: Literal["sqlite", "postgres"] | None = None
    flags: dict[Short, str] = Field(default_factory=dict, max_length=12)

    @field_validator("flags")
    @classmethod
    def feature_flags(cls, flags):
        import re

        if any(
            not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", key)
            or len(value) > 256
            or "\0" in value
            for key, value in flags.items()
        ):
            raise ValueError("功能开关需使用大写环境变量名及短文本值")
        return flags


class Check(BaseModel):
    name: Short
    profile: Short
    strategy: Short
    command: Text
    setup_command: Text | None = None
    timeout_seconds: int = Field(default=600, ge=15, le=1200)
    environment: Environment | None = None
    baseline_files: list[Short] = Field(default_factory=list, max_length=80)
    acceptance: list[Annotated[int, Field(ge=1)]] = Field(min_length=1, max_length=30)

    @field_validator("baseline_files")
    @classmethod
    def repository_relative_baseline_files(cls, paths):
        for raw in paths:
            path = PurePosixPath(raw)
            if (
                not path.parts
                or raw == "."
                or path.is_absolute()
                or ".." in path.parts
                or any(part.lower() == ".git" for part in path.parts)
                or any(char in raw for char in "*?[]\\\x00")
            ):
                raise ValueError("基线验收文件必须使用仓库相对路径")
        return list(dict.fromkeys(str(PurePosixPath(path)) for path in paths))


class Plan(BaseModel):
    scope: list[Short] = Field(min_length=1, max_length=80)
    constraints: list[Text] = Field(max_length=80)
    checks: list[Check] = Field(min_length=1, max_length=30)

    @field_validator("scope")
    @classmethod
    def paths_only(cls, paths):
        for raw in paths:
            path = PurePosixPath(raw)
            if (
                path.is_absolute()
                or ".." in path.parts
                or any(s.lower() == ".git" for s in path.parts)
                or any(c in raw for c in "*?[]\\\x00")
            ):
                raise ValueError("允许范围必须是仓库相对路径；整个仓库请写 .")
        return list(dict.fromkeys(str(PurePosixPath(p)) for p in paths))


class ImportRepo(BaseModel):
    url: Short
    branch: str = Field(default="", max_length=250)


class TaskRequest(BaseModel):
    repo_id: Short
    request: Text
    node_id: str | None = Field(default=None, max_length=1024)


class Revision(BaseModel):
    version: int = Field(ge=1)


class GoalApproval(Revision):
    goal: Goal


class PlanApproval(Revision):
    plan: Plan


def check_coverage(plan: Plan, goal: dict):
    expected = set(range(1, len(goal["acceptance"]) + 1))
    actual = {number for check in plan.checks for number in check.acceptance}
    if actual != expected:
        raise ValueError("每项验收条件都需要对应的检查，编号从 1 开始。")
    keys = [
        (c.name, c.profile, c.environment.model_dump_json() if c.environment else "")
        for c in plan.checks
    ]
    if len(set(keys)) != len(keys):
        raise ValueError("同一配置下的检查名称不能重复。")
