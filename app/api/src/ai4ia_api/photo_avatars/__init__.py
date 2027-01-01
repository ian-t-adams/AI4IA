"""Owner-scoped photo avatars, disabled by default.

The apps Speech transport requires an existing project. Access to existing
avatars does not enable creation or deletion. The bounded preview fetch copies
the provider image into private Blob storage (:mod:`preview`).

Module map:

* :mod:`models` -- the HTTP contract, persisted records and the error type.
* :mod:`catalog` -- the typed ``photoAvatars`` block of the voice catalog.
* :mod:`provider` -- the only module that knows the undocumented provider contract.
* :mod:`preview` -- the preview fetch and owner-scoped Blob artifacts.
* :mod:`store` -- owner-partition records and the per-user limit ledger.
* :mod:`availability` -- the capability probe and the one availability predicate.
* :mod:`service` -- orchestration used by ``routers/photo_avatars.py``.

See ``docs/photo-avatars.md`` for the design and the enablement prerequisites.
"""
