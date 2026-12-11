from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.adapters.audio import AudioNormalizeError
from app.adapters.classifier.base import ChoiceAnswer, ClassificationResult, ScoreAnswer
from app.adapters.classifier.factory import get_classifier
from app.adapters.classifier.gateway_jev import ClassificationFailed
from app.adapters.extractor.base import Extraction, TextFact
from app.adapters.extractor.factory import get_extractor
from app.adapters.extractor.gateway_claude import ExtractionFailed
from app.adapters.gateway.errors import GatewayError
from app.adapters.stt.factory import get_stt_adapter
from app.config import Settings
from app.domain.taxonomy.loader import Taxonomy, load_taxonomy
from app.domain.taxonomy.questions import build_questions
from app.models import Issue, Recording, Transcript
from app.models.base import utcnow
from app.schemas.common import Classified, Evidenced, IssueExtraction
from app.services.cancel_intent import check_cancel_intent, move_to_trash
from app.services.driving_relevance import check_driving_relevance
from app.services.glossary import load_glossary
from app.services.mentioned_time import resolve_mentioned_time
from app.services.speaker_turns import SpeakerPrep, prepare_speaker_transcript, select_driver_text
from app.services.state_text import build_state_text
from app.services.verify import apply_confidence_gate, apply_stt_confidence, verify_evidence


class ExternalCallError(Exception):
    pass


class UnrelatedRecording(Exception):
    """운행과 무관한 발화. 녹음과 이슈를 저장하지 않는다."""


@dataclass(frozen=True)
class RecordingMeta:
    """앱이 녹음할 때 함께 보내는 부가 정보. 분석 결과에는 영향을 주지 않고 녹음 행에만 남긴다."""

    duration_sec: float | None = None
    start_trigger: str | None = None
    location_status: str | None = None
    location_accuracy_m: float | None = None
    location_requested_at: datetime | None = None
    location_captured_at: datetime | None = None


def _as_evidenced(value: str | None, evidence: str | None) -> Evidenced[str]:
    return Evidenced[str](value=value, evidence=evidence)


def _pipeline_meta(settings: Settings, stt_provider: str, taxonomy_version: str, step_errors: dict[str, str]) -> dict:
    meta: dict[str, object] = {
        "stt_provider": stt_provider,
        "extractor_model": settings.extract_model.strip() or settings.claude_model.strip(),
        "jev_model_version": settings.jev_model_version,
        "taxonomy_version": taxonomy_version,
        "thresholds": {
            "cls_conf_high": settings.cls_conf_high,
            "cls_conf_low": settings.cls_conf_low,
            "stt_conf_min": settings.stt_conf_min,
        },
    }
    if step_errors:
        meta["errors"] = step_errors
    return meta


def run_pipeline(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    audio_path: Path,
    recorded_at: datetime | None,
    vehicle_number: str | None = None,
    occurred_on: date | None = None,
    autonomy_version: str | None = None,
    map_version: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    drive_session_id: uuid.UUID | None = None,
    meta: RecordingMeta | None = None,
) -> Issue:
    try:
        return _run(
            db,
            settings,
            user_id=user_id,
            audio_path=audio_path,
            recorded_at=recorded_at,
            vehicle_number=vehicle_number,
            occurred_on=occurred_on,
            autonomy_version=autonomy_version,
            map_version=map_version,
            latitude=latitude,
            longitude=longitude,
            drive_session_id=drive_session_id,
            meta=meta or RecordingMeta(),
        )
    except (NotImplementedError, GatewayError, AudioNormalizeError) as exc:
        raise ExternalCallError(str(exc)) from exc


def _run(
    db: Session,
    settings: Settings,
    *,
    user_id: uuid.UUID,
    audio_path: Path,
    recorded_at: datetime | None,
    vehicle_number: str | None,
    occurred_on: date | None,
    autonomy_version: str | None,
    map_version: str | None,
    latitude: float | None,
    longitude: float | None,
    drive_session_id: uuid.UUID | None,
    meta: RecordingMeta,
) -> Issue:
    taxonomy = load_taxonomy()
    glossary = load_glossary()
    stt = get_stt_adapter(settings)
    hints = glossary.terms if stt.capabilities.supports_hints else []
    transcript = stt.transcribe(audio_path, hints)
    prep = prepare_speaker_transcript(transcript, glossary)
    corrected = prep.corrected_text
    cancel = check_cancel_intent(settings, prep.llm_text)
    # 취소로 휴지통·검토에 두는 녹음은 사람이 볼 수 있게 남긴다. 그 외 운행과 무관하면 저장하지 않는다.
    if cancel.decision not in ("trash", "review"):
        relevance = check_driving_relevance(settings, prep.llm_text)
        if relevance.discard:
            raise UnrelatedRecording()
    step_errors: dict[str, str] = {}
    driver_label: str | None = None
    if cancel.trash:
        # 취소 요청 녹음은 신고 내용을 뽑지 않는다.
        extracted = Extraction(cause=TextFact(), location=TextFact(), mentioned_time=TextFact())
        classified = ClassificationResult(answers=[])
    else:
        extracted, classified, driver_label = _extract_and_classify(settings, taxonomy, prep, step_errors)
    words = [word.model_copy() for word in transcript.words]

    cause = verify_evidence(_as_evidenced(extracted.cause.value, extracted.cause.evidence), corrected)
    location = verify_evidence(_as_evidenced(extracted.location.value, extracted.location.evidence), corrected)
    mentioned = verify_evidence(
        _as_evidenced(extracted.mentioned_time.value, extracted.mentioned_time.evidence),
        corrected,
    )
    cause = apply_stt_confidence(cause, corrected, words, settings)
    location = apply_stt_confidence(location, corrected, words, settings)
    mentioned = apply_stt_confidence(mentioned, corrected, words, settings)

    event_type = Classified[str](value=None, probabilities={}, confidence=None)
    severity = Classified[str](value=None, probabilities={}, confidence=None)
    guided = {group_id: Classified[str]() for group_id in taxonomy.guide}
    for answer in classified.answers:
        if isinstance(answer, ChoiceAnswer) and answer.id == "event_type":
            event_type = apply_confidence_gate(
                Classified[str](
                    value=answer.value,
                    probabilities=answer.probabilities,
                    confidence=answer.confidence,
                ),
                settings,
            )
        elif isinstance(answer, ChoiceAnswer) and answer.id in guided:
            guided[answer.id] = apply_confidence_gate(
                Classified[str](
                    value=answer.value,
                    probabilities=answer.probabilities,
                    confidence=answer.confidence,
                ),
                settings,
            )
        elif isinstance(answer, ScoreAnswer) and answer.id == "severity":
            label = None
            if answer.score is not None and 0 <= answer.score < len(taxonomy.severity_levels):
                label = taxonomy.severity_levels[answer.score].key
            severity = apply_confidence_gate(
                Classified[str](
                    value=label,
                    probabilities=answer.distribution,
                    confidence=answer.confidence,
                ),
                settings,
            )

    when = recorded_at or utcnow()
    resolved = None
    if not cancel.trash:
        resolved = resolve_mentioned_time(
            corrected,
            mention=mentioned.value or mentioned.evidence,
            words=words,
            recorded_at=when,
        )
    extraction = IssueExtraction(
        cause=cause,
        location=location,
        mentioned_time=mentioned,
        event_type=event_type,
        severity=severity,
        road_type=guided["road_type"],
        ego_action_before=guided["ego_action_before"],
        target_type=guided["target_type"],
        ego_reaction=guided["ego_reaction"],
        mentioned_time_resolved=resolved,
        cancel_intent=cancel.classified,
    )
    recording = Recording(
        audio_path=str(audio_path),
        recorded_at=when,
        user_id=user_id,
        drive_session_id=drive_session_id,
        latitude=latitude,
        longitude=longitude,
        duration_sec=meta.duration_sec,
        start_trigger=meta.start_trigger,
        location_status=meta.location_status,
        location_accuracy_m=meta.location_accuracy_m,
        location_requested_at=meta.location_requested_at,
        location_captured_at=meta.location_captured_at,
    )
    db.add(recording)
    db.flush()
    db.add(
        Transcript(
            recording_id=recording.id,
            raw_text=transcript.text,
            corrected_text=corrected,
            words=[word.model_dump() for word in words],
            stt_provider=transcript.provider,
        )
    )
    meta = _pipeline_meta(settings, transcript.provider, taxonomy.version, step_errors)
    issue = Issue(
        recording_id=recording.id,
        ai_extraction=extraction.model_dump(mode="json"),
        final_extraction=None,
        status="error" if step_errors else "draft",
        pipeline_meta=meta,
        vehicle_number=vehicle_number,
        occurred_on=occurred_on,
        autonomy_version=autonomy_version,
        map_version=map_version,
        latitude=latitude,
        longitude=longitude,
        content=corrected,
    )
    trashed = move_to_trash(issue) if cancel.trash else False
    extra_meta: dict[str, object] = {"cancel_intent": cancel.meta(settings, trashed=trashed)}
    if prep.is_multi_speaker:
        extra_meta["speakers"] = {
            "count": prep.speaker_count,
            "driver": driver_label,
            "turns": [
                {"speaker": turn.label, "text": turn.text, "start": turn.start, "end": turn.end} for turn in prep.turns
            ],
        }
    issue.pipeline_meta = {**meta, **extra_meta}
    db.add(issue)
    db.commit()
    db.refresh(issue)
    return issue


def _extract_and_classify(
    settings: Settings,
    taxonomy: Taxonomy,
    prep: SpeakerPrep,
    step_errors: dict[str, str],
) -> tuple[Extraction, ClassificationResult, str | None]:
    try:
        extracted = get_extractor(settings).extract(prep.llm_text)
    except (GatewayError, ExtractionFailed) as exc:
        step_errors["extraction"] = str(exc)[:500]
        extracted = Extraction(cause=TextFact(), location=TextFact(), mentioned_time=TextFact())
        return extracted, ClassificationResult(answers=[]), None
    driver_text, driver_label = select_driver_text(
        prep,
        [extracted.cause.evidence, extracted.location.evidence, extracted.mentioned_time.evidence],
    )
    state_text = build_state_text(driver_text, extracted.cause.value, extracted.location.value)
    try:
        classified = get_classifier(settings).classify(state_text, build_questions(taxonomy))
    except (GatewayError, ClassificationFailed) as exc:
        step_errors["classification"] = str(exc)[:500]
        classified = ClassificationResult(answers=[])
    return extracted, classified, driver_label
