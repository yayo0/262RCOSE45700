from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

T = TypeVar("T")


class Evidenced(BaseModel, Generic[T]):
    value: T | None = None
    evidence: str | None = None
    span: list[int] | None = None
    needs_review: bool = False
    review_reason: str | None = None


class Classified(BaseModel, Generic[T]):
    value: T | None = None
    probabilities: dict[str, float] = Field(default_factory=dict)
    confidence: float | None = None
    needs_review: bool = False


def empty_classified() -> Classified[str]:
    return Classified[str]()


class ResolvedMentionedTime(BaseModel):
    """상대 표현을 녹음 시각에서 되돌린 추정 시각. 없는 녹음은 null."""

    expression: str
    offset_seconds: float
    uncertainty_seconds: float
    anchor: str
    estimated_at: datetime
    window_start: datetime
    window_end: datetime


def canonical_severity(value: str | None) -> str | None:
    """예전 저장값 medium 을 프론트 변수명 mid 로 맞춘다."""
    if value == "medium":
        return "mid"
    return value


class IssueExtraction(BaseModel):
    cause: Evidenced[str]
    location: Evidenced[str]
    mentioned_time: Evidenced[str]
    event_type: Classified[str]
    severity: Classified[str]
    road_type: Classified[str] = Field(default_factory=empty_classified)
    ego_action_before: Classified[str] = Field(default_factory=empty_classified)
    target_type: Classified[str] = Field(default_factory=empty_classified)
    ego_reaction: Classified[str] = Field(default_factory=empty_classified)
    mentioned_time_resolved: ResolvedMentionedTime | None = None
    cancel_intent: Classified[str] = Field(default_factory=empty_classified)

    @model_validator(mode="after")
    def use_frontend_severity_name(self) -> "IssueExtraction":
        probabilities: dict[str, float] = {}
        for key, score in self.severity.probabilities.items():
            name = canonical_severity(key) or key
            probabilities[name] = probabilities.get(name, 0.0) + score
        value = canonical_severity(self.severity.value)
        if value == self.severity.value and probabilities == self.severity.probabilities:
            return self
        self.severity = self.severity.model_copy(update={"value": value, "probabilities": probabilities})
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "cause": {
                        "value": "컷인",
                        "evidence": "검은 차가 컷인해서 급제동했다",
                        "span": [8, 24],
                        "needs_review": False,
                        "review_reason": None,
                    },
                    "location": {
                        "value": "강남대로",
                        "evidence": "강남대로에서",
                        "span": [0, 6],
                        "needs_review": False,
                        "review_reason": None,
                    },
                    "mentioned_time": {
                        "value": None,
                        "evidence": None,
                        "span": None,
                        "needs_review": False,
                        "review_reason": None,
                    },
                    "event_type": {
                        "value": "cut_in",
                        "probabilities": {"cut_in": 0.82, "other": 0.18},
                        "confidence": 0.82,
                        "needs_review": False,
                    },
                    "severity": {
                        "value": "high",
                        "probabilities": {"low": 0.05, "mid": 0.15, "high": 0.8},
                        "confidence": 0.8,
                        "needs_review": False,
                    },
                    "road_type": {
                        "value": None,
                        "probabilities": {"intersection": 0.2},
                        "confidence": 0.2,
                        "needs_review": True,
                    },
                    "ego_action_before": {
                        "value": None,
                        "probabilities": {"going_straight": 0.2},
                        "confidence": 0.2,
                        "needs_review": True,
                    },
                    "target_type": {
                        "value": "vehicle",
                        "probabilities": {"vehicle": 0.9, "pedestrian": 0.04},
                        "confidence": 0.9,
                        "needs_review": False,
                    },
                    "ego_reaction": {
                        "value": "hard_decel",
                        "probabilities": {"hard_decel": 0.9, "stop": 0.05},
                        "confidence": 0.9,
                        "needs_review": False,
                    },
                }
            ]
        }
    )


class WordToken(BaseModel):
    text: str
    start: float
    end: float
    confidence: float | None = None
    speaker: str | None = None


class ErrorBody(BaseModel):
    """HTTPException 으로 내려가는 모든 오류의 형태. 화면에 그대로 보여 줘도 되는 한국어 문장이다."""

    detail: str


class HealthOut(BaseModel):
    status: Literal["ok"]


class ValidationErrorItem(BaseModel):
    type: str
    loc: list[str | int] = Field(description='오류 위치. 예: ["body", "code"], ["query", "from"]')
    msg: str
    input: Any = None
    ctx: dict[str, Any] | None = None


class UnprocessableBody(BaseModel):
    """422 본문. 형식 검증 실패는 detail 이 배열이고, 서버가 직접 거부한 경우는 문장이다."""

    detail: str | list[ValidationErrorItem]
