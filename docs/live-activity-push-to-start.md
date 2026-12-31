# Live Activity push-to-start

Starts the Printbuddy Live Activity on an iPhone while the app is closed (iOS 17.2+).

## Flow

1. The app observes `Activity<LiveActivityAttributes>.pushToStartTokenUpdates` (expo-live-activity:
   `addActivityPushToStartTokenListener`, needs push enabled) and sends the token to the server on every change:

   ```
   POST /api/v1/notifications/app-devices/live-activity/push-to-start
   {
     "push_token": "ExponentPushToken[...]",      // the phone's /app-devices registration
     "push_to_start_token": "<hex>",
     "environment": "production" | "development",
     "bundle_id": "tech.printbuddy.app",
     "relay_url": "https://...",                 // optional, PRINTBUDDY_LIVE_ACTIVITY_RELAY_URL wins
     "labels": {"eta_prefix": "done", "states": {...}},
     "time_zone": "Europe/Berlin", "hour12": false,
     "printer_names": {"3": "X1C"},              // printer id -> title
     "attributes": {"name": "ExpoLiveActivity", "progressViewTint": "#2563EB"}   // widget LiveActivityAttributes
   }
   ```

   `POST .../push-to-start/end` with `{"push_token": ...}` forgets it (user turned the feature off).

2. When a printer changes from not printing to printing/preparing and the phone has no activity registered for
   it, the server POSTs to the relay:

   ```
   {"token": "<push-to-start token>", "environment": ..., "bundle_id": ..., "event": "start",
    "attributes_type": "LiveActivityAttributes", "attributes": {...},
    "content_state": {"title", "subtitle", "timerEndDateInMilliseconds", "progress"},
    "alert": {"title", "body"}, "priority": 10, "timestamp": ..., "stale_date": ...}
   ```

3. The relay forwards it to APNs (`apns-push-type: liveactivity`, topic `<bundle>.push-type.liveactivity`) as
   `aps: {timestamp, event: "start", "content-state", "attributes-type", attributes, alert, "stale-date"}`.
4. iOS creates the activity and wakes the app. The app reads the new activity's push token
   (`addActivityTokenListener`) and registers it with `POST .../live-activity`; updates and `end` work as before.

## Relay change needed (`relay/worker.js` in the mobile app repo)

- accept `event === 'start'` next to `update` / `end`
- for `start`: require `attributes_type` (must equal `LiveActivityAttributes`) and an `attributes` object, and add
  `'attributes-type'`, `attributes` and `alert` to `aps`
- the `ALLOWED_BUNDLES` check stays as is

## Which printer is it? (`{printer_id}` placeholder)

The app registers one attribute set per phone. The server replaces `{printer_id}` in string values with the
printer's id, so the app sends e.g. `"name": "printbuddy:{printer_id}"` and
`"deepLinkUrl": "printbuddy://printers/{printer_id}"`. The activity's `name` comes back in the token event
(`activityName`), which is how the app adopts a remotely started activity for the right printer instead of
starting a second one.

## Notes

- One start per print: only the observed idle→active transition triggers it. After a server restart in the middle
  of a print nothing is started, so a swiped-away activity does not come back.
- If the app is open at print start and starts its own activity, make sure it does not also create a second one
  for a printer that already has one.
- Devices on iOS < 17.2 have no push-to-start token and keep the current behaviour (activity starts in the app).
- Needs testing on a real device with the app force-quit; the simulator does not deliver push-to-start.
