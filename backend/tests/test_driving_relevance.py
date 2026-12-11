from __future__ import annotations

import json
import uuid
from pathlib import Path

import httpx
import pytest
from app.adapters.classifier.base import ClassificationResult, ClassifierAdapter, NoulAnswer
from app.adapters.classifier.gateway_jev import GatewayJevClassifier
from app.adapters.classifier.mock import MockClassifier
from app.adapters.gateway.client import GatewayClient
from app.adapters.stt.base import Transcript
from app.adapters.stt.mock import MockSTT
from app.config import Settings
from app.domain.driving_relevance import build_driving_question
from app.models import Issue, Recording
from app.services import driving_relevance as relevance_service
from app.services.pipeline import UnrelatedRecording, run_pipeline
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests.conftest import OPERATOR_CODE, login, upload

RELATED = "강남대로에서 검은 차가 컷인해서 급제동했다"
UNRELATED = "오늘 점심은 김치찌개로 하자"


class FixedRelevance(ClassifierAdapter):
    def __init__(self, probability: float) -> None:
        self.probability = probability
        self._mock = MockClassifier()

    def classify(self, state_text, questions):
        if [question.id for question in questions] == ["driving_related"]:
            return ClassificationResult(
                answers=[NoulAnswer(id="driving_related", probability=self.probability, confidence=None)]
            )
        return self._mock.classify(state_text, questions)


def _audio(tmp_path: Path, text: str) -> Path:
    audio = tmp_path / f"{uuid.uuid4().hex}.wav"
    audio.write_bytes(b"")
    audio.with_name(f"{audio.stem}.transcript.txt").write_text(text, encoding="utf-8")
    return audio


def _run(db: Session, settings: Settings, tmp_path: Path, user_id: uuid.UUID, text: str) -> Issue:
    return run_pipeline(db, settings, user_id=user_id, audio_path=_audio(tmp_path, text), recorded_at=None)


def _count(db: Session) -> tuple[int, int]:
    issues = db.scalar(select(func.count()).select_from(Issue)) or 0
    recordings = db.scalar(select(func.count()).select_from(Recording)) or 0
    return issues, recordings


def test_mock_marks_driving_speech_related_and_chatter_unrelated() -> None:
    question = [build_driving_question()]
    related = MockClassifier().classify(RELATED, question).answers[0]
    chatter = MockClassifier().classify(UNRELATED, question).answers[0]
    assert related.probability >= 0.5
    assert chatter.probability < 0.5


def test_unrelated_speech_is_not_stored(db, settings, tmp_path, accounts) -> None:
    with pytest.raises(UnrelatedRecording):
        _run(db, settings, tmp_path, accounts["operator"], UNRELATED)
    assert _count(db) == (0, 0)


def test_related_speech_is_stored(db, settings, tmp_path, accounts) -> None:
    issue = _run(db, settings, tmp_path, accounts["operator"], RELATED)
    assert issue.ai_extraction["event_type"]["value"] == "cut_in"
    assert _count(db) == (1, 1)


def test_empty_transcript_is_still_stored(db, settings, tmp_path, accounts) -> None:
    issue = _run(db, settings, tmp_path, accounts["operator"], "")
    assert issue.recording.transcript.raw_text == ""
    assert _count(db) == (1, 1)


def test_relevance_failure_does_not_drop_report(db, settings, tmp_path, accounts) -> None:
    settings.classifier_provider = "gateway_jev"
    settings.gateway_api_key = ""
    issue = _run(db, settings, tmp_path, accounts["operator"], RELATED)
    assert issue.ai_extraction["cause"]["value"] is not None


def test_disabled_relevance_keeps_chatter(db, settings, tmp_path, accounts) -> None:
    settings.driving_relevance_enabled = False
    issue = _run(db, settings, tmp_path, accounts["operator"], UNRELATED)
    assert issue.content == UNRELATED


@pytest.mark.parametrize("probability,discarded", [(0.49, True), (0.5, False)])
def test_relevance_threshold(db, settings, tmp_path, accounts, monkeypatch, probability, discarded) -> None:
    monkeypatch.setattr(relevance_service, "get_classifier", lambda _settings: FixedRelevance(probability))
    if discarded:
        with pytest.raises(UnrelatedRecording):
            _run(db, settings, tmp_path, accounts["operator"], RELATED)
        assert _count(db) == (0, 0)
        return
    issue = _run(db, settings, tmp_path, accounts["operator"], RELATED)
    assert issue.ai_extraction["event_type"]["value"] == "cut_in"


def test_jev_noul_question_uses_yes_probability() -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"answers": {"driving_related": {"type": "noul", "noul": 0.12}}})

    client = GatewayClient("https://example.test/v1/gateway", "test-key", transport=httpx.MockTransport(handler))
    result = GatewayJevClassifier(client, "jev-1.14.0").classify(UNRELATED, [build_driving_question()])
    question = seen[0]["questions"]["driving_related"]
    assert question["type"] == "noul"
    assert set(question["criteria"]) == {"true", "false"}
    assert "주행 상황" in question["instructions"]
    answer = result.answers[0]
    assert isinstance(answer, NoulAnswer)
    assert answer.probability == 0.12


def test_upload_of_unrelated_speech_removes_audio(client, app, db, monkeypatch) -> None:
    def transcribe(self, audio_path, hints):
        del self, audio_path, hints
        return Transcript(text=UNRELATED, words=[], language="ko", provider="mock")

    monkeypatch.setattr(MockSTT, "transcribe", transcribe)
    token = login(client, OPERATOR_CODE).json()["access_token"]
    response = upload(client, token)
    assert response.status_code == 200, response.text
    assert response.json() == {"saved": False, "reason": "unrelated"}
    storage = Path(app.state.settings.storage_dir)
    assert list(storage.iterdir()) == []
    assert _count(db) == (0, 0)
