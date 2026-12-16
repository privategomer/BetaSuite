# Engine protocol

How a front end (the desktop UI, a stub client, a test) drives the engine. The schemas in `v1/` are the contract; `betautils_protocol.py` implements it, and the tests keep the two in step.

## Transport

- The client starts the engine as a child process (`python betaengine.py serve`) and owns it for its whole life. There is no network socket.
- One JSON object per line, UTF-8, `\n` ending (`\r\n` accepted). The engine reads commands on its stdin and writes results and events on its stdout, and nothing else ever reaches its stdout.
- Logs go to the engine's log file and its stderr. **The client must keep reading stderr** (or point it at a file): a pipe nobody drains fills after a few tens of KiB and then blocks the engine's next log write.
- A line longer than `limits.max_line_bytes` (reported by `hello`, 1 MiB in v1, line ending not counted) is discarded and reported with `protocol.line_too_long`. The limit is fixed; a client checks it before sending.
- Closing the engine's stdin ends the session as cleanly as `shutdown` does.

## Messages

Every message has `v` (the protocol version, 1), `kind`, `name` (dotted, lower case) and `data` (an object):

| kind | direction | carries |
|---|---|---|
| `cmd` | client to engine | `id`: a string of 1 to 128 characters, unique per session (a UUID is a good choice) |
| `result` | engine to client | the command's `id` and `name`; `"ok": true` with `data`, or `"ok": false` with `error` |
| `event` | engine to client | no `id` |

Each command gets exactly one result, and a result always carries the `id` of the command it answers.

A line too broken to read an `id` from (bad UTF-8, bad JSON, too long, or an envelope with no usable `id`) gets no result. The engine sends a `protocol.rejected` event instead, with `line` (which line) and `error`. Lines are numbered from 1 in the order the engine read them, counting every line, blank ones included, so a client that counts the lines it writes knows which command failed.

An error is `{"code": "...", "params": {...}}` with exactly the params `v1/errors.schema.json` lists for that code. The engine never sends sentences: the client owns wording and translation, and tracebacks stay in the engine log.

## Compatibility

- Both sides ignore fields they do not know.
- `v` changes only on a breaking change.
- `hello` must come first: the client sends the versions it speaks, the engine answers with the one it chose, its own version, and the commands and events it has. Any other command before a successful `hello` (except `shutdown`) gets `protocol.hello_required`.

## Settings

Four commands read and change the settings. They use the same local config file and the same checks as `tools/setup/local_config.py`, so a value set here is what the command-line tools read on their next run.

| command | does |
|---|---|
| `config.schema` | the settings registry: every setting's path, kind, limits, scope, level, screen, the settings it requires, the cache keys it moves, its message and help keys, and `app_only: true` for a setting that changes only the app itself (its art, icon or tray) and shows at once |
| `config.get` | Current values, defaults and every layer that sets them (`default`, `local` or a `run` override). With `labels: true` the response includes each resolved label value, its source, why other tiers did not apply and any profile override. A label the selected backend cannot supply directly or through promotion has `available: false` and `unavailable: {code: "label.not_in_model", params: {backend}}` |
| `config.set` | checks a change as a run would and writes it to the local config only if it passes; `dry_run` checks without writing; `resets` removes settings in the same change, so a change that needs both is checked whole |
| `config.reset` | removes settings from the local config, so the shipped values apply again |

A path is the setting's name, then the keys inside it, joined by dots: `encode_crf`, `detector_backend.nudenet_v3.nms_iou`. A value set whole, such as a censor style or a list of rules, is set at its own path, never inside.

To change one [label suppression rule](../CONFIG_REFERENCE.md#class-suppression), read the detector's current `class_suppression` mapping first. Send the edited mapping at its whole setting path and retain the other entries and sibling rules. Use an empty list to remove all rules for one target, including inherited rules.

`config.set` and `config.reset` answer `moves`, the cache keys the change moves: `detection` (re-detect), `censor` (re-render) or `encode` (re-encode). The engine works it out by comparing the keys before and after, which is how a client says what a change will cost before making it.

`may_move` lists additional keys that could change for some files, such as when a change selects a different video type or preview slice. Both lists describe the combined change from the current file. Keys appear once and a key in `moves` is omitted from `may_move`.

With `dry_run: true`, send `include_draft: true` to also receive `draft: {settings, labels}`. The two arrays have the same shape as `config.get` with `labels: true`. Rows describe the local config that would result from the whole edit. A reset can reveal an inherited value or remove a row whose path has no default. Label fields show their resolved value, source and inheritance chain under the draft. Send all pending values and resets together in each request to see their combined effect. A reset-only change can use `config.reset` or `config.set` with empty `values` and nonempty `resets`. The draft is returned alongside `moves`, `may_move`, `written: false` and `dry_run: true`. Requests without that opt-in keep the original result shape. A supplied `include_draft` must be Boolean even on a write or a deferred save. Only `dry_run` controls whether a request is a dry run.

Each setting in `config.schema` has a `saving` policy for desktop editors. `automatic` applies to `art_style`, `app_icon`, `tray_icon_shown`, `check_updates_on_launch`, `log_level`, `console_level`, `console_color` and `console_palette`. `reviewed` means the editor asks the user to apply the change. Treat a missing policy as `reviewed`. Saving policy is independent of both regeneration costs and `app_only` and uses the existing config write commands.

Supplying a removed detector floor returns `config.retired_setting` with its `path`, `received` value and `replacement`. Remove the obsolete key and choose `global_min_prob` separately if the floor should change for all detectors.

A change that would fail validation answers `config.invalid`, listing every problem as `config.bad_type`, `config.out_of_range`, `config.bad_choice`, `config.invalid_strength`, `config.suppression_conflict`, or `config.rule` with a stable rule id. Nothing is written then. The rule ids are listed in `v1/errors.schema.json`. A test keeps that list equal to the ids the checks return.

`config.suppression_conflict` identifies a loop of rules that can all match at once. `path` names the editable suppression setting. `cycle` maps the dotted path of each participating rule to its saved or proposed value, including the zero-based index for list entries. `variants` lists affected models and is empty for a detector without variants. Remove one rule from the loop and validate again.

The six threshold conflict rules require numeric `received` and `comparison_value` alongside `rule`, `path` and `comparison_path`. The paths identify the setting with the rejected value and the setting that supplies the effective comparison value after inheritance. The rule id determines the relation and repair guidance. Other `config.rule` errors carry `rule` and `path` only.

Both `config.bad_type` and `config.out_of_range` require `path` and `received`, including inside `config.invalid.params.problems`. The former also requires the registry kind in `expected`. The latter also requires `minimum`, `maximum`, `min_open`, `max_open` and `odd`. A null bound is absent. Zero is a bound. An open endpoint excludes equality. Apply the odd requirement together with any bounds.

For type and range errors, `received` is diagnostic text of 1 to 40 characters. Numbers use the same representation as `config.invalid_strength`, including `nan`, `inf` and `-inf`. The values `<unset>`, `None`, `False`, `0` and `'0'` distinguish a missing setting, null, false, zero and a string. Only short strings resembling scalar literals are quoted. Other strings and containers report their type and length. Oversized numbers report their type.

`config.get` preserves the saved file and represents nonfinite numbers as text throughout values, layers and label chains. An invalid setting row can include `problems` with the same type, range, strength, threshold or suppression conflict errors, including fields of a value edited as a whole. If invalid settings prevent label resolution, the response can omit `labels`. Use the row's `path` with `config.reset` or `config.set` to repair it.

Settings must not change while a job runs. While any job is queued, running or paused, `config.set` and `config.reset` answer `config.busy` and write nothing. `config.get` returns saved settings and requested label views captured together when the queue became busy or settings changed at a job restart. A nonempty `overrides` object returns `config.busy`. `paths` filters only settings rows. The snapshot can omit label views when saved settings cannot be resolved, such as when a job needs an override to repair an invalid value. `config.schema` is always answered.

## Jobs

### Settings changed while jobs run

Settings stay as they were while a job holds the queue, because a run reads them as it goes (`config.busy`). The app offers three ways to keep the change instead of losing it:

| Way | Command |
|---|---|
| after the jobs | `config.set` or `config.reset` with `when: "after_jobs"`. The change is checked now and kept in the state folder (`pending_config.json`), so a restart keeps it, then written when the queue is idle or at the next engine start. `config.pending` lists what waits; `config.pending_discard` drops one (`id`) or all |
| pause, apply, go on | `job.restart_with_changes` with `mode: "resume"`: the running job pauses at its next safe point, the change is written, and it resumes. The file in progress keeps its checkpoints where its keys did not move |
| start again with it | `mode: "requeue"`: the engine waits for a safe point and checks the affected jobs with the proposed settings. If the checks and write succeed, it replaces each affected job with its remaining files in queue order. Job overrides and reusable checkpoints carry forward. Work already cancelled stays cancelled |

`config.applied` reports success. `config.pending_failed` carries the reason a change could not be applied, including validation, a restart timeout or shutdown. For a restart, both events use `id: null`. A requeue refusal before the write keeps the original jobs. A second restart request while one is in progress is refused with `job.restart_pending`.

A client may send a nonempty string `restart_id` to correlate an attempt. The engine echoes it in the acknowledgement and the terminal event. An idle write can emit its event before the acknowledgement. Use a different value for each attempt.

A job is a list of files run one after another through the same pipeline as `betatv.py`, with settings overrides for that job only. The command line runs everything in its input folder as one job, through the same code.

| command | does |
|---|---|
| `job.submit` | queues the chosen files (absolute paths) with optional `overrides` (dotted paths, as in `config.get`); answers the job's id and how many jobs are ahead of it |
| `job.pause` | the running job stops at its next safe point and the queue waits behind it; detection checkpoints and finished render chunks are kept |
| `job.resume` | the paused job runs again: the file it paused in continues from its checkpoints, finished files are not run again |
| `job.cancel` | a queued or paused job is cancelled at once, a running one at its next safe point; the partial outputs of the file it was on are removed, finished outputs and detection caches stay |
| `job.pause_all` | holds dispatch, including future submissions, and asks the active job to pause at its next safe point |
| `job.resume_all` | releases the queue-wide hold, resumes the active job and adds held, restored jobs after the waiting ones in saved order |
| `job.cancel_all` | cancels the unfinished jobs present when the command runs, including held, restored jobs. Removes waiting work immediately and lets active work reach its next safe point. Keeps completed outputs and detection checkpoints |
| `job.list` | the jobs the queue remembers: the active one at position 0, the waiting ones in run order, then the ended ones (position null), with their files, counts and overrides. Includes the current `queue` state |
| `job.move` | moves a waiting job to another position; it cannot go ahead of the active job, and a position past either end is taken as that end |
| `job.estimate` | Time for these `files` and `overrides` from comparable runs, per file and in total. A missing rate gives `null` (`basis: none`). Cache lookup uses the evaluated detection keys and any fixed preview slice. A random preview counts as fresh only when several offsets are possible. `look_seen` checks for a matching render key for each media kind in the request. An idle queue can run a short probe (`probing`, then `job.probed`). Jobs wait for it and its rates fill gaps in the history (`basis: probe`) |

While jobs are queued, running or paused, `job.estimate` uses the same saved snapshot as `config.get`. Only `preview_mode_enabled` and `preview_max_seconds` can override that snapshot for an estimate. The start time and random choice stay at their saved values so the active worker's settings cannot affect another estimate. Request an estimate while idle to try different `preview_start_seconds` or `preview_random_slice` values.

Jobs run one at a time, in queue order: the order submitted unless `job.move` changed it. A paused job holds the queue. While any job is queued, running or paused, the engine holds the library's run lock, so a command-line run is refused, and `job.submit` answers `run.locked` while a command-line run holds it. A file under the input folder writes its output to the same place under the output folder; any other file writes to the output folder itself.

The three queue-wide commands take an empty object and return `{ paused, cancelling }`, the same shape as `job.list`'s `queue` field and the `job.queue_state` event. `paused` means dispatch is held, even while the active job is still reaching its safe point. `cancelling` means an active job is settling after Cancel all. Follow `job.state` for the active job's actual state. Repeating a command is safe, and `job.queue_state` is emitted when either flag changes. Clients can discover the commands in `hello` and read `job.list` on connection for the initial state.

Pause all preserves order and checkpoints. Its hold survives restart and remains in effect through per-job commands and Cancel all. Resume all sent while a pause is in progress lets the same job resume after it pauses and any requested pause-and-apply settings write has settled. Cancel all removes its jobs from the saved queue before signalling active work, so shutdown cannot restore them. The active job may complete if its last file finishes before the stop takes effect. Subsequent submissions follow the existing dispatch hold and wait for active cancellation to settle. A restored job has no in-memory record of its partial render paths, so cancelling it leaves those files alone. A failure to save a queue-wide change reports `engine.internal` and leaves the previous state in effect.

**Kept across restarts.** Every job that has not ended is written to `queue.json` in the state folder each time the queue changes, and so is a job stopped only because the engine shut down. The next engine reads them back held: `paused`, `restored` in `job.list`, after the waiting jobs. A held job runs nothing and holds nothing (no run lock; settings stay writable; a command-line run is not refused) until `job.resume` puts it back in the queue. It then continues from the file it had reached, its detection checkpoints and finished render chunks being on disk already. `job.cancel` drops a held job; it cannot be moved or paused. A saved job whose settings no longer validate is dropped, with a warning in the log.

A job's checks (`config.invalid`, `job.nothing_to_render`) refuse `job.submit` when the queue is idle. A job submitted behind another is checked when it starts, and stops with that code if it fails. An empty normal selection or a selection the job cannot censor returns `job.nothing_to_render`. Reverse mode with passthrough also returns this code when the remaining media cannot supply a trigger detection, a censored box or an activating Show window. For both photos and videos a promotion target can qualify if the detector supports its source and required evidence. This check runs again at dispatch and resume. It cannot predict which detections a file contains.

### Job events

| event | when |
|---|---|
| `job.state` | the job is `queued`, `running` or `paused`, or ends `completed`, `cancelled` or `stopped`; a stopped job carries the `code` (`disk.full`, `model.load_failed`, `config.invalid`, `engine.stopping`, ...) |
| `job.queue_state` | the queue-wide dispatch hold or active cancellation flag changed |
| `job.file` | one file `started`, or ended `processed` (with its `output`), `skipped` (with its `output` when that was already there) or `failed` |
| `job.progress` | a file's stage (`detect` per size, `persons`, `render`): done, total, rate |
| `job.decision` | a choice the engine made about a file, as a code: the structure profile and the rule that chose it, an output already present, a source that is not a video |
| `job.error` | a file that failed (`file.failed`, the job goes on), or the code that stopped the job, just before its `stopped` state |
| `job.probed` | the estimate probe a `job.estimate` started has ended (`ok` when it measured a rate); asking `job.estimate` again gives the measured estimate |

A processed `job.file` can carry an optional `reverse` measurement, for example
`{"job":"j1","file":0,"state":"processed","output":"out.mp4","reverse":{"trigger_intervals":0,"empty_frame":"passthrough"}}`.
The nonnegative count covers merged qualifying spans before fades and the empty-frame policy. A photo counts as zero or one. At zero, the whole-picture effect stays off with `passthrough` and stays on with `obscure`. Individual censors can still apply. A zero count can include detections that do not qualify as triggers. An absent measurement means unknown. Started, skipped, failed and normal-mode files omit it.

Set `reverse.trigger.overrides.<label>` to a boolean to control activation independently of censoring. True enables both qualifying detections and applicable retained boxes. False suppresses both for that label. Reset restores the list and box rules. In `config.get` with `labels: true` and in the dry-run draft, `triggers_detection` and `triggers_retained` describe these sources and `triggers_effect` is their union. The setting row records an explicit choice, including false. Availability and whole-person evidence are separate.

When removing a censor, send the edited `reverse.censor.labels` and the whole override dictionary at `reverse.censor.inactive.<label>` in one change, resetting its active `reverse.censor.overrides.<label>.*` fields. To restore it, set those fields and reset the inactive entry in the same change. Omit empty customizations. The same values and resets work in `preview.look` as overrides and resets.

Without a per-label override, set `reverse.windows.<label>.activates_background` to `true` with a new Show selection. An absent flag or `false` preserves legacy activation. Reset the flag with the other window fields when removing a window. For a window, `config.get` with `labels: true` and the draft label view return the effective boolean as `labels[].activates_background`. The flag uses retained Show boxes independently of `reverse.trigger.labels` and its confidence cutoff.

Order: `job.submit`'s result comes before the job's first event. A file's events come between its `started` and its ending; a job's last event is its final `job.state`. When the last job in the queue sends its final `job.state`, the run lock is already given back and `config.set` is accepted, so a client can start a command-line run or change settings as soon as it reads it. `job.progress` is coalesced to a few per second per job (the latest of each stage), and is the only event that can be dropped. A full disk stops the job and every job queued behind it with `disk.full`. When the engine shuts down (`shutdown`, end of input, a signal), a running job stops at its next safe point with `engine.stopping` and its checkpoints kept, so submitting it again continues where it was.

The client must keep reading stdout while a job runs, as it does stderr: events are written as they happen, so a client that stops reading without closing the pipe stalls the job once the pipe is full. The engine also ends its jobs when the client closes stdin, so a job that keeps running after the window closes needs the client process to stay alive.

## Look previews

`preview.look` returns cached PNGs illustrating a look. Supply either `art: {style, item}` from `assets/art/<style>/style.json` or an image path with `boxes`. Figure and tile boxes are authored examples. The engine uses the selected detector's supported labels, then the same filters and box conversion as a photo. It does not run detection or person segmentation.

- `labels` selects the parts for this example, including a part currently switched off. By default a normal entry uses `items_to_censor`
- `mode: "reverse"` uses the reverse windows and censored labels by default. Each entry's mode takes precedence over the saved mode. `frame: "on"` forces the background effect for demonstration. Automatic previews use filtered trigger detections, retained activating windows and triggering censor boxes
- `seed` repeats random choices. `overrides` and `resets` try settings without writing them

Each result contains `{path, key, cached, width, height, boxes, mode}`. The original boxes remain available for hit testing. The cache key includes the actual frame opacity, pixels, resolved looks, render settings and censor code. A busy queue returns `config.busy`. Unknown art returns `preview.unknown_art {style, item}` and unreadable images return `preview.bad_image`.

`config.schema` also lists the look presets (`presets`: `{id, version, name_key, style}`), each a `censor_style` value with a name.

## Catalog

The library: every video and photo the engine knows (`kind`, by the file name's extension), identified by its content (the 16-character hash in its cache keys and output names), with where it is, what happened to it and what video type it gets. The engine keeps it in `catalog.sqlite` in the data folder, opened on the first catalog command. Files are never moved or copied; the catalog points at them where they are.

| command | does |
|---|---|
| `catalog.list` | a page of items (at most 500), filtered by kind (video, photo), status, availability, video type, output, duplicates, pinned, folder or censors applied (`censored`: labels hidden and kinds of look used, by one present output), sorted by name, added_at, size or status; with `total`, `pending` (files waiting to be hashed) and `reclaimable_bytes` (what removing every extra copy would free) |
| `catalog.get` | one item with every path it was found at, its full outputs and their keys, its available preview files, and its last 50 runs |
| `catalog.folders` | the watched folders |
| `catalog.add_folder` | watch a folder; with `type_from_folder` its subfolder names pick the video type, as a 1.x `uncensored_vids` tree did |
| `catalog.remove_folder` | stop watching a folder; its items keep their history and pins and come back with it |
| `catalog.add_files` | index chosen files, ahead of everything else; a moved file is found again as the same item, so this is also how a client locates a missing one |
| `catalog.rescan` | schedule a pass over every watched folder, optionally with a client-generated `scan_id` |
| `catalog.pin_type` | pin an item's video type, or unpin it (Auto) |
| `catalog.thumbnail` | an item's blurred thumbnail, or with `reveal` its clear frame, made in memory and written nowhere; or its censored output's thumbnail |
| `catalog.forget` | remove an item, its history and its feedback; its files are not touched |
| `catalog.strip` | a video's scrub strip for the player (by `path`): small frames at known times, in a JPEG in the cache folder; answered at once with what is on disk, while the missing pass is built in the background |

**Watching.** A pass lists each watched folder and reads each file's size, modification time and inode, never its bytes. A rename or a move on one disk is followed by inode; anything else is hashed once it has held still for a few seconds, and found again as the same item when its content is known. Hashing waits while a run is on (a job of this engine, or any run holding the library's run lock, such as the command line). Passes run at start, every `catalog_scan_interval_seconds` (0: only when asked), never sooner than ten times the last pass's length, and on `catalog.rescan`. A new catalog watches the library's `source`, `uncensored_vids` and `uncensored_pics` folders and the 1.x input folders a migration recorded, each with its folder rule; a catalog made before photos starts watching `uncensored_pics` once. A file named as a censored output is an output, wherever it sits. In a folder that holds a video, a media server's artwork (`folder.jpg`, `poster.png`, `<video name>.jpg`, `<video name>-fanart.jpg`) is not indexed; a file chosen with `catalog.add_files` always is.

**Photos.** A photo is an item like a video, hashed the same way. Once hashed it is decoded once, never while a run is on, for the hash of its pixels and its size: its output names and detection caches carry that pixel hash, so its outputs are found through it. A photo has no video type (a run ignores it), no encode key (`encode_key` null on its outputs) and no timeline: feedback on it is made with `time` null.

**Status and availability are separate.** `status` says what happened: `new`, `queued` and `processing` while a job holds it, `done` once a run finished (or found its output already there), `failed`. `availability` says whether its file is there: `present`, `missing` (its folder was read and the file was not in it) or `offline` (its folder could not be read: an unmounted share, an unplugged drive). A missing item stays in the library with its status, history and pin; nothing is removed because it went missing. `outputs` and `outputs_missing` count its censored outputs found and lost, so a done item whose output was deleted still says done, with its output missing.

**Quick filters.** Send `filter.previews: true` for items with a currently available preview file. Send `filter.done_today: true` for items with a new full render whose recorded end time falls on the local calendar date of the engine at query time. An overnight render counts on the day it ends, including on short or long daylight saving days. The engine includes a render that ended at local midnight starting today. Cache hits, previews and file discovery do not count as new full renders. A full render still counts if its file later goes missing or a later run fails. Send `filter.status: ["failed"]` for items whose current displayed status is Failed. Queued and Processing take precedence while active. An item that rendered today and then failed can appear in both views. Each new boolean defaults to false, with false leaving that dimension unrestricted. All filters intersect before sorting and pagination, and `total` counts matching item hashes across pages.

**Preview playback.** `catalog.get` and `catalog.pin_type` include `preview_files`, an array of `{path, ended_at}` available independently of the item's source availability and full outputs. The engine checks the recorded final video filename, the item hash, and the file's presence within the current censored video folder. It returns one entry per path from successful preview renders or preview runs that found that exact output already present. Entries are ordered by the latest qualifying end time in Unix seconds, then by path. Discovery uses retained runs, including those beyond the last 50, so clearing run history removes these entries. Open the returned path through the same single-file player command as a full result. A present file can disappear between catalog lookup and playback.

**Video type.** Precedence, highest first: the item's pin, `--profile`, a path pattern, a folder rule, measurement, the default. An item's `type` says which one decides and when: `declared` (a pin or a rule, known before the run), `last_run` (measured on its last run) or `at_run` (the scan will decide). What the catalog chooses (a pin, or the folder rule of a watched folder outside the 1.x tree) is keyed in the censor key, so the next run renders again and never reuses an output made under another type. The command line honors pins and folder rules too.

**History** is kept from each run's own record, for the app's jobs and command-line runs alike: outcome and reason, output and keys, the video type and its rule, a failure's type and stage. It exists only in the catalog, like pins and feedback: `tools/setup/catalog_backup.sh` backs up the catalog file, safely while the app runs, and restores it with the app closed. `tools/setup/catalog_rebuild.sh` builds the catalog again from the disk and carries folders, pins, history and feedback from the old file while it can be read.

**Thumbnails.** Only a source's blurred thumbnail (24 pixels on its long side, blurred) is ever written to disk. `reveal` decodes the frame again into memory and answers it; it is written nowhere. A censored output's thumbnail is stored like any other.

**Scrub strips** are built in two passes. The keyframes pass decodes only keyframes, which is quick even on long-GOP 4K, so the player has pictures within seconds. When keyframes are sparser than one every 2 seconds, an even pass follows: the whole stream is decoded and a frame kept at an even interval (four frames a second at most), at most 1200. The even pass waits while a run is on. Each pass's end is announced by `catalog.strip_ready`. A file the catalog lists as a present censored output gets a clear strip. Any other file's frames are shrunk and blurred as a source thumbnail is before anything is written.

`catalog.changed` says which items changed (`items`, or `all` when another process wrote the catalog or more than 1000 changed at once) and why (`reasons`: scan, job, pin, external). It is merged to a few a second and never dropped. `catalog.strip_ready` says a strip pass for a `path` was written (`ok`) or could not be made.

For `catalog.rescan`, a command without `scan_id` keeps the empty reply and has no completion event. With a `scan_id` (32 lowercase hexadecimal characters), the reply echoes that ID with `accepted`. A full notification queue returns `accepted: false` and the client can retry. For an accepted request, `catalog.rescan_finished` reports the ID and `ok` for the completed pass. Subscribe before sending the command because the event can precede the reply. Requests waiting to start can share a pass. A request received during a running pass waits for a subsequent pass. An unchanged pass can succeed without `catalog.changed`, and an offline folder remains marked offline. Files found by the pass can still be waiting to hash. Notifications are scoped to the current engine process.

### Feedback

Marks made in the player on a result: "missed something" (`missed`) or "censored too much" (`too_much`), at a time, about a label or none ("not sure"). Capture only: kept in the catalog, sent nowhere.

| command | does |
|---|---|
| `feedback.list` | whether the file at `path` is a result, with its item, its kind, keys and preview offset, and the marks already made on it; `result` null for any other file; `labels`, every label a mark can be about |
| `feedback.add` | keep one mark at `time` seconds into the result at `path` (`time` null for a photo, and only for one) |
| `feedback.remove` | remove one mark by `id`, for one made by mistake |

The client names the result by its path and never sends keys. The engine finds the result as a censored output the catalog lists, then as a run that wrote that file (previews are recorded only there), then by its name for an item the library knows. Anything else is `feedback.not_a_result`. A mark is stored with the source's content hash, the time in the source (`at_seconds`: a preview slice's offset, from its name, is added), the label, the verdict and the result's detection, censor and encode keys. `time` is on the result's own timeline, as the player shows it. No path is stored. Feedback is not tied to the item's row: a rebuild carries it, and an item that comes back (a share mounted again, a restored backup on a new machine) has its feedback with it. Forgetting the item removes it.

## Models

| Command | Does |
|---|---|
| `models.list` | every installable model with its state, which ones the settings use, the detector recommended for this machine and why, and whether the GPU is usable and enabled |
| `models.install` | queue a download; returns at once |
| `models.cancel` | stop a download or take it off the queue, keeping what arrived |
| `models.import` | "I already have the file": install a file whose SHA-256 is a catalog model's |
| `models.remove` | delete a model and any partial download |
| `models.use` | change the settings to use an installed model; `gpu: true` also turns on GPU detection |

The catalog of models is data (`assets/models/catalog.json`): each file's pinned SHA-256 and size, the mirrors it is hosted on, its license and the upstream source files mirrored beside it. A file is never used unless its hash matches: a download is checked before it is moved into place, and a file someone swapped in shows as `modified`, not `installed`.

**Downloads** run one at a time, in the order asked, and use the network only then. Each goes to a partial file that a later install resumes with a range request: after `models.cancel`, a lost connection, an engine shutdown or a killed engine. Mirrors are tried in turn. A wrong file is deleted (`model.hash_mismatch`), and a web page served instead of the file is not kept (`model.download_failed`, reason `not_a_model`). There must be room for the file plus a margin first (`disk.full`).

**Using a model** writes its backend and variant to the local config, like `config.set`, and clears a `model_path` set by hand so the model chosen is the one that runs. It is refused while a job holds the queue (`config.busy`), as is `models.remove`. The recommended detector is 640m on a machine whose GPU onnxruntime can use (the CUDA provider and a GPU nvidia-smi sees) and 320n otherwise; the app sends `gpu: true` with it on such a machine, so the recommendation never runs on the CPU. A model's file hash is part of the detection key (and of the person-mask identity), so switching files is never mistaken for a cache hit.

| Event | Says |
|---|---|
| `models.state` | `queued`, `downloading`, `installed`, `stopped`, `failed` (with an error `code` and `params`), `removed` |
| `models.progress` | bytes on disk so far, of total; a few a second, the last one complete |

## Resources

| Command | Does |
|---|---|
| `hw.detect` | this machine: OS, CPU, memory, the NVIDIA GPU and whether onnxruntime can use it, whether it has a battery, free space on the disk of each kind of folder; and `safe_settings`, the settings these facts settle without measuring |
| `resources.watch` | `on: true` starts `resource.sample` events and answers the latest sample; `on: false` stops them |

| Event | Says |
|---|---|
| `resource.sample` | about once a second while watched: memory pressure and free memory, on battery and how full, CPU busy split into this engine (with its ffmpeg children) and everything else, input idle time (Windows), GPU use and memory, the engine's memory, free space for cache and outputs. May be dropped; the next one replaces it |

| Command | Does |
|---|---|
| `governor.get` | the governor's decision now and its recent changes |
| `governor.override` | "run at full speed anyway": `scope` `run` (this run) or `session` (until the engine stops); `memory_guard: false` also releases the memory guard |
| `governor.override_clear` | end the override |
| `governor.enable` | the on/off switch (`governor.enabled`), live; `saved` says whether the setting was written `now` or will be `after_jobs` |

| Event | Says |
|---|---|
| `governor.change` | the decision changed: the render worker cap (null: as planned), priority, detection pace, the reasons as codes with params, whether the memory guard holds, the override in force, and `active` (a run is attached). Outside a run, while `resources.watch` is on, the governor still follows the machine, so the decision says what a run would meet now. `memory_start_cap` (optional) is set while a render runs on fewer workers than the processor allows because memory was short when it started: `workers`, `wanted` and `available_mb`; this cap is the render's own and no override lifts it. An event is also sent when such a render starts or ends. Never dropped |

Reason codes: `governor.full`, `governor.off`, `governor.override`, `governor.memory`, `governor.memory_severe`, `governor.busy`, `governor.user_active`, `governor.battery`, `governor.battery_low`. The policy and its settings are in CONFIG_REFERENCE.md, "The resource governor". A decision changes when and how fast work happens, never what is computed: the render's chunks and encoder threads stay as planned, and a chunk already running finishes as it started. The command line runs under the same governor and logs each change.

The sampler runs only while the UI watches or a job runs, and costs well under a millisecond a second on Linux (it reads only this engine's own processes, through the kernel's children lists). The GPU is read by one long-lived nvidia-smi printing a line a second, never by starting a process each time. On battery follows the mains supply where there is one: a laptop held at a charge limit reports its battery as discharging while plugged in.

Detection reads `/proc` and `/sys` on Linux and the Win32 API on Windows, and runs nvidia-smi once; no model is loaded. Disks are numbered by file system (`volume`), so kinds of folder on one disk share a number, and no path is sent. A safe setting is only one that cannot change what is detected: today `gpu_enabled`, which moves the same model between providers (`hw.gpu_usable`, `hw.gpu_not_usable`). The batch size is left to Optimize, which checks the detections.

## Performance evidence

| Command | Does |
|---|---|
| `perf.evidence` | what past runs on this machine measured at the settings in use (speed per resolution band), how often memory capped the render, and nudges, each with a one-click action |
| `perf.rebuild` | empty the performance index and import the stats log again |

**The index.** The stats log is the record of every processed file. The performance index (`perf.sqlite`, beside the stats log) is an index of it:
- The first time the index is opened, it imports the whole log once, so past runs count from the first day.
- After that, every run adds its own row as it finishes. Nothing is read back from the logs.

**Which runs count.** A run counts for this machine when its hardware fingerprint matches. Older rows have no fingerprint; they count when their execution providers match what a run would use now, so CUDA and CPU runs are never pooled.

**What the speeds leave out.** Speeds come from full runs at the same model and batch size. Left out are previews, runs the governor slowed for more than a twentieth of their time, and, for detection speed, runs that read cached detections.

**Nudges:**
- `perf.gpu_off`: a usable GPU is off.
- `perf.memory_capped`: the memory cap set the render workers in at least 30% of recent renders.
- `perf.not_optimized` and `perf.settings_changed`: no optimization yet, or the settings changed since the last one.
- `perf.slower_than_usual`: the last three runs were well below this machine's usual speed.

A run measures only the settings it used; Optimize measures the others.

### Optimize for this PC

| Command | Does |
|---|---|
| `perf.optimize` | measure the settings that set this machine's speed and propose values, changing nothing; answers the plan |
| `perf.optimize_cancel` | stop it; nothing is proposed or applied |
| `perf.optimize_apply` | write the last finished proposal to the local config, as `config.set` does |

| Event | Says |
|---|---|
| `perf.optimize_progress` | `running` (each stage as it ends), then `finished` with the proposal, `failed` (`optimize.failed`, the exit code) or `cancelled`. Never dropped |

**How it runs.** Optimize runs `tools/bench/tune_machine.py` in a child process and follows the `results.json` it writes after each stage. It never reads the log. The measurements go to the benchmarks folder (`optimize-<time>`).

**Shortened by evidence.** The evidence from past runs decides how much to measure:
- Where past runs at the settings in use are steady, detect, prefetch and render try only values next to the ones in use.
- When memory has been capping the render, the render's full spread is measured.
- The encode stage is skipped when an earlier optimization on this machine measured the same encoder.
- The scan stage never runs: it tunes the bench tool only.

`full: true` measures every stage a run uses, and `stages` limits it to some stages (a nudge's action). Each proposal still needs tune_machine's own checks: a gain above the measurement noise, and identical detections for a batch size.

**When it may run.** It is refused while a job holds the queue (`perf.busy`), while another one runs (`perf.optimize_running`), and when the machine is busy (`perf.machine_busy`, the same check as `tune_machine.sh`) unless `force: true`. While it measures, `job.submit` answers `perf.optimize_running`.

## Stickers

- `stickers.list` takes an optional `label` and returns sticker records and the label vocabulary. Each record includes `eligible`, determined by the same stored-copy hash check that the renderer uses. Missing or changed copies remain listed with their tags and `eligible: false`
- `stickers.import` takes an absolute image `path`, optional `labels` and optional `move`. By default it copies a PNG or WebP. The result identifies the stored asset by its full hash and reports whether it was new
- `stickers.tag` and `stickers.untag` take the full `hash` and one `label`. `stickers.remove` takes the hash and removes the library copy
- `stickers.migrate` previews legacy folder copies, duplicates, failures and eligible local style changes by default. Send `dry_run: false` to copy images and convert eligible styles. The response reports the settings backup path if one was written

Sticker mutations and migration take the library run lock so active renders keep their input assets through completion.

## Storage

| Command | Does |
|---|---|
| `storage.usage` | what the app's files use, by category, with what removing each costs; free space per kind of folder; where the cache folder comes from |
| `storage.clean` | remove named categories |
| `storage.history` | "Clear history": for a time range, what clearing each kind would remove (bytes, files, catalog rows), which kinds the dialog ticks by default, and whether "Delete permanently" starts ticked |
| `storage.clear_history` | clear the named kinds for a time range |

Each category has a policy:
- `safe`: made again when needed, quickly. Look previews, thumbnails, transcodes, partial or set-aside model files, the setup's own download cache, and a previous cache folder.
- `costly`: slow to get back. Detections and shot cuts are made again when needed, but slowly. Benchmark results (Optimize's and the bench tools' measurements) are never made again; only running Optimize measures again.
- `resume`: unfinished renders, whose parts are rendered again.
- `shared` and `kept`: listed only. Outputs, models, the catalog, logs, stats, run keys, and a download cache in uv's shared default place, which other tools may use.

`storage.clean` refuses `shared` and `kept` categories (`storage.not_cleanable`). It needs `confirm: true` for `costly` and `resume` ones (`storage.needs_confirm`), and while a job holds the queue it refuses anything the pipeline writes (`storage.busy`). It removes nothing unless every named category may be removed. No paths are sent.

`storage.history` and `storage.clear_history` take `range`: `hour`, `day`, `week` or `all` (the default). The kinds are `run_history`, `previews`, `transcodes`, `logs` (ticked by default), and `detections`, `run_keys`, `stats`, `library` (each needs `confirm: true`), and `feedback` (unticked, no confirm). `run_keys` and `library` have no time and always clear everything (`ranged: false`). While a job holds the queue every kind is refused (`storage.busy`). Files go to the system trash unless `permanent: true` (default: the `storage_delete_permanently` setting); catalog rows are deleted for good either way and the catalog file is vacuumed. A log the app is writing is cut back in place and only the cleared lines are discarded. Clearing `run_history` or `library` also forgets the ended jobs `job.list` showed. Catalog backups the user saved are kept; the app's own copies beside the catalog are cleared with the rows they hold.

The cache folder comes from `BETASUITE_CACHE_DIR`, else the `cache_dir` setting, else the operating system's cache folder (`cache_source`: `variable`, `setting`, `default`). The folder is found when the engine starts. When it has moved, the old folder is listed as `previous_cache` until it is deleted. Setup keeps its downloads in `setup-downloads` inside the cache folder.

## Files

- `v1/envelope.schema.json`: the four message shapes
- `v1/errors.schema.json`: every error code and its params
- `v1/commands/<name>.schema.json`: per command, `$defs/data` (what the client sends) and `$defs/result` (the `data` of a successful result)
- `v1/events/<name>.schema.json`: per event, `$defs/data`

The schemas use JSON Schema draft 2020-12. Their `$id`s sit under `https://betasuite.invalid/`, a placeholder host that is never fetched.
