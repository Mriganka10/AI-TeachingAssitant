"""Learner wording for the fixed labels of a study pack (a lesson a student asked for).

A lesson made by a teacher is a teacher's guide: "Teacher's copy", "Classroom activity",
"Session plan". A student who asks about a topic gets the same package written for them, so
these labels are swapped for learner wording while their files are built (see
`app.core.labels.for_learner`). Keys are the English labels used in the exporters; each value
is wrapped in T(...) so the label translator picks it up for lessons in other languages.
"""

from __future__ import annotations


def T(text: str) -> str:
    """Marks a label for the translator (see app.core.labels); returns it unchanged."""
    return text


LEARNER_LABELS: dict[str, str] = {
    "TEACHER'S GUIDE - CONTAINS ANSWER KEYS": T("STUDY GUIDE - ANSWERS INCLUDED"),
    "TEACHER'S GUIDE": T("STUDY GUIDE"),
    (
        "This is the teacher's copy. It has the answer keys, model answers, timings and teaching "
        "notes, so keep it for your own use. Share the slides and the video with students."
    ): T(
        "This is your study guide. It explains the topic part by part, with worked examples, "
        "self-test questions with their answers, and further reading. Try each question before "
        "you read its answer."
    ),
    "Teacher's copy": T("Your study guide"),
    "Teacher's guide": T("Study guide"),
    "Session at a Glance": T("At a Glance"),
    "Lesson purpose": T("Why this matters"),
    "Session Plan": T("Study Plan"),
    "Teaching Focus": T("What you will learn"),
    "Detailed Lecture Notes": T("Study Notes"),
    "Lecture Section": T("Part"),
    "Audience": T("Written for"),
    "Duration": T("Study time"),
    "Teaching notes": T("How to approach this case"),
    "Classroom activity": T("Try it yourself"),
    "Mini discussion": T("Think about it"),
    "Closing prompt": T("Before you move on"),
    "Board / Slide Work": T("Notes to keep"),
    "Common Errors to Address": T("Common Mistakes to Avoid"),
    "Teaching tip": T("Study tip"),
    "Assessment and Engagement Toolkit": T("Test Yourself"),
    "Answer key and rationale": T("Answer and why"),
    "Assignments": T("Practice Tasks"),
    "Assignment": T("Practice task"),
    "Viva Questions and Expected Answers": T("Viva and Interview Practice"),
    "Expected Answer / Talking Points": T("Good answer / points to make"),
    "Bloom's Taxonomy Mapping": T("What Each Question Tests"),
    "Evidence Base Named in the Teaching Plan": T("Evidence Used in This Guide"),
    "Before You Teach": T("Before You Rely on This"),
    "Look at these first": T("Read or check these next"),
}
