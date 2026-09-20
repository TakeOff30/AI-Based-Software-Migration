from pydantic import BaseModel, Field


class SearchQueries(BaseModel):
    queries: list[str] = Field(default_factory=list)

    @classmethod
    def from_keywords(
        cls,
        keywords: list[str],
        source_library: str,
        *,
        k_queries: int = 5,
    ) -> "SearchQueries":
        if not keywords:
            return cls(queries=[])

        queries: list[str] = []
        for keyword in keywords[:k_queries]:
            queries.append(
                f"python {keyword} library alternative to {source_library}"
            )
        return cls(queries=queries)
