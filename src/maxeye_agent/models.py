from datetime import datetime
from pydantic import BaseModel, HttpUrl, Field


class TenderRecord(BaseModel):
    source: str
    source_tender_id: str = Field(min_length=1)
    canonical_url: HttpUrl
    title: str = Field(min_length=1)
    department: str | None = None
    location: str | None = None
    estimated_value: float | None = None
    emd: float | None = None
    published_at: datetime | None = None
    deadline_at: datetime | None = None
    status: str | None = None
    description: str | None = None

    def normalized(self) -> dict:
        data = self.model_dump(mode="json")
        data["canonical_url"] = str(self.canonical_url)
        return data
