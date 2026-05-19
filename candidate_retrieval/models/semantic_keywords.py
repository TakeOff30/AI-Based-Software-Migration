from pydantic import BaseModel, Field


class SemanticKeywords(BaseModel):
    keywords: list[str] = Field(description="Semantic terms for library search APIs.")
    capabilities: list[str] = Field(
        default_factory=list,
        description="Short phrases describing how the source library is used.",
    )
    search_queries: list[str] = Field(
        default_factory=list,
        description="Web-oriented search queries (3–6) for finding alternatives.",
    )
