"""Configuration Studio foundation (V2 guide Phase 3; architecture §11; PRD §5.2).

One lifecycle for every configurable module: draft, validate, test (preview), publish an immutable version,
activate it, compare versions, roll back by a new activation, export and import versioned packages. Every action is
audited. Nothing a person writes is executed: payloads are data checked by typed and domain validators.

* `registry`: the configuration types and what each provides (validators, preview, defaults, migration).
* `lifecycle`: the shared services over the tenant database.
* `fanout`: copies each published version and its activation to every regional database (CSP-D-113).
* `packages`: export and import of versioned packages.

Revenue settings are the pilot type (CSP-D-129).
"""
