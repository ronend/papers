"""What the API accepts."""

from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

MAX_FILE_BYTES = 40 * 1024 * 1024
MAX_FILES_PER_USER = 10_000
MAX_FILES_PER_DOCUMENT = 10
MAX_TAGS = 10
MAX_DOCUMENTS_AT_ONCE = 500
MAX_FIELDS = 200
ALWAYS_SENSITIVE = {"document_number", "account_number"}  # the same as in extraction
# The properties that can be put on a document's card. Its name is always there.
MARKABLE = {"subject", "docType", "issueDate", "expiryDate", "tags", "state", "description"}

ContentType = Literal["application/pdf", "image/png", "image/jpeg"]
DocType = Literal[
    "passport", "driver_license", "id_card", "birth_certificate", "visa",
    "insurance", "vehicle_registration", "medical", "invoice", "receipt",
    "contract", "bank_statement", "tax", "certificate", "letter", "other",
]
Name = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=50)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50, pattern="^[^,]*$")]
Subject = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Value = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


def once(tags: list[str]) -> list[str]:
    """Each tag once, ignoring case, in the order given."""
    kept = {}
    for tag in tags:
        kept.setdefault(tag.casefold(), tag)
    return list(kept.values())


class NewFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Label = ""
    fileName: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    contentType: ContentType
    size: int = Field(gt=0)


class NewField(BaseModel):
    """A value the user gives, rather than one AI finds."""

    model_config = ConfigDict(extra="forbid")

    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    value: Annotated[Value, StringConstraints(min_length=1)]
    type: Literal["text", "date", "number"] = "text"
    sensitive: bool = False
    # For filters. Made from the label if left out.
    key: Annotated[str, StringConstraints(pattern=r"^\w+$", max_length=100)] = ""


class AddedFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fields: list[NewField] = Field(min_length=1, max_length=MAX_FIELDS)


class NewFiles(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[NewFile] = Field(min_length=1, max_length=MAX_FILES_PER_DOCUMENT)
    readWithAi: bool = False  # nothing is sent to the model unless this is true


class NewDocument(NewFiles):
    name: Name = ""
    fields: list[NewField] = Field([], max_length=MAX_FIELDS)


class FileChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: Label


class Changes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[Name, StringConstraints(min_length=1)] = None
    secondaryName: Name = None
    docType: DocType = None
    subject: Subject = None
    description: Description = None
    issueDate: Value = None  # YYYY-MM-DD, or empty
    expiryDate: Value = None
    tags: Annotated[list[Tag], Field(max_length=MAX_TAGS), AfterValidator(once)] = None
    state: Literal["current", "archived"] = None
    fields: dict[str, Value] = None


class AddedTags(BaseModel):
    """Tags to add to several documents."""

    model_config = ConfigDict(extra="forbid")

    documentIds: list[Annotated[str, StringConstraints(min_length=1, max_length=100)]] = Field(
        min_length=1, max_length=MAX_DOCUMENTS_AT_ONCE)
    addTags: Annotated[list[Tag], Field(min_length=1, max_length=MAX_TAGS), AfterValidator(once)]


class Mark(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A property's name, or "fields." and the key of an extracted field.
    item: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    marked: bool


class SubjectChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[Subject, StringConstraints(min_length=1)]
    newName: Subject  # empty removes the subject from its documents


def is_date(value: str) -> bool:
    """True for a real date written as YYYY-MM-DD."""
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
