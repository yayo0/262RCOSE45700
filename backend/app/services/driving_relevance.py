"""STT 텍스트가 운행 상황을 말하는지 Jev noul 로 본다.

예 확률이 DRIVING_RELEVANCE_MIN 미만이면 녹음과 이슈를 저장하지 않는다.
판정이 실패하거나 텍스트가 비어 있으면 녹음을 버리지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.adapters.classifier.base import NoulAnswer
from app.adapters.classifier.factory import get_classifier
from app.adapters.classifier.gateway_jev import ClassificationFailed
from app.adapters.gateway.errors import GatewayError
from app.config import Settings
from app.domain.driving_relevance import DRIVING_QUESTION_ID, build_driving_question

Decision = Literal["related", "unrelated", "skipped"]


@dataclass
class RelevanceCheck:
    decision: Decision
    probability: float | None = None
    error: str | None = None

    @property
    def discard(self) -> bool:
        return self.decision == "unrelated"


def check_driving_relevance(settings: Settings, text: str) -> RelevanceCheck:
    if not settings.driving_relevance_enabled or not text.strip():
        return RelevanceCheck(decision="skipped")
    try:
        result = get_classifier(settings).classify(text, [build_driving_question()])
    except (GatewayError, ClassificationFailed) as exc:
        return RelevanceCheck(decision="skipped", error=str(exc)[:500])
    answer = next(
        (item for item in result.answers if isinstance(item, NoulAnswer) and item.id == DRIVING_QUESTION_ID),
        None,
    )
    if answer is None:
        return RelevanceCheck(decision="skipped", error="driving_related 답이 없습니다.")
    if answer.probability < settings.driving_relevance_min:
        return RelevanceCheck(decision="unrelated", probability=answer.probability)
    return RelevanceCheck(decision="related", probability=answer.probability)
