from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field

Service = Literal["auth", "upload", "search"]
TicketID = Annotated[str, Field(pattern=r"^T[0-9]{1,24}$")]
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Identity(Strict):
    user_id: str
    tenant_id: str
    role: str

    @property
    def owner(self):
        return f"{self.tenant_id}/{self.user_id}"


class Account(Strict):
    tenant_id: str
    name: str
    plan: str
    region: str
    storage_used_gib: int
    storage_limit_gib: int


class Status(Strict):
    service_id: Service
    region: str
    status: Literal["operational", "outage", "degraded"]
    incident_id: str | None
    description: str


class Draft(Strict):
    service_id: Service
    subject: str = Field(min_length=1, max_length=150)
    description: str = Field(min_length=1, max_length=750)
    priority: Literal["P1", "P2", "P3"]


class Ticket(Draft):
    ticket_id: TicketID
    status: str


class Created(Strict):
    ticket_id: TicketID
    status: str
    replay: bool


class Empty(Strict):
    pass


class Lookup(Strict):
    ticket_id: TicketID


class CheckService(Strict):
    service_id: Service


class Search(Strict):
    query: str = Field(min_length=1, max_length=600)


class Passage(Strict):
    chunk_id: str
    document_id: str
    version: int
    title: str
    passage: str
    score: float


class Proposal(Strict):
    proposal_id: Name
    body: Draft


class Message(Strict):
    text: str = Field(min_length=1, max_length=1200)
    key: Name | None = None


class Fact(Strict):
    value: str = Field(min_length=1, max_length=320)


class Confirmation(Strict):
    key: Name
