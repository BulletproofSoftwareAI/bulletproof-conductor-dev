# Audit Sink — Operator Configuration

Conductor emits audit events to an external SIEM (Wazuh, Splunk, syslog, file, HTTP webhook, or a local substrate audit chain) when `audit_sink.enabled = true` in `conductor-state.json` AND an operator-owned config file names the destination. This document explains how to configure it.

> **Where the destination lives.** `transport`, `syslog_target`, `syslog_facility`, `syslog_app_name` and `auth` are read ONLY from the `audit_sink` object of the file named by `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` (default `~/.config/conductor-kernel/audit-substrate.json`). That file must be outside every project and `/tmp`, owned by you or root, and not group/world-writable (file `0600`, directory `0700`). The same keys in `conductor-state.json` are ignored: the state file is written by agents, and an agent must not be able to choose where the audit trail goes or which file it appends to. The transport snippets below show the keys; put them in the operator file.
>
> **Upgrading.** If your `conductor-state.json` already carries `transport`/`syslog_target`, the sink stops sending and you get one notice (`AUDIT SINK IGNORED: ...` from the hook, and in `audit_sink.last_error`) naming the file to move them to. Move the keys, keep `enabled` and `events_to_emit` in the state file, and events resume on the next state write. State changes made while the sink was ignored are not sent afterwards.

## Quick start

1. Pick a transport (see §Transports below)
2. Put the destination in the operator-owned file (`mkdir -p -m 700 ~/.config/conductor-kernel`, then create `audit-substrate.json` with mode `600`):

```json
{
  "audit_sink": {
    "enabled": true,
    "transport": "file",
    "syslog_target": "/var/log/conductor/audit.jsonl"
  }
}
```

   Then switch the sink on in your project's `conductor-state.json` and choose the events (event types listed in the operator file are always sent as well):

```json
{
  "audit_sink": {
    "enabled": true,
    "events_to_emit": [
      "phase_transition",
      "gate_pass",
      "gate_block",
      "kill_switch",
      "escalation",
      "gemini_validation_fail",
      "prohibited_behavior",
      "cost_threshold",
      "workflow_complete",
      "nhi_spawn",
      "nhi_terminate"
    ],
    "emit_count": 0
  }
}
```

**This is the recommended setup, not the default.** When `transport` is omitted the emitter (and the schema default) use `syslog-udp`, so set `"transport": "file"` explicitly as above. Pairing the `file` transport with a Wazuh agent that tails the JSONL moves delivery to the agent's own encrypted, authenticated and queued channel and integrates with Wazuh's existing dashboards. See "Wazuh agent setup (recommended pattern)" below.

3. Save the file with the Write or Edit tool (the hook does not see a state file written through Bash). The PostToolUse hook fires immediately; new events emit on the next state change.
4. Verify in your SIEM. Verify `audit_sink.emit_count` increments. If `audit_sink.last_error` appears, fix the transport config.

## How it works

- Hook: `hooks/scripts/post-state-write.sh` calls `hooks/scripts/lib/audit_emitter.py` on every conductor-state.json write
- Emitter compares current state to a cached prior snapshot (`.conductor-cache/prior_state.json` per project, `chmod 600`)
- New events are detected, filtered by `events_to_emit[]`, formatted as JSON, and sent via the configured transport
- Every computed record is queued in an outbox (`.conductor-cache/audit-outbox.json`, `chmod 600`) together with the snapshot it was derived from, so the snapshot never advances past events that are not saved. When the cache cannot be written (read-only, a non-file in the way, an unreadable outbox left in place), the queue and its snapshot go to `.conductor-audit-outbox.json` beside the state file instead. That file is on the same filesystem, so it does not help on a full disk. The hook's dirty-tree check ignores exactly the fallback outbox, its lock (`.conductor-audit-outbox.lock`), its spill files (`.conductor-audit-outbox.spill-<32 hex>.json`), their `<name>.<8 chars>.tmp` temp files and `<name>.corrupt-<time>-<pid>` copies, each compared whole as a file. The outbox is sent oldest first and stops at the first failed send; a record leaves it only once sent. So a failed send is retried on later state writes, in order and before newer events, even when the state has moved on in between (a gate that failed and then passed still reports its `gate_block`)
- Delivery is at least once, with a stable `event_id` to de-duplicate on. Delivered ids are remembered, so an event derived again from a snapshot that could not advance is not sent again. The cases that can send a record twice are listed below
- Parallel emitters on one state file (parallel PostToolUse hooks) take an exclusive lock, `.conductor-cache/audit-outbox.lock`, for the whole load, diff, save and send, waiting at most 3 s. After taking it, and before each outbox write, an emitter checks that the lock file is still the one it locked; if it was deleted or replaced, the emitter writes its queue to a spill file instead of over the outbox and stops sending. An emitter that times out keeps the state it read in a uniquely named spill file, which the next emitter diffs in order; when no spill file can be written either, it diffs from the snapshot on disk and sends at once, possibly ahead of older queued events, rather than drop them
- Durable means: each outbox, snapshot and spill file is written to a uniquely named temp file, fsynced, renamed into place, and the directory fsynced. A killed emitter leaves the old or the new file, never a torn one; a power loss keeps it on filesystems that honour fsync
- When neither outbox location can be written, the queue and the state writes it came from go to a spill file (in the cache, else beside the state file), which is sent from and read like an outbox, and `audit_sink.last_error` starts with `AUDIT OUTBOX NOT SAVED`. When no spill file can be written either (a full disk defeats all three, since they share a filesystem), the events of that write exist only in memory: they are sent if the sink is up; otherwise they are not kept and the snapshot stays where it was. When the state directory itself is read-only, the state file cannot be rewritten either, so `last_error` is not updated at all: the emitter prints an `audit_emitter: ALERT:` line on stderr and the hook shows it to the operator as its `systemMessage` (`AUDIT EVENTS AT RISK: ...`), which is then the only record. An outbox, fallback or spill file that cannot be read (mode 000, another owner) is left in place, never written over or deleted, and read again on every write, so its events are sent once it becomes readable (after the events sent while it was unreadable: order across that period is not kept). Queued records from every home and spill file are merged by `event_id` and each is sent once; sent ids are remembered in the queue file's `delivered` list: the last 2,000, and every older one that a queue file still present (unreadable, or impossible to remove) held when it was last read, up to 20,000 more. Order depends neither on the clock nor on file identity (inode, size, mtime): each emitter that holds the lock takes the next value of a counter kept in the lock file before it reads the state file, every snapshot is saved with the counter of the write it came from, and the lock file names the home that holds the newest one. When that snapshot cannot be read, or a state write taken since it is missing while some queue file cannot be read, no events are derived: each state write is held, with its counter, in whichever home can be written, and the held writes are diffed in counter order once everything needed can be read. As tested, with the lock file intact and the `.conductor-cache` directory readable: no event is lost under any sequence of either outbox, `prior_state.json` or a spill file being unreadable or impossible to remove, for up to 100 distinct held state writes, with the clock stepped an hour back or forward between writes and with 8 emitters per write; and a record sent while a copy of it stays behind in such a file is not sent again after more than 2,000 further events. Duplicates are possible: a crash between a send and the outbox rewrite re-sends that record with the same `event_id`; a state kept by an emitter that timed out on the lock is diffed after the snapshot that is current when it is read, so when it is older than that snapshot its transitions are sent again (with new ids); a crash while a queue is being saved, a deleted `prior_state.json` (the next write derives from an older snapshot, and `last_error` says so) and giving up the wait (below) derive transitions again; and past 20,000 pinned older ids `last_error` says the others may be sent twice; and a record already sent can be sent again, with the same `event_id`, while the cache outbox (which holds the list of delivered ids) cannot be read and a copy of that record remains in a fallback or spill file that could not be removed (the same applies to the `audit_events_lost` record of a file that becomes unreadable again). Known limitation, not reported: write order is kept in a counter inside `.conductor-cache/audit-outbox.lock`. If that file is deleted, torn, replaced by an older copy or cannot be opened (including a `.conductor-cache` directory at mode 000) while the cache outbox, `prior_state.json` or the fallback outbox cannot be read, gate transitions written in that period can be lost with no `audit_events_lost` record, and `last_error` is then cleared. Apart from that, losses are possible in two cases, each reported to the sink as an `audit_events_lost` record (payload `reason`, `count`, `first_seq`, `last_seq`) as well as in `last_error` and on stderr: after 100 distinct held state writes the emitter stops waiting for the unreadable snapshot and diffs from the newest one it can read, so transitions kept only in the unreadable file are not derived; and held state writes whose file was deleted, or torn and moved aside, before it could be read. An HTTP sink's error is reported as its status code, and any other HTTP-layer failure (a malformed status line, a dropped connection, a refused redirect) as the exception's class name only; text the sink sent (reason phrase, body, status line, redirect target) is never reported, and alert text is reduced to printable ASCII. A torn file is moved aside (`<name>.corrupt-<time>-<pid>`); its complete records are re-sent and `last_error` says how many were recovered and how many were lost. Either kind of loss also queues one `audit_events_lost` record (severity `error`; payload `file`, `reason`, `recovered`, `lost` (null when unknown), `moved_to`, `left_in_place`), sent whether or not it is listed in `events_to_emit`, so a later clean write that clears `last_error` does not hide it
- The outbox holds at most 1,000 records. Past that the oldest are dropped and replaced by one `audit_events_dropped` record (severity `error`; payload `dropped`, `dropped_by_type`, `first_dropped_at`, `last_dropped_at`, `limit`), sent whether or not it is listed in `events_to_emit`; the drop is also written to `audit_sink.last_error` and logged on stderr
- Ad-hoc events from the hook (`gate_shed`, `domain_initiator_mismatch`, `phase_unparseable`) go through the same outbox
- `audit_sink.emit_count` counts successful sends; `audit_sink.last_error` records the most recent failure and is not cleared while any event is still queued
- Every record carries `"source": "conductor-kernel"` (the emitter is shared with conductor-kernel); match on that value in SIEM rules
- **Fail-open**: emitter errors NEVER block the state write or the workflow

## Transports

### `syslog-udp` (default; lowest setup cost)
```json
"transport": "syslog-udp",
"syslog_target": "wazuh.example.com:514"
```
- Wire format: RFC 5424-ish — `<priority>app_name PID {JSON}`
- Wazuh ingests JSON natively after a small decoder (see Wazuh setup below)
- Pro: zero TLS/auth setup. Con: UDP loss possible on busy networks; not encrypted

### `syslog-tcp`
```json
"transport": "syslog-tcp",
"syslog_target": "wazuh.example.com:601"
```
- Same wire format as UDP, reliable delivery
- Pro: no loss. Con: still unencrypted

### `syslog-tls`
```json
"transport": "syslog-tls",
"syslog_target": "wazuh.example.com:6514"
```
- TLS-wrapped TCP syslog
- Pro: encrypted in transit. Con: requires CA-trusted cert on Wazuh receiver

### `http`
```json
"transport": "http",
"syslog_target": "https://siem.example.com/conductor/ingest",
"auth": { "hmac_secret_env": "CONDUCTOR_AUDIT_HMAC_SECRET" }
```
- POSTs JSON event to webhook
- Optional HMAC-SHA256 signature in `X-Conductor-Signature` header (set the env var)
- Use for: Splunk HEC, custom webhook receivers, Wazuh API endpoints
- 5-second timeout
- HMAC is the only integrity mechanism the emitter provides, and only on this transport; syslog and file records are unsigned

### `file`
```json
"transport": "file",
"syslog_target": "/var/log/conductor/audit.jsonl"
```
- Appends one JSON line per event
- Use for: local Wazuh agent that monitors files; air-gapped environments; testing
- Directory created if missing

### `substrate`
```json
"transport": "substrate"
```
- Records each event through an operator-installed `substrate_orchestrator.conduct_audit` CLI; no `syslog_target` is needed
- The interpreter and working directory come only from the operator-owned file named by `CONDUCTOR_AUDIT_SUBSTRATE_CONFIG` (default `~/.config/conductor-kernel/audit-substrate.json`; see [CONFIGURATION.md](CONFIGURATION.md)), never from `conductor-state.json`. Without that file nothing is executed and the failure lands in `last_error`

## Event types you can subscribe to

| Event | Severity | When |
|-------|----------|------|
| `phase_transition` | info | `current_phase.number` changes |
| `gate_pass` | info | a `verification_status.<gate>` becomes `pass` |
| `gate_block` | error | a `verification_status.<gate>` becomes `fail` |
| `gate_decision` | info | any `verification_status.<gate>` changes (catches advisory + skipped too) |
| `nhi_spawn` | info | new entry appended to `agent_instances[]` |
| `nhi_terminate` | info | existing NHI status → completed/failed/killed |
| `kill_switch` | critical | NHI status → killed |
| `handoff` | info | new entry appended to `handoff_history[]` |
| `gemini_validation` | info | new Gemini validation completed (verdict PASS) |
| `gemini_validation_fail` | warning | new Gemini validation FAIL or PARTIAL |
| `escalation` | error | new entry appended to `failed_tasks[]` |
| `prohibited_behavior` | critical | reserved — emitted by future kill-switch logic |
| `cost_threshold` | warning | `cost_tracking.budget_exceeded` flips false→true |
| `workflow.tier_classified` | info | `tier` is set or changes; the payload has the tier, score, rationale, signals and override as the state records them |
| `recovery_attempt` | notice | new `recovery.recovery_history[]` entry |
| `recovery_success` | notice | recovery event with `outcome: success` |
| `recovery_exhausted` | error | recovery event with `outcome: escalated` |
| `compliance_overview_generated` | notice | reserved — emitted by future compliance agent integration |
| `review_cap_hit` | warning | new `review_budget.cap_hits[]` entry; also sent when `gate_decision` is listed |
| `review_cap_stop` | error | the same with `action: stop` |
| `workflow_complete` | notice | `current_phase.number == 7 && current_step.status == "completed"` |

The state-write hook also sends these out-of-band events (not from the state diff):

| Event | Severity | When | Sent if |
|-------|----------|------|---------|
| `gate_cold_start` | warning | no longer sent: without a phase on record a write is judged from phase 1 | listed, or `phase_transition` is listed |
| `tier_reclassified` | info | tier or domain changed without a phase move | listed, or `phase_transition` is listed |
| `phase_rollback` | info | phase moved backward (exit gates not enforced) | listed, or `phase_transition` is listed |
| `optional_phase_skipped` | info | a transition passed over an optional phase that was never entered | listed, or `phase_transition` is listed |
| `gate_shed` | info | a non-dev domain dropped dev-only gates on a transition | always, when the sink is enabled |
| `domain_initiator_mismatch` | info | a dev-initiated workflow declared a non-dev domain | always, when the sink is enabled |
| `phase_unparseable` | info | `current_phase` has no usable number, so nothing was gated | always, when the sink is enabled |
| `audit_events_dropped` | error | the outbox passed its 1,000-record bound and its oldest records were dropped (payload counts them) | always, when the sink is enabled |

## Recommended event sets

### Minimum (security-only, low volume)
```json
["gate_block", "kill_switch", "escalation", "prohibited_behavior", "cost_threshold", "gemini_validation_fail"]
```
~5-15 events per workflow; only failure paths.

### Standard (production)
```json
["phase_transition", "gate_pass", "gate_block", "gate_decision", "kill_switch", "escalation", "gemini_validation_fail", "prohibited_behavior", "cost_threshold", "workflow_complete"]
```
~20-40 events per workflow.

### Full (compliance-grade, every action)
All event types above. ~50-200 events per workflow. Required for SOC 2 evidence trail or regulatory audit reconstruction.

## Wazuh setup

### 1. Receive syslog at Wazuh manager
Edit `/var/ossec/etc/ossec.conf`:
```xml
<remote>
  <connection>syslog</connection>
  <port>514</port>
  <protocol>udp</protocol>
  <allowed-ips>10.0.0.0/8</allowed-ips> <!-- example: your internal CIDR -->
  <local_ip>0.0.0.0</local_ip>
</remote>
```
Reload: `systemctl restart wazuh-manager`.

### 2. Add a JSON decoder
Edit `/var/ossec/etc/decoders/local_decoder.xml`:
```xml
<decoder name="conductor">
  <prematch>^conductor</prematch>
</decoder>

<decoder name="conductor-json">
  <parent>conductor</parent>
  <plugin_decoder offset="after_parent">JSON_Decoder</plugin_decoder>
</decoder>
```

### 3. Add rules to alert on critical events
Edit `/var/ossec/etc/rules/local_rules.xml`:
```xml
<group name="conductor,">
  <rule id="100100" level="3">
    <decoded_as>conductor</decoded_as>
    <description>Conductor audit event</description>
  </rule>

  <rule id="100101" level="10">
    <if_sid>100100</if_sid>
    <field name="event_type">prohibited_behavior</field>
    <description>Conductor: prohibited behavior detected (kill-switch triggered)</description>
    <group>authentication_failure,attack,</group>
  </rule>

  <rule id="100102" level="9">
    <if_sid>100100</if_sid>
    <field name="event_type">kill_switch</field>
    <description>Conductor: agent killed</description>
  </rule>

  <rule id="100103" level="7">
    <if_sid>100100</if_sid>
    <field name="event_type">gate_block</field>
    <description>Conductor: phase gate blocked workflow</description>
  </rule>

  <rule id="100104" level="6">
    <if_sid>100100</if_sid>
    <field name="event_type">escalation</field>
    <description>Conductor: task escalated to operator (dead-letter)</description>
  </rule>

  <rule id="100105" level="5">
    <if_sid>100100</if_sid>
    <field name="event_type">cost_threshold</field>
    <description>Conductor: cost budget exceeded</description>
  </rule>

  <rule id="100106" level="5">
    <if_sid>100100</if_sid>
    <field name="event_type">gemini_validation_fail</field>
    <description>Conductor: Gemini validation failed</description>
  </rule>
</group>
```
Reload: `systemctl restart wazuh-manager`.

### 4. Verify
```bash
# From the conductor host, send a test event:
echo '<134>conductor-test 1234 {"event_type":"test","payload":{}}' | nc -u -w1 wazuh.example.com 514

# On Wazuh:
tail -f /var/ossec/logs/archives/archives.log | grep conductor
```



## Wazuh agent setup (recommended pattern)

Pattern: `file` transport on the conductor host + Wazuh agent that tails the JSONL. Written against Wazuh 4.x; check paths and rule-loading order against your Wazuh version.

### On the conductor host (where conductor runs)

1. Install Wazuh agent (per https://documentation.wazuh.com/current/installation-guide/wazuh-agent/index.html). Linux:

```bash
WAZUH_MANAGER="manager.example.com" apt-get install wazuh-agent
# or yum/rpm equivalent
```

2. Add the conductor JSONL as a localfile in `/var/ossec/etc/ossec.conf`:

```xml
<localfile>
  <log_format>json</log_format>
  <location>/var/log/conductor/audit.jsonl</location>
</localfile>
```

3. Create the JSONL directory and start the agent:

```bash
mkdir -p /var/log/conductor
touch /var/log/conductor/audit.jsonl
chmod 644 /var/log/conductor/audit.jsonl
systemctl restart wazuh-agent
```

### On the Wazuh manager

1. Enable filebeat to ship `/var/ossec/logs/archives/archives.json` to the indexer. In `/etc/filebeat/filebeat.yml`:

```yaml
filebeat.modules:
  - module: wazuh
    alerts:
      enabled: true
    archives:
      enabled: true   # CHANGE FROM false
```

Restart filebeat (or the manager container, if you run Wazuh in containers).

2. Drop conductor alert rules into a file that loads BEFORE the Suricata generic JSON rule. Filename `0050_conductor_rules.xml` works (Wazuh loads rules in alphabetical order):

```xml
<group name="conductor,">

  <rule id="100200" level="3">
    <decoded_as>json</decoded_as>
    <field name="source">conductor-kernel</field>
    <description>Conductor audit event</description>
    <options>no_full_log</options>
  </rule>

  <rule id="100201" level="12">
    <if_sid>100200</if_sid>
    <field name="event_type">prohibited_behavior</field>
    <description>Conductor: PROHIBITED BEHAVIOR — kill-switch triggered</description>
    <group>attack,</group>
  </rule>

  <rule id="100202" level="10">
    <if_sid>100200</if_sid>
    <field name="event_type">kill_switch</field>
    <description>Conductor: agent killed</description>
  </rule>

  <rule id="100203" level="7">
    <if_sid>100200</if_sid>
    <field name="event_type">gate_block</field>
    <description>Conductor: phase gate blocked workflow</description>
  </rule>

  <rule id="100204" level="6">
    <if_sid>100200</if_sid>
    <field name="event_type">escalation</field>
    <description>Conductor: task escalated</description>
  </rule>

  <rule id="100205" level="5">
    <if_sid>100200</if_sid>
    <field name="event_type">cost_threshold</field>
    <description>Conductor: cost budget exceeded</description>
  </rule>

  <rule id="100206" level="5">
    <if_sid>100200</if_sid>
    <field name="event_type">gemini_validation_fail</field>
    <description>Conductor: Gemini validation failed</description>
  </rule>

  <rule id="100207" level="4">
    <if_sid>100200</if_sid>
    <field name="event_type">workflow_complete</field>
    <description>Conductor: workflow completed</description>
  </rule>

  <rule id="100208" level="3">
    <if_sid>100200</if_sid>
    <field name="event_type">gate_pass</field>
    <description>Conductor: gate passed</description>
  </rule>

</group>
```

**Important**: rule IDs 100100-100199 are used by `github_webhook_rules.xml` in default Wazuh installs. Use 100200+ to avoid conflict. Reload manager: `/var/ossec/bin/wazuh-control restart`.

3. Build a dashboard against the `wazuh-archives-*` index (none ships with this plugin). Suggested panels:

- Per-project event count (donut)
- Events over time (line, grouped by project)
- Event type breakdown (horizontal bar, stacked by project)
- Severity by project (heatmap)
- Recent events (auto-refresh table)

Filter every panel to `data.source : "conductor-kernel"`.

### Why this beats syslog-udp

| Property | syslog-udp | file + Wazuh agent |
|---|---|---|
| Authentication | None (HMAC exists only on the `http` transport) | Wazuh agent enrollment key |
| Encryption in transit | None (TLS only with syslog-tls) | AES-256 (Wazuh agent built-in) |
| Reliability | UDP — packets can drop | TCP, queued retry on disconnect |
| Identity | Source IP only | Per-agent identity with auth key |
| SIEM dashboards | Manual | Built into Wazuh dashboard |
| Setup complexity | None on producer; firewall + decoder on receiver | Agent install once; everything else automatic |

## Splunk setup (HEC transport)

```json
"transport": "http",
"syslog_target": "https://splunk.example.com:8088/services/collector/event",
"auth": { "hmac_secret_env": "SPLUNK_HEC_TOKEN" }
```
**Note:** the current `http` transport sends `X-Conductor-Signature` (HMAC). Splunk HEC expects `Authorization: Splunk <token>`. Use a generic webhook receiver (e.g., n8n, Cribl) that translates HMAC → Splunk auth, OR run a small inbound proxy. (A future enhancement could add a `splunk-hec` transport variant — open an issue if you need it.)

## File transport with Wazuh agent

Run the Wazuh agent on the conductor host and have it tail the JSON-lines file:
```json
"transport": "file",
"syslog_target": "/var/log/conductor/audit.jsonl"
```
Then in `/var/ossec/etc/ossec.conf` on the conductor host:
```xml
<localfile>
  <log_format>json</log_format>
  <location>/var/log/conductor/audit.jsonl</location>
</localfile>
```
This is the simplest production setup if you already have Wazuh agents deployed.

## Operational notes

- The `.conductor-cache/prior_state.json` file is the diff baseline. Deleting it makes the next write derive every event in the current state again, as if from an empty state, but it does not force a re-emit: an event whose `event_id` is already in the outbox's delivered list (`.conductor-cache/audit-outbox.json`, last 2,000 ids) is not sent again, and an event identical to one derived from an empty state before (the first write after enabling the sink, for example) gets the same `event_id` again. Events with a new `event_id` are sent.
- `events_to_emit` is an allowlist. An empty array (`[]`) disables the state-diff events even when `enabled: true`, but the enforcement-visibility events (`gate_shed`, `domain_initiator_mismatch`, `phase_unparseable`) are still sent whenever the sink is enabled and has a target.
- `last_error` clears on the next write that has nothing left queued and nothing to report.
- The destination is global and operator-owned (`CONDUCTOR_AUDIT_SUBSTRATE_CONFIG`); each project's `conductor-state.json` only switches the sink on and selects event types. Point the variable at a different file per project if projects need different destinations.
- `"trust_state_sink": true` in the operator file makes the emitter take the whole sink from the state file again. It is unsafe (any agent that can write the state file picks the destination) and exists for migration and the test suite.
- The schema lists the allowed `transport`, `syslog_facility`, and `events_to_emit` values. A bad value only produces a schema WARNING from the PostToolUse hook; nothing is rejected, and the emitter ignores an event name it does not know.

## Verification

Run the included smoke test:
```bash
bash "$CLAUDE_PLUGIN_ROOT/tests/test-audit-emitter.sh"   # or ./tests/test-audit-emitter.sh from a clone
```
Expected: file transport produces JSON-lines; syslog-udp captures via netcat in RFC 5424 format; emit_count increments.

## Limitations & roadmap

- Currently tested: `file`, `syslog-udp`. `syslog-tcp` / `syslog-tls` / `http` use the same code path as syslog-udp / urllib but have not been live-tested against real Wazuh/Splunk. Operator should validate before relying for compliance evidence.
- No batching: each event is one packet/POST. For very high event rates (>100/s sustained), add a batched-HTTP transport or use the file transport with a Wazuh agent.
- No back-pressure and no in-write retry: a failed send is not retried within the same state write; it stays at the head of the outbox and is retried, ahead of newer events, on each later state write. During a persistent SIEM outage the outbox grows to its 1,000-record bound, after which the oldest records are dropped and counted (`audit_events_dropped`); only the latest error survives in `last_error`. A record the sink always rejects blocks the records behind it until the bound drops it.
- `compliance_overview_generated` and `prohibited_behavior` events are reserved in the schema but not yet emitted by any code path — they need the corresponding agent code to write the trigger to conductor-state.json first.
