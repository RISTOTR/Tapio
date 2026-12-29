"""Provider capability and disclosure boundary.

Independently testable and independent of any model integration: this
module only decides whether private, untrusted content (Gmail, AI-Core
knowledge) may enter a provider request. It implements no provider and
holds no credentials.
"""

from dataclasses import dataclass
from enum import StrEnum

# Content classes that must never reach a cloud provider request without
# explicit, owner-authorized disclosure.
PRIVATE_CONTENT_CLASSES = frozenset({"UNTRUSTED_PRIVATE_EMAIL", "UNTRUSTED_PRIVATE_KNOWLEDGE"})


class ProviderCapability(StrEnum):
    LOCAL = "LOCAL"
    CLOUD = "CLOUD"


@dataclass(frozen=True)
class ProviderDisclosure:
    """Trusted declaration of where a provider executes and its disclosure."""

    capability: ProviderCapability
    disclosure_authorized: bool = False


def allows_private_content(provider: ProviderDisclosure, privacy: str) -> bool:
    """Enforceable gate: private classes require a local provider or opt-in."""
    if privacy not in PRIVATE_CONTENT_CLASSES:
        return True
    return isinstance(provider, ProviderDisclosure) and (
        provider.capability is ProviderCapability.LOCAL
        or (
            provider.capability is ProviderCapability.CLOUD
            and provider.disclosure_authorized is True
        )
    )
