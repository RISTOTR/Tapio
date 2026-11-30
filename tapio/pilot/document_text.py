"""Private content-addressed page text; never an accepted knowledge or tariff write."""

import hashlib
import json
import re

from integrations.gmail.auth import GmailSettings
from integrations.gmail.cache import private_write
from integrations.gmail.models import Message

VERSION = "PAGE_TEXT_V1"


def root():
    return GmailSettings().cache / "document-text"


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def store_text(record, pages, *, truncated=False, directory=None):
    value = {
        "version": VERSION,
        "reference": record.get("reference"),
        "source_hash": record.get("sha256") or record.get("content_hash"),
        "title": record.get("filename") or record.get("subject") or "Selected email",
        "kind": "PDF" if record.get("source") == "Email PDF attachment" else "EMAIL",
        "pages": [{"page": n, "text": text} for n, text in enumerate(pages, 1)],
        "truncated": bool(truncated),
    }
    raw = encode(value)
    handle = hashlib.sha256(raw).hexdigest()
    private_write((directory or root()) / (handle + ".json"), raw)
    return handle


def load_text(record, *, directory=None):
    handle = record.get("text_handle", "")
    if not re.fullmatch(r"[a-f0-9]{64}", handle):
        raise ValueError("DOCUMENT_TEXT_HANDLE_INVALID")
    path = (directory or root()) / (handle + ".json")
    if path.is_symlink():
        raise ValueError("DOCUMENT_TEXT_INTEGRITY")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != handle:
        raise ValueError("DOCUMENT_TEXT_INTEGRITY")
    value = json.loads(raw)
    if (
        value["version"] != VERSION
        or value["reference"] != record.get("reference")
        or value["source_hash"] != (record.get("sha256") or record.get("content_hash"))
    ):
        raise ValueError("DOCUMENT_TEXT_IDENTITY")
    return value


def email_text(record):
    """Recover complete normalized email text from the existing exact-message cache."""
    if record.get("text_handle"):
        return load_text(record)
    reference = record.get("reference", "")
    if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", reference):
        cache = GmailSettings().cache
        pointer = cache / ("message-" + reference + ".json")
        if pointer.exists() and not pointer.is_symlink():
            key = json.loads(pointer.read_text()).get("key", "")
            path = cache / (key + ".json")
            if (
                re.fullmatch(r"version-[a-f0-9]{64}", key)
                and path.exists()
                and not path.is_symlink()
            ):
                message = Message.model_validate_json(path.read_text())
                if message.message_id == reference and message.content_hash == record.get(
                    "content_hash"
                ):
                    copy = dict(record)
                    copy["text_handle"] = store_text(
                        copy, [message.body], truncated=message.body_truncated
                    )
                    return load_text(copy)
    # Older stored evidence may only have an excerpt. Its missing text stays visible.
    copy = dict(record)
    copy["text_handle"] = store_text(
        copy, [record.get("excerpt", "")], truncated=record.get("excerpt_limited", True)
    )
    return load_text(copy)
