# 0098. Plugin routines can ask for an earlier next run

- Status: Proposed
- Date: 2026-12-19
- Extends: [0035](0035-plugin-file-fields-and-routines.md), [0097](0097-plugin-pages-store-actions-and-ai-completions.md)

## Context

A routine runs every `every_minutes`, checked by the plugin schedule task. That is enough for a fixed rhythm such as "every hour", but not for work the plugin itself schedules more freely: a cron expression the person edits on the plugin's page, a nightly processing window that crosses midnight, or a loop that starts a new analysis batch as soon as the previous one finishes and keeps going while the window is open.

Securo core should not learn cron syntax, windows or what counts as useful work for a plugin. It already invokes the plugin's `routine(params, context)` with the routine's key and state, holds one connection lock per call and backs off on failure. What it lacks is a way for a plugin to tell it "I am not done with this window yet; wake me sooner than `every_minutes`" or "my next occurrence is at this exact minute". Editing the schedule from the plugin page's store cannot reach a core routine row either, and the 5-minute beat is too coarse for minute-accurate triggers.

## Decision

1. **A routine result may carry `next_run_at`.** The plugin runner contract for a routine becomes `{"state"?, "secrets"?, "next_run_at"?}`, where `next_run_at` is an optional timezone-aware ISO-8601 timestamp. Securo stores it on `plugin_connection_routines.next_run_at` (migration 173) and exposes it read-only on the connection API.
2. **`every_minutes` is the maximum gap, not only a fixed period.** A scheduled call is due when `now - last_run_at >= every_minutes` or, after a successful run with a hint, when `now >= next_run_at`. A hint can therefore pull the next call earlier but can never postpone it past `every_minutes`; edits made on the plugin page therefore take effect within one heartbeat even without waking the routine directly.
3. **Failures clear the hint.** After a routine failure (`failures > 0`) the existing backoff from `every_minutes` governs and `next_run_at` is ignored and cleared, so a plugin cannot shorten Securo's failure backoff. Invalid or naive hints are logged and treated as absent; past hints clamp to now and hints further than 366 days clamp to 366 days.
4. **Routine calls receive `scheduled` and `now`.** `params["scheduled"]` is false for a forced run (the connection's first run after new values and "Run now"), true for the timer. `params["now"]` is Securo's UTC time at the call, so cron/window arithmetic does not depend on the runner's clock. The plugin keeps the schedule definition, its own progress records and the last cycle summary in its workspace store; Securo stays plugin-agnostic.
5. **The plugin schedule beat runs every 60 seconds** instead of every 5 minutes. That makes a requested minute accurate and lets a long window loop continue on the next beat after a call's own time budget ends. The routine timeout remains capped at 600 seconds; the plugin stays well inside it and saves progress after every batch, asking for an immediate follow-up when its budget ends with work left. The existing sequential-beat trade-off of ADR 0035 remains: one long routine call delays other routines in that tick until it returns. If that becomes a problem, dispatching due routines as separate tasks is the follow-up, not part of this contract.
6. **Backward compatibility.** An older core ignores `next_run_at` and still calls a routine every `every_minutes`; the plugin still enforces its own rules, only with coarser timing. A plugin that returns no hint behaves exactly as before.

## Consequences

- Plugin authors can implement cron expressions, processing windows, retries and back-to-back batches entirely in their own code and UI, without core changes for each product idea.
- A plan with a rotation of connections incurs one cheap heartbeat call per connection every 15 minutes even when the plugin is idle or disabled; a plugin should keep an idle call free of AI calls and heavy work.
- `next_run_at` is advisory: a routine can run later than its hint when the worker is busy or a previous call still holds the connection lock, and the plugin must treat every call as a chance to continue or recompute its state.
- Routine results no longer imply a fixed period; the connection UI shows the next requested run next to the schedule and last run.
