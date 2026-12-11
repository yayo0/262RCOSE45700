from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Issue, Recording, RecordingReview, User
from app.models.base import utcnow
from app.schemas.reviews import ReviewOut, ReviewWrite

logger = logging.getLogger(__name__)


def to_review(review: RecordingReview) -> ReviewOut:
    return ReviewOut(
        id=review.id,
        recording_id=review.recording_id,
        title=review.title,
        status=review.status,  # type: ignore[arg-type]
        note=review.note,
        fields=dict(review.fields),
        other_fields=list(review.other_fields),
        other_field_values=dict(review.other_field_values),
        updated_at=review.updated_at,
    )


def visible_recording(db: Session, recording_id: uuid.UUID, user: User) -> Recording | None:
    recording = db.get(Recording, recording_id)
    if recording is None:
        return None
    if user.role != "admin" and recording.user_id != user.id:
        return None
    if recording.issue is not None and recording.issue.trashed_at is not None:
        return None
    return recording


def get_review(db: Session, recording_id: uuid.UUID, user: User) -> RecordingReview | None:
    if visible_recording(db, recording_id, user) is None:
        return None
    return db.scalar(select(RecordingReview).where(RecordingReview.recording_id == recording_id))


def list_reviews(db: Session, user: User) -> list[RecordingReview]:
    stmt = (
        select(RecordingReview)
        .join(RecordingReview.recording)
        .outerjoin(Issue, Issue.recording_id == Recording.id)
        .where(Issue.trashed_at.is_(None))
    )
    if user.role != "admin":
        stmt = stmt.where(Recording.user_id == user.id)
    return list(db.scalars(stmt.order_by(RecordingReview.updated_at.desc())))


def _review_snapshot(review: RecordingReview) -> dict[str, object]:
    return {
        "title": review.title,
        "status": review.status,
        "note": review.note,
        "fields": dict(review.fields),
        "other_fields": list(review.other_fields),
        "other_field_values": dict(review.other_field_values),
    }


def save_review(db: Session, recording: Recording, user: User, payload: ReviewWrite) -> RecordingReview:
    """음성 원본은 바꾸지 않는다. 같은 녹음의 검토는 한 행만 유지한다."""
    review = db.scalar(select(RecordingReview).where(RecordingReview.recording_id == recording.id))
    before = None if review is None else _review_snapshot(review)
    if review is None:
        review = RecordingReview(
            recording_id=recording.id,
            title="",
            status=payload.status,
            note="",
            fields={},
            other_fields=[],
            other_field_values={},
        )
        db.add(review)
    review.title = payload.title
    review.status = payload.status
    review.note = payload.note
    review.fields = payload.fields
    review.other_fields = payload.other_fields
    review.other_field_values = payload.other_field_values
    review.updated_at = utcnow()
    after = _review_snapshot(review)
    changed = [name for name, value in after.items() if before is None or before.get(name) != value]
    if changed:
        logger.info(
            "review_edit recording_id=%s user_id=%s fields=%s",
            recording.id,
            user.id,
            ",".join(changed),
        )
    db.commit()
    db.refresh(review)
    return review
