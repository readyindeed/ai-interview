"""Local access controls (M00 Technical Decisions D7): Host, Origin/CSRF and security headers.

Middleware order, outermost first (set in ``app.factory``)::

    SecurityHeadersMiddleware   every response, rejections and 500s included
    RequestIdMiddleware         request_id bound before any check logs
    HostMiddleware              400 invalid_host
    OriginMiddleware            403 forbidden_origin / csrf_rejected
    application

These are pure ASGI middleware for HTTP. WebSocket scopes pass through; the
voice endpoint (M08a) brings its own Origin check. See ``SECURITY.md`` for what
this does not protect against.
"""
