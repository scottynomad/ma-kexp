"""Tests for the KEXP music provider."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import podcastparser
import pytest
from music_assistant_models.enums import ContentType, MediaType, StreamType
from music_assistant_models.errors import (
    MediaNotFoundError,
    ProviderUnavailableError,
    RetriesExhausted,
    UnplayableMediaError,
)
from music_assistant_models.media_items import BrowseFolder

from kexp import SUPPORTED_FEATURES
from kexp.constants import (
    ARCHIVE_URL,
    NO_ARTWORK_PATH,
    OMNY_PROGRAMS_URL,
    PAST_SHOW_UPDATE_INTERVAL,
    PLAYS_MAX_AGE,
    PLAYS_URL,
    SHOWS_URL,
    STREAM_DELAY,
    STREAM_METADATA_UPDATE_INTERVAL,
    STREAM_URL,
    UNLISTED_TITLE_INTERVAL,
)
from kexp.provider import (
    ARCHIVE_PARTS_KEY,
    LAST_SONG_KEY,
    KexpProvider,
)
from music_assistant.controllers.streams.constants import (
    STREAMDETAILS_INBAND_TITLE_HANDOFF_KEY,
    STREAMDETAILS_INBAND_TITLE_KEY,
)
from music_assistant.helpers.datetime import from_iso_string
from music_assistant.helpers.json import json_dumps, json_loads
from tests.common import use_real_create_task

FIXTURES = Path(__file__).parent / "fixtures"
FEED = "kexp.provider.get_cached_podcast"

LIVE_ON_KEXP = "18f3a48e-1c64-43e8-96e9-aa40002038ee"
HERMANOS = f"{LIVE_ON_KEXP} 639ac2ed-060f-4454-a736-b504013f3bce"
TIME = "kexp.provider.time.time"
SLEEP = "music_assistant.helpers.throttle_retry.asyncio.sleep"
MONOTONIC = "music_assistant.helpers.throttle_retry.time.monotonic"

# you're hearing "Johnny Is Dead"; "Put It in the Air" is logged but hasn't reached you yet
Q_TIP_HEARD = from_iso_string("2026-12-05T15:40:50-08:00").timestamp() + STREAM_DELAY + 60
TALIB_ON_AIR = from_iso_string("2026-12-05T15:43:51-08:00").timestamp()

# the archive files with the two afternoon Variety Mix shows
MIDDAY_FILE = "https://archive.example/20261205115008-16-1997-variety-mix-weekends.mp3"
AFTERNOON_FILE = "https://archive.example/20261205145007-16-1998-variety-mix-weekends.mp3"
ARCHIVE_FILES = (
    (MIDDAY_FILE, from_iso_string("2026-12-05T11:50:08-08:00").timestamp()),
    (AFTERNOON_FILE, from_iso_string("2026-12-05T14:50:07-08:00").timestamp()),
)
# the afternoon Variety Mix fits in one file; the midday one spills into the afternoon's file
AFTERNOON_SHOW = "show-68504"
MIDDAY_SHOW = "show-68503"
AFTERNOON_START = from_iso_string("2026-12-05T15:00:42-08:00").timestamp()


class FakeCache:
    """
    A fake cache controller: keeps entries as JSON until they expire.

    It uses time.time, so patching the time in a test moves the cache's clock too.
    """

    def __init__(self) -> None:
        """Start with an empty cache."""
        self.entries: dict[tuple[str | None, str], tuple[str, float]] = {}

    async def get_with_freshness(
        self,
        key: str,
        provider: str | None = None,
        *,
        include_expired: bool = False,
        **_kwargs: Any,
    ) -> tuple[Any, bool, bool]:
        """Return the value, whether it's fresh, and whether it was found."""
        if (provider, key) not in self.entries:
            return None, False, False
        raw, expires = self.entries[(provider, key)]
        fresh = time.time() < expires
        if not fresh and not include_expired:
            return None, False, False
        return json_loads(raw), fresh, True

    async def set(
        self, key: str, data: Any, expiration: int, provider: str | None = None, **_kwargs: Any
    ) -> None:
        """Store the value as JSON for the given number of seconds."""
        self.entries[(provider, key)] = (json_dumps(data), time.time() + expiration)


async def _settle() -> None:
    """Let the cache's background tasks (like writes) finish."""
    for _ in range(10):
        await asyncio.sleep(0)


def _requests(service: AsyncMock, url: str) -> int:
    """Count the requests to a URL."""
    return len([call for call in service.await_args_list if call.args[0] == url])


def _feed() -> dict[str, Any]:
    """Load the saved podcast feed, parsed the way the feed helpers do it."""
    with (FIXTURES / "podcast.rss").open("rb") as feed:
        parsed: dict[str, Any] = podcastparser.parse("https://feed.example/podcast.rss", feed)
    return parsed


def _fixture(name: str) -> dict[str, Any]:
    """Load a saved answer from KEXP's API."""
    data: dict[str, Any] = json.loads((FIXTURES / f"{name}.json").read_text())
    return data


def _service(plays: dict[str, Any] | None = None, show: dict[str, Any] | None = None) -> AsyncMock:
    """Return a fake API that answers with the saved answers."""
    plays = _fixture("plays") if plays is None else plays
    show = _fixture("show") if show is None else show

    async def answer(url: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if url == OMNY_PROGRAMS_URL:
            return _fixture("omny_programs")
        if url == SHOWS_URL:
            return _fixture("shows")
        if url == ARCHIVE_URL:
            return _archive_answer(params["timestamp"])
        if url == PLAYS_URL and "show_ids" in params:
            return _fixture("show_plays")
        return plays if url == PLAYS_URL else show

    return AsyncMock(side_effect=answer)


def _stub(provider: KexpProvider, service: AsyncMock) -> AsyncMock:
    """Point the provider's KEXP and Omny requests at a fake."""
    provider._kexp.get_json = service  # type: ignore[method-assign]
    provider._omny.get_json = service  # type: ignore[method-assign]
    return service


def _archive_answer(timestamp: str) -> dict[str, Any]:
    """Answer like the archive: the latest file that started by then, and the offset into it."""
    at = from_iso_string(timestamp).timestamp()
    started = [(url, start) for url, start in ARCHIVE_FILES if start <= at]
    if not started:
        return {"sg-url": None, "sg-url-next": None, "sg-offset": None}
    url, start = started[-1]
    return {"sg-url": url, "sg-url-next": None, "sg-offset": int(at - start)}


def _archive_lookups(service: AsyncMock) -> list[str]:
    """Return the moments we asked the archive about."""
    return [
        call.args[1]["timestamp"] for call in service.await_args_list if call.args[0] == ARCHIVE_URL
    ]


def _archive_audio(provider: KexpProvider, *responses: MagicMock) -> MagicMock:
    """Make the HTTP session answer audio requests with these responses."""
    requests = []
    for response in responses:
        request = MagicMock()
        request.__aenter__ = AsyncMock(return_value=response)
        request.__aexit__ = AsyncMock(return_value=None)
        requests.append(request)
    session = cast("MagicMock", provider.mass.http_session)
    session.get.side_effect = requests
    return session


def _audio_response(status: int, *chunks: bytes, error: Exception | None = None) -> MagicMock:
    """Return an archive response with these bytes, cut off by an error if given."""

    async def iter_chunked(_size: int) -> AsyncGenerator[bytes]:
        for chunk in chunks:
            yield chunk
        if error is not None:
            raise error

    response = MagicMock(status=status)
    response.content.iter_chunked = iter_chunked
    return response


def _ranges(session: MagicMock) -> list[str]:
    """Return the byte ranges we asked the archive for."""
    return [call.kwargs["headers"]["Range"] for call in session.get.call_args_list]


@pytest.fixture
async def provider() -> KexpProvider:
    """Return a KexpProvider wired up to mocks."""
    manifest = MagicMock()
    manifest.domain = "kexp"
    manifest.name = "KEXP"

    config = MagicMock()
    config.instance_id = "kexp_test"
    config.values = {}

    def _get_value(key: str, default: Any = None) -> Any:
        if key == "log_level":
            return "GLOBAL"
        return default

    config.get_value.side_effect = _get_value
    mass = MagicMock()
    mass.cache = FakeCache()
    use_real_create_task(mass)
    provider = KexpProvider(mass, manifest, config, SUPPORTED_FEATURES)
    await provider.handle_async_init()
    # the tests fire requests back to back, so lift the rate limit
    provider._kexp.throttler.set_rate_limit(1000)
    provider._omny.throttler.set_rate_limit(1000)
    return provider


async def test_get_radio_and_unknown_station(provider: KexpProvider) -> None:
    """Getting the station doesn't call KEXP; an unknown station raises."""
    service = _stub(provider, _service())
    radio = await provider.get_radio("kexp")
    assert radio.name == "KEXP 90.3 FM"
    assert radio.metadata.images
    service.assert_not_awaited()
    with pytest.raises(MediaNotFoundError):
        await provider.get_radio("kexp2")


async def test_search_finds_the_station(provider: KexpProvider) -> None:
    """Search finds the station by name or frequency, for radio only."""
    for query in ("kexp", "KEXP Seattle", "90.3"):
        assert [radio.item_id for radio in (await provider.search(query, [MediaType.RADIO])).radio]
    assert not (await provider.search("fip", [MediaType.RADIO])).radio
    assert not (await provider.search("  ", [MediaType.RADIO])).radio
    assert not (await provider.search("kexp", [MediaType.TRACK])).radio


async def test_browse_lists_the_station_and_the_podcasts(provider: KexpProvider) -> None:
    """Browsing shows the station and the folders; podcasts are sorted by name."""
    _stub(provider, _service())
    root = await provider.browse("kexp://")
    assert [item.item_id for item in root] == ["kexp", "podcasts", "shows"]
    assert isinstance(root[1], BrowseFolder)
    podcasts = await provider.browse(root[1].path)
    assert [item.name for item in podcasts] == [
        "In Our Headphones",
        "Live on KEXP",
        "The Runcast with John Richards",
    ]


async def test_search_for_kexp_finds_every_podcast(provider: KexpProvider) -> None:
    """Searching "KEXP" finds the station and everything else."""
    _stub(provider, _service())
    results = await provider.search("KEXP", [MediaType.RADIO, MediaType.PODCAST], limit=10)
    assert [radio.item_id for radio in results.radio] == ["kexp"]
    # podcasts first, then programs with past shows
    assert [podcast.name for podcast in results.podcasts] == [
        "In Our Headphones",
        "Live on KEXP",
        "The Runcast with John Richards",
        "90.TEEN",
        "Positive Vibrations",
        "Sounds of Survivance",
        "Variety Mix",
    ]
    assert len((await provider.search("kexp", [MediaType.PODCAST], limit=2)).podcasts) == 2


async def test_search_finds_a_podcast_by_name(provider: KexpProvider) -> None:
    """Searching for a podcast finds it, and not the station."""
    _stub(provider, _service())
    results = await provider.search("runcast", [MediaType.RADIO, MediaType.PODCAST])
    assert not results.radio
    assert [podcast.name for podcast in results.podcasts] == ["The Runcast with John Richards"]


async def test_podcasts_are_listed_once_a_day(provider: KexpProvider) -> None:
    """The podcast list is fetched once a day, and the old one stays if Omny is down."""
    service = _service()
    _stub(provider, service)
    with patch(TIME, return_value=1000.0):
        await provider.browse("kexp://podcasts")
        await _settle()
        await provider.search("kexp", [MediaType.PODCAST])
    assert _requests(service, OMNY_PROGRAMS_URL) == 1

    # a day later the old list shows right away while a new one loads
    service.side_effect = ProviderUnavailableError("Omny is down")
    with patch(TIME, return_value=1000.0 + 25 * 3600):
        assert len(await provider.browse("kexp://podcasts")) == 3
        await _settle()
    assert _requests(service, OMNY_PROGRAMS_URL) == 2
    with patch(TIME, return_value=1000.0 + 26 * 3600):
        assert len(await provider.browse("kexp://podcasts")) == 3


async def test_a_podcast_and_its_episodes_come_from_its_feed(provider: KexpProvider) -> None:
    """A podcast's details and episodes (newest first) come from its feed."""
    _stub(provider, _service())
    feed = AsyncMock(return_value=_feed())
    with patch(FEED, feed):
        podcast = await provider.get_podcast(LIVE_ON_KEXP)
        episodes = [episode async for episode in provider.get_podcast_episodes(LIVE_ON_KEXP)]
        episode = await provider.get_podcast_episode(HERMANOS)
    assert (podcast.item_id, podcast.name, podcast.total_episodes) == (
        LIVE_ON_KEXP,
        "Live on KEXP",
        2,
    )
    assert [episode.name for episode in episodes] == [
        "Hermanos Gutiérrez (Live on KEXP)",
        "Wednesday (Live on KEXP)",
    ]
    assert episode.item_id == HERMANOS
    assert episode.duration == 1656
    assert feed.await_args is not None
    assert feed.await_args.kwargs["feed_url"].endswith(
        "/856f4314-821f-46ca-bc8e-aa40002038f2/podcast.rss"
    )


async def test_an_episode_without_a_guid_is_left_out(provider: KexpProvider) -> None:
    """Episodes the server would identify by their audio URL are skipped."""
    _stub(provider, _service())
    feed = _feed()
    feed["episodes"][0]["guid"] = None
    feed["episodes"][1]["guid"] = "a guid with spaces"
    with patch(FEED, AsyncMock(return_value=feed)):
        episodes = [episode async for episode in provider.get_podcast_episodes(LIVE_ON_KEXP)]
    assert episodes == []


async def test_an_episode_streams_from_its_feed(provider: KexpProvider) -> None:
    """An episode plays the audio from its feed, and you can seek in it."""
    _stub(provider, _service())
    with patch(FEED, AsyncMock(return_value=_feed())):
        details = await provider.get_stream_details(HERMANOS, MediaType.PODCAST_EPISODE)
        with pytest.raises(MediaNotFoundError):
            await provider.get_stream_details(
                f"{LIVE_ON_KEXP} not-an-episode", MediaType.PODCAST_EPISODE
            )
    assert details.media_type == MediaType.PODCAST_EPISODE
    assert details.stream_type == StreamType.HTTP
    assert isinstance(details.path, str)
    assert details.path.endswith(
        "/639ac2ed-060f-4454-a736-b504013f3bce/audio.mp3?utm_source=Podcast"
    )
    assert details.audio_format.content_type == ContentType.MP3
    assert details.can_seek


async def test_an_unknown_podcast_is_not_found(provider: KexpProvider) -> None:
    """An unknown podcast isn't found, and no feed gets read."""
    _stub(provider, _service())
    feed = AsyncMock(return_value=_feed())
    with patch(FEED, feed), pytest.raises(MediaNotFoundError):
        await provider.get_podcast("not-a-kexp-podcast")
    feed.assert_not_awaited()


async def test_stream_details_wire_the_live_metadata(provider: KexpProvider) -> None:
    """The station plays KEXP's AAC stream and starts with the song you're hearing."""
    _stub(provider, _service())
    with patch(TIME, return_value=Q_TIP_HEARD):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)

    assert details.path == STREAM_URL
    assert details.stream_type == StreamType.HTTP
    assert details.audio_format.content_type == ContentType.AAC
    assert details.audio_format.sample_rate == 44100
    assert details.stream_metadata_update_callback == provider._update_stream_metadata
    assert details.data[STREAMDETAILS_INBAND_TITLE_HANDOFF_KEY] is True
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Johnny Is Dead"
    assert details.stream_metadata.album == "The Renaissance"
    assert details.stream_metadata.description is not None
    assert details.stream_metadata.description.startswith("Variety Mix with Troy Nelson")


async def test_stream_details_refuse_other_media(provider: KexpProvider) -> None:
    """Only the station can be streamed."""
    with pytest.raises(UnplayableMediaError):
        await provider.get_stream_details("kexp", MediaType.TRACK)
    with pytest.raises(MediaNotFoundError):
        await provider.get_stream_details("kexp2", MediaType.RADIO)


async def test_a_logged_play_sets_the_next_update(provider: KexpProvider) -> None:
    """A logged song that hasn't reached you yet moves the next refresh to when it does."""
    _stub(provider, _service())
    with patch(TIME, return_value=TALIB_ON_AIR + STREAM_DELAY - 2):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Johnny Is Dead"
    assert details.stream_metadata_update_interval == 2

    with patch(TIME, return_value=TALIB_ON_AIR + STREAM_DELAY):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Put It in the Air"
    assert details.stream_metadata_update_interval == STREAM_METADATA_UPDATE_INTERVAL


async def test_the_same_song_keeps_its_metadata(provider: KexpProvider) -> None:
    """While the same song plays, now-playing is left alone."""
    _stub(provider, _service())
    with patch(TIME, return_value=Q_TIP_HEARD):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    shown = details.stream_metadata
    with patch(TIME, return_value=Q_TIP_HEARD + 30):
        await provider._update_stream_metadata(details, 30)
    assert details.stream_metadata is shown


async def test_a_failed_request_keeps_the_display(provider: KexpProvider) -> None:
    """If KEXP doesn't answer, now-playing stays as it was."""
    _stub(provider, _service())
    with patch(TIME, return_value=Q_TIP_HEARD):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    shown = details.stream_metadata

    _stub(provider, AsyncMock(side_effect=ProviderUnavailableError("KEXP is down")))
    with patch(TIME, return_value=Q_TIP_HEARD + 60):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is shown
    assert details.stream_metadata_update_interval == STREAM_METADATA_UPDATE_INTERVAL


async def test_a_song_without_art_shows_the_gold_record(provider: KexpProvider) -> None:
    """A song without album art shows the gold record."""
    plays = _fixture("plays")
    no_art = {**plays, "results": [{**plays["results"][0], "image_uri": ""}, *plays["results"][1:]]}
    _stub(provider, _service(plays=no_art))
    get_image_url = cast("MagicMock", provider.mass.metadata.get_image_url)
    get_image_url.return_value = "http://ma.local/imageproxy/gold-record"
    with patch(TIME, return_value=TALIB_ON_AIR + STREAM_DELAY + 60):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Put It in the Air"
    assert details.stream_metadata.image_url == "http://ma.local/imageproxy/gold-record"
    image = get_image_url.call_args.args[0]
    assert (image.path, image.provider, image.remotely_accessible) == (
        NO_ARTWORK_PATH,
        provider.instance_id,
        False,
    )


async def test_resolve_image_serves_the_gold_record(provider: KexpProvider) -> None:
    """The provider serves the gold record and passes other image URLs through."""
    gold_record = await provider.resolve_image(NO_ARTWORK_PATH)
    assert isinstance(gold_record, bytes)
    assert gold_record.startswith(b"\xff\xd8")
    assert await provider.resolve_image("https://example.com/art.jpg") == (
        "https://example.com/art.jpg"
    )


async def test_an_empty_playlist_shows_the_station(provider: KexpProvider) -> None:
    """With an empty playlist, the player just shows the station."""
    _stub(provider, _service(plays={"results": []}))
    details = await provider.get_stream_details("kexp", MediaType.RADIO)
    assert details.stream_metadata is None


async def test_players_share_requests(provider: KexpProvider) -> None:
    """Players starting together share one request, and a show is fetched once."""
    service = _service()
    _stub(provider, service)
    with patch(TIME, return_value=Q_TIP_HEARD):
        await asyncio.gather(
            provider.get_stream_details("kexp", MediaType.RADIO),
            provider.get_stream_details("kexp", MediaType.RADIO),
        )
        await _settle()
    urls = [call.args[0] for call in service.await_args_list]
    assert urls == [PLAYS_URL, "https://api.kexp.org/v2/shows/68504/"]

    with patch(TIME, return_value=Q_TIP_HEARD + 60):
        await provider.get_stream_details("kexp", MediaType.RADIO)
    assert [call.args[0] for call in service.await_args_list[2:]] == [PLAYS_URL]


async def test_the_playlist_is_asked_for_every_regular_refresh(provider: KexpProvider) -> None:
    """Without a new stream title, the last playlist is reused for a while, but not past a refresh."""
    assert PLAYS_MAX_AGE < STREAM_METADATA_UPDATE_INTERVAL
    service = _service()
    _stub(provider, service)
    start = TALIB_ON_AIR + STREAM_DELAY - 2
    with patch(TIME, return_value=start):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    for later in (2, PLAYS_MAX_AGE - 1):
        with patch(TIME, return_value=start + later):
            await provider._update_stream_metadata(details, 0)
    assert _requests(service, PLAYS_URL) == 1
    with patch(TIME, return_value=start + STREAM_METADATA_UPDATE_INTERVAL):
        await provider._update_stream_metadata(details, 0)
    assert _requests(service, PLAYS_URL) == 2


async def test_a_new_title_asks_for_the_playlist(provider: KexpProvider) -> None:
    """A title the playlist doesn't have triggers a few quick re-checks, and no more."""
    plays = _fixture("plays")
    service = _service(plays={"results": plays["results"][1:]})
    _stub(provider, service)
    with patch(TIME, return_value=Q_TIP_HEARD):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Johnny Is Dead"

    # the stream names a song the playlist doesn't have yet
    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "Someone - A Song Not Logged Yet"
    with patch(TIME, return_value=Q_TIP_HEARD + 10):
        await provider._update_stream_metadata(details, 0)
    assert _requests(service, PLAYS_URL) == 2
    assert details.stream_metadata_update_interval == UNLISTED_TITLE_INTERVAL
    # requests stay at least 5 seconds apart
    with patch(TIME, return_value=Q_TIP_HEARD + 12):
        await provider._update_stream_metadata(details, 0)
    assert _requests(service, PLAYS_URL) == 2
    # re-checked every 10 seconds for half a minute, then back to normal
    for later in (20, 30, 40):
        with patch(TIME, return_value=Q_TIP_HEARD + later):
            await provider._update_stream_metadata(details, 0)
    assert _requests(service, PLAYS_URL) == 4
    assert details.stream_metadata_update_interval == STREAM_METADATA_UPDATE_INTERVAL

    # once the DJ logs it, the next refresh finds it in the playlist
    service.side_effect = _service().side_effect
    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "Talib Kweli feat. DJ Quik - Put It in the Air"
    with patch(TIME, return_value=Q_TIP_HEARD + 50):
        await provider._update_stream_metadata(details, 0)
    assert _requests(service, PLAYS_URL) == 5
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Put It in the Air"


async def test_a_named_song_moves_the_display_on(provider: KexpProvider) -> None:
    """A song the stream names shows up as soon as you hear it, even before the clock says so."""
    _stub(provider, _service())
    with patch(TIME, return_value=Q_TIP_HEARD):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Johnny Is Dead"

    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "Talib Kweli feat. DJ Quik - Put It in the Air"
    with patch(TIME, return_value=Q_TIP_HEARD + 1):
        await provider._update_stream_metadata(details, 0)
    shown = details.stream_metadata
    assert shown is not None
    assert shown.title == "Put It in the Air"
    assert shown.elapsed_time == 0

    with patch(TIME, return_value=Q_TIP_HEARD + 30):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is shown


async def test_a_named_song_never_moves_the_display_back(provider: KexpProvider) -> None:
    """The stream names songs late, so an older title never brings back an older song."""
    _stub(provider, _service())
    with patch(TIME, return_value=TALIB_ON_AIR + STREAM_DELAY + 5):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "Q-Tip - Johnny Is Dead"
    with patch(TIME, return_value=TALIB_ON_AIR + STREAM_DELAY + 10):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Put It in the Air"


async def test_an_unlisted_title_leaves_the_clock_in_charge(provider: KexpProvider) -> None:
    """A title the playlist doesn't have yet changes nothing; the playlist's clock decides."""
    _stub(provider, _service())
    with patch(TIME, return_value=Q_TIP_HEARD):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    shown = details.stream_metadata
    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "Someone - A Song Not Logged Yet"
    details.data[LAST_SONG_KEY] = TALIB_ON_AIR
    with patch(TIME, return_value=Q_TIP_HEARD + 10):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is shown
    assert details.stream_metadata_update_interval == UNLISTED_TITLE_INTERVAL


async def test_a_title_after_the_last_song_shows_the_show(provider: KexpProvider) -> None:
    """When the title changes and the DJ has logged a break, the show is shown."""
    plays = _fixture("plays")
    air_break = {**plays["results"][3], "id": 3741150, "airdate": "2026-12-05T15:47:02-08:00"}
    _stub(provider, _service(plays={"results": [air_break, *plays["results"]]}))
    with patch(TIME, return_value=TALIB_ON_AIR + 60):
        details = await provider.get_stream_details("kexp", MediaType.RADIO)
    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "Talib Kweli feat. DJ Quik - Put It in the Air"
    with patch(TIME, return_value=TALIB_ON_AIR + 61):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Put It in the Air"

    details.data[STREAMDETAILS_INBAND_TITLE_KEY] = "KEXP 90.3 FM"
    with patch(TIME, return_value=TALIB_ON_AIR + 200):
        await provider._update_stream_metadata(details, 0)
    assert details.stream_metadata is not None
    assert (details.stream_metadata.title, details.stream_metadata.artist) == (
        "Variety Mix",
        "Troy Nelson",
    )


def _session_answer(provider: KexpProvider, status: int, **kwargs: Any) -> MagicMock:
    """Make the HTTP session answer every request with this response."""
    response = MagicMock(status=status, **kwargs)
    response.json = AsyncMock(return_value=_fixture("plays"))
    request = MagicMock()
    request.__aenter__ = AsyncMock(return_value=response)
    request.__aexit__ = AsyncMock(return_value=None)
    session = cast("MagicMock", provider.mass.http_session)
    session.get.return_value = request
    return session


async def test_get_json_reads_the_service(provider: KexpProvider) -> None:
    """Answers come back as JSON; failures raise once the retry fails too."""
    session = _session_answer(provider, 200)
    params = {"format": "json", "limit": 5}
    assert await provider._kexp.get_json(PLAYS_URL, params) == _fixture("plays")
    assert session.get.call_args.args[0] == PLAYS_URL
    assert session.get.call_args.kwargs["params"] == params
    response = session.get.return_value.__aenter__.return_value

    response.status = 503
    with patch(SLEEP) as sleep, pytest.raises(RetriesExhausted):
        await provider._kexp.get_json(PLAYS_URL, params)
    assert session.get.call_count == 3
    sleep.assert_awaited_once()

    response.status = 404
    with pytest.raises(MediaNotFoundError):
        await provider._kexp.get_json(PLAYS_URL, params)
    assert session.get.call_count == 4

    response.status = 200
    response.json.return_value = ["not", "an", "answer"]
    with pytest.raises(ProviderUnavailableError):
        await provider._kexp.get_json(PLAYS_URL, params)

    session.get.return_value.__aenter__.side_effect = TimeoutError
    with patch(SLEEP), pytest.raises(RetriesExhausted):
        await provider._kexp.get_json(PLAYS_URL, params)


async def test_a_rate_limited_answer_pauses_requests(provider: KexpProvider) -> None:
    """Once a service asks us to wait, nothing goes out until the wait is over."""
    session = _session_answer(provider, 429, headers={"Retry-After": "120"})
    with pytest.raises(RetriesExhausted):
        await provider._kexp.get_json(PLAYS_URL, {})
    assert session.get.call_count == 1

    session.get.return_value.__aenter__.return_value.status = 200
    with pytest.raises(RetriesExhausted):
        await provider._kexp.get_json(PLAYS_URL, {})
    assert session.get.call_count == 1

    real_monotonic = time.monotonic
    with patch(MONOTONIC, side_effect=lambda: real_monotonic() + 121):
        assert await provider._kexp.get_json(PLAYS_URL, {}) == _fixture("plays")
    assert session.get.call_count == 2


async def test_a_rate_limit_without_a_wait_is_tried_once_more(provider: KexpProvider) -> None:
    """A rate limit with no Retry-After gets one retry after a pause, then backs off."""
    session = _session_answer(provider, 429, headers={})
    with patch(SLEEP) as sleep, pytest.raises(RetriesExhausted):
        await provider._kexp.get_json(PLAYS_URL, {})
    assert session.get.call_count == 2
    assert sleep.await_args is not None
    assert sleep.await_args.args[0] >= 5

    with pytest.raises(RetriesExhausted):
        await provider._kexp.get_json(PLAYS_URL, {})
    assert session.get.call_count == 2


async def test_a_rate_limit_pauses_only_that_service(provider: KexpProvider) -> None:
    """A rate limit from Omny doesn't block KEXP's API, and vice versa."""
    session = _session_answer(provider, 429, headers={"Retry-After": "120"})
    with pytest.raises(RetriesExhausted):
        await provider._omny.get_json(OMNY_PROGRAMS_URL, {})
    session.get.return_value.__aenter__.return_value.status = 200
    assert await provider._kexp.get_json(PLAYS_URL, {}) == _fixture("plays")
    with pytest.raises(RetriesExhausted):
        await provider._omny.get_json(OMNY_PROGRAMS_URL, {})
    assert session.get.call_count == 2


async def test_browse_lists_the_programs_of_past_shows(provider: KexpProvider) -> None:
    """The Past shows folder lists programs that aired, but not the one on air now."""
    _stub(provider, _service())
    root = await provider.browse("kexp://")
    assert isinstance(root[2], BrowseFolder)
    assert root[2].name == "Past shows"
    programs = await provider.browse(root[2].path)
    assert [program.name for program in programs] == [
        "90.TEEN",
        "Positive Vibrations",
        "Sounds of Survivance",
        "Variety Mix",
    ]
    assert programs[-1].item_id == "program-18"


async def test_search_finds_a_program_by_its_host(provider: KexpProvider) -> None:
    """Searching for a host finds their program."""
    _stub(provider, _service())
    results = await provider.search("larry rose", [MediaType.PODCAST])
    assert [podcast.name for podcast in results.podcasts] == ["Variety Mix"]


async def test_past_shows_are_listed_from_one_request(provider: KexpProvider) -> None:
    """Two weeks of shows come in one request and get cached."""
    service = _service()
    _stub(provider, service)
    with patch(TIME, return_value=AFTERNOON_START + 4 * 3600):
        await provider.browse("kexp://shows")
        await _settle()
        await provider.get_podcast("program-18")
        await provider.get_podcast_episode(MIDDAY_SHOW)
    shows_requests = [call for call in service.await_args_list if call.args[0] == SHOWS_URL]
    assert len(shows_requests) == 1
    params = shows_requests[0].args[1]
    assert params["limit"] == 500
    since = from_iso_string(params["start_time_after"]).timestamp()
    assert since == AFTERNOON_START + 4 * 3600 - 13 * 24 * 3600


async def test_a_program_opens_on_its_past_shows(provider: KexpProvider) -> None:
    """A program's episodes are its past shows, newest first."""
    _stub(provider, _service())
    podcast = await provider.get_podcast("program-18")
    episodes = [episode async for episode in provider.get_podcast_episodes("program-18")]
    assert (podcast.name, podcast.total_episodes) == ("Variety Mix", 3)
    assert [episode.name for episode in episodes] == [
        "Saturday, December 5, 3 PM with Troy Nelson",
        "Saturday, December 5, 12 PM with Larry Rose",
        "Saturday, December 5, 3 AM with Greta Rose",
    ]
    episode = await provider.get_podcast_episode(MIDDAY_SHOW)
    assert (episode.item_id, episode.duration) == (MIDDAY_SHOW, 10842)


async def test_an_unknown_program_or_show_is_not_found(provider: KexpProvider) -> None:
    """Unknown programs and shows aren't found."""
    _stub(provider, _service())
    with pytest.raises(MediaNotFoundError):
        await provider.get_podcast("program-1")
    with pytest.raises(MediaNotFoundError):
        await provider.get_podcast_episode("show-68506")
    with pytest.raises(MediaNotFoundError):
        await provider.get_stream_details("show-1", MediaType.PODCAST_EPISODE)


async def test_a_past_show_streams_from_the_archive(provider: KexpProvider) -> None:
    """A past show plays its part of the archive file, and you can seek in it."""
    service = _service()
    _stub(provider, service)
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    assert details.stream_type == StreamType.CUSTOM
    assert details.audio_format.content_type == ContentType.MP3
    assert details.audio_format.bit_rate == 128
    assert details.media_type == MediaType.PODCAST_EPISODE
    assert (details.duration, details.can_seek, details.allow_seek) == (10770, True, True)
    assert details.path is None
    assert details.stream_metadata_update_callback == provider._update_stream_metadata
    parts = details.data[ARCHIVE_PARTS_KEY]
    assert [(part.url, part.offset, part.seconds) for part in parts] == [
        (AFTERNOON_FILE, 635, 10770)
    ]
    # the file with the show's end has its start too
    assert len(_archive_lookups(service)) == 1


async def test_a_show_that_runs_into_the_next_file_plays_from_both(
    provider: KexpProvider,
) -> None:
    """We ask the archive for the show's end first, then for the file before that."""
    service = _service()
    _stub(provider, service)
    details = await provider.get_stream_details(MIDDAY_SHOW, MediaType.PODCAST_EPISODE)
    parts = details.data[ARCHIVE_PARTS_KEY]
    assert [(part.url, part.offset, part.seconds) for part in parts] == [
        (MIDDAY_FILE, 592, 10207),
        (AFTERNOON_FILE, 0, 635),
    ]
    assert details.duration == 10842
    assert _archive_lookups(service) == [
        "2026-12-05T23:00:12+00:00",
        "2026-12-05T22:49:37+00:00",
    ]
    # playing the show again doesn't ask the archive again
    await _settle()
    await provider.get_stream_details(MIDDAY_SHOW, MediaType.PODCAST_EPISODE)
    assert len(_archive_lookups(service)) == 2


async def test_a_show_the_archive_no_longer_holds_is_not_found(provider: KexpProvider) -> None:
    """A show the archive doesn't have can't be played."""
    _stub(provider, _service())
    with pytest.raises(MediaNotFoundError):
        await provider.get_stream_details("show-68500", MediaType.PODCAST_EPISODE)


async def test_the_audio_of_a_past_show_plays_its_stretches(provider: KexpProvider) -> None:
    """Each part is fetched by byte range, one after the other."""
    _stub(provider, _service())
    details = await provider.get_stream_details(MIDDAY_SHOW, MediaType.PODCAST_EPISODE)
    session = _archive_audio(
        provider, _audio_response(206, b"midday"), _audio_response(206, b"afternoon")
    )
    audio = [chunk async for chunk in provider.get_audio_stream(details, seek_position=100)]
    assert audio == [b"midday", b"afternoon"]
    assert [call.args[0] for call in session.get.call_args_list] == [MIDDAY_FILE, AFTERNOON_FILE]
    assert _ranges(session) == [
        f"bytes={(592 + 100) * 16000}-{(592 + 10207) * 16000 - 1}",
        f"bytes=0-{635 * 16000 - 1}",
    ]


async def test_seeking_past_a_stretch_starts_in_the_next(provider: KexpProvider) -> None:
    """Seeking into the second part skips the first file."""
    _stub(provider, _service())
    details = await provider.get_stream_details(MIDDAY_SHOW, MediaType.PODCAST_EPISODE)
    session = _archive_audio(provider, _audio_response(206, b"afternoon"))
    audio = [chunk async for chunk in provider.get_audio_stream(details, seek_position=10217)]
    assert audio == [b"afternoon"]
    assert _ranges(session) == [f"bytes={10 * 16000}-{635 * 16000 - 1}"]


async def test_a_broken_off_stretch_is_asked_for_again(provider: KexpProvider) -> None:
    """When the connection drops, we pick up from where it stopped."""
    _stub(provider, _service())
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    session = _archive_audio(
        provider,
        _audio_response(206, b"12345", error=aiohttp.ClientPayloadError("dropped")),
        _audio_response(206, b"6789"),
    )
    audio = [chunk async for chunk in provider.get_audio_stream(details)]
    assert audio == [b"12345", b"6789"]
    first = 635 * 16000
    last = (635 + 10770) * 16000 - 1
    assert _ranges(session) == [f"bytes={first}-{last}", f"bytes={first + 5}-{last}"]


async def test_the_archive_refusing_a_stretch_stops_playback(provider: KexpProvider) -> None:
    """If the archive ignores the range and sends the whole file, we stop."""
    _stub(provider, _service())
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    _archive_audio(provider, _audio_response(200, b"whole file"))
    with pytest.raises(UnplayableMediaError):
        [chunk async for chunk in provider.get_audio_stream(details)]


async def test_a_past_show_shows_the_song_on_air(provider: KexpProvider) -> None:
    """In a past show, you see the song that was on at your spot."""
    service = _service()
    _stub(provider, service)
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    call_me = from_iso_string("2026-12-05T15:08:00-08:00").timestamp()
    await provider._update_stream_metadata(details, int(call_me - AFTERNOON_START) + 60)
    metadata = details.stream_metadata
    assert metadata is not None
    assert (metadata.title, metadata.artist) == ("Call Me", "Throwing Muses")
    assert (
        metadata.uri
        == "external://track/musicbrainz_recordingid:8230a3c9-2b2e-4223-b8ee-d1ec186745af"
    )
    assert metadata.description is not None
    assert metadata.description.startswith("Variety Mix with Troy Nelson")
    # the progress bar covers the whole show
    assert (metadata.elapsed_time, metadata.elapsed_time_last_updated) == (None, None)
    plays_requests = [call for call in service.await_args_list if call.args[0] == PLAYS_URL]
    assert [call.args[1]["show_ids"] for call in plays_requests] == [68504]


async def test_a_past_show_switches_songs_when_they_are_due(provider: KexpProvider) -> None:
    """The next refresh lands when the next song starts, without calling KEXP."""
    service = _service()
    _stub(provider, service)
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    delivery = from_iso_string("2026-12-05T15:11:59-08:00").timestamp()
    await provider._update_stream_metadata(details, int(delivery - AFTERNOON_START) - 2)
    assert details.stream_metadata_update_interval == 2
    await _settle()
    await provider._update_stream_metadata(details, int(delivery - AFTERNOON_START))
    assert details.stream_metadata is not None
    assert details.stream_metadata.title == "Measuring Cup"
    assert details.stream_metadata_update_interval == PAST_SHOW_UPDATE_INTERVAL
    assert len([call for call in service.await_args_list if call.args[0] == PLAYS_URL]) == 1


@pytest.mark.parametrize(("moment"), ["2026-12-05T15:01:00-08:00", "2026-12-05T15:17:00-08:00"])
async def test_a_past_show_shows_the_show_between_songs(
    provider: KexpProvider, moment: str
) -> None:
    """Before the first song and during air breaks, you see the show."""
    _stub(provider, _service())
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    position = int(from_iso_string(moment).timestamp() - AFTERNOON_START)
    await provider._update_stream_metadata(details, position)
    assert details.stream_metadata is not None
    assert (details.stream_metadata.title, details.stream_metadata.artist) == (
        "Variety Mix",
        "Troy Nelson",
    )


async def test_a_long_show_reads_at_most_two_pages_of_plays(provider: KexpProvider) -> None:
    """A full page of plays fetches one more page, and no more."""
    service = _service()
    _stub(provider, service)
    details = await provider.get_stream_details(AFTERNOON_SHOW, MediaType.PODCAST_EPISODE)
    with patch("kexp.provider.SHOW_PLAYS_LIMIT", 6):
        await provider._update_stream_metadata(details, 600)
    plays_requests = [call for call in service.await_args_list if call.args[0] == PLAYS_URL]
    assert [call.args[1]["offset"] for call in plays_requests] == [0, 6]
