# KPAB.FM

Forkable internet radio player for [AzuraCast](https://azuracast.com/) stations. Edit one config file and you have a station.

Zero build tools, zero frameworks, zero dependencies. Just static files you can host anywhere.

**[Listen live at kpab.fm](https://kpab.fm)**

![KPAB.FM pirate radio web player broadcasting from Brunswick](screenshots/hero.png)

## What it does
- **One-file setup:** Point `js/config.js` at your AzuraCast stream and now-playing endpoint to go live.
- **Full radio deck:** Live visualizer, track history, song request search (cached in IndexedDB), Media Session lock-screen controls, and PWA offline screen.
- **Easy re-theming:** Every color and spacing token lives in the `:root` block of `css/style.css`.

## Run it locally
1. Fork or clone this repo.
2. Edit `js/config.js` with your AzuraCast stream and API URLs, and update branding in `index.html`.
3. Serve the folder from any static host (HTTPS enables the service worker and PWA install).

## Deep dive
- Full config schema, song request catalog format, theming tokens, and architecture live in [`docs/CONFIG.md`](./docs/CONFIG.md).

## License
[MIT](LICENSE). Built by [Pablo](https://madebypablo.app) in Melbourne and Bangkok.
