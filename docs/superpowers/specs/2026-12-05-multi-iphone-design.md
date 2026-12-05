# Multiple iPhones in one BlueFerry daemon

Date: 2026-12-05
Status: approved design, not implemented
Repository: McoreD/blueferry, branch `feat/multi-iphone` (upstream erikwb/blueferry)

## Summary

BlueFerry supervises exactly one iPhone: the MAC in `local.env` is read into
module constants, and every supervisor, session and store is built from it.
Pairing a different phone calls `forget_device()` on the saved one, so a second
phone cannot be added without losing the first.

This design adds a device registry, a per-phone runtime and per-phone storage,
so one daemon supervises a default phone with every feature and any number of
secondary phones with messages and contacts only. It also fixes a restart loop
that hits every install that was never configured.

## Goals

1. An install with no phone configured keeps one idle daemon instead of
   restarting every few seconds.
2. Pairing a second iPhone leaves the first one paired and working.
3. The default phone is the one the clients show by default and the one a new
   conversation is sent from.
4. A secondary phone mirrors messages (receive, reply, read state) and
   contacts.
5. The terminal client and the Quickshell client get a phone filter and phone
   management. GTK and Qt keep working against the default phone.

## Non-goals

- Notifications (ANCS), calls, call history, media control, cover art, audio
  routing, tethering, the proximity lock and the battery warning on secondary
  phones.
- Group replies on secondary phones.
- Changes to the GTK and Qt clients.
- An upstream pull request. The work stays on a fork branch.

## Decisions

| Decision | Choice |
| --- | --- |
| Process model | One daemon, one bus name, one registry |
| Secondary phone | Messages and contacts only |
| Default phone | Shown by default and used for sending |
| Clients changed | Shared client layer, terminal client, Quickshell client |
| Clients unchanged | GTK, Qt |
| Storage | One directory per phone, keyed by profile id |
| Older D-Bus clients | Answer for the default phone only |

## Part 1: restart loop

### Cause

`_check_target_config()` in `daemon.py` compares `config.current_target()` with
the module constants `config.IPHONE_MAC` and `config.ADAPTER`. On an install
that was never configured, `current_target()` returns an empty MAC while
`IPHONE_MAC` is the placeholder `AA:BB:CC:DD:EE:FF`. They never match, so the
daemon logs "saved iPhone target was cleared; stopping daemon" and quits about
two seconds after every start.

The daemon exits with status 0, so the unit's `Restart=on-failure` does not
restart it. The Quickshell bridge opens a new session-bus connection every five
seconds and calls `org.freedesktop.DBus.StartServiceByName` for
`io.weirdware.BlueFerry`. D-Bus activation starts `blueferry.service` through
`dbus-broker-launch`, and the cycle repeats. On the development machine this
was 6,470 daemon starts in one day.

### Fix

- `config` gains one helper that treats the placeholder and an empty value as
  the same "not configured" state.
- `_check_target_config()` keeps the daemon running while both sides are
  unconfigured. With the registry, an unconfigured install has no phones: the
  daemon claims the bus name, builds no phone links and starts no Bluetooth
  supervision.
- The exits for a cleared target, a changed target and a removed bond are
  unchanged.
- When a phone is paired the registry changes, and the daemon takes the
  existing "target changed" restart path.

### Test

One lifecycle test covers the three cases: unconfigured stays up, a cleared
target stops the daemon, a changed target restarts it.

## Part 2: device registry

`local.env` stays the only configuration file.

| Key | Meaning |
| --- | --- |
| `BLUEFERRY_MAC` | MAC of the default phone (unchanged) |
| `BLUEFERRY_PROFILE_ID` | Profile id of the default phone (unchanged) |
| `BLUEFERRY_ADAPTER` | Adapter of the default phone (unchanged) |
| `BLUEFERRY_EXTRA_DEVICES` | JSON array of the other phones |

Each entry of `BLUEFERRY_EXTRA_DEVICES` is an object with `mac`, `profile_id`
and `adapter`. The default phone is always first.

Rules:

- An explicit `BLUEFERRY_MAC` in the process environment forces a single-phone
  run, as today.
- An entry with an invalid MAC, adapter or profile id is ignored and logged.
- A MAC may appear once; a duplicate is ignored.
- The registry is read once at startup. `_check_target_config()` re-reads it on
  its timer and restarts the daemon (exit 75) when the set of phones, the
  default phone or any adapter changed. It also reads each phone's bond
  status: the default phone keeps today's behaviour, and a secondary that lost
  its bond has its link stopped.

## Part 3: pairing and phone management

- `pairing-complete <mac> --add` pairs and verifies a second phone. In add mode
  `complete_pairing()` must not call `prepare_target_replacement()` or
  `forget_device()` for the saved phone. The new phone's bond is created or
  reused, its iOS toggles are verified as today, and its entry is appended to
  `BLUEFERRY_EXTRA_DEVICES` with a fresh profile id. The service is stopped and
  restarted as today.
- `SetupClient.complete_isolated(..., add=True)` passes the flag to the
  isolated helper.
- Add mode on an install with no phone behaves like a first pairing: the phone
  becomes the default.
- A phone that is already bonded is adopted without removing its bond. This
  has to be checked against `pair_setup.complete_pairing()`.
- `blueferry devices` is a new command with `list`, `add <mac>`,
  `remove <mac>` and `default <mac>`. `add` adopts a phone that is already
  bonded; pairing a new phone goes through `pairing-complete --add`.
- The D-Bus methods in Part 6 and the command share one registry writer.
- A phone keeps its profile id and its store when it is promoted or demoted;
  only the keys in `local.env` move.
- `remove`: stop the service, remove the bond with `forget_device()`, drop the
  registry entry, delete the phone's state directory and settings document,
  restart the service. If the removed phone was the default and another phone
  remains, the first remaining phone becomes the default.
- `default <mac>`: swap the entries in `local.env`; the daemon restarts.

## Part 4: per-phone runtime

A new module builds one link per registry entry. A link owns everything that
belongs to one phone:

- `SessionManager` bound to that MAC. `_create_session()` in
  `obex/sessions.py` reads `config.IPHONE_MAC` today and takes the MAC as an
  argument.
- `BearerSupervisor` for that device path, with LE disabled for secondaries.
- `Connectivity` and `ProfileSupervisor`.
- The MAP MNS subscription in `obex/map_events.py`.
- `MessageBackfill`.
- `ContactSync` and that phone's contact cache.
- `EventDispatcher` with its own `SqliteSink(path=...)`.
- `BackendOperations` for that phone.

Shared by every link: the OBEX worker, `AdapterClassSupervisor`,
`SolicitationSupervisor`, `BluezHealth`, `StorageSecurity`, the D-Bus service
and the desktop notification service.

Default phone only: the ANCS client, AMS, `CallController`, call history,
`PhoneCoverArt`, `PhoneAudioRoute`, `PhoneBattery`, `TetherController`,
`ProximityLock`, `BluetoothRecovery` and `ProfileResetController`.

The daemon keeps its current attribute names for the default phone, so the
single-phone code paths stay as they are. Secondary links live in a list.

## Part 5: storage

```text
~/.local/state/blueferry/phones/<profile_id>/events.sqlite
~/.local/state/blueferry/phones/<profile_id>/contacts.sqlite
~/.local/state/blueferry/phones/<profile_id>/calls.sqlite      default only
~/.config/blueferry/settings.json                              global settings
~/.config/blueferry/settings.<profile_id>.json                 secondary phone
```

`settings.json` keeps every global setting and the default phone's
thread-keyed preferences. A secondary's starred threads, confirmed groups and
saved group routes live in its own document.

Changes:

- The functions in `history.py` already take `path`; every caller passes the
  phone's path.
- `ContactRepository` takes a path. It is hard-wired to `config.CONTACTS_DB`
  today.
- `EventDispatcher.setup()` passes the phone's path to `SqliteSink`.
- `StarredThreadsStore`, `ConfirmedGroupsStore` and `GroupRoutesStore` take the
  phone's settings path.
- `config` gains the per-phone directory and settings paths, created 0700 with
  0600 files.
- The storage key and policy are shared. `ClearHistory` and `ResetStorage`
  apply to every phone.

Migration: on the first start with at least one phone, `events.sqlite`,
`contacts.sqlite` and `calls.sqlite` move from `~/.local/state/blueferry/` into
the default phone's directory. No row is converted. If the target file already
exists, the legacy file is left in place and logged.

## Part 6: API

A router sits between `dbus_service.MessagesService` and the per-phone
`BackendOperations`.

| Call | Behaviour |
| --- | --- |
| `Send` | Default phone |
| `SendToThread`, `SendToThreadChecked`, `MarkThreadRead`, `SetThreadStarred`, `DeleteThreads`, `SetGroupParticipants` | Routed by the thread key's device prefix |
| `ListThreads`, `ListEvents`, `ListRecent`, `Search`, `FindContacts`, `ListContacts`, `ListContactCards`, `GetContact`, `GetContactCardPhotos`, `GetContactPhoto` | Default phone only, so GTK and Qt keep their current meaning |
| `SyncContacts` | Every phone |
| Notifications, calls, call history, media, audio, tether, proximity, storage, features | Default phone |

Keys:

- The default phone's thread keys and contact ids are unchanged.
- Another phone's key is `dev:<profile_id>/<key>`. Aliases and contact ids
  carry the same prefix.
- Inbound keys are parsed, the prefix is stripped, and the call goes to that
  phone. An unknown profile id raises `NotFound`.
- Thread and event JSON gain `device` (profile id) and `device_name` (the
  phone's BlueZ name).

New methods on `Messages1`:

- `ListDevices()` returns JSON: one object per phone with `id`, `name`,
  `default`, `role`, `bonded`, `connected`, `map`, `pbap`, `contacts` and
  `events`.
- `SetDefaultDevice(id)`, `RemoveDevice(id)` and `ReconnectDevice(id)`.
- `ListThreadsForDevice(device, limit)`,
  `ListEventsForDevice(device, kinds, limit)`,
  `SearchForDevice(device, query, limit)`,
  `FindContactsForDevice(device, query)`,
  `ListContactsForDevice(device, offset, limit)` and
  `ListContactCardsForDevice(device, offset, limit, query)`. `device` is an
  empty string for all phones or a profile id.

`GetStatus` gains `devices` and `default_device`. `MESSAGES_API_VERSION` stays
2, because every change is additive.

Merging for "all phones":

- Threads and events: newest first across phones, then cut to `limit`.
- Search: run on each phone, merge each section, cut each section to `limit`,
  sum the counts.
- Contacts: one page per phone, default phone first.

## Part 7: clients

Shared client layer (`client.py`, `client_wire.py`, `models.py`):

- `Thread` gains `device` and `device_name`. `BackendStatus` gains `devices`
  and `default_device`.
- New calls: `devices()`, `set_default_device(id)`, `remove_device(id)` and
  `reconnect_device(id)`.
- `threads`, `events`, `search` and the contact calls take an optional
  `device`.
- A daemon without `ListDevices` reads as one default phone.

Terminal client:

- A phone filter above the conversation list: the default phone, each other
  phone, and all phones.
- Conversations from another phone show the phone name.
- A Phones section in Settings with the list, Add another iPhone, Make default
  and Remove.

Quickshell client:

- The same filter and phone name in the conversation list.
- A Phones section in `PhoneSettingsPage.qml`.
- `SetupController.qml`, `SetupJob.qml` and `SetupTransport.qml` run
  `pairing-complete --add` for Add another iPhone.
- `quickshell_bridge.py` gains `devices`, `set_default_device`,
  `remove_device`, `reconnect_device`, and a `device` argument on `threads`,
  `contacts`, `contact_cards` and `search`.

## Part 8: error handling

- A secondary whose bond is missing or removed is reported as not bonded and
  its link is stopped; the daemon keeps running. The default phone keeps
  today's behaviour.
- A failing secondary link never blocks the default phone. Each link's
  supervisors are independent, and a callback exception is logged and
  contained.
- Invalid registry entries are ignored and logged. The daemon never starts a
  phone whose entry is invalid.
- `SetDefaultDevice` and `RemoveDevice` write `local.env` under the existing
  lock, answer the D-Bus call, and then request the daemon's own restart.

## Part 9: testing

The suite stays hermetic as `TESTING.md` requires: no live BlueZ, no OBEX, no
contact with the installed daemon.

New or extended tests:

- Registry parsing, validation and the legacy single-phone layout.
- `_check_target_config()`: unconfigured, cleared, changed, and a changed
  registry.
- Per-phone storage isolation: the same contact on two phones stays two
  records, and each phone's history is separate.
- Key qualification and routing: a reply and a read receipt go to the phone
  that owns the thread; `Send` goes to the default phone; an unknown prefix is
  `NotFound`.
- Merged lists: order, limits and paging across phones.
- Older-client behaviour: `ListThreads` and its siblings answer for the default
  phone only.
- `pairing-complete --add` leaves the saved phone bonded and configured.
- Removal, default promotion and the storage migration.

The existing suite must stay green.

## Part 10: limits and risks

- The daemon is one file of about 2,400 lines built around one phone. Moving
  its wiring into per-phone links is the bulk of the work and the main risk.
  The default phone keeps its attribute names, and the change lands in stages
  behind tests.
- A secondary has no ANCS, so its group chats appear as one-to-one threads and
  group replies stay off there.
- The ANCS solicitation advert that makes iOS show the MAP and PBAP toggles
  belongs to the default phone. A secondary may not get its toggles while the
  default phone is absent. This has to be checked on hardware.
- The OBEX worker is shared, so a slow phonebook pull on one phone delays the
  other.
- `ContactRepository` and `EventDispatcher.setup()` need a path parameter.

## Part 11: delivery stages

1. Restart-loop fix and its test.
2. Registry, `blueferry devices` and `pairing-complete --add`.
3. Per-phone storage paths and the migration.
4. Per-phone links, the router and the new D-Bus methods.
5. Shared client, terminal client and Quickshell client.
6. Build the Arch packages, replace the installed backend in place, pair the
   second iPhone, make it the default and check both phones.

## Part 12: to verify on hardware

- iOS shows the MAP and PBAP toggles for a secondary while the default phone
  owns the advert.
- Both phones stay connected at the same time.
- A reply in a secondary's thread leaves from that phone.
- With no phone configured the daemon stays idle, and the first pairing from
  the Quickshell setup flow works.
