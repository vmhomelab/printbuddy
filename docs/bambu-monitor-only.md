# Bambu monitor-only mode (#88)

Monitor-only is a per-printer setting for Bambu Lab printers that stay in
**cloud mode without Developer Mode**, usually so Bambu Handy keeps working
(skipping objects from the phone, Handy notifications, cloud prints).

In cloud mode the printer still publishes its status and AMS data over the
local MQTT connection, so monitoring, archiving and spool/usage tracking work.
What fails are writes: the printer refuses every control command and raises
**HMS 0500-0500-0001-0007** ("MQTT command verification failed") in the printer
and in Handy for each one. Monitor-only stops Printbuddy from sending them.

It is off by default. Printers in LAN-only / Developer Mode need nothing here,
and one installation can mix both kinds.

## Turning it on

**Printers → Edit printer → Monitor-only (cloud mode, no Developer Mode)**, or
the same checkbox when adding a Bambu printer. Saving reconnects the printer
with the new setting. Printer cards in this mode show a short note under the
card.

API: `bambu_monitor_only` on `POST /api/v1/printers` and
`PATCH /api/v1/printers/{id}`.

## What changes

MQTT (all writes go through one gate in `BambuMQTTClient._publish`):

- Only these read-only requests are sent: `pushing.pushall`, `pushing.start`
  and `info.get_version`. Every other write is dropped and logged as a
  warning: `monitor-only: blocked MQTT write <section>.<command>`.
- Commands from the UI or API (pause, stop, light, temperatures, AMS, G-code,
  drying, HMS actions, and so on) report "not sent".
- The Developer-Mode probe (an `ams_filament_setting` sent after connect) is
  skipped.
- The request topic is not subscribed. A1 / P1S brokers drop the connection
  for that subscription.
- The virtual-printer bridge's forwarded commands go through the same gate.

FTP:

- Nothing is deleted from the printer: no post-print SD-card cleanup, no
  timelapse delete after archiving, no file delete from the file manager.
  Each refused delete is logged as `monitor-only: blocked FTP delete of ...`.
- Uploads are refused too (file manager upload, firmware upload, queue
  dispatch), because a monitor-only printer is never written to. A queued
  print for such a printer fails right away with a clear message, before
  anything is uploaded.
- Downloads are unchanged, so the 3MF and timelapses still reach the archive.
- The connection check in Add/Edit Printer uses a read-only client as well, so
  testing the access code does not send a K-profile request.

The developer-mode banner is not shown for monitor-only printers, since
Developer Mode is off on purpose.

## Features that stop working

Everything that has to write to the printer, including:

- Starting prints from Printbuddy (queue, library, reprint). The print command
  is refused.
- **K-profile reads** (`extrusion_cali_get`) and K-profile writes. The
  K-profile view reports that reads are disabled in this mode.
- The **post-print plate-restore moves** (`gcode_line` Z moves after a print).
- Printer controls: pause/resume/stop, lights, temperatures, fans, speed,
  AMS load/unload/settings, RFID refresh, drying, calibration, HMS actions.
  The controls on the printer card are disabled for these printers.
- SD-card cleanup after prints, and deleting files on the printer.

Use Bambu Studio, Bambu Handy or the printer's screen for those.
