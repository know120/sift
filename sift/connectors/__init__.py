"""Cloud workspace connectors (Google Workspace & Microsoft 365) for federated Sift search."""

from .base import (
    ALL_REMOTE_SOURCES,
    REMOTE_SOURCE_LABELS,
    OAuthManager,
    TokenStore,
    parse_iso_timestamp,
    strip_html,
)
from .google_workspace import search_google_workspace, test_google_connection
from .microsoft365 import search_microsoft365, test_microsoft_connection

__all__ = [
    "ALL_REMOTE_SOURCES",
    "REMOTE_SOURCE_LABELS",
    "OAuthManager",
    "TokenStore",
    "parse_iso_timestamp",
    "search_google_workspace",
    "search_microsoft365",
    "strip_html",
    "test_google_connection",
    "test_microsoft_connection",
]
