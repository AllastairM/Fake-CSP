"""Service layer: the logic behind pages and the API, kept out of the route handlers.

Routes parse the request, call a service and render. Services take the database,
the CRM client and the current user explicitly, so they are easy to test.
"""
