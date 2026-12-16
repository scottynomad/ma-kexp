"""Constants for the KEXP provider."""

from pathlib import Path

import aiohttp

# KEXP's public playlist API, the same one that powers the playlist on kexp.org.
PLAYS_URL = "https://api.kexp.org/v2/plays/"
SHOW_URL = "https://api.kexp.org/v2/shows/{show_id}/"

# The song you're hearing, plus a few the DJ has already logged that haven't reached you yet
# because of the stream delay.
PLAYS_LIMIT = 5

# KEXP's Icecast stream: AAC, 160 kbit/s, 44.1 kHz stereo. The ICY titles look like
# "Song - Artist - Album" and show up 10 to 45 seconds into a song, once the DJ logs it. They
# never carry art. During an air break they name the host and the show.
STREAM_URL = "https://kexp.streamguys1.com/kexp160.aac"

STATION_ID = "kexp"
STATION_NAME = "KEXP 90.3 FM"
STATION_DESCRIPTION = "Where the Music Matters"
STATION_IMAGE_URL = "https://www.kexp.org/static/assets/img/KEXP_ios_safari_152px.png"

# The gold record we show when a song has no album art. Players get it through the image proxy.
NO_ARTWORK_PATH = "kexp://no_artwork.jpg"
NO_ARTWORK_FILE = Path(__file__).parent / "media" / "no_artwork.jpg"

# How far (seconds) the audio lags behind the playlist. A play's airdate is when it went out in
# the studio; by the time it gets through the stream and the player's buffers, it's about 5
# seconds later (timed by ear on a Sonos).
STREAM_DELAY = 5

# How often (seconds) to refresh now-playing when nothing else triggers it. New ICY titles
# already trigger a refresh, so this picks up songs the stream names late, and things like a DJ
# adding notes to a song. kexp.org's playlist checks every 30 seconds too.
STREAM_METADATA_UPDATE_INTERVAL = 30

# How long (seconds) we trust the last playlist answer before asking again. A title the
# playlist doesn't know yet can trigger an earlier refresh. Kept below the refresh interval so
# every regular refresh asks KEXP again, like the playlist on kexp.org does every 30 seconds.
PLAYS_MAX_AGE = 25

# Never ask for the playlist more than once in this many seconds.
PLAYS_MIN_INTERVAL = 5

# The DJ sometimes logs a song a bit after the stream names it (or skips logging an air break).
# When that happens, check again every 10 seconds for 30 seconds, then go back to normal.
UNLISTED_TITLE_INTERVAL = 10
UNLISTED_TITLE_WINDOW = 30

# A song logged longer ago than this (seconds) is probably over, so show the show instead.
STALE_TRACK_AGE = 16 * 60

# How long (seconds) to cache a show. Its program, hosts and picture are set before it airs.
SHOW_CACHE_TTL = 6 * 60 * 60

# KEXP hosts its podcasts on Omny: one request lists them all, and each has its own feed.
OMNY_ORG_ID = "bad5d079-8dcb-4630-8770-aa090049131d"
OMNY_PROGRAMS_URL = f"https://api.omny.fm/orgs/{OMNY_ORG_ID}/programs"
OMNY_FEED_URL = (
    "https://www.omnycontent.com/d/playlist/{org_id}/{program_id}/{playlist_id}/podcast.rss"
)

# Cache the podcast list for a day; new podcasts only show up a few times a year. When it
# expires, the old list is shown right away while a fresh one loads.
PODCASTS_CACHE_TTL = 24 * 60 * 60

# Cache a podcast's feed for six hours; KEXP adds at most one episode a day.
PODCAST_FEED_CACHE_TTL = 6 * 60 * 60

PODCASTS_FOLDER = "podcasts"

# KEXP's list of shows, and the API that tells us which archive file holds a given moment.
# The archive covers the last two weeks, in files a few hours long.
SHOWS_URL = "https://api.kexp.org/v2/shows/"
ARCHIVE_URL = "https://api.kexp.org/get_streaming_url/"

# The archive keeps two weeks; listing one day less means every listed show is still there.
PAST_SHOW_DAYS = 13

# Two weeks is about 130 shows, so this fits them all in one request.
SHOWS_LIMIT = 500

# Cache the show list for ten minutes. When it expires, the old list is shown right away while
# a fresh one loads.
SHOWS_CACHE_TTL = 10 * 60

# Archive files are constant 128 kbit/s MP3, so seconds map straight to bytes: 16000 a second.
ARCHIVE_BITRATE = 128
ARCHIVE_BYTES_PER_SECOND = ARCHIVE_BITRATE * 1000 // 8

# A show that runs long spills into the next archive file, so it never needs more than this.
MAX_ARCHIVE_FILES = 3

# A past show plays for hours and only stalls when the player pauses, so we only time out on
# connecting and on long silence.
ARCHIVE_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=120)
ARCHIVE_CHUNK_SIZE = 64 * 1024

# If the archive connection drops without sending anything, retry up to 3 times, waiting 1, 2,
# then 4 seconds.
ARCHIVE_RETRIES = 3
ARCHIVE_RETRY_DELAY = 1

# A three-hour show has about 60 plays, so one page almost always does it.
SHOW_PLAYS_LIMIT = 200
SHOW_PLAYS_PAGES = 2

# A finished show's plays and archive files never change, so cache them for the two weeks the
# archive keeps them.
PAST_SHOW_CACHE_TTL = 14 * 24 * 60 * 60

# How often (seconds) to refresh now-playing for a past show. The plays are already loaded, so
# this costs KEXP nothing and keeps up when you seek.
PAST_SHOW_UPDATE_INTERVAL = 5

PAST_SHOWS_FOLDER = "shows"

API_TIMEOUT = aiohttp.ClientTimeout(total=5)

# One request a second to each of KEXP's API and Omny. Neither publishes a limit, so this
# matches what Music Assistant uses for other keyless services.
API_RATE_LIMIT = 1
API_RATE_PERIOD = 1.0

# Try a failed request once more before giving up.
API_RETRY_ATTEMPTS = 2
