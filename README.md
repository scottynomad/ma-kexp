# KEXP for Music Assistant

![GitHub Downloads (all assets, all releases)](https://img.shields.io/github/downloads/scottynomad/ma-kexp/total)


Listen to [KEXP 90.3 FM](https://www.kexp.org), Seattle's listener-powered radio station, on your own speakers with [Music Assistant](https://music-assistant.io).

This is my fun project. I love KEXP and I love Music Assistant, and they're great together.

## What you get

- **The live stream.** You see what's playing as you hear it, with the artist, album and cover art from KEXP's playlist. During an air break you see the DJ and the show.
- **Podcasts.** Live on KEXP, The Runcast, In Our Headphones and the rest of KEXP's podcasts, in a Podcasts folder next to the station.
- **Past shows.** Missed a show? The last two weeks of shows are under Past shows. Each one plays from KEXP's archive and shows the songs as they come up, and you can skip around in it.

You don't need an account and there's nothing to set up.

## Installing

KEXP is a community provider. Once it's in the
[community catalog](https://github.com/music-assistant/community-catalog), an admin of your Music Assistant server can add it under Settings > Music sources.

## Being a good neighbour

KEXP runs on listener support, so the provider is careful with its services: it asks for the
playlist only when something changes, keeps what it can in the cache, and backs off when a service
asks it to wait. If you enjoy the station, consider [donating to KEXP](https://www.kexp.org/donate/).

## Wishlist

Both of these are in the works:

- **The DJ's notes in the web player.** KEXP's DJs often add a note to a song in the playlist,
  and it would be nice to see it in Music Assistant's web player too.
- **Favorite a song you hear.** Heart the song that's on air, found by its MusicBrainz id, so it
  lands in your favorites.

## Under the hood

Curious how the song timing, the archive or the caching work? See
[kexp/NOTES.md](kexp/NOTES.md).

To work on the provider, `uv sync`, then `scripts/run.sh` runs a server with it at
<http://localhost:8095>. `uv run pytest`, `uv run ruff check .`, `uv run mypy` and
`uv run codespell` should all pass.

## The fine print

The KEXP name and logo belong to KEXP. This provider isn't made or endorsed by KEXP, and Music Assistant isn't connected with the station.

Licensed under Apache-2.0.
