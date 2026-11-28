"""PostgreSQL access: the async engine, sessions and the database readiness check.

Transactions are explicit. Callers open a session and a transaction together::

    async with sessionmaker() as session, session.begin():
        ...  # commits on success, rolls back on any exception

There is no autocommit and no session-per-request dependency yet.
"""
