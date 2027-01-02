# Printbuddy v0.2.5.7

Stable release after the 0.2.5.7 beta series. Everything below is new since v0.2.5.6; the full list with details is in `CHANGELOG.md` under **0.2.5.7**.

## ✨ Highlights

- **Printers**: Bambu Lab **H3C** (AMS 3H) and **P3C** (AMS 3P) support (experimental), **Prusa Connect Local** (experimental), **OctoPrint** as printer type, **QIDI Box** support, Bambu **monitor-only** mode (#88), internal/external storage toggle for tunnel-capable Bambu printers (#102).
- **Printbuddy app**: Live Activities start by themselves when a print begins (iOS 17.2+), camera pictures in notifications, notifications open the right server.
- **Queue and projects**: duplicate pending and printing queue items (#116, #119), link queue items to projects and job plans, default project for virtual printers.
- **Fail reason statistics** (#53): report failed prints, editable reasons, import of the existing failure history, "stopped at" progress.
- **Model sources**: combined **Model import** page with MakerWorld and **GyroidVault**.
- **Klipper / Moonraker**: reprint of prints started outside Printbuddy, printer card preview for non-Bambu printers (#115), layer timelapse for Moonraker printers (#89), many reliability fixes.
- **Other**: scheduled backups to Google Drive, open the printer's own web interface from its card, Home Assistant select entities per printer (#106), lockable location filter (#70), OctoEverywhere AI failure detection, "Remember me for 30 days".

## 🐛 Fixes

MQTT relay for non-Bambu printers (#118), notification repeats after short connection drops, queue powering on a printer that still waits for its plate (#120), cloud prints archived without 3MF/usage (#88), H3C/P3C tray handling (#97), slow UI with HTTP printers, and more. See the changelog.

## ⬆️ Updating

Pull the new image and restart. Database changes (new tables and columns) are applied automatically on start. Back up your data volume first, as with every release.
