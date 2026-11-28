# app/services/attachment_storage.py
from typing import Protocol

from ..extensions import db
from ..models import AttachmentContent


class AttachmentStorage(Protocol):
    def put(self, attachment_id: int, data: bytes) -> None: ...

    def read(self, attachment_id: int) -> bytes | None: ...

    def delete(self, attachment_id: int) -> None: ...


class SQLiteAttachmentStorage:
    def put(self, attachment_id, data):
        db.session.add(AttachmentContent(attachment_id=attachment_id, data=data))

    def read(self, attachment_id):
        return db.session.scalar(db.select(AttachmentContent.data).where(
            AttachmentContent.attachment_id == attachment_id,
        ))

    def delete(self, attachment_id):
        db.session.execute(db.delete(AttachmentContent).where(AttachmentContent.attachment_id == attachment_id))
