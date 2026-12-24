# SPDX-License-Identifier: Apache-2.0
"""RXF version 1: the models. Published as ``rxf-spec/schema/rxf-v1.schema.json``; exports in it stay
valid for good, so nothing here changes any more (new fields belong in the newest version)."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Item(_Strict):
    id: str | None = Field(None, description="Local id, unique within this file (e.g. c1, m2); "
                                             "user_insights.links_to and review_cards.about refer to it")


PaperType = Literal["research", "tool", "resource", "benchmark", "review", "protocol"]


_MD_LINK = re.compile(r"^\[(?P<text>[^\]]*)\]\((?P<href>[^)\s]+)\)(?P<tail>.*)$")


def unwrap_markdown_link(v: str | None) -> str | None:
    """A URL that a chat UI rendered as markdown, `[https://x](https://x)rest`, back to the plain
    URL. Only when the link text is itself the start of the href (an autolink), so a real label
    is left alone."""
    if v is None:
        return v
    m = _MD_LINK.match(v.strip())
    if not m:
        return v
    text, href, tail = m.group("text"), m.group("href"), m.group("tail")
    return (href + tail) if href.startswith(text) or text.startswith(href) else v


class Paper(_Strict):
    doi: str | None = Field(None, description="DOI without the https://doi.org/ prefix")
    title: str
    year: int | None = Field(None, ge=1600, le=2100)
    type: list[PaperType] = Field(default_factory=list)
    organisms: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    authors: list[str] = Field(default_factory=list)
    venue: str | None = None
    url: str | None = None

    @field_validator("url")
    @classmethod
    def _plain_url(cls, v: str | None) -> str | None:
        return unwrap_markdown_link(v)

    @field_validator("doi")
    @classmethod
    def _strip_doi(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        for prefix in ("https://doi.org/", "http://doi.org/", "doi:", "DOI:"):
            if v.startswith(prefix):
                v = v[len(prefix):]
        return v


class TopicRef(_Item):
    name: str
    relation: Literal["about", "applicable_to"]
    aliases: list[str] = Field(default_factory=list,
                               description="Other names for the same topic (the Chinese name, an acronym), "
                                           "so it is matched to an existing topic instead of becoming a second one")


class Claim(_Item):
    text: str
    evidence_type: Literal["causal", "correlational", "speculative"]
    evidence: str = Field(description="Location in the paper, e.g. 'Fig. 3B' (required)")
    boundary: str | None = None
    logic_jump: bool = False
    stance: Literal["supports", "contradicts"] = "supports"


class Dataset(_Item):
    accession: str | None = None
    database: Literal["GEO", "SRA", "ENA", "GSA", "CNGB", "ArrayExpress", "Zenodo", "other"] | None = None
    name: str | None = None
    organism: str | None = None
    tissue: str | None = None
    modality: str | None = None
    scale: str | int | None = None
    public: Literal["yes", "no", "unknown"] | bool | None = None  # true | false | unknown, like maintained
    role: Literal["uses", "produces"] = "uses"
    evidence: str | None = None

    @model_validator(mode="after")
    def _needs_identity(self) -> "Dataset":
        if not (self.accession or self.name):
            raise ValueError("dataset needs an accession or a name")
        return self


class Method(_Item):
    name: str
    repo: str | None = None
    biotools: str | None = None
    role: Literal["proposes", "uses", "evaluates"] = "uses"
    io: str | None = None
    maintained: Literal["yes", "no", "unknown"] | bool | None = None
    modality: str | None = None
    extends: list[str] = Field(default_factory=list)
    evidence: str | None = None

    @field_validator("repo")
    @classmethod
    def _plain_repo(cls, v: str | None) -> str | None:
        return unwrap_markdown_link(v)


class Transfer(_Strict):
    type: Literal["cross-species", "cross-modality", "cross-problem"]
    to: str | None = None
    barrier: str | None = None


class Idea(_Item):
    text: str
    transfer: Transfer | None = None
    origin: Literal["model", "user"] = "model"


class Assets(_Strict):
    datasets: list[Dataset] = Field(default_factory=list)
    methods: list[Method] = Field(default_factory=list)
    ideas: list[Idea] = Field(default_factory=list)


class Issue(_Item):
    severity: Literal["minor", "major", "critical"]
    location: str | None = None
    text: str
    test: str | None = None


class UserInsight(_Item):
    text: str
    links_to: list[str] = Field(default_factory=list, description="ids of items in this file")


class ReviewCard(_Item):
    q: str
    a: str
    about: str | None = Field(None, description="id of the item in this file the card is about")


class RxfDocument(_Strict):
    rxf_version: Literal[1]
    id: str | None = Field(None, description="Id of this export, assigned by the exporting chat")
    exported_at: str | None = Field(None, description="When the export was written (ISO 8601)")
    language: str | None = Field(None, description="Main language of the free-text values, e.g. zh-CN, en")
    instructions_version: str | float | int | None = Field(None, description="Version of the export instructions, copied as is")

    @field_validator("instructions_version", mode="before")
    @classmethod
    def _version_text(cls, v):
        return str(v) if isinstance(v, (int, float)) else v  # YAML reads 2026.10 as a number
    prompt_version: str | None = None
    depth: Literal["light", "deep"] = "light"
    paper: Paper
    tldr: list[str] = Field(default_factory=list, max_length=5)
    topics: list[TopicRef] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    assets: Assets = Field(default_factory=Assets)
    issues: list[Issue] = Field(default_factory=list)
    user_insights: list[UserInsight] = Field(default_factory=list)
    review_cards: list[ReviewCard] = Field(default_factory=list)
