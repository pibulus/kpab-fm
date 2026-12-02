# KPAB.FM Configuration, Catalog & Theming

All station-specific values live in `js/config.js`:

```js
const STATION = {
  name:            // Station display name (UI, Media Session, share text)
  tagline:         // Short tagline shown when no track metadata is present
  subtitle:        // Shown in header area
  url:             // Public URL of your station
  streamUrl:       // Direct MP3 stream URL (AzuraCast: /radio.mp3 or /listen/<mount>/radio.mp3)
  apiUrl:          // AzuraCast now-playing API (/api/nowplaying/<station_shortcode>)
  catalogUrl:      // URL to your song request catalog JSON
  mutinyEndpoint:  // Optional vote-to-skip backend (set null to disable)
  msgEndpoint:     // Optional listener message backend (set null to disable)
  pollInterval:    // Now-playing poll interval in ms (10000 = 10s)
};
```

## Song Request Catalog Schema
Point `catalogUrl` at a JSON array matching this shape (cached in IndexedDB for 6 hours; see `catalog.example.json`):

```json
[
  { "a": "Artist Name", "t": "Track Title", "b": "Album Name", "art": "/art/path.jpg", "id": "azuracast_unique_id" },
  { "a": "Another Artist", "t": "Another Track", "b": "", "art": null, "url": "/api/station/1/request/abc123" }
]
```

## Theming
All colors, spacing, and sizes live in the `:root` block of `css/style.css`:

```css
:root {
  --bg: #060608;
  --cyan: #00ffea;
  --magenta: #ff00ff;
  --text: #d8d8dc;
  --dim: #5a5a66;
  --panel: #0c0c10;
  --border: #1c1c24;
}
```

## Architecture
- `index.html`, `offline.html`, `manifest.json`, `sw.js`: static shell and PWA assets.
- `js/config.js`: single config file to edit when forking.
- `js/player.js`, `js/request.js`, `js/mutiny.js`, `js/messages.js`, `js/about.js`, `js/share.js`, `js/utils.js`: IIFE-wrapped zero-dependency modules.
