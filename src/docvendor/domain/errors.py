"""Error types shared by all layers. Each error carries a human-readable message."""


class SyncError(Exception):
    """Base class for all expected (handled) errors of this application."""


class ConfigurationError(SyncError):
    """Invalid user input: manifest, environment, metadata file or missing tool. Exit code 2."""


class RemoteDocumentError(SyncError):
    """A document could not be checked at its source (not found, auth, network...)."""


class DocumentNotFoundError(RemoteDocumentError):
    """The source has no such document, or does not show it to this user."""


class ExportError(SyncError):
    """A document could not be exported, processed or written locally."""
