"""Plain messages for people using the app, never technical details.

Errors from the AI services, storage, email and configuration can mention API keys, provider
names, environment variables, status codes and file paths. Those details are useful in the
server log, but mean nothing to a teacher or student and should not be shown to them.

`public_message` keeps a message that is already written for people, and swaps a technical one
for a plain sentence that says what to do. A plain lead-in such as "Your guide and slides are
ready, but the video could not be made this time:" is kept, and only the technical part after
it is replaced. The original text stays in the database and the server log.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

# Anything that names the technology behind the app rather than what the person did.
_TECHNICAL = re.compile(
    r"api[ _-]?key|_KEY\b|_ID\b|credential|environment variable|\.env\b|configure|"
    r"openai|gemini|elevenlabs|anthropic|claude|veo\b|omni\b|imagen|aws\b|\bs3\b|\bses\b|textract|boto3|"
    r"bedrock|google|workload_identity|admin_api_key|font_dir|noto sans|fonts\.google|"
    r"traceback|exception|errno|stack|\(\s*\d{3}\s*\)|\bhttps?://|status code|"
    r"\bjson\b|structured (?:content|response)|model (?:response|returned)|the model\b(?! answer)|"
    r"interaction id|operation name|download address|quota|rate.?limit|billing|"
    r"ffmpeg|manim|pango|uvicorn|sqlalchemy|sqlite|postgres|database|"
    r"[A-Z][A-Z0-9]+_[A-Z0-9_]+",  # SETTING_NAMES
    re.IGNORECASE,
)

SETUP = "This feature is not set up on the server yet. Please ask your administrator."
LIMIT = "The AI service has reached its usage limit for now. Please try again later."
VOICE = "The voice for the video could not be recorded. Please try again in a few minutes."
FONT = (
    "Videos in this language cannot be made on this server yet. "
    "Please ask your administrator to install a font for it."
)
EMAIL = "The email could not be sent. Please try again later."
FILE = "This file could not be read. Try a PDF or Word file with selectable text."
BUSY = "The AI service had a problem. Please try again in a few minutes."


def is_technical(text: str) -> bool:
    return bool(_TECHNICAL.search(text or ""))


def _plain_for(text: str) -> str:
    lowered = text.lower()
    if "font" in lowered:
        return FONT
    if re.search(r"quota|rate.?limit|billing|\b429\b|insufficient", lowered):
        return LIMIT
    if re.search(r"api[ _-]?key|credential|must be configured|is required|environment variable|_KEY\b|_ID\b|"
                 r"s3_bucket|configure|not set", text, re.IGNORECASE):
        return SETUP
    if re.search(r"elevenlabs|narration|speech|voice", lowered):
        return VOICE
    if re.search(r"\bses\b|email", lowered):
        return EMAIL
    if re.search(r"textract|ocr|boto3", lowered):
        return FILE
    return BUSY


def public_message(text: str | None) -> str | None:
    """The message to show a person: as written if plain, otherwise a plain replacement."""
    if not text:
        return text
    message = str(text).strip()
    if not is_technical(message):
        return message
    logger.info("Technical detail hidden from the user: %s", message[:500])
    # Keep a plain lead-in ("...the video could not be made this time: <technical>").
    head, separator, tail = message.partition(": ")
    if separator and head and not is_technical(head):
        return f"{head.rstrip('.')}. {_plain_for(tail)}"
    return _plain_for(message)
