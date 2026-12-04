"""One schema, defined once. Extraction, validation, storage and evaluation all use these classes,
so a field cannot be called one thing in the prompt and another in the parser."""
from datetime import date

from pydantic import BaseModel, Field


class Release(BaseModel):
    library: str = Field(min_length=1, max_length=80)
    version: str = Field(min_length=1, max_length=40)
    release_date: date
    breaking_changes: bool
    summary: str = Field(max_length=300)
    evidence_url: str = Field(min_length=8, max_length=500)
    evidence_quote: str = Field(min_length=15, max_length=600, description="copied exactly from the page")
    confidence: float = Field(ge=0, le=1)


class Releases(BaseModel):
    releases: list[Release]


class Note(BaseModel):
    text: str = Field(min_length=1, max_length=1500)
    url: str = Field(min_length=8, max_length=500)
    quote: str = Field(min_length=10, max_length=800)


class Task(BaseModel):
    name: str = "library-releases"
    window_start: date
    window_end: date

    def instructions(self, target: str) -> str:
        return (f"Find every release of the software library '{target}' published between "
                f"{self.window_start} and {self.window_end} (inclusive). For each release give the version, the "
                f"publication date, whether it contains breaking changes, and a short summary. "
                f"Prefer the project's official release notes over mirrors, blogs or third-party sites. "
                f"If there were no releases in that period, say so.")
