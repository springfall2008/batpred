# AI components

The components that connect Predbat to AI assistants. For what components are and how to manage them, see [Predbat Components](components.md).

## MCP Server (mcp)

**Can be restarted:** Yes

### What it does (mcp)

Provides a programmatic API that allows AI assistants (like ChatGPT, Claude, or other MCP-compatible tools) to read and control Predbat. This enables you to use natural language commands to check status, adjust settings, or override plans.

### When to enable (mcp)

- You want to control Predbat through AI assistants
- You're building custom integrations or tools
- You want programmatic access to Predbat data

### Security note (mcp)

The MCP server requires a secret key for authentication. Keep this secret secure and don't share it publicly. The server will not start until you set your own `mcp_secret`: with it unset, or left at the published default `predbat_mcp_secret`, Predbat logs an error and reports the MCP component as failed.

***CAUTION*** Predbat WebUI does not support https currently, so exposing this MCP port externally to your home network would be unwise.

### Configuration Options (mcp)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `mcp_enable` | Boolean | Yes | false | `mcp_enable` | Set to `true` to enable the MCP server |
| `mcp_secret` | String | No | `predbat_mcp_secret` | `mcp_secret` | Secret key for authentication. The server will not start with the default, so set your own |
| `mcp_port` | Integer | No | 8199 | `mcp_port` | Port number for the MCP server |

### How to configure your MCP client (mcp)

Below is an example MCP configuration inside VSCode, but it will be similar in Cline/Claude/Cursor etc.

```json
Example usage in VSCode
{
 "servers": {
  "predbat-mcp": {
   "url": "http://homeassistant.local:8199/mcp",
   "type": "http",
   "description": "Predbat Model Context Protocol Server",
   "headers": {
    "Authorization" : "Bearer <your mcp_secret>",
   },
  }
 },
 "inputs": []
}
```

### OAuth-based MCP clients (mcp)

Clients that connect through OAuth instead of a fixed `Authorization` header, such as a claude.ai custom connector, only need the server URL (for example `http://homeassistant.local:8199/mcp`). The client discovers the rest itself:

- Discovery documents: `/.well-known/oauth-protected-resource` (also at `/.well-known/oauth-protected-resource/mcp`) and `/.well-known/oauth-authorization-server` (also at `/.well-known/oauth-authorization-server/mcp`)
- Dynamic client registration at `/oauth/register`, authorization at `/oauth/authorize` and tokens at `/oauth/token`

When the client opens the authorization page, enter your `mcp_secret` to approve it. A client that registers itself is given no secret of its own, so it can only connect through that page.

The page names the site the approval will be sent to, such as `claude.ai`. Anyone who can reach the port can register a client, so only enter your secret on a page you reached by connecting the client yourself, and check that site first. Predbat refuses a return address that no real client needs: a plain `http://` address anywhere but this computer (`localhost`, `127.0.0.1`), one with a `#` fragment or a user name in it, or a `javascript:`, `data:` or `file:` link. It shows an error page instead of sending you there. Desktop clients that listen on `localhost`, and apps with their own address scheme such as `cursor://`, are accepted.

An OAuth token carries scopes. A token with only `mcp:read` can call the tools that read Predbat but not `set_config` or `set_plan_override`, which need `mcp:write` or `mcp:control`. The scopes are the ones the client asks for when it opens the authorization page. When it fetches the token it can narrow them, but it cannot add a scope it did not ask for there. A client that asks for none of the three gets all three, as does the `Authorization: Bearer <your mcp_secret>` header.

Tokens are signed with a random key that Predbat creates on first start and keeps in its cache, so they survive a restart. Changing `mcp_secret` replaces the key, which revokes every token issued so far. After upgrading from a version before this change, each OAuth client has to authorise once more. A cloud-hosted client such as claude.ai connects from the internet rather than your home network, so read the security note above before you expose the port.

Behind a reverse proxy or tunnel that terminates TLS, such as a Cloudflare Tunnel, Predbat itself is reached over plain http, so it takes the URL it advertises from the proxy's headers. The scheme comes from `CF-Visitor` (sent by Cloudflare), then from the first entry of `X-Forwarded-Proto`. The host comes from the first entry of `X-Forwarded-Host`, then from the `Host` header. If your proxy sends none of these, the discovery documents keep advertising `http://` and an https-only client such as claude.ai cannot authorise, so configure the proxy to pass `X-Forwarded-Proto`.

The discovery documents name the server's base URL (`http://<host>:<port>`, or `https://<host>` behind a TLS proxy) as the protected resource, not `<base>/mcp`. Clients that insist the two match, such as Codex, are tracked in [#4799](https://github.com/springfall2008/batpred/issues/4799).

### Available commands (mcp)

| Tool | What it returns or does |
| ---- | ----------------------- |
| `get_status` | Current system status - mode, SoC, live power figures |
| `get_plan` | The current battery plan, with forecasts and costs. Returned as a markdown table with the same columns as the plan page, plus a legend describing each one |
| `get_config` | Every Predbat setting, with its current value and its default |
| `get_apps` | Your `apps.yaml` configuration, with credentials redacted |
| `get_apps_config` | The current value of one `apps.yaml` key, with a credential-like value redacted |
| `get_log` | Lines from `predbat.log`, filtered by level, search term, regular expression and time window |
| `get_state` | Predbat's internal state variables - the same data a debug yaml carries |
| `get_entities` | All Predbat entities and their states |
| `search_entities` | Search *every* Home Assistant entity id with a regular expression, not just Predbat's own - requires `switch.predbat_ai_ha_state_enable` |
| `get_entity_state` | The current state (and optionally attributes) of one Home Assistant entity - requires `switch.predbat_ai_ha_state_enable` |
| `get_entity_history` | One Home Assistant entity's history over a time window, bucketed into fixed-width time slots - requires `switch.predbat_ai_ha_state_enable` |
| `set_config` | Change a Predbat setting |
| `set_plan_override` | Override the plan for one 30 minute period |

### Asking an AI assistant to review your setup (mcp)

`get_config`, `get_apps` and `get_log` together give an assistant everything a bug report
normally has to carry, so you can ask it to look over your setup without opening an issue -
for example *"compare my Predbat settings against their defaults and tell me which changes
look wrong"*, or *"find the warnings in the last 24 hours of my log and explain them"*.

`get_log` takes optional arguments:

| Argument | Description |
| -------- | ----------- |
| `filter` | `all`, `info`, `warnings` (the default) or `errors` |
| `search` | Only return lines containing this text, case-insensitive |
| `pattern` | Only return lines matching this Python regular expression, case-insensitive |
| `hours` | Only return lines written in the last N hours |
| `start` | Only return lines at or after this point in time |
| `end` | Only return lines at or before this point in time |
| `max_lines` | How many lines to return - the most recent matches are the ones kept, but they come back oldest-first (default 200, maximum 5000) |
| `line_number` | Return this one line in full, ignoring every other filter |
| `context` | With `line_number`, also return this many lines either side |

All of these narrow the result together rather than replacing one another, so
`filter: errors` with `pattern: "inverter [12]"` returns only the errors that also mention those
inverters.

`start` and `end` each accept a date, a time, or both:

| Value | Means |
| ----- | ----- |
| `2026-08-28` | As `start`, the beginning of that day; as `end`, the end of it - so `end: 2026-08-28` includes everything that happened that day |
| `17:00` or `17:00:30` | That time today |
| `2026-08-28 17:00` | Exactly that moment |

`hours` still works and can be combined with `start`, in which case the narrower of the two wins.
A line with no timestamp of its own - the second and later lines of a traceback - belongs to the
entry above it, so a multi-line entry is kept or dropped as a whole.

### Keeping the response small enough to be useful

`max_lines` bounds how many lines come back, not how big they are, and some Predbat log lines are
enormous - a single Octopus GraphQL response is one 20KB line. Left unchecked, a few hundred of
those made a tool result of nearly a megabyte, which overflowed the model's context and cost the
assistant the rest of the conversation.

So the response has three guards. Beyond `max_lines`, any single line longer than about a thousand
characters is cut and marked with how much was left off, and the response as a whole stops at a
total size budget - `truncated_reason` says which of the two ended it. A cut line still tells you
its number, and passing that back as `line_number` returns it in full:

```text
2026-08-30 09:58:11: OctopusAPI: GraphQL response for get-saving-sessions (status 200): {'data': {'savingSessions': {'events': ... [+19069 chars, get_log line_number=26793]
```

Line numbers count from the start of the previous (rotated) log through the current one, so they
stay valid as the log grows but not across a rotation.

`get_state` exposes the same internal state a `predbat_debug.yaml` carries, but a variable at a
time rather than as a 5MB file. Called with no arguments it returns every variable small enough
to be worth reading - a few hundred of them, together well under a page - and *describes* the
handful of large ones (the per-minute series such as `load_minutes`, `rate_import` and
`pv_today`) in an `omitted` section giving each one's type, length and value range. Ask for one
of those by name with `keys`, narrow by name with `filter`, or raise the per-variable budget
with `max_bytes`.

| Argument | Description |
| -------- | ----------- |
| `keys` | Specific variable names to return (omit for every small variable) |
| `filter` | Only return variables whose name matches this Python regex |
| `max_bytes` | Per-variable size budget before a value is described instead of returned (default 2048, maximum 262144) |

`get_state` and `get_apps` both redact credentials. `get_apps` replaces credential-like values
with `xxx`, so your API keys are not sent to your AI provider; pass `masked: false` if you
deliberately want the raw values. A value counts as a credential if its name contains `_key`,
`password`, `secret` or `token`, **or** if the component registry flags it explicitly - which
covers the credentials a name alone cannot reveal, such as your Octopus account number, a Kraken
MPAN, a site or plant id, and login identifiers like `deye_username`, `kraken_email`, `wallbox_username`, `hypervolt_username` and
`myenergi_hub_serial` (the myenergi API's digest-auth username). Inverter serial numbers are
deliberately *not* redacted: they identify hardware rather than authenticate it, and they are
what makes an integration bug report diagnosable. `get_state` applies the same rule *and* the debug yaml's exclusion list, so it can never
return anything a debug dump would not - credentials, the Home Assistant interface, loaded
secrets and the URL caches are not reachable through it at all. `get_apps_config` uses the same
credential check as `get_apps`, but with no `masked: false` escape hatch at all - there is no
legitimate reason for an assistant to ever see one raw credential value, so it is simply never
offered.

`get_apps_config` and `set_apps_config` let an assistant read, and change, one `apps.yaml` setting
at a time - either a top-level key or, using a dotted path such as `forecast_solar[0].azimuth`,
one value inside a nested structure. Both halves accept the same paths, so the model can read back
what it just wrote, and a path that does not exist is answered with the keys that do - see [`set_apps_config`](#available-tools-chat) below for the write side, which is
chat-only.

### Reading Home Assistant state (mcp)

Every other tool above reads *Predbat's own* entities and configuration. `search_entities`,
`get_entity_state` and `get_entity_history` are different: they can read **any** entity in your
Home Assistant install - presence sensors, device names, anything else in the state machine -
not just the ones Predbat publishes itself. That is a materially larger disclosure to whichever
third-party model is asking than everything else on this page, so all three can be turned off with
`switch.predbat_ai_ha_state_enable`. The switch is **on** by default, so these tools can read every entity unless you turn it off. With the switch off, each tool still
appears in the tool list but returns a clean failure naming the switch, rather than vanishing -
so an assistant can tell you which switch to turn on instead of just failing silently. The
switch is prefixed `ai_`, not `chat_`: it controls this for MCP as well as the Chat tab, since an
MCP client is no less a third party than a chat model is.

`search_entities` returns only `entity_id`, `state` and `last_changed` - never attributes, which
can be bulky on a large install - capped at `limit` matches (default 50, maximum 200) with the
true match count reported separately so a capped result is visibly capped.

`get_entity_history` fetches one entity's history between `start` and `end` (ISO-8601
timestamps, assumed UTC if no offset is given) and aggregates it into `bucket_minutes`-wide
buckets (default 30). The lookback is capped at 30 days before `end`, and the bucket count is
capped at 500 by pulling `end` in rather than widening the buckets - both are reported in the
response (`lookback_clamped`, `range_truncated`) when they bite. Pass `attribute` to bucket a
named attribute instead of the entity's state. Numeric data (including `on`/`off`/`true`/`false`,
which map to 1/0) is bucketed as `min`/`max`/`mean`/`count`/`unavailable`; anything else is
bucketed as `first`/`last`/`changes`, since a most-common value would hide a sensor that flipped
once and stayed there. Which mode applies is decided once per request and reported as `mode`.

---

## AI Chat Agent (chat)

**Can be restarted:** Yes

### What it does (chat)

Adds a Chat tab to the web interface, backed by a large language model served through
[OpenRouter](https://openrouter.ai). The model can call the same read-only tools the MCP server
exposes, plus a handful of chat-only tools for searching Predbat's documentation and its own
installed source code, and can propose the same two write actions MCP has - each one held for
your approval before it runs when `switch.predbat_chat_confirm_writes` is on (the default). See
[the Chat tab](web-interface.md#chat-view) for how to use it day to day.

Each conversation's system prompt (your Predbat snapshot plus the agent's instructions) is
captured once, when the conversation starts, and replayed byte-for-byte on every later turn rather
than being rebuilt from live state each time. It is sent with an explicit prompt-caching
breakpoint, and, on OpenRouter, so is the newest message in the conversation - so there the cached
prefix grows to cover the history as well as the static prompt. The same requests carry a stable
session id, which keeps that conversation routed to the provider that warmed its cache rather than
starting again somewhere else. Together this means a provider that supports prompt caching only
charges full price
for a prefix once - later turns charge a fraction of it, since the cached portion is billed at a
steep discount rather than as fresh input. The first turn itself costs slightly *more* than it
otherwise would, because writing the prompt into the cache is itself a billed operation. A
provider with no prompt-caching support simply ignores the breakpoints and is unaffected either
way, and a free model on a provider without caching will report no cached tokens however well the
request is formed. Measured against `anthropic/claude-sonnet-5` on OpenRouter, with a roughly
2,600-token system prompt: an uncached turn cost $0.005282, and a turn that hit the cache cost
$0.000580 - about a ninth as much. Treat those figures as an illustration of the mechanism, not a
guarantee - the actual saving depends on the model, the provider and the size of your own prompt.

Caching works best with the default `max_history` of `0` (unlimited). A non-zero limit trims the
request to a sliding window, and because that window's starting point moves as the conversation
grows, the request no longer shares a byte-identical prefix with the previous turn and the cache
misses. If you set a limit to bound cost, expect the cache saving on the history to largely
disappear - the static system prompt may still be cached.

### When to enable (chat)

- You want a conversational way to ask about your Predbat setup, without running an MCP client
- You are comfortable with log lines and configuration being sent to a third-party AI provider
- You have (or are willing to create) an OpenRouter account and API key

### Security note (chat)

***CAUTION*** The web UI has no login unless you set **web_username** and **web_password**
(see [Web interface in apps.yaml](apps-yaml.md#web-interface)); both are unset by default. Without
them, anyone who can reach port 5052 can open the Chat tab, read every saved conversation, and
spend your OpenRouter credit - the same caution about exposing the web/MCP port outside your home
network applies here, more so. With them set, the Chat tab asks for the login first.

- Tool results - including log lines and configuration - are sent to OpenRouter, and on to
  whichever provider serves the model you selected. `get_apps` always redacts credential-like
  values before they leave; unlike MCP, chat cannot ask for the unmasked `masked: false` form.
- Conversations are stored on disk and expire after `expiry_days` of inactivity. Deleting a
  conversation hides it immediately, but Predbat's storage layer has no delete operation -
  deletion is a flag, not a removal - so **its stored copy remains readable to anyone with
  filesystem access until it expires**.
- The agent can read its own installed source (`search_source`, `read_source`), but the allowlist
  is by file extension, not by directory: `apps.yaml`, `secrets.yaml`, `predbat.log` and cached
  OAuth tokens can all sit in the same directory as the source being searched. `get_apps` and
  `get_log` are the only routes to that content, and both redact and filter what they return.
- `chat_web_search` costs roughly $0.001-0.015 per request. It is an OpenRouter-only plugin - if
  the active provider is not OpenRouter it is not sent at all, and a warning is logged
  once.
- `fetch_url` can only reach a small allowlist of hosts (the Predbat docs site and GitHub). This
  is deliberate, not a limitation to work around.
- `search_entities`, `get_entity_state` and `get_entity_history` can read **any** Home Assistant
  entity, not just Predbat's own - see [Reading Home Assistant state](#reading-home-assistant-state-mcp)
  above. They sit behind `switch.predbat_ai_ha_state_enable`, which is on by default. That is a
  materially larger disclosure than everything else on this page, so if you would rather the model
  saw only Predbat's own data, this is the switch to turn off.

### Configuration Options (chat)

| Setting | Type | Default | Description |
| ------- | ---- | ------- | ----------- |
| `providers` | Dict | - | Named endpoints, each `{url, api_key, type, model}` - see [apps.yaml](apps-yaml.md#ai-chat-agent). Configuring one is what enables chat; there is no separate `chat_enable` setting. `model` sits on the provider rather than here, since a model id only means anything to the endpoint serving it |
| `system_context` | String | none | Free text describing the installation's hardware and wiring, included in a conversation's system prompt when that conversation's **System context** toggle is on. See [System context](apps-yaml.md#system-context) |
| `max_tokens` | Integer | 0 | Maximum tokens per completion; `0` leaves it to the model/provider's own default |
| `max_tool_rounds` | Integer | 32 | Maximum model round trips (completions) within one turn before Predbat stops and asks you to continue. Every tool call the model makes inside one round trip still runs - this bounds round trips, not tool calls |
| `max_history` | Integer | 0 | Maximum recent messages sent to the model each turn, trimmed at a user-message boundary so a tool call and its reply are never split apart. Bounds cost, not how much is stored. `0` means unlimited |
| `max_conversations` | Integer | 20 | Conversations kept before the least recently updated are pruned |
| `expiry_days` | Integer | 30 | Days of inactivity before a conversation's stored copy expires |
| `turn_timeout` | Integer | 1800 | Seconds a whole turn may run, across every round trip |
| `request_timeout` | Integer | 300 | Seconds one completion request may take |
| `fetch_allowlist` | String list | docs site, `github.com`, `raw.githubusercontent.com` | Hosts `fetch_url` may reach |

All of these live inside the single `chat:` block in `apps.yaml`, which is the component's only
argument - the defaults above come from `CHAT_DEFAULTS` in `chat.py` rather than the component
registry, so each sits beside the code that reads it.

Three switches also control the chat agent. All three appear both under
[Config](web-interface.md#config-view) and in the Chat tab's own footer, so you can change your
mind about a permission without leaving the conversation:

| Entity | Default | Description |
| ------ | ------- | ----------- |
| `switch.predbat_chat_confirm_writes` | On | Hold every `set_config`, `set_plan_override` and `set_apps_config` call for your Approve/Reject before it runs |
| `switch.predbat_chat_web_search` | Off | Let the model search the wider web through OpenRouter's plugin - costs money per request, see above. The only one of the three that costs anything, and the only one off by default. Predbat's own `search_docs` does not go through it |
| `switch.predbat_ai_ha_state_enable` | On | Let `search_entities`, `get_entity_state` and `get_entity_history` read Home Assistant state - see [Reading Home Assistant state](#reading-home-assistant-state-mcp) above. Unlike the other two, this is `ai_`-prefixed rather than `chat_`-prefixed: it also gates the MCP server, not just this tab |

### Available tools (chat)

Thirteen tools are shared with the [MCP server](#mcp-server-mcp) - see
[its tool table](#available-commands-mcp) above for what each one returns or does:

`get_status`, `get_plan`, `get_config`, `get_apps`, `get_apps_config`, `get_log`, `get_state`,
`get_entities`, `search_entities`, `get_entity_state`, `get_entity_history`, `set_config`,
`set_plan_override`

`search_entities`, `get_entity_state` and `get_entity_history` are the three that read arbitrary
Home Assistant state rather than just Predbat's own, and sit behind
`switch.predbat_ai_ha_state_enable` (on by default) - see the Security note above and
[Reading Home Assistant state](#reading-home-assistant-state-mcp) in the MCP section. The Chat
tab's footer carries a live toggle for this switch, next to the model picker.

`set_config` and `set_plan_override` are two of the tools that write. With
`switch.predbat_chat_confirm_writes` on (the default), each one pauses in the transcript for your
Approve or Reject before it runs, showing the tool name and the exact arguments the model wants to
call it with. `set_apps_config`, below, is the third - and the only one of the three that is
chat-only rather than shared with MCP.

Six more tools only exist in chat:

| Tool | What it returns or does |
| ---- | ------------------------ |
| `set_chat_title` | Sets the conversation's title - the agent calls this itself, early in a new conversation |
| `search_docs` | Searches the published Predbat documentation, returning matching **sections** with an excerpt, a section id and its length (up to 10 results). Internal design documents under `superpowers/` are excluded |
| `read_docs` | Reads one documentation section in full by its section id, paged at 8,000 characters. Served from the cached search index, so it needs no network call - and returns just that section rather than a whole page of navigation and unrelated content |
| `search_source` | Searches Predbat's own installed source code - the exact version that is running - with a Python regular expression. Covers `.py`, `.cpp`, `.h`, `.hpp`, `.proto`, `.sh` and `.md` files only (up to 100 matches, five-second scan budget) |
| `read_source` | Reads a numbered slice of one source file found by `search_source` (up to 400 lines at a time) |
| `fetch_url` | Fetches a web page as text, restricted to the hosts in `fetch_allowlist` |
| `set_apps_config` | Changes one `apps.yaml` key - see below |

### Changing apps.yaml from chat (chat)

`set_apps_config` changes a single `apps.yaml` setting - the same file the
[web apps.yaml editor](web-interface.md#apps-view) edits, through the same mechanism: it loads
the file with `ruamel.yaml`, so your comments and formatting survive, and writes it back with only
the one key changed.

It is deliberately narrow:

- **It can only change a key that already exists.** This is not a way to add new configuration -
  ask a key that is not already in your `apps.yaml` and the tool refuses, the same way the web
  editor does.
- **It refuses any credential-like key outright** - anything matching the same `_key`, `password`,
  `secret` or `token` heuristic `get_apps` masks. Neither the model nor an instruction hidden in
  something it read (a fetched web page, a documentation search result) can use this tool to set
  or swap an API key. The check runs on every part of a nested path, so
  `forecast_solar[0].api_key` is refused just as `ha_key` is.
- **It refuses the keys that decide where your credentials are sent** - `ha_url`,
  `openrouter_base_url` and anything ending `_url`, `_host` or `_endpoint`. Guarding the
  credential alone is not enough: repointing `ha_url` leaves `ha_key` untouched while sending it
  to somewhere else entirely.
- **It can change one value inside a nested structure**, using a path such as
  `forecast_solar[0].azimuth` - the same dotted-path syntax the web editor uses. This is how you
  change one roof's direction without rewriting the whole `forecast_solar` list. It matters for
  more than convenience: credentials are masked when the model reads them, so if it wrote a whole
  list back it would carry that mask into the file and overwrite the real key. Writing a
  container whose credential has been replaced by the mask is refused for exactly that reason,
  with an error pointing at the nested path instead.
- **It refuses a container write that adds, changes or removes a credential or endpoint anywhere
  inside it**, even when the credential it carries is intact - for example adding a second
  `chat` provider with its own `api_key`, or dropping an entry that has one from `forecast_solar`.
  Change the single ordinary setting by its nested path instead, or edit `apps.yaml` directly.
- **Its reply masks credentials**, so the old and new values it reports back to the model never
  contain a real key.
- **It checks the new value's type against `apps.yaml`'s schema** where the key has one, so a
  value that would stop Predbat parsing its own configuration next start-up is refused before it
  is written, not discovered after a restart.
- **It backs up your `apps.yaml` to `apps.yaml.backup` first**, every time - the same safety net
  the raw whole-file editor gives you, extended to this tool too.

Because it is one of the three tools that write, `set_apps_config` is held for your Approve or
Reject when `switch.predbat_chat_confirm_writes` is on (the default, see above) - and unlike the
other two, the confirmation card shows the key's **current** value alongside the **proposed** one,
so you can see the actual change rather than just the model's intent. It also warns you there,
before you approve, that **saving restarts Predbat to apply the change**: the restart drops the
chat's live connection and ends that turn abruptly, but your conversation is not lost - it is
saved to Predbat's storage and is still there once Predbat has reconnected.

---
