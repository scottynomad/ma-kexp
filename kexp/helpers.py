"""Helper functions for the KEXP provider."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from music_assistant_models.enums import ExternalID, ImageType, MediaType
from music_assistant_models.helpers import create_uri
from music_assistant_models.media_items import MediaItemImage, ProviderMapping, Radio
from music_assistant_models.streamdetails import StreamMetadata

from music_assistant.constants import EXTERNAL_ID_PROVIDER
from music_assistant.helpers.datetime import from_iso_string
from music_assistant.helpers.external_ids import external_item_id, is_valid_mbid

from .constants import (
    STALE_TRACK_AGE,
    STATION_DESCRIPTION,
    STATION_ID,
    STATION_IMAGE_URL,
    STATION_NAME,
    STREAM_DELAY,
)


@dataclass(frozen=True)
class KexpPlay:
    """One entry in the playlist: a song, or an air break while the DJ talks."""

    play_id: int
    airdate: float
    show_id: int | None
    song: str | None
    artist: str | None
    album: str | None
    recording_id: str | None
    image_url: str | None
    comment: str | None
    is_live: bool
    is_request: bool
    is_local: bool

    @property
    def is_track(self) -> bool:
        """Return whether this is a song rather than an air break."""
        return self.song is not None


@dataclass(frozen=True)
class KexpShow:
    """A show on KEXP: a program and the DJs who host it."""

    show_id: int
    program_name: str
    host_names: tuple[str, ...]
    tagline: str | None
    image_url: str | None
    program_id: int | None = None
    program_image_url: str | None = None
    program_tags: tuple[str, ...] = ()

    @property
    def hosts(self) -> str | None:
        """Return the hosts on one line, or None if there aren't any."""
        return " & ".join(self.host_names) or None

    @property
    def summary(self) -> str:
        """Return the program and its hosts on one line, like "Variety Mix with Troy Nelson"."""
        return f"{self.program_name} with {self.hosts}" if self.hosts else self.program_name


def parse_radio(instance_id: str, provider_domain: str) -> Radio:
    """
    Create the KEXP station item.

    :param instance_id: The provider instance id.
    :param provider_domain: The provider domain string.
    """
    radio = Radio(
        provider=instance_id,
        item_id=STATION_ID,
        name=STATION_NAME,
        provider_mappings={
            ProviderMapping(
                item_id=STATION_ID,
                provider_domain=provider_domain,
                provider_instance=instance_id,
                available=True,
            )
        },
    )
    radio.metadata.description = STATION_DESCRIPTION
    radio.metadata.add_image(
        MediaItemImage(
            provider=instance_id,
            type=ImageType.THUMB,
            path=STATION_IMAGE_URL,
            remotely_accessible=True,
        )
    )
    return radio


def parse_plays(data: dict[str, Any]) -> list[KexpPlay]:
    """
    Parse a plays answer from KEXP's API, newest first.

    :param data: The JSON answer.
    """
    plays = (parse_play(raw) for raw in data.get("results") or [])
    return sorted((play for play in plays if play), key=lambda play: play.airdate, reverse=True)


def parse_play(raw: dict[str, Any]) -> KexpPlay | None:
    """
    Parse one play, or return None if it's unusable.

    :param raw: One item of the answer's "results".
    """
    try:
        play_id = int(raw["id"])
        airdate = from_iso_string(raw["airdate"]).timestamp()
    except KeyError, TypeError, ValueError:
        return None
    # anything that isn't a song (an air break, or some type KEXP adds later) shows the show
    song = clean_text(raw.get("song")) if raw.get("play_type") == "trackplay" else None
    return KexpPlay(
        play_id=play_id,
        airdate=airdate,
        show_id=_as_int(raw.get("show")),
        song=song,
        artist=clean_text(raw.get("artist")),
        album=clean_text(raw.get("album")),
        recording_id=_mbid(raw.get("recording_id")),
        image_url=clean_text(raw.get("image_uri")),
        comment=clean_text(raw.get("comment")),
        is_live=bool(raw.get("is_live")),
        is_request=bool(raw.get("is_request")),
        is_local=bool(raw.get("is_local")),
    )


def parse_show(data: dict[str, Any]) -> KexpShow | None:
    """
    Parse a show from KEXP's API, or return None if it's unusable.

    :param data: The JSON for one show.
    """
    show_id = _as_int(data.get("id"))
    program_name = clean_text(data.get("program_name"))
    if show_id is None or program_name is None:
        return None
    hosts = tuple(name for name in (clean_text(n) for n in data.get("host_names") or []) if name)
    program_image_url = clean_text(data.get("program_image_uri"))
    tags = clean_text(data.get("program_tags")) or ""
    return KexpShow(
        show_id=show_id,
        program_name=program_name,
        host_names=hosts,
        tagline=clean_text(data.get("tagline")),
        image_url=clean_text(data.get("image_uri")) or program_image_url,
        program_id=_as_int(data.get("program")),
        program_image_url=program_image_url,
        program_tags=tuple(tag for tag in (t.strip() for t in tags.split(",")) if tag),
    )


def named_play(plays: list[KexpPlay], title: str, last_song: float | None) -> KexpPlay | None:
    """
    Return the play a stream title points to, or None if the playlist doesn't have it.

    :param plays: The playlist, newest first.
    :param title: The stream's title where you are.
    :param last_song: When the previous song the stream named went on air, if known.
    """
    for play in plays:
        if play.is_track and matches_title(play, title):
            return play
    # a title that isn't a listed song, after the last song we heard, means the DJ is talking
    songs = [play.airdate for play in plays if play.is_track]
    after = last_song if last_song is not None else max(songs, default=0.0)
    air_break = next((play for play in plays if not play.is_track), None)
    if air_break is not None and air_break.airdate > after:
        return air_break
    return None


def matches_title(play: KexpPlay, title: str) -> bool:
    """
    Return whether a stream title is this play's song.

    :param play: A play from the playlist.
    :param title: The stream's title, usually "Song - Artist - Album".
    """
    song = _comparable(play.song)
    if not song:
        return False
    named = _comparable(title)
    artist = _comparable(play.artist)
    return named in (artist + song, song) or (song in named and bool(artist) and artist in named)


def heard_play(plays: list[KexpPlay], at: float) -> tuple[KexpPlay | None, KexpPlay | None]:
    """
    Return the play you're hearing, and the next one on its way to you.

    :param plays: The playlist, newest first.
    :param at: The current time (epoch seconds).
    """
    # airdates are studio time; you hear things STREAM_DELAY seconds later
    heard_at = at - STREAM_DELAY
    heard: KexpPlay | None = None
    upcoming: KexpPlay | None = None
    for play in plays:
        if play.airdate <= heard_at:
            heard = play
            break
        upcoming = play
    return heard, upcoming


def build_stream_metadata(
    play: KexpPlay | None,
    show: KexpShow | None,
    at: float,
    heard_since: float | None = None,
    no_artwork_url: str | None = None,
) -> StreamMetadata | None:
    """
    Build now-playing for what you're hearing, or None to just show the station.

    :param play: The play you're hearing.
    :param show: Its show, if known.
    :param at: The current time (epoch seconds), for the elapsed time.
    :param heard_since: When you got to the play (epoch seconds), if known.
    :param no_artwork_url: The image for songs without album art.
    """
    if play is not None and play.is_track and at - play.airdate < STALE_TRACK_AGE:
        heard_from = heard_since if heard_since is not None else play.airdate + STREAM_DELAY
        return StreamMetadata(
            title=play.song or "",
            artist=play.artist,
            album=play.album,
            image_url=play.image_url or no_artwork_url,
            description=_track_description(play, show),
            uri=_recording_uri(play.recording_id),
            elapsed_time=max(0, at - heard_from),
            elapsed_time_last_updated=at,
        )
    # air break, or no song: show the show instead
    if show is None:
        return None
    return StreamMetadata(
        title=show.program_name,
        artist=show.hosts,
        image_url=show.image_url,
        description=show.tagline,
    )


def same_display(shown: StreamMetadata | None, new: StreamMetadata | None) -> bool:
    """
    Return whether new now-playing looks the same as what's showing, ignoring the position.

    :param shown: What's showing now.
    :param new: The freshly built now-playing.
    """
    if shown is None or new is None:
        return shown is new
    return _shown_parts(shown) == _shown_parts(new)


def _track_description(play: KexpPlay, show: KexpShow | None) -> str | None:
    """Return the show, any live/request/local labels and the DJ's notes, as one text."""
    flags = [
        label
        for flag, label in (
            (play.is_live, "Live performance"),
            (play.is_request, "Listener request"),
            (play.is_local, "Local artist"),
        )
        if flag
    ]
    # players with no album line show the first line there, so put the show first
    heading = [line for line in (show.summary if show else None, " · ".join(flags)) if line]
    parts = ["\n".join(heading)] if heading else []
    if play.comment:
        parts.append(play.comment)
    return "\n\n".join(parts) or None


def _shown_parts(metadata: StreamMetadata) -> tuple[str | None, ...]:
    """Return the parts of now-playing you can see, plus the song's uri."""
    return (
        metadata.title,
        metadata.artist,
        metadata.album,
        metadata.image_url,
        metadata.description,
        metadata.uri,
    )


def _recording_uri(recording_id: str | None) -> str | None:
    """Return a track uri for a MusicBrainz recording, or None without one."""
    if recording_id is None:
        return None
    item_id = external_item_id(ExternalID.MB_RECORDING, recording_id)
    return create_uri(MediaType.TRACK, EXTERNAL_ID_PROVIDER, item_id)


def _comparable(text: str | None) -> str:
    """Return just the letters and digits, lowercased, so titles compare loosely."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", text).casefold()
    return re.sub(r"[\W_]+", "", folded)


def clean_text(value: Any) -> str | None:
    """
    Return a text field from KEXP or Omny, stripped, or None if it's empty.

    :param value: The field as it came in.
    """
    if not isinstance(value, str):
        return None
    return value.strip() or None


def matches_words(query: str, *texts: str) -> bool:
    """
    Return whether every word of a search query shows up in the texts.

    :param query: The search query.
    :param texts: The item's name and what it's about.
    """
    words = query.casefold().split()
    about = " ".join(texts).casefold()
    return bool(words) and all(word in about for word in words)


def _mbid(value: Any) -> str | None:
    """Return a MusicBrainz id, or None if it's missing or malformed."""
    text = clean_text(value)
    return text if text and is_valid_mbid(text) else None


def _as_int(value: Any) -> int | None:
    """Return an id as an int, or None if it's missing."""
    try:
        return int(value) if value is not None else None
    except TypeError, ValueError:
        return None
