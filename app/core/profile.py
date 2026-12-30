"""Sign-up details asked once after sign-in, by kind of account.

Teachers and researchers: name, email, department, mobile number, years of experience, and their
experience in their own words (what they teach or research, and where).
Students: name, email, course, batch, specialisation or CGPA (at least one), mobile number.
Admin sessions (Kairoz team): name only.

The email is the sign-in email and is never asked again. The name is kept in users.full_name (as
before), the rest in users.profile. An account with a detail missing is asked for it at its next
sign-in, so accounts made before these details existed fill them in once.
"""

from __future__ import annotations

import re

from fastapi import HTTPException

# (key, label, required). "specialisation" and "cgpa" are checked together: one of them is needed.
STAFF_FIELDS = (("department", "Department", True), ("mobile", "Mobile number", True),
                ("experience", "Years of experience", True), ("experience_details", "Your experience", True))
STUDENT_FIELDS = (("course", "Course", True), ("batch", "Batch", True), ("specialisation", "Specialisation", False),
                  ("cgpa", "CGPA", False), ("mobile", "Mobile number", True))


def fields_for(role: str, *, admin: bool = False) -> tuple:
    from app.core.auth import is_student

    if admin:
        return ()
    return STUDENT_FIELDS if is_student(role) else STAFF_FIELDS


def missing(role: str, name: str, profile: dict | None, *, admin: bool = False) -> list[str]:
    """Labels of the details still to give ([] when complete)."""
    profile = profile or {}
    gaps = [] if (name or "").strip() else ["Name"]
    fields = fields_for(role, admin=admin)
    gaps += [label for key, label, required in fields if required and not str(profile.get(key) or "").strip()]
    if fields is STUDENT_FIELDS and not (str(profile.get("specialisation") or "").strip()
                                         or str(profile.get("cgpa") or "").strip()):
        gaps.append("Specialisation or CGPA")
    return gaps


def _text(value, label: str, limit: int = 120) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > limit:
        raise HTTPException(status_code=422, detail=f"{label} is too long (at most {limit} characters).")
    return text


def clean_mobile(raw) -> str:
    """An Indian mobile number as +91 and 10 digits. Accepts spaces, dashes, +91, 91 or a leading 0."""
    digits = re.sub(r"[\s\-().]", "", str(raw or ""))
    digits = re.sub(r"^(\+91|0091|91(?=\d{10}$)|0(?=\d{10}$))", "", digits)
    if not re.fullmatch(r"[6-9]\d{9}", digits):
        raise HTTPException(status_code=422, detail="Enter a 10-digit Indian mobile number, for example 98765 43210.")
    return "+91" + digits


def clean_experience(raw) -> str:
    text = _text(raw, "Experience", 20).lower().replace("years", "").replace("year", "").replace("yrs", "").strip()
    try:
        years = float(text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter your experience in years, for example 5.") from exc
    if not 0 <= years <= 60:
        raise HTTPException(status_code=422, detail="Experience should be between 0 and 60 years.")
    return f"{years:g}"


def clean_cgpa(raw) -> str:
    text = _text(raw, "CGPA", 10)
    if not text:
        return ""
    try:
        value = float(text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter your CGPA as a number out of 10, for example 8.2.") from exc
    if not 0 <= value <= 10:
        raise HTTPException(status_code=422, detail="CGPA should be between 0 and 10.")
    return f"{value:g}"


def clean(role: str, values: dict, *, admin: bool = False) -> dict:
    """The details to keep, checked. Raises 422 with a plain message."""
    fields = fields_for(role, admin=admin)
    out: dict[str, str] = {}
    for key, label, required in fields:
        raw = values.get(key)
        if key == "mobile":
            value = clean_mobile(raw) if str(raw or "").strip() else ""
        elif key == "experience":
            value = clean_experience(raw) if str(raw or "").strip() else ""
        elif key == "cgpa":
            value = clean_cgpa(raw)
        elif key == "experience_details":
            value = _text(raw, label, 1000)
        else:
            value = _text(raw, label)
        if required and not value:
            raise HTTPException(status_code=422, detail=f"{label} is required.")
        out[key] = value
    if fields is STUDENT_FIELDS and not (out["specialisation"] or out["cgpa"]):
        raise HTTPException(status_code=422, detail="Give your specialisation or your CGPA.")
    return out


def public(role: str, profile: dict | None, *, admin: bool = False) -> dict:
    """The details of this kind of account, for the page (no other keys)."""
    profile = profile or {}
    return {key: str(profile.get(key) or "") for key, _, _ in fields_for(role, admin=admin)}
