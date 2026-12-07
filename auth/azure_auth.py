"""Credential construction. Managed Identity by default; Azure CLI only for local development.

One credential instance is created per run and shared by all Azure calls.
"""
from __future__ import annotations

from typing import Any

from config.loader import Settings


def build_credential(settings: Settings) -> Any:
    """Return a TokenCredential. azure-identity is imported lazily so tests need no SDK."""
    if settings.authentication == "managed_identity":
        from azure.identity import ManagedIdentityCredential
        if settings.managed_identity_client_id:
            return ManagedIdentityCredential(client_id=settings.managed_identity_client_id)
        return ManagedIdentityCredential()
    if settings.authentication == "azure_cli":
        from azure.identity import AzureCliCredential
        return AzureCliCredential()
    raise ValueError(f"unsupported authentication mode: {settings.authentication}")
