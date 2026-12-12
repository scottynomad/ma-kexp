"""KEXP's podcasts, as listed on Omny."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from music_assistant_models.enums import ImageType, LinkType
from music_assistant_models.media_items import (
    MediaItemImage,
    MediaItemLink,
    Podcast,
    ProviderMapping,
)

from .constants import OMNY_FEED_URL, OMNY_ORG_ID
from .helpers import clean_text, matches_words

PUBLISHER = "KEXP"


@dataclass(frozen=True)
class KexpPodcast:
    """One of KEXP's podcasts."""

    podcast_id: str
    name: str
    description: str | None
    image_url: str | None
    website: str | None
    feed_url: str


def parse_programs(data: dict[str, Any]) -> list[KexpPodcast]:
    """
    Parse Omny's program list into KEXP's podcasts, sorted by name.

    :param data: Omny's JSON answer.
    """
    podcasts = (parse_program(raw) for raw in data.get("Programs") or [])
    return sorted((podcast for podcast in podcasts if podcast), key=lambda p: p.name.casefold())


def parse_program(raw: dict[str, Any]) -> KexpPodcast | None:
    """
    Parse one Omny program, or return None if it's hidden, archived or has no feed.

    :param raw: One item of the answer's "Programs".
    """
    if raw.get("Hidden") or raw.get("Archived"):
        return None
    program_id = clean_text(raw.get("Id"))
    playlist_id = clean_text(raw.get("DefaultPlaylistId"))
    name = clean_text(raw.get("Name"))
    if program_id is None or playlist_id is None or name is None:
        return None
    return KexpPodcast(
        podcast_id=program_id,
        name=name,
        description=clean_text(raw.get("Description")),
        image_url=clean_text(raw.get("ArtworkUrl")),
        website=clean_text(raw.get("SocialWeb")),
        feed_url=OMNY_FEED_URL.format(
            org_id=OMNY_ORG_ID, program_id=program_id, playlist_id=playlist_id
        ),
    )


def podcast_item(podcast: KexpPodcast, instance_id: str, provider_domain: str) -> Podcast:
    """
    Create a podcast item from Omny's listing, without reading the feed.

    :param podcast: The podcast.
    :param instance_id: The provider instance id.
    :param provider_domain: The provider domain string.
    """
    item = Podcast(
        item_id=podcast.podcast_id,
        provider=instance_id,
        name=podcast.name,
        publisher=PUBLISHER,
        provider_mappings={
            ProviderMapping(
                item_id=podcast.podcast_id,
                provider_domain=provider_domain,
                provider_instance=instance_id,
            )
        },
    )
    item.metadata.description = podcast.description
    if podcast.image_url:
        item.metadata.add_image(
            MediaItemImage(
                type=ImageType.THUMB,
                path=podcast.image_url,
                provider=instance_id,
                remotely_accessible=True,
            )
        )
    if podcast.website:
        item.metadata.links = {MediaItemLink(type=LinkType.WEBSITE, url=podcast.website)}
    return item


def matches_query(podcast: KexpPodcast, query: str) -> bool:
    """
    Return whether a search matches a podcast's name or description.

    :param podcast: The podcast.
    :param query: The search query.
    """
    return matches_words(query, podcast.name, podcast.description or "")
