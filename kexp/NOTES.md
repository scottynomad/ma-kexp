# How the KEXP provider works

These are my notes on what's going on under the hood. For the friendly overview, see the
[README](../README.md).

## The live stream

The station plays KEXP's AAC stream (160 kbit/s, 44.1 kHz stereo). The stream sends ICY titles
like `Random Violence - Hot Chip - A Long Way From Kansas` (song, artist, album), but no cover
art, no show and none of the DJ's notes. So now-playing comes from KEXP's public playlist API
(`https://api.kexp.org/v2/`), the same one behind the playlist on kexp.org.

Besides the station, you get KEXP's podcasts (Live on KEXP, The Runcast and friends) in a
Podcasts folder, and the last two weeks of shows in a Past shows folder, played from KEXP's
archive with the songs showing up as they play.

## Finding the exact recording

KEXP links most songs to their MusicBrainz recording. When it does, the provider puts that
recording in now-playing as the song's uri (`external://track/musicbrainz_recordingid:<id>`).
That points at the exact recording the DJ played, not just any song with the same artist and
title.

## Getting the timing right

A play's airdate in the playlist is when it went out in the studio. You hear it a little later,
after the stream's own delay and the buffering in the server and the player. By ear on a Sonos
that's about 5 seconds (`STREAM_DELAY`). So the provider grabs the latest five plays and shows
the newest one that's at least 5 seconds old. If the DJ has already logged a song that hasn't
reached you yet, the next refresh is scheduled for the moment it does.

The ICY titles help too. Music Assistant's streams controller can hand in-band titles back to
the provider instead of showing them directly, and the provider opts into that. When playback
reaches a new title, the provider gets a nudge to refresh:

- If the title matches a song in the playlist, you're definitely hearing that song, even if the
  playlist's clock says it hasn't started yet. The display switches to it.
- If the title doesn't match a song but the DJ has logged an air break since the last song, the
  DJ is talking, so the display shows the show and its host.
- A title never moves the display back to an older song.
- If the title isn't in the playlist yet, the DJ probably just hasn't logged it. The provider
  checks again every 10 seconds for half a minute, then goes back to the normal refresh.

The stream sometimes starts with up to 30 seconds of its own message before the live audio. It
joins the live audio wherever it's at by then, so the delay stays the same.

## Podcasts

KEXP hosts its podcasts on Omny. One request to Omny's programs API
(`https://api.omny.fm/orgs/<KEXP>/programs`) lists them all with their feeds. The provider sorts
them by name and skips any that Omny marks hidden or archived. A podcast's feed is only read
when you open it, using Music Assistant's shared podcast helpers, and the episodes and audio
come from there. Episodes without a usable guid are skipped, since Music Assistant would
otherwise use their audio URL as the id.

Searching "KEXP" finds every podcast, because they're all KEXP's. Any other search finds a
podcast when every word is in its name or description.

## Past shows

KEXP keeps two weeks of shows in its archive (the "listen to past shows" feature on kexp.org).
The Past shows folder lists programs that aired in the last 13 days, one day less than the
archive keeps, so everything listed is still there. Each program shows up in Music Assistant as
a podcast, and each show as an episode named by the day and time it aired in Seattle. You can
search for a program by name, host or genre.

One request to the shows API (`/v2/shows/`) gets all the shows from that stretch. A show ends
when the next one starts, so the show that's on air right now isn't listed until it's over.

### Finding the audio

The archive API (`/get_streaming_url/`) tells you which file holds a given moment and how far
into the file it is. The files are constant 128 kbit/s MP3, one per schedule block, each
starting ten minutes before its block and ending when the block ends. When two files cover the
same moment, the archive picks the later one.

Shows sometimes run past their block and spill into the next file. So the provider first asks
for the file holding the show's end, then for the file just before that one, and so on until
it reaches the file with the show's start. Each file plays until the next one starts.

The audio streams through the provider (a custom stream), which fetches each piece with an HTTP
range request starting wherever you seek to. If the connection drops, it picks up again from
the byte where it stopped. The archive's URLs never leave the server.

### Now-playing for past shows

While a show plays, the provider shows the song that was on air at that point. It loads the
show's plays once (`/v2/plays/?show_ids=`, one request, two at most), then schedules the next
refresh for when the next song started, so the display flips right on time. Otherwise it
refreshes every 5 seconds so a seek catches up quickly. None of these refreshes call KEXP. The
progress bar covers the whole show, which you can seek in, rather than the current song.

## Being nice to KEXP's servers

For the live stream, the provider asks the playlist API for the latest plays when a new ICY
title arrives (when the DJ logs a song or starts talking), and otherwise every 30 seconds, as
often as the playlist on kexp.org checks. The regular check catches songs whose title the stream
sends late or not at all, and things that change without a new title, like the DJ adding notes
to a song. Every player on the station shares the same copy of the plays, which is reused for 25
seconds, so each regular check asks KEXP again. Only a title the copy doesn't have triggers an early request, and never within 5
seconds of the last one. Each show's details are fetched once and kept for six hours.

Slow-changing things live in Music Assistant's cache, so they survive a restart:

| What | Kept for |
|---|---|
| The podcast list | a day |
| A podcast's feed | six hours |
| The list of past shows | ten minutes |
| A past show's plays and archive lookups | two weeks |

When the podcast list or the past show list expires, the old copy still shows up right away
while a fresh one loads. A finished show's plays and archive files never change, so they're
kept as long as the archive keeps the show. If the archive has no file for a moment, that miss
isn't cached.

KEXP's API and Omny each get their own throttler, at one request a second. A request that fails
or times out gets one retry about 5 seconds later. If a service asks us to wait, nobody sends it
anything until the wait is over: a wait of up to a minute is sat out once and then the request
is tried again, and anything longer fails the request. Requests that come up during a wait fail
straight away instead of piling up, and whatever is already showing (or cached) fills in. So if
the playlist API is down, now-playing keeps showing the last plays, and if Omny is down, the
podcasts and past shows you saw before stay put.

For past shows, each piece of audio is requested once. If a connection drops after sending some
audio, the provider picks up from where it stopped. If it drops without sending anything, the
provider retries after 1, 2 and 4 seconds, and then gives up.

## The logo and the gold record

The provider icons (`icon.svg`, `icon_monochrome.svg`) redraw the four bars of the KEXP logo.
The station image is loaded from kexp.org and isn't part of this repository. The KEXP name and
logo belong to KEXP, and Music Assistant isn't affiliated with the station.

The gold record (`media/no_artwork.jpg`) was drawn just for this provider and shows up when a
song has no album art. Players get it through Music Assistant's image proxy, which asks the
provider for it by its path.
