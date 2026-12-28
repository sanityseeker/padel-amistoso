"""The in-app guide (``features/guide/guide.json``): complete, plain, and true to the app's labels."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "frontend" / "admin-app" / "src"
GUIDE = json.loads((SRC / "features" / "guide" / "guide.json").read_text())
STORIES = json.loads((SRC / "features" / "guide" / "stories.json").read_text())
LANGUAGES = ("en", "es", "ru")
LABEL = re.compile(r"\[\[(.*?)\]\]")
# ASD-STE100: 20 words for an instruction, 25 for an explanation.
MAX_WORDS = 25


def _stages() -> list[dict]:
    return [stage for story in STORIES.values() for stage in story["stages"]]


def _steps() -> list[dict]:
    tasks = [step for tasks in GUIDE.values() for task in tasks for step in task["steps"]]
    return tasks + [step for stage in _stages() for step in stage["steps"]]


def _story_texts() -> list[dict[str, str]]:
    texts = [story[key] for story in STORIES.values() for key in ("title", "intro")]
    for stage in _stages():
        texts += [stage[key] for key in ("title", "goal", "others", "done")]
        texts += [step["text"] for step in stage["steps"]]
        texts += [question[key] for question in stage["questions"] for key in ("q", "a")]
    return texts


def _texts() -> list[dict[str, str]]:
    return _story_texts() + [
        text
        for tasks in GUIDE.values()
        for task in tasks
        for text in (
            task["title"],
            task["summary"],
            *(step[key] for step in task["steps"] for key in ("text", "note") if key in step),
        )
    ]


def test_every_text_has_every_language_with_the_same_labels() -> None:
    for text in _texts():
        assert sorted(text) == sorted(LANGUAGES), text
        assert all(text.values()), text
        labels = sorted(LABEL.findall(text["en"]))
        assert all(sorted(LABEL.findall(value)) == labels for value in text.values()), text


def test_task_ids_are_unique_per_role() -> None:
    assert sorted(GUIDE) == ["organizers", "players"]
    for tasks in GUIDE.values():
        ids = [task["id"] for task in tasks]
        assert len(ids) == len(set(ids))


def test_every_task_has_a_phase() -> None:
    assert {task["group"] for tasks in GUIDE.values() for task in tasks} <= {"before", "during", "after"}


def test_every_stage_of_a_story_is_complete() -> None:
    assert sorted(STORIES) == ["organizers", "players", "pozo"]
    folder = SRC / "features" / "guide" / "shots"
    for stage in _stages():
        title = stage["title"]["en"]
        shots = [step["shot"] for step in stage["steps"] if "shot" in step]
        assert shots, f"{title}: a stage needs a picture"
        missing = [
            f"{lang}/{s}" for lang in LANGUAGES for s in shots if not (folder / lang / f"guide-{s}.webp").is_file()
        ]
        assert missing == [], title
        assert len(stage["questions"]) >= 2, title


def test_english_sentences_stay_short() -> None:
    long = [
        sentence
        for text in _texts()
        for sentence in re.split(r"(?<=[.!?])\s+", LABEL.sub(r"\1", text["en"]))
        if len(sentence.split()) > MAX_WORDS
    ]
    assert long == []
    instructions = [step["text"]["en"] for step in _steps()]
    assert [
        s for x in instructions for s in re.split(r"(?<=[.!?])\s+", LABEL.sub(r"\1", x)) if len(s.split()) > 20
    ] == []


def test_english_follows_simplified_technical_english() -> None:
    """One instruction in a sentence, no contractions, no present perfect."""
    verbs = "tap|open|select|enter|check|copy|save|send|write|set|turn|add|show|give|press|choose"
    two_instructions = re.compile(rf"\b(?:and|, then) (?:{verbs})\b", re.IGNORECASE)
    start = re.compile(rf"^(?:{verbs}|look|go|log)\b", re.IGNORECASE)
    texts = [LABEL.sub("X", text["en"]) for text in _texts()]
    sentences = [s for text in texts for s in re.split(r"(?<=[.!?:])\s+", text)]
    assert [s for s in sentences if start.search(s) and two_instructions.search(s)] == []
    assert [s for s in sentences if re.search(r"n't\b|'(?:re|ll|ve)\b|\b(?:has|have) been\b", s)] == []


@pytest.mark.parametrize("language", ["es", "ru"])
def test_named_buttons_exist_and_are_translated(language: str) -> None:
    code = "".join(path.read_text() for path in SRC.rglob("*.ts*"))
    catalog = json.loads((SRC / "locales" / f"{language}.json").read_text())
    labels = {label for text in _texts() for label in LABEL.findall(text["en"])}
    renamed = sorted(x for x in labels if not any(f"{q}{x}{q}" in code.replace("\\'", "'") for q in "'\""))
    assert renamed == [], "the guide names a button the app no longer has"
    assert sorted(labels - catalog.keys()) == []


def test_every_screenshot_exists_in_every_language() -> None:
    steps = [step for tasks in GUIDE.values() for task in tasks for step in task["steps"]]
    assert [step["text"]["en"] for step in steps if "shot" not in step] == [], "every step has a picture"
    shots = {step["shot"] for step in steps}
    folder = SRC / "features" / "guide" / "shots"
    missing = [f"{lang}/{s}" for lang in LANGUAGES for s in shots if not (folder / lang / f"guide-{s}.webp").is_file()]
    assert missing == [], "run `npm run guide:shots` in frontend/admin-app"


@pytest.mark.parametrize("language", LANGUAGES)
def test_walkthrough_spots_lie_inside_their_pictures(language: str) -> None:
    spots = json.loads((SRC / "features" / "guide" / "shots" / language / "spots.json").read_text())
    shots = {step["shot"] for tasks in GUIDE.values() for task in tasks for step in task["steps"] if "shot" in step}
    # The TV view has no single control to tap.
    assert shots - spots.keys() == {"p-tv"}
    assert [s for s, (x, y, w, h) in spots.items() if x < 0 or y < 0 or x + w > 101 or y + h > 101] == []


def test_russian_follows_the_controlled_style() -> None:
    """Typography and words that the project's controlled Russian does not use."""
    russian = [LABEL.sub("X", text["ru"]) for text in _texts()]
    assert [t for t in russian if '"' in t or "..." in t or " - " in t] == []
    # "Вы" and "Ваш" take a capital only at the start of a sentence.
    assert [t for t in russian if re.search(r"(?<![.!?:] )(?<!^)\b(?:Вы|Ваш)", t)] == []
    forbidden = r"необходимо|\bданн(?:ый|ая|ое|ого|ом)\b|\bявляется|осуществ|посредством|в случае если|при наличии|произвести|\bбыл[аио]?\b"
    assert [t for t in russian if re.search(forbidden, t, re.IGNORECASE)] == []
    assert [t for t in russian if re.search(r"\b(?:еще|счет)\b", t)] == []
