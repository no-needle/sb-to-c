"""Errors whose text is safe to show to the operator."""


class PublicError(ValueError):
    """A failure message that contains no credentials, URLs, or raw responses."""
