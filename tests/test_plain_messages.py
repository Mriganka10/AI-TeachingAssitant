"""Narration says each term once, and people never see technical details."""

from app.core.languages import spoken_text
from app.core.user_messages import BUSY, FONT, LIMIT, SETUP, VOICE, public_message


def test_english_gloss_is_shown_but_not_spoken_twice():
    assert spoken_text("এটি সেরিব্রাম (Cerebrum), চিন্তা নিয়ন্ত্রণ করে।", "Bengali") == "এটি সেরিব্রাম, চিন্তা নিয়ন্ত্রণ করে।"
    assert spoken_text("यह हृदय [Heart] है।", "Hindi") == "यह हृदय है।"
    # Formulas, single-letter labels and doubled words stay as they are.
    assert spoken_text("সূত্র (x + 1)^2 এবং অংশ (a), ধীরে ধীরে।", "Bengali") == "সূত্র (x + 1)^2 এবং অংশ (a), ধীরে ধীরে।"
    # English narration keeps its brackets: nothing is said twice there.
    assert spoken_text("Blood (deoxygenated) returns.", "English") == "Blood (deoxygenated) returns."


def test_narration_sent_to_the_voice_is_cleaned(monkeypatch, tmp_path):
    from app.artifacts import video
    from app.core import languages

    sent = {}

    def fake_elevenlabs(text, path):
        sent["text"] = text

    monkeypatch.setattr(video.settings, "video_tts_provider", "elevenlabs")
    monkeypatch.setattr(video, "_create_elevenlabs_narration", fake_elevenlabs)
    with languages.using_language("Bengali", "সেরিব্রাম"):
        video._create_narration("সেরিব্রাম (Cerebrum) চিন্তা করে।", tmp_path / "a.wav")
    assert sent["text"] == "সেরিব্রাম চিন্তা করে।"


def test_technical_messages_become_plain():
    assert public_message("OPENAI_API_KEY is required. Configure it as an environment variable.") == SETUP
    assert public_message("ElevenLabs narration failed (401): invalid key") in {SETUP, VOICE}
    assert public_message("ElevenLabs narration failed (500): server error") == VOICE
    assert public_message("Gemini could not make the shot: billing not enabled") == LIMIT
    assert public_message("Could not connect to OpenAI: timed out") == BUSY
    assert public_message("No installed font covers this language's script (bengali). Install Noto Sans Bengali.") == FONT
    kept = public_message(
        "Your teacher's guide and slides are ready, but the video could not be made this time: "
        "Missing credentials. Please pass an `api_key`."
    )
    assert kept.startswith("Your teacher's guide and slides are ready, but the video could not be made this time.")
    assert "api_key" not in kept and kept.endswith(SETUP)


def test_plain_messages_are_left_alone():
    for text in (
        "Choose a photo first.",
        "No class has this code. Check it and try again.",
        "Include a model answer to improve marking.",
        "This quiz has closed.",
    ):
        assert public_message(text) == text
    assert public_message(None) is None


def test_error_responses_hide_technical_details():
    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    from app.main import app

    @app.get("/api/__test_technical_error")
    def boom():
        raise HTTPException(status_code=502, detail="OpenAI request failed (429): quota exceeded")

    response = TestClient(app).get("/api/__test_technical_error")
    assert response.status_code == 502
    assert response.json() == {"detail": LIMIT}
