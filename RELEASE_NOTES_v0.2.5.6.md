# Printbuddy v0.2.5.6 🎄

<p align="center">
  <img src="docs/screenshots/v0256-christmas-banner.jpg" alt="Merry Printmas – Printbuddy v0.2.5.6 Winter Release" width="900">
</p>

<p align="center">
  <strong>❄️ Merry Printmas! ❄️</strong><br>
  <em>The Winter Release – fresh snow on the dashboard, a big upstream sleigh full of gifts and a few naughty bugs sent back to the North Pole.</em>
</p>

---

**v0.2.5.6 is our holiday gift to your print farm.** 🎁 It brings an opt-in **Christmas theme** in two variants, the full **Bambuddy 1.3.0 upstream sync** (hundreds of improvements under the tree), a **lockable location filter** for Printers, Archives and Maintenance, **seven new interface languages** (16 in total, now including Russian), a combined **Model Sources** page with **Manyfold**, file previews for PDF, spreadsheets and STEP, and a set of **Klipper fixes** that make prints started outside Printbuddy reprintable again.

<!-- SCREENSHOT 1 (Hero): docs/screenshots/v0256-hero-christmas.png
     Printers page on desktop with "Christmas (realistic)" style active: fir garland on top, green navigation, tree with gifts in the sidebar.
<p align="center">
  <img src="docs/screenshots/v0256-hero-christmas.png" alt="Printbuddy v0.2.5.6 with the Christmas theme" width="800">
</p>
-->

---

## 🎁 Highlights

- 🎄 **Christmas theme**: snowfall, fairy lights, a Santa hat on the logo and "Santa's Factory" in the Farm Command Center, as *simple* or *realistic* variant (opt-in)
- 🛷 **Bambuddy 1.3.0 upstream sync**: five monthly upstream merges plus 1.3.0, with a new G-code viewer, file previews, Manyfold, scheduled drying, label templates and much more
- 📍 **Lockable location filter** shared by Printers, Archives and Maintenance (#70)
- 🌍 **16 languages**: Russian, Dutch, Ukrainian, Swedish, Polish, Korean and Turkish join the list
- 📦 **Model Sources**: MakerWorld, Manyfold and GyroidVault on one page
- 🧵 **Spoolman location & slot sync** with printer assignments
- 🔧 **Klipper**: fileless archives can be reprinted, IP changes reconnect correctly, Spoolman works with multi-tool toolheads
- 🎥 **Faster live camera view**: no more pile-up of parallel streams

---

## ✨ New features

### 🎄 Christmas theme

Time to dress up the printer farm! Under **Settings → Appearance** you'll find new Christmas options for dark and light mode. Nothing changes until you pick them: new installs and updates keep the regular theme.

**Christmas (simple)** – the hand-drawn version:
- ❄️ Falling snow and a string of fairy lights along the top edge
- 🎅 A Santa hat on the Printbuddy logo (sidebar and login)
- 🏘️ A snowy village with a decorated tree and **Santa's sleigh**, which flies behind the content in a lane free of text and controls
- New **Christmas** background and **Christmas red** accent

**Christmas (realistic)** – the painted version for the whole app:
- 🌲 A painted fir garland with pine cones and fairy lights replaces the string of lights
- 🎁 A painted tree with gifts at the bottom of the sidebar (when there is room)
- 💚 Green navigation, tabs and progress bars, gold-tinted frames
- 🏭 The login page shows a painted night panorama of Santa's workshop
- Painted gift and village thumbnails for projects without a cover image

**Santa's Factory** 🏭 – with either variant, the **Farm Command Center** and its **TV mode** get a fir garland on top, Santa's workshop with printers on a conveyor belt along the bottom, green progress, red actions, gold-tinted frames and **"Gifts today"** instead of "Parts today". The TV-mode logo wears a Santa hat too.

All animations respect *reduced motion*, and the snowfall is tuned to keep pages at 60 fps. The theme also follows the new **System** mode, so a dark OS gets the dark Christmas look automatically.

<!-- SCREENSHOT 2: docs/screenshots/v0256-christmas-settings.png
     Settings → Appearance with the Christmas background, accent and the Style dropdown open ("Christmas (simple)" / "Christmas (realistic)").
<p align="center">
  <img src="docs/screenshots/v0256-christmas-settings.png" alt="Christmas options in Settings → Appearance" width="700">
</p>
-->

<!-- SCREENSHOT 3: docs/screenshots/v0256-christmas-simple.png
     Any page (e.g. Printers or Archives) with "Christmas (simple)": snowfall, fairy lights, Santa hat on the logo, village with sleigh at the bottom.
<p align="center">
  <img src="docs/screenshots/v0256-christmas-simple.png" alt="Christmas (simple) style with village and sleigh" width="800">
</p>
-->

<!-- SCREENSHOT 4: docs/screenshots/v0256-santas-factory.png
     Farm Command Center (or TV mode) with the Christmas style: garland on top, workshop panorama at the bottom, "Gifts today".
<p align="center">
  <img src="docs/screenshots/v0256-santas-factory.png" alt="Farm Command Center as Santa's Factory" width="800">
</p>
-->

<!-- SCREENSHOT 5: docs/screenshots/v0256-christmas-login.png
     Login page with "Christmas (realistic)": painted workshop panorama and Santa hat on the logo.
<p align="center">
  <img src="docs/screenshots/v0256-christmas-login.png" alt="Christmas login page" width="600">
</p>
-->

### 📍 Lockable location filter (#70)

Requested by @FueSee. The location dropdown from the Printers page now also appears on **Archives** (grid and print log) and on the **Maintenance** status tab.

- 🔒 A **lock button** keeps the chosen location on all three pages, even after a reload, until you unlock it
- A **"Location: …"** badge with an unlock button shows while the lock is active
- Stored per browser, so every workstation in the workshop can lock its own location
- Unlocked, the filter works per page as before
- On the Printers page, the status summary now counts only the selected location

<!-- SCREENSHOT 6: docs/screenshots/v0256-location-filter.png
     Archives page with the location dropdown, the lock button active and the "Location: …" badge visible.
<p align="center">
  <img src="docs/screenshots/v0256-location-filter.png" alt="Lockable location filter on the Archives page" width="800">
</p>
-->

### 🌍 Seven new languages – 16 in total

Printbuddy now speaks **Русский** (Russian, contributed by @DeNeMiX83 in #71), **Nederlands**, **Українська**, **Svenska**, **Polski**, **한국어** and **Türkçe**, next to English, German, Spanish, French, Italian, Japanese, Portuguese (Brazil) and Chinese (Simplified and Traditional). Russian plural forms are handled correctly, and all 16 locales are checked for completeness.

### 🛷 Bambuddy 1.3.0 upstream sync

Printbuddy is now up to date with upstream **Bambuddy 1.3.0**: five monthly merges plus the 1.3.0 release. Thanks to @rsantamaria01 for the huge sync work (#50, merged via #75). Printbuddy's own features, branding and providers stay; Bambu behaviour, fixes, printer models and security come from upstream.

A selection of what came down the chimney:

**📦 Model Sources**
- MakerWorld, the new **Manyfold** integration and GyroidVault now live together on one **Model Sources** page with a shared Settings tab. Old links (`/makerworld`, `/gyroidvault`, `/import`) redirect.

**🗂️ File Manager & previews**
- New **G-code viewer** based on libvgcode
- **File previews** for PDF, CSV, XLSX, STEP and images
- **Combine to 3MF**: slice several STLs together on one plate
- **Print alternatives** across printer models, also when queueing

**🔪 Slicing**
- Auto-orient and auto-arrange for server-side slicing
- "Slice as designed" mode that honours a 3MF's embedded settings, and keeping the designer's settings when re-slicing for another printer
- An "Other printers" group in the slice dialog

**🖨️ Printers, queue & cameras**
- Cam wall with S/M/L/XL tiles, and printer cameras from any page
- The printer card shows the job the scheduler starts next and the plug that powers the printer
- K-profile value on the AMS slot card, resolved filament colours and AMS mapping on queue cards
- Print log with per-run cost and energy and selectable columns
- One **Print** action in the archives replaces the separate Reprint and Schedule buttons
- Streaming overlays for portrait and landscape

**🧵 Filament**
- **Scheduled drying** and waiting for sustained humidity before ambient auto-drying
- **Custom label sheets** and saved label templates
- Structured **storage locations** for spools

**🔔 Notifications & more**
- **Gotify** as a new notification provider
- Restore selected categories from a Git backup
- Media tokens for library thumbnails, secret masking in API responses
- New `PRINTBUDDY_*` environment variables (the old `BAMBUDDY_*` names keep working as aliases)
- **System** theme mode that follows your OS

<!-- SCREENSHOT 7: docs/screenshots/v0256-model-sources.png
     Model Sources page with the tabs MakerWorld / Manyfold / GyroidVault / Settings, ideally the Manyfold tab with a few models.
<p align="center">
  <img src="docs/screenshots/v0256-model-sources.png" alt="Model Sources page with Manyfold" width="800">
</p>
-->

<!-- SCREENSHOT 8: docs/screenshots/v0256-file-preview.png
     File Manager with a preview open (PDF or XLSX), or the new G-code viewer.
<p align="center">
  <img src="docs/screenshots/v0256-file-preview.png" alt="File previews in the File Manager" width="800">
</p>
-->

### 🧵 Spoolman location and slot sync

Spoolman now knows where your spools are. When a spool is assigned to a printer slot, Printbuddy writes the **printer and slot** to Spoolman; unassigned spools get no location. New setting `spoolman_sync_location`, **on by default**. The slicer fields are now named `printbuddy_slicer_filament` / `printbuddy_slicer_filament_name` (migrated automatically).

---

## 🐛 Fixes (the naughty list)

### Klipper / Moonraker
- **Fileless Klipper archives can be reprinted.** Archives of prints started from Fluidd, Mainsail, the touchscreen or a slicer upload stayed at 0 B whenever the G-code copy at print start failed. Printbuddy now tries the copy again when the print ends, and the **Print** action stays enabled for such archives: it fetches the G-code from the printer first (new `POST /archives/{id}/fetch-printer-file`). This also repairs existing archives, as long as the file is still on the printer. A missing or too large file gives a clear error.
- **Reconnect after an IP change.** Changing the IP/hostname of a Klipper or PrusaLink printer kept the old API URL, so the printer kept connecting to the old address. The URL now moves to the new host (scheme, port and path stay). An API URL that points to another host on purpose (e.g. a reverse proxy) is left alone.
- **Spoolman with multi-tool toolheads.** Spoolman spools can now be assigned to the toolheads of multi-tool Klipper printers.
- **Drying targets** no longer crash with an `AttributeError` on non-Bambu printers.

### Cameras & filament
- **Live camera view no longer crawls.** The camera viewer could open up to 14 parallel MJPEG streams from renders that were thrown away. A stream now opens only from a committed render.
- **External spool stays configured.** Incremental external-spool updates from the printer used to wipe the stored slot ("assigned, not configured yet" until a reload). They are now merged into the stored slot.
- **Slot presets at printer power-on** survive a concurrent insert instead of failing on a unique constraint.

### General
- **Settings page 500 after upgrading** an existing install to the 1.3.0 sync is fixed.
- **Gallery images** no longer return 401 with authentication enabled.
- **Virtual printer MQTT** now reads whole packet payloads.
- The CLI no longer fails on Spoolman commands because of a circular import.
- SQLAlchemy is pinned below 2.1, which breaks the print scheduler.

---

## ⬆️ Updating

As always, make a **backup** first (Settings → Backup), then update with the built-in updater or Docker:

```bash
docker compose pull && docker compose up -d
```

Database changes (new columns, renamed Spoolman fields) are applied automatically on start. The PostgreSQL upgrade path from v0.2.4.6 and v0.2.5.5 has been checked against a fresh install. See [UPDATING.md](UPDATING.md) for details.

---

## 🙏 Thank you

A big Christmas thank you 🎅 to everyone who contributed, tested and reported bugs this year, especially **@rsantamaria01** (Bambuddy 1.3.0 sync), **@DeNeMiX83** (Russian translation) and **@FueSee** (location filter idea and fail reason statistics), and to the upstream Bambuddy project.

Found something that isn't working? Open an [issue](https://github.com/vmhomelab/Printbuddy/issues) or drop by our [Discord](https://discord.gg/N89h92tdRn).

<p align="center">
  🎄 <strong>Happy holidays and smooth first layers!</strong> 🎄<br>
  <em>– The Printbuddy team</em>
</p>
