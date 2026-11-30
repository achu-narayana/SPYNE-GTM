"""A draft email: sentences that each cite evidence or an approved claim."""

from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from spyne_gtm.core.models import content_hash

#: Typographic characters models like to produce, mapped to plain ones.
_PLAIN = str.maketrans(
    {chr(c): "-" for c in (0x2010, 0x2011, 0x2012, 0x2013, 0x2014)}
    | {chr(0x2018): "'", chr(0x2019): "'", chr(0x201C): '"', chr(0x201D): '"'}
    | {chr(0x00A0): " ", chr(0x2026): "..."}
)


def plain_text(value: str) -> str:
    return value.translate(_PLAIN).strip()


PlainText = Annotated[str, AfterValidator(plain_text)]


class Sentence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Annotated[PlainText, Field(min_length=1, max_length=400)]
    evidence_ids: list[Annotated[str, Field(pattern=r"^E\d{1,3}$")]] = Field(default_factory=list)
    claim_id: Annotated[str, Field(pattern=r"^C\d{1,2}$")] | None = None
    #: Greetings, questions and sign-offs that state no fact.
    is_courtesy: bool = False


class DraftContent(BaseModel):
    """What a writer (model or template) returns. There is no recipient field on purpose."""

    model_config = ConfigDict(extra="forbid")
    subject: Annotated[PlainText, Field(min_length=3, max_length=120)]
    sentences: Annotated[list[Sentence], Field(min_length=2, max_length=12)]

    @property
    def body(self) -> str:
        """Greetings and sign-offs get their own paragraph; facts are joined into one."""
        paragraphs: list[list[str]] = []
        for sentence in self.sentences:
            if sentence.is_courtesy or not paragraphs or not paragraphs[-1]:
                paragraphs.append([sentence.text.strip()])
                if sentence.is_courtesy:
                    paragraphs.append([])
            else:
                paragraphs[-1].append(sentence.text.strip())
        return "\n\n".join(" ".join(p) for p in paragraphs if p)

    @property
    def content_hash(self) -> str:
        return content_hash(f"{self.subject}\n{self.body}")
