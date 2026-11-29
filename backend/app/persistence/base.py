"""The declarative base shared by every module's tables.

Migrations are written by hand (M00 D8); this metadata is not used for
autogenerate, only by the ORM.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass
