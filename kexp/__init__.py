"""KEXP Music Provider for Music Assistant."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.enums import ProviderFeature

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant import MusicAssistant
    from music_assistant.models import ProviderInstanceType

from .provider import KexpProvider

SUPPORTED_FEATURES = {
    ProviderFeature.BROWSE,
    ProviderFeature.SEARCH,
}


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """
    Set up the KEXP provider.

    :param mass: The MusicAssistant instance.
    :param manifest: The manifest of the provider.
    :param config: The configuration of the provider instance.
    """
    return KexpProvider(mass, manifest, config, SUPPORTED_FEATURES)
