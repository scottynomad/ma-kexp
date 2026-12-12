"""KEXP's past shows: the last two weeks of shows, played from KEXP's archive."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any

from music_assistant_models.enums import ImageType, MediaType
from music_assistant_models.media_items import (
    ItemMapping,
    MediaItemImage,
    Podcast,
    PodcastEpisode,
    ProviderMapping,
)

from music_assistant.helpers.datetime import from_iso_string

from .constants import ARCHIVE_BYTES_PER_SECOND
from .helpers import KexpPlay, KexpShow, matches_words, parse_show
from .podcasts import PUBLISHER

# Id prefixes for programs and shows, so they never clash with Omny's UUID podcast ids.
PROGRAM_PREFIX = "program-"
SHOW_PREFIX = "show-"


@dataclass(frozen=True)
class PastShow:
    """A show KEXP aired, from its start until the next show began."""

    show: KexpShow
    start: datetime
    end: datetime

    @property
    def item_id(self) -> str:
        """Return the show's episode id."""
        return f"{SHOW_PREFIX}{self.show.show_id}"

    @property
    def program_item_id(self) -> str:
        """Return the program's podcast id."""
        return f"{PROGRAM_PREFIX}{self.show.program_id}"

    @property
    def duration(self) -> int:
        """Return how long the show ran (seconds)."""
        return round((self.end - self.start).total_seconds())


@dataclass(frozen=True)
class ArchiveFile:
    """An archive file: its URL, and when its recording starts (epoch seconds)."""

    url: str
    start: int


@dataclass(frozen=True)
class ArchivePart:
    """The part of an archive file that belongs to a show."""

    url: str
    offset: int
    seconds: int

    def byte_range(self, skip: int = 0) -> tuple[int, int]:
        """
        Return the first and last byte of this part in its file.

        :param skip: How far into the part to start (seconds).
        """
        first = (self.offset + skip) * ARCHIVE_BYTES_PER_SECOND
        last = (self.offset + self.seconds) * ARCHIVE_BYTES_PER_SECOND - 1
        return first, last


def parse_past_shows(data: dict[str, Any]) -> list[PastShow]:
    """
    Parse KEXP's show list into finished shows, newest first.

    A show ends when the next one starts, so the one on air right now is left out.

    :param data: The JSON answer.
    """
    started = sorted(
        (
            (start, raw)
            for raw in data.get("results") or []
            if (start := _datetime(raw.get("start_time"))) is not None
        ),
        key=lambda started_show: started_show[0],
    )
    shows = (_past_show(raw, start, end) for (start, raw), (end, _) in pairwise(started))
    return [show for show in reversed(list(shows)) if show is not None]


def programs_of(shows: Iterable[PastShow]) -> list[list[PastShow]]:
    """
    Group past shows by program, sorted by program name.

    :param shows: Past shows, newest first; each group keeps that order.
    """
    programs: dict[int | None, list[PastShow]] = {}
    for show in shows:
        programs.setdefault(show.show.program_id, []).append(show)
    return sorted(programs.values(), key=lambda program: program[0].show.program_name.casefold())


def program_item(shows: list[PastShow], instance_id: str, provider_domain: str) -> Podcast:
    """
    Create a podcast for a program, with its past shows as episodes.

    :param shows: The program's past shows, newest first.
    :param instance_id: The provider instance id.
    :param provider_domain: The provider domain string.
    """
    latest = shows[0]
    item = Podcast(
        item_id=latest.program_item_id,
        provider=instance_id,
        name=latest.show.program_name,
        publisher=PUBLISHER,
        total_episodes=len(shows),
        provider_mappings={
            ProviderMapping(
                item_id=latest.program_item_id,
                provider_domain=provider_domain,
                provider_instance=instance_id,
            )
        },
    )
    if hosts := _hosts(shows):
        item.metadata.description = f"Hosted by {', '.join(hosts)}"
    if latest.show.program_tags:
        item.metadata.genres = set(latest.show.program_tags)
    if image_url := latest.show.program_image_url or latest.show.image_url:
        item.metadata.add_image(_image(image_url, instance_id))
    return item


def show_episode(show: PastShow, instance_id: str, provider_domain: str) -> PodcastEpisode:
    """
    Create a podcast episode for a past show.

    :param show: The past show.
    :param instance_id: The provider instance id.
    :param provider_domain: The provider domain string.
    """
    episode = PodcastEpisode(
        item_id=show.item_id,
        provider=instance_id,
        name=show_name(show),
        # the start time as position keeps the newest show on top
        position=int(show.start.timestamp()),
        duration=show.duration,
        podcast=ItemMapping(
            item_id=show.program_item_id,
            provider=instance_id,
            name=show.show.program_name,
            media_type=MediaType.PODCAST,
        ),
        provider_mappings={
            ProviderMapping(
                item_id=show.item_id,
                provider_domain=provider_domain,
                provider_instance=instance_id,
            )
        },
    )
    episode.metadata.description = show.show.tagline
    episode.metadata.release_date = show.start
    if show.show.image_url:
        episode.metadata.add_image(_image(show.show.image_url, instance_id))
    return episode


def show_name(show: PastShow) -> str:
    """
    Return a past show's name: when it aired (Seattle time) and who hosted it.

    :param show: The past show.
    """
    # shows start a bit after the hour (or later if the one before ran long), so round to the
    # nearest half hour to match the schedule
    midnight = show.start.replace(hour=0, minute=0, second=0, microsecond=0)
    minutes = round((show.start - midnight).total_seconds() / 1800) * 30
    aired = midnight + timedelta(minutes=minutes)
    hour = aired.hour % 12 or 12
    clock = f"{hour}:{aired.minute:02d}" if aired.minute else str(hour)
    when = f"{aired:%A}, {aired:%B} {aired.day}, {clock} {'AM' if aired.hour < 12 else 'PM'}"
    return f"{when} with {show.show.hosts}" if show.show.hosts else when


def matches_program(shows: list[PastShow], query: str) -> bool:
    """
    Return whether a search matches a program's name, hosts or genres.

    :param shows: The program's past shows.
    :param query: The search query.
    """
    show = shows[0].show
    return matches_words(query, show.program_name, *_hosts(shows), *show.program_tags)


def parse_archive_file(data: dict[str, Any], at: int) -> ArchiveFile | None:
    """
    Parse the archive's answer for a moment, or None if it has no file.

    :param data: The JSON answer.
    :param at: The moment we asked about (epoch seconds).
    """
    url = data.get("sg-url")
    offset = data.get("sg-offset")
    if not isinstance(url, str) or not url or not isinstance(offset, int) or offset < 0:
        return None
    return ArchiveFile(url=url, start=at - offset)


def archive_parts(files: list[ArchiveFile], start: int, end: int) -> list[ArchivePart]:
    """
    Return the parts of archive files that make up a show, in order.

    The files overlap, so each one plays until the next one starts.

    :param files: The files that cover the show, earliest first.
    :param start: When the show started (epoch seconds).
    :param end: When the show ended (epoch seconds).
    """
    parts = []
    for file, following in zip(files, [*files[1:], None], strict=True):
        begin = max(start, file.start)
        until = min(end, following.start) if following is not None else end
        if until > begin:
            parts.append(
                ArchivePart(url=file.url, offset=begin - file.start, seconds=until - begin)
            )
    return parts


def played_at(plays: list[KexpPlay], at: float) -> tuple[KexpPlay | None, KexpPlay | None]:
    """
    Return the play on air at a moment in a show, and the one after it.

    :param plays: The show's plays, newest first.
    :param at: The moment (epoch seconds).
    """
    following: KexpPlay | None = None
    for play in plays:
        if play.airdate <= at:
            return play, following
        following = play
    return None, following


def _past_show(raw: dict[str, Any], start: datetime, end: datetime) -> PastShow | None:
    """Return a show as a past show, or None if it has no program or no length."""
    show = parse_show(raw)
    if show is None or show.program_id is None or end <= start:
        return None
    return PastShow(show=show, start=start, end=end)


def _hosts(shows: list[PastShow]) -> list[str]:
    """Return the hosts of some past shows, each once, the latest show's first."""
    return list(dict.fromkeys(host for show in shows for host in show.show.host_names))


def _image(url: str, instance_id: str) -> MediaItemImage:
    """Return a KEXP image as an item's thumbnail."""
    return MediaItemImage(
        type=ImageType.THUMB, path=url, provider=instance_id, remotely_accessible=True
    )


def _datetime(value: Any) -> datetime | None:
    """Return a time from KEXP, in Seattle's time zone, or None if it's missing."""
    if not isinstance(value, str):
        return None
    try:
        return from_iso_string(value)
    except ValueError:
        return None
