from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from vision.ocr import OcrResult

_PUNCTUATION = re.compile(r"[\s:：,，。.、;；!！?？·|/\\()（）\[\]【】<>《》\"'“”‘’_-]")


def normalize_ui_text(value: str) -> str:
    """Normalize OCR text for UI labels without changing Chinese characters."""
    return _PUNCTUATION.sub("", str(value or "")).casefold()


@dataclass(frozen=True)
class UiTextMatch:
    result: OcrResult
    label: str


@dataclass(frozen=True)
class UiTextSnapshot:
    items: tuple[OcrResult, ...]

    @property
    def text(self) -> str:
        return " ".join(item.text for item in self.items)

    @property
    def normalized(self) -> str:
        return "".join(normalize_ui_text(item.text) for item in self.items)

    def has(self, *labels: str, min_confidence: float = 0.55, exact: bool = False) -> bool:
        return self.find(*labels, min_confidence=min_confidence, exact=exact) is not None

    def has_all(self, *labels: str, min_confidence: float = 0.55) -> bool:
        return all(self.has(label, min_confidence=min_confidence) for label in labels)

    def find(
        self,
        *labels: str,
        min_confidence: float = 0.55,
        exact: bool = False,
        exclude: Iterable[str] = (),
    ) -> UiTextMatch | None:
        excluded = tuple(normalize_ui_text(value) for value in exclude)
        candidates: list[UiTextMatch] = []
        for result in self.items:
            if result.confidence < min_confidence:
                continue
            text = normalize_ui_text(result.text)
            if not text or any(value and value in text for value in excluded):
                continue
            for label in labels:
                needle = normalize_ui_text(label)
                if not needle:
                    continue
                if (text == needle if exact else needle in text):
                    candidates.append(UiTextMatch(result, label))
                    break
        if not candidates:
            return None
        # Prefer the most confident OCR box; ties favour the longer exact label.
        return max(
            candidates,
            key=lambda match: (
                match.result.confidence,
                len(normalize_ui_text(match.result.text)),
            ),
        )

    def all(self, *labels: str, min_confidence: float = 0.55) -> list[OcrResult]:
        found: list[OcrResult] = []
        for label in labels:
            match = self.find(label, min_confidence=min_confidence)
            if match is not None and match.result not in found:
                found.append(match.result)
        return found


def build_snapshot(results: Iterable[OcrResult]) -> UiTextSnapshot:
    return UiTextSnapshot(tuple(results))

