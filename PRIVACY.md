# Privacy

**Pomona 1.0 sends nothing about you or your music to the Pomona project.** There are no accounts, no ads
and no tracking.

## What leaves your computer

| Where it goes | What is sent | Why | Switch |
|---|---|---|---|
| Apple's public iTunes Search API | artist, album and song names | official titles, explicit flags, genre, a missing cover | Settings: "Check albums against Apple's catalogue" |
| lrclib.net | artist, song and album name, song length | counting strong words in the published lyrics (the lyrics are never stored or shown) | Settings: "Screen published lyrics for explicit words" |
| GitHub (api.github.com) | nothing about you: a request for the list of Pomona releases, with the app version | automatic updates | Settings: Updates |

Your device's library, your files and folder names stay on your computer. Device database backups, reports and
caches live in `%LOCALAPPDATA%\Pomona`.

## Planned: usage counts and error reports

A later version will send anonymous usage counts (a random install id, app and Windows version, how many albums
were checked or sent and how many songs were added, replaced or fixed) and error reports with file paths, titles,
artists, albums and folder names removed. It will be **on by default, with a notice on first run and an off switch in
Settings**, and this page will be updated before that version ships. It will never send anything about your music,
your files or your device's library, and no IP addresses will be stored.
