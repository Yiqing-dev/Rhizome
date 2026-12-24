# SPDX-License-Identifier: Apache-2.0
"""RXF version 2: version 1 plus observations, what makes an asset reusable, where each inference comes
from, and the questions an item answers.

Everything version 1 has means the same here. What is new is optional, except on observations, and says
only what is known: a field that does not apply is left out. References must point at an item of the
file of the right kind (:data:`REFERENCES`); names are not looked up."""

from __future__ import annotations

import unicodedata
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator

from . import v1

Origin = Literal["paper", "model", "user"]
Text = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]

QUESTION_CHARS = 300
QUESTIONS_PER_ITEM = 12


def question_key(q: str) -> str:
    """Two questions with this in common are one: width, case and spacing do not count."""
    return " ".join(unicodedata.normalize("NFKC", q).casefold().split())


def tidy_questions(questions: list[str]) -> list[str]:
    out: dict[str, str] = {}
    for q in questions:
        out.setdefault(question_key(q), " ".join(unicodedata.normalize("NFC", q).split()))
    return list(out.values())


Questions = Annotated[
    list[Annotated[str, StringConstraints(min_length=1, max_length=QUESTION_CHARS, strip_whitespace=True)]],
    Field(max_length=QUESTIONS_PER_ITEM), AfterValidator(tidy_questions)]


class SourceRef(v1._Strict):
    doc: str | None = Field(None, description="Which file of the paper: main, or the id of an attached file (si1). "
                                              "Left out: the paper itself")
    page: int | None = Field(None, ge=1, description="Page of the PDF, counted from 1 (not the printed page number)")
    section: str | None = None
    figure: str | None = None
    table: str | None = None


_NOT_CONTENT = {"id", "source_ref", "field_origins", "retrieve_when", "origin", "interpretation_origin"}


class _Asked(BaseModel):
    retrieve_when: Questions = Field(default_factory=list, description=(
        "Up to three questions a reader would ask later that this item answers, in words the item does not use itself. "
        "A search aid, never evidence"))


class _Sourced(BaseModel):
    source_ref: SourceRef | None = Field(None, description="Where in the paper's files this is, when known")
    field_origins: dict[str, Origin] = Field(default_factory=dict, description=(
        "Who a field of this item comes from, by field name: paper (stated there), model (inferred), user"))

    @classmethod
    def content_fields(cls) -> list[str]:
        return [n for n in cls.model_fields if n not in _NOT_CONTENT]

    @model_validator(mode="after")
    def _origins_name_fields(self):
        unknown = [k for k in self.field_origins if k not in self.content_fields()]
        if unknown:
            raise ValueError(f"field_origins names no field of this item: {', '.join(unknown)}")
        return self

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema, handler) -> dict[str, Any]:
        out = handler(core_schema)
        handler.resolve_ref_schema(out)["properties"]["field_origins"]["propertyNames"] = {"enum": cls.content_fields()}
        return out


class Claim(v1.Claim, _Asked, _Sourced):
    reasoning: str | None = Field(None, description="How the evidence leads to the claim, in short, so it can be checked")
    alternative_explanations: list[Text] = Field(default_factory=list)


class Dataset(v1.Dataset, _Asked, _Sourced):
    experimental_design: str | None = Field(None, description="Pairing, independent units, sampling design")
    unique_properties: list[Text] = Field(default_factory=list, description="What few other datasets have")
    validation_value: list[Text] = Field(default_factory=list, description="What could be tested with it")
    limitations: list[Text] = Field(default_factory=list)


class Method(v1.Method, _Asked, _Sourced):
    assumptions: list[Text] = Field(default_factory=list)
    failure_conditions: list[Text] = Field(default_factory=list, description="When it breaks, as something one can observe")
    components: list[Text] = Field(default_factory=list, description="Parts that can be used on their own")
    complexity: str | None = Field(None, description="As reported, with what the variables stand for and the size it was run at")


class Idea(v1.Idea, _Asked, _Sourced):
    original_context: str | None = Field(None, description="What it was in this paper, with its concrete objects")
    evidence: str | None = Field(None, description="Location in the paper")
    abstraction: str | None = Field(None, description="The principle behind it")
    prerequisites: list[Text] = Field(default_factory=list, description="What must hold where it is used")


class Assets(v1._Strict):
    datasets: list[Dataset] = Field(default_factory=list)
    methods: list[Method] = Field(default_factory=list)
    ideas: list[Idea] = Field(default_factory=list)


class Issue(v1.Issue, _Asked, _Sourced):
    affected_claims: list[str] = Field(default_factory=list, description="ids of the claims in this file it weakens")


class UserInsight(v1.UserInsight, _Asked):
    pass


_EXPLAINED: dict[str, Any] = {  # the same rule as Observation._says_who_explains, for readers of the schema
    "if": {"properties": {"significance": {"type": "string"}}, "required": ["significance"]},
    "then": {"properties": {"interpretation_origin": {"enum": ["paper", "model", "user"]}}, "required": ["interpretation_origin"]}}


class Observation(v1._Strict, _Asked, _Sourced):
    model_config = {"json_schema_extra": _EXPLAINED}

    id: Text = Field(description="Local id, unique within this file (o1, o2, ...)")
    text: Text = Field(description="What was observed, without interpretation")
    evidence: Text = Field(description="Location in the paper (required)")
    origin: Origin = Field("paper", description="Who made the observation; paper unless it is not reported there")
    context: str | None = Field(None, description="Under which conditions")
    significance: str | None = Field(None, description="What it may mean: an interpretation, with interpretation_origin")
    interpretation_origin: Origin | None = None
    links_to: list[str] = Field(default_factory=list, description="ids of items in this file")

    @model_validator(mode="after")
    def _says_who_explains(self):
        if self.significance and self.interpretation_origin is None:
            raise ValueError("significance needs interpretation_origin: paper, model or user")
        return self


class RxfDocument(v1.RxfDocument):
    rxf_version: Literal[2]  # type: ignore[assignment]
    claims: list[Claim] = Field(default_factory=list)  # type: ignore[assignment]
    observations: list[Observation] = Field(default_factory=list, description=(
        "Findings worth keeping that are no claim, dataset, method or idea yet"))
    assets: Assets = Field(default_factory=Assets)  # type: ignore[assignment]
    issues: list[Issue] = Field(default_factory=list)  # type: ignore[assignment]
    user_insights: list[UserInsight] = Field(default_factory=list)  # type: ignore[assignment]


# where a reference may point: field -> the kinds of item it accepts
REFERENCES: dict[tuple[str, str], tuple[str, ...]] = {
    ("observation", "links_to"): ("topic", "claim", "dataset", "method", "idea", "observation", "user_insight"),
    ("user_insight", "links_to"): ("topic", "claim", "dataset", "method", "idea", "observation", "user_insight"),
    ("review_card", "about"): ("topic", "claim", "dataset", "method", "idea", "observation", "user_insight"),
    ("issue", "affected_claims"): ("claim",),
    ("idea", "transfer.to"): ("topic",),
}
