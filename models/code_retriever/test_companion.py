from typing import ClassVar

from pydantic import BaseModel


class TestCompanion(BaseModel):
    """A package the tests import that requires a package the migration removes (`responses` -> `requests`)."""

    __test__: ClassVar[bool] = False

    import_root: str
    distribution: str
    #: The removed distributions it requires.
    depends_on: list[str]
