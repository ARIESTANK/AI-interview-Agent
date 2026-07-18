"""One-shot scoring of a finished interview transcript using Gemini's text API.

This is separate from GeminiLiveLLMService (which is speech-to-speech only
and has no clean way to force JSON output). We make a single non-streaming
text call here instead.
"""

import json
import os

from google import genai
from google.genai import types
from loguru import logger

SCORING_MODEL = os.getenv("GEMINI_SCORING_MODEL", "gemini-2.5-flash")

SCORING_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "score": {
            "type": "INTEGER",
            "description": "Overall score from 1 (poor) to 10 (excellent).",
        },
        "strengths": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "2-4 short, specific strengths observed.",
        },
        "improvements": {
            "type": "ARRAY",
            "items": {"type": "STRING"},
            "description": "2-4 short, specific areas to improve.",
        },
        "summary": {
            "type": "STRING",
            "description": "One or two encouraging sentences summarizing performance.",
        },
    },
    "required": ["score", "strengths", "improvements", "summary"],
}


def _transcript_from_context(context_messages: list[dict]) -> str:
    """Render the LLMContext message history as a plain transcript.

    Skips the system prompt and the synthetic kickoff instruction — we only
    want what was actually said back and forth.
    """
    lines = []
    for i, msg in enumerate(context_messages):
        role = msg.get("role")
        content = msg.get("content")
        if role == "system":
            continue
        if i == 1 and role == "user":
            # This is the synthetic kickoff instruction we seeded the
            # context with, not something the candidate said.
            continue
        if not content:
            continue
        speaker = "Candidate" if role == "user" else "Interviewer"
        lines.append(f"{speaker}: {content}")
    return "\n".join(lines)


async def score_interview(field_label: str, context_messages: list[dict]) -> dict:
    """Call Gemini once, asking it to grade the transcript. Returns a dict
    matching SCORING_SCHEMA, or a fallback dict on any failure — this should
    never raise, since it runs in response to a client request mid-session.
    """
    transcript = _transcript_from_context(context_messages)

    if not transcript.strip():
        logger.warning("score_interview: empty transcript, returning fallback")
        return {
            "score": 0,
            "strengths": [],
            "improvements": ["No answers were recorded for this session."],
            "summary": "The interview ended before any answers were captured.",
        }

    prompt = (
        f"You are grading a spoken mock interview for the '{field_label}' field.\n"
        "Here is the transcript so far:\n\n"
        f"{transcript}\n\n"
        "Grade the candidate's answers on clarity, relevance, and depth. "
        "Be fair but honest — this is practice feedback, not a pass/fail gate."
    )

    try:
        client = genai.Client(api_key=os.getenv("GOOGLE_API_KEY"))
        response = await client.aio.models.generate_content(
            model=SCORING_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=SCORING_SCHEMA,
            ),
        )
        result = json.loads(response.text)
        # Clamp score defensively in case the model ignores the schema bounds.
        result["score"] = max(0, min(10, int(result.get("score", 0))))
        return result
    except Exception as exc:  # noqa: BLE001 - this must never crash the call
        logger.error(f"score_interview failed: {exc}")
        return {
            "score": 0,
            "strengths": [],
            "improvements": [],
            "summary": "Scoring failed due to a server error. Your interview was still recorded.",
        }
