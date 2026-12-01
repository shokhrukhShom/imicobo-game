# iMicobo — relaunch deploy (out of beta)

The site is now one app at the root domain. **imicobo.com** opens a **home menu**
that leads to three things, with the **Karaoke Game** front and center:

```
imicobo.com/                → Home menu (Game • YouTube Karaoke • Studio)
imicobo.com/game.html       → Karaoke Game  (the singing game, scored)
imicobo.com/youtube.html    → YouTube Karaoke (rebranded from the old home page)
imicobo.com/studio.html     → Karaoke Studio (the browser editor)
imicobo.com/mic.html        → Phone mic (browser mic — same one for every mode)
```

No "beta" branding anywhere user-facing. (Song/asset files still live under
`/opt/imicobo/beta/` internally — that's just plumbing; rename later if you want.)

## What changed vs before
- The **old root page** (your YouTube karaoke) is now **`/youtube.html`**, rebranded.
- The **root** is now the **home menu** (`index.html`).
- The **game** moved from `/beta/…` to **`/game.html`** (assets still read from `/beta/…`).
- The phone mic is the **browser mic you liked** (the old "beta" one), now at **`/mic.html`** and shared by the game and YouTube karaoke. QR codes point to it — no iOS app needed.

## Files to upload to `/opt/imicobo/`
```
index.html      game.html      youtube.html    studio.html    mic.html
serve.py        qr.js          relay.py        Caddyfile
privacy.html    terms.html     tools/make_covers.py
```
Leave your existing `/opt/imicobo/beta/` (bg_animation, character, **songs** with your
20 covers) exactly where it is — nothing there moves.

> ⚠️ **youtube.html**: this was rebranded from the copy I had. If your **live**
> YouTube-karaoke page is newer than that, don't overwrite it — instead re-apply
> these 4 small edits to your live file: (1) `<title>` → "YouTube Karaoke · iMicobo",
> (2) nav brand onclick → `location.href='/'`, (3) the `.tag` text → "YouTube Karaoke"
> plus a `⌂ Home` link to `/`, (4) the `<h1>` → "YouTube Karaoke".

## Caddy
Replace `/etc/caddy/Caddyfile` with the included one, then:
```
sudo systemctl reload caddy
```
It serves the new pages from disk, keeps sending everything else (signaling,
accounts, paywall, song list, `/j`) to your relay, and adds the two headers the
**Studio** needs to run multi-core in the browser. You do **not** need `serve.py`
on the server (Caddy sends those headers); `serve.py` is only for running the
Studio locally.

## Relay
`relay.py` is unchanged — it still scans `beta/songs/` for the game and serves the
YouTube-karaoke accounts/paywall APIs. Just restart it if you replaced the file:
```
sudo systemctl restart imicobo
```

## Adding songs (unchanged)
Drop each song folder into `/opt/imicobo/beta/songs/<id>/` with
`title.txt · backing.mp3 · original.mp3 · pitch.json · lyrics.lrc` (+ your
`cover.jpeg`). They appear in the game automatically once all four required files
are present — no restart needed.
