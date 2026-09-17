"""Base of expected failures."""


class ReviewerError(Exception):
    """An expected failure (configuration, input, GitHub, model). The message is safe to show to the user."""
