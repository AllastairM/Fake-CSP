"""Service layer: the logic behind pages and the API, kept out of the route handlers.

Routes parse the request, call a service and render. Services take the database,
the CRM client and the current user explicitly, so they are easy to test.
"""


class Invalid(ValueError):
    """Input a service refuses, with a message fit to show the person (pages flash it)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message
