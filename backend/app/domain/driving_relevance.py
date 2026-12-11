"""운행 관련 여부 질문. 보고서 분류(taxonomy)와 따로 둔다."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from app.adapters.classifier.base import NoulQuestion

DRIVING_QUESTION_ID = "driving_related"


class DrivingRelevanceSpec(BaseModel):
    id: str
    instructions: str = Field(min_length=1)
    true_criteria: str = Field(min_length=1)
    false_criteria: str = Field(min_length=1)
    keywords: list[str]


def driving_relevance_path() -> Path:
    return Path(__file__).with_name("driving_relevance.yaml")


@lru_cache
def load_driving_relevance() -> DrivingRelevanceSpec:
    raw = yaml.safe_load(driving_relevance_path().read_text(encoding="utf-8"))
    spec = DrivingRelevanceSpec.model_validate(raw)
    if spec.id != DRIVING_QUESTION_ID or not spec.keywords:
        raise ValueError(f"driving_relevance.yaml 구성이 다릅니다: id={spec.id}")
    return spec


def build_driving_question() -> NoulQuestion:
    spec = load_driving_relevance()
    return NoulQuestion(
        id=spec.id,
        prompt=spec.instructions.strip(),
        true_criteria=spec.true_criteria.strip(),
        false_criteria=spec.false_criteria.strip(),
    )
