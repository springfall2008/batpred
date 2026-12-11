# Predbat Components

This document provides a comprehensive overview of all Predbat components, their purposes, and configuration options.

## Table of Contents

- [Overview](#overview)
- [Component List](#component-list)
    - [Database Manager (db)](#database-manager-db)
    - [Home Assistant Interface (ha)](#home-assistant-interface-ha)
    - [Home Assistant History (ha_history)](#home-assistant-history-ha_history)
    - [Web Interface (web)](#web-interface-web)
    - [MCP Server (mcp)](#mcp-server-mcp)
    - [AI Chat Agent (chat)](#ai-chat-agent-chat)
    - [GivEnergy Cloud Direct (gecloud)](#givenergy-cloud-direct-gecloud)
    - [GivEnergy Cloud Data (gecloud_data)](#givenergy-cloud-data-gecloud_data)
    - [Octopus Energy Direct (octopus)](#octopus-energy-direct-octopus)
    - [Axle Energy VPP (axle)](#axle-energy-vpp-axle)
    - [Ohme Charger (ohme)](#ohme-charger-ohme)
    - [myenergi (myenergi)](#myenergi-myenergi)
    - [Wallbox Charger (wallbox)](#wallbox-charger-wallbox)
    - [Hypervolt Charger (hypervolt)](#hypervolt-charger-hypervolt)
    - [Fox ESS API (fox)](#fox-ess-api-fox)
    - [Tesla Powerwall Teslemetry API (teslemetry)](#tesla-powerwall-teslemetry-api-teslemetry)
    - [Enphase API (enphase)](#enphase-api-enphase)
    - [Solax Cloud API (Solax)](#solax-cloud-api-solax)
    - [Solis Cloud API (Solis)](#solis-cloud-api-solis)
    - [Sigenergy Cloud API (Sigenergy)](#sigenergy-cloud-api-sigenergy)
    - [DEYE Cloud API (deye)](#deye-cloud-api-deye)
    - [Sunsynk Cloud API (sunsynk)](#sunsynk-cloud-api-sunsynk)
    - [AlphaESS Cloud API (alphaess)](#alphaess-cloud-api-alphaess)
    - [Growatt OpenAPI (growatt)](#growatt-openapi-growatt)
    - [Predbat Gateway (gateway)](#predbat-gateway-gateway)
    - [Alert Feed (alert_feed)](#alert-feed-alert_feed)
    - [Carbon Intensity API (carbon)](#carbon-intensity-api-carbon)
    - [Temperature API (temperature)](#temperature-api-temperature)
    - [Kraken Energy (kraken)](#kraken-energy-kraken)
    - [ML Load Prediction (load_ml)](#ml-load-prediction-load_ml)
- [Managing Components](#managing-components)
    - [Checking Component Status](#checking-component-status)
    - [Restarting Components](#restarting-components)
    - [Editing Component Configuration](#editing-component-configuration)
    - [Component Health](#component-health)

## Overview

Predbat uses a modular component architecture where each component provides specific functionality such as database management, cloud API integration, web interfaces, and energy provider integrations.
Each component can be enabled or disabled independently through your `apps.yaml` configuration file.

## Component List

### Database Manager (db)

**Can be restarted:** No

#### What it does (db)

Stores and manages all historical data for Predbat, including energy usage, sensor values, and system states. This allows Predbat to keep its own database of historical information independent of Home Assistant.

#### When to enable (db)

- You want to retain data longer than Home Assistant keeps or you want to run Predbat without Home Assistant.  Under normal use you should not need to configure DB manager and the component will be disabled.

#### Configuration Options (db)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `db_enable` | Boolean | Yes | - | `db_enable` | Set to `true` to enable the database, `false` to disable |
| `db_days` | Integer | No | 30 | `db_days` | Number of days of historical data to keep in the database |

---

### Home Assistant Interface (ha)

**Can be restarted:** No

#### What it does (ha)

Provides the connection between Predbat and Home Assistant. This is the core communication channel that allows Predbat to read sensor data, control devices, and update its status in Home Assistant.

If you are using Predbat without Home Assistant then this interface layer just talks directly to the Database Manager.

#### When to enable (ha)

This component is always enabled and required for Predbat to function.

#### Configuration Options (ha)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `ha_url` | String | No | `http://supervisor/core` | `ha_url` | Home Assistant API URL (the default is for when using an HA app) |
| `ha_key` | String | No | Auto-detected | `ha_key` | Home Assistant access token (auto-detected when running as app) |
| `db_enable` | Boolean | No | false | `db_enable` | Enable database integration |
| `db_mirror_ha` | Boolean | No | false | `db_mirror_ha` | Copy Home Assistant data into Predbat's database |
| `db_primary` | Boolean | No | false | `db_primary` | Use Predbat's database instead of Home Assistant for the primary data source |

---

### Home Assistant History (ha_history)

**Can be restarted:** No

#### What it does (ha_history)

Retrieves and processes historical sensor data from Home Assistant's database (or from the Predbat database).
This component handles all lookups of past energy usage, battery levels, and other historical information.

#### When to enable (ha_history)

This component is always enabled.

#### Configuration Options (ha_history)

No configuration required. This component automatically uses your Home Assistant connection.

---

### Web Interface (web)

**Can be restarted:** Yes

#### What it does (web)

Provides a built-in web server that lets you view and manage Predbat through your web browser. Access dashboards, view battery plans, check logs, and edit configuration all from an easy-to-use web interface.

#### Configuration Options (web)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `enable` | Boolean | No | true | `web_enable` | Set to `false` to turn the web interface off entirely, see [web interface](apps-yaml.md#web-interface) |
| `port` | Integer | No | 5052 | `web_port` | Port number for the web server |
| `username` | String | No | None | `web_username` | Login for the settings pages, see [web interface](apps-yaml.md#web-interface) |
| `password` | String | No | None | `web_password` | Password for the settings pages (keep it in `secrets.yaml`) |

#### How to access (web)

If you use Predbat as a Home Assistant app then click 'Open Web UI' from the app or add Predbat Web UI to your side bar.
If you run Predbat outside then you can access it from the port as configured:  `http://homename:5052`

---

### MCP Server (mcp)

**Can be restarted:** Yes

#### What it does (mcp)

Provides a programmatic API that allows AI assistants (like ChatGPT, Claude, or other MCP-compatible tools) to read and control Predbat. This enables you to use natural language commands to check status, adjust settings, or override plans.

#### When to enable (mcp)

- You want to control Predbat through AI assistants
- You're building custom integrations or tools
- You want programmatic access to Predbat data

#### Security note (mcp)

The MCP server requires a secret key for authentication. Keep this secret secure and don't share it publicly. The server will not start until you set your own `mcp_secret`: with it unset, or left at the published default `predbat_mcp_secret`, Predbat logs an error and reports the MCP component as failed.

***CAUTION*** Predbat WebUI does not support https currently, so exposing this MCP port externally to your home network would be unwise.

#### Configuration Options (mcp)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `mcp_enable` | Boolean | Yes | false | `mcp_enable` | Set to `true` to enable the MCP server |
| `mcp_secret` | String | No | `predbat_mcp_secret` | `mcp_secret` | Secret key for authentication. The server will not start with the default, so set your own |
| `mcp_port` | Integer | No | 8199 | `mcp_port` | Port number for the MCP server |

#### How to configure your MCP client (mcp)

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

#### OAuth-based MCP clients (mcp)

Clients that connect through OAuth instead of a fixed `Authorization` header, such as a claude.ai custom connector, only need the server URL (for example `http://homeassistant.local:8199/mcp`). The client discovers the rest itself:

- Discovery documents: `/.well-known/oauth-protected-resource` (also at `/.well-known/oauth-protected-resource/mcp`) and `/.well-known/oauth-authorization-server` (also at `/.well-known/oauth-authorization-server/mcp`)
- Dynamic client registration at `/oauth/register`, authorization at `/oauth/authorize` and tokens at `/oauth/token`

When the client opens the authorization page, enter your `mcp_secret` to approve it. A client that registers itself is given no secret of its own, so it can only connect through that page.

The page names the site the approval will be sent to, such as `claude.ai`. Anyone who can reach the port can register a client, so only enter your secret on a page you reached by connecting the client yourself, and check that site first. Predbat refuses a return address that no real client needs: a plain `http://` address anywhere but this computer (`localhost`, `127.0.0.1`), one with a `#` fragment or a user name in it, or a `javascript:`, `data:` or `file:` link. It shows an error page instead of sending you there. Desktop clients that listen on `localhost`, and apps with their own address scheme such as `cursor://`, are accepted.

An OAuth token carries scopes. A token with only `mcp:read` can call the tools that read Predbat but not `set_config` or `set_plan_override`, which need `mcp:write` or `mcp:control`. The scopes are the ones the client asks for when it opens the authorization page. When it fetches the token it can narrow them, but it cannot add a scope it did not ask for there. A client that asks for none of the three gets all three, as does the `Authorization: Bearer <your mcp_secret>` header.

Tokens are signed with a random key that Predbat creates on first start and keeps in its cache, so they survive a restart. Changing `mcp_secret` replaces the key, which revokes every token issued so far. After upgrading from a version before this change, each OAuth client has to authorise once more. A cloud-hosted client such as claude.ai connects from the internet rather than your home network, so read the security note above before you expose the port.

Behind a reverse proxy or tunnel that terminates TLS, such as a Cloudflare Tunnel, Predbat itself is reached over plain http, so it takes the URL it advertises from the proxy's headers. The scheme comes from `CF-Visitor` (sent by Cloudflare), then from the first entry of `X-Forwarded-Proto`. The host comes from the first entry of `X-Forwarded-Host`, then from the `Host` header. If your proxy sends none of these, the discovery documents keep advertising `http://` and an https-only client such as claude.ai cannot authorise, so configure the proxy to pass `X-Forwarded-Proto`.

The discovery documents name the server's base URL (`http://<host>:<port>`, or `https://<host>` behind a TLS proxy) as the protected resource, not `<base>/mcp`. Clients that insist the two match, such as Codex, are tracked in [#4799](https://github.com/springfall2008/batpred/issues/4799).

#### Available commands (mcp)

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

#### Asking an AI assistant to review your setup (mcp)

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

#### Keeping the response small enough to be useful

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

#### Reading Home Assistant state (mcp)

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

### AI Chat Agent (chat)

**Can be restarted:** Yes

#### What it does (chat)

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

#### When to enable (chat)

- You want a conversational way to ask about your Predbat setup, without running an MCP client
- You are comfortable with log lines and configuration being sent to a third-party AI provider
- You have (or are willing to create) an OpenRouter account and API key

#### Security note (chat)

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

#### Configuration Options (chat)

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

#### Available tools (chat)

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

#### Changing apps.yaml from chat (chat)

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

### GivEnergy Cloud Direct (gecloud)

**Can be restarted:** Yes

#### What it does (gecloud)

Connects directly to the GivEnergy Cloud to control your GivEnergy inverter and battery. This allows Predbat to automatically set charge/discharge times, power limits, and read real-time data from your inverter without relying on Home Assistant integrations.

#### When to enable (gecloud)

- You have a GivEnergy inverter
- You want direct cloud-based control (more reliable than local control)
- You have your GivEnergy Cloud API key
- You want automatic control of your battery

#### Important notes (gecloud)

- Requires a GivEnergy Cloud account and API key, or a GivEnergy partner connection set up by Predbat.com
- Can also control GivEnergy EV chargers and smart devices

#### Configuration Options (gecloud)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `ge_cloud_direct` | Boolean | One of | false | `ge_cloud_direct` | Set to `true` to enable GivEnergy Cloud for your inverter and EV charger — see [Monitoring and control](#monitoring-and-control-gecloud) |
| `evc_direct` | Boolean | One of | false | `ge_cloud_evc_direct` | Set to `true`, without `ge_cloud_direct`, to use GivEnergy Cloud for your EV charger only — the inverters are not read or written |
| `api_key` | String | Credentials | - | `ge_cloud_key` | Your GivEnergy Cloud API key. In OAuth mode (`ge_cloud_auth_method: oauth`) it instead holds the partner access token supplied by Predbat.com, and may be left out when `ge_cloud_token_hash` is set. Sensitive: keep it in `secrets.yaml` |
| `auth_method` | String | No | `api_key` | `ge_cloud_auth_method` | `oauth` for a GivEnergy partner connection supplied by Predbat.com; unset uses the personal API key in `ge_cloud_key` |
| `token_expires_at` | String | No | - | `ge_cloud_token_expires_at` | Partner access token expiry, supplied by Predbat.com |
| `token_hash` | String | Credentials | - | `ge_cloud_token_hash` | Partner token version supplied by Predbat.com for coordinating refreshes. Used in `oauth` mode. Treat it as sensitive |
| `automatic` | Boolean | No | false | `ge_cloud_automatic` | Set to `true` to automatically configured Predbat to use GivEnergy Cloud direct (no additional apps.yaml changes required). An inverter GivTCP also reports (`givtcp_automatic`) is configured from GivTCP, the local connection, except behind a GivEnergy EMS |
| `automatic_evc` | Boolean | No | false | `ge_cloud_automatic_evc` | Set to `true` to wire your GivEnergy EV chargers into `car_charging_energy`, `car_charging_planned`, `car_charging_plugged`, `car_charging_now` and `num_cars` — see [EV chargers](#ev-chargers-gecloud). Separate from `ge_cloud_automatic` because it registers a car |
| `evc_control` | Boolean | No | false | `ge_cloud_evc_control` | Set to `true` to let Predbat start and stop your EV charger from its car charging plan — see [Charger control](#charger-control-gecloud). Needs `ge_cloud_automatic_evc` |
| `inverter_control` | Boolean | No | true | `ge_cloud_inverter_control` | Set to `false` to monitor the inverter without Predbat controlling it — see [Monitoring and control](#monitoring-and-control-gecloud). Predbat writes no default settings and `ge_cloud_automatic` is ignored; changes you make to the `_gecloud_` entities are still sent |
| `poll_settings` | Boolean | No | false | `ge_cloud_poll_settings` | Set to `true` to read every inverter register every 10 minutes. Off, the registers Predbat controls are read at startup and every 12 hours (and again on leaving read only mode, or after a control failure at most every 4 hours and once more 30 minutes later if a slot is still failing), and the rest only when there is no stored copy from the last 7 days — see [Register reads](#register-reads-gecloud) |
| `status_poll_minutes` | Integer | No | 5 | `ge_cloud_status_poll_minutes` | How often the inverter status, meter and EV charger data are read: 5, 10, 15 or 30 minutes, one minute before each interval boundary — see [GivEnergy API allowance](#givenergy-api-allowance-gecloud) |
| `load_today_ignore` | Boolean | No | false | `ge_cloud_load_today_ignore` | Set to `true` to ignore GE Cloud load_today data and use the `load_today` sensor from `apps.yaml` instead |
| `automatic_shared_ct` | Boolean | No | false | `ge_cloud_automatic_shared_ct` | Set to `true` to force shared CT clamp mode — only the first inverter's grid and load readings are used, preventing double-counting on multi-inverter systems with a single shared CT |
| `automatic_split_ct` | Boolean | No | false | `ge_cloud_automatic_split_ct` | Set to `true` to force split CT clamp mode — each inverter's readings are summed independently. Takes priority over `ge_cloud_automatic_shared_ct` if both are set |
| `automatic_split_pv` | Boolean | No | false | `ge_cloud_automatic_split_pv` | Set to `true` to also include standalone PV-only inverters' solar readings in `pv_today`/`pv_power`, in addition to battery inverters |

"One of" needs `ge_cloud_direct` or `ge_cloud_evc_direct` set. "Credentials" needs either `ge_cloud_key`, or `ge_cloud_auth_method: oauth`
with `ge_cloud_token_hash` - a Predbat.com partner connection can request an access token without a saved one. Both are
needed: credentials without either switch, or a switch without credentials, leave the component off. If GivEnergy refuses a
partner connection, the Predbat status asks you to reconnect GivEnergy in Predbat.com instead of checking an API key - see
[GivEnergy partner connection](apps-yaml.md#givenergy-partner-connection-predbatcom).

With `ge_cloud_automatic` on, GE Cloud hands its inverter configuration to Predbat's discovery rather than writing it itself: each
inverter it finds takes an inverter slot after any you configured by hand, keeps that slot while Predbat runs, and takes over a manual slot
that names the same serial (with a warning). The options above still apply - `ge_cloud_load_today_ignore` leaves `load_today` alone, your
own `inverter_mode` and `export_limit` are kept, and `ge_cloud_automatic_split_pv` adds the PV-only inverters - and GE Cloud logs whether
the result matches what its previous automatic configuration would have written. A value you set in `apps.yaml` for a setting GE Cloud
does not configure, such as `battery_size_power`, `battery_voltage`, `soc_kw` or `battery_min_soc`, is kept. A control your inverter
does not have (pause, say) is cleared, so an entity left over from the GivTCP template is not used. GE Cloud, GivTCP, Fox Cloud, Solis Cloud, the PredBat Hub, SolaX Cloud, Enphase and Growatt have been converted so far. See
[Automatic configuration](discovery-catalogue.md#automatic-configuration).

GE Cloud no longer sets `inverter_hybrid`, `ge_cloud_serial` or `ge_cloud_data` itself. With `ge_cloud_automatic` on, discovery sets
`inverter_hybrid` from each inverter's model (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). Whatever `ge_cloud_automatic`
is set to, GE Cloud Data finds its serial from GE Cloud's inverters and declines to run behind an EMS by itself (see [GE Cloud Data](#givenergy-cloud-data-gecloud_data)).
An `inverter_hybrid` value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself.

#### EMS house load (gecloud)

With an EMS, discovery sets `load_today` to `sensor.predbat_gecloud_<ems serial>_consumption_derived_today`.
This is the house load so far today, worked out from the EMS's daily counters by energy balance:
grid import − grid export + solar + battery discharge − battery charge.
The Predbat hub works out house load the same way.

Predbat does not use the EMS's own consumption counters, for two reasons:

- **`consumption_total`** counts battery charging from the grid as house load, so it reads well above the real load
  whenever the battery charges from the grid.
- **`consumption_today`** reads low and can fall during the day.

GivEnergy resets the five daily counters at slightly different moments around midnight. Each counter is therefore held
at its highest value of the day. Once a counter resets, the sensor reads 0 until they all have, for at most an hour.
A reset in progress is kept in storage, so it carries on through a restart.

**Upgrading from a version that used `consumption_total`.** The load history recorded before the change was measured
with the old counter and stays high until it ages out of `days_previous`; the new sensor has no history at first.
For the first few days the load forecast therefore still leans on the old, inflated figures. This corrects itself, and
needs no action.

#### GivEnergy API allowance (gecloud)

Since 1 December 2026 GivEnergy gives the personal API keys on an account a daily allowance of calls, which resets at
midnight UK time:

- **Premium you pay for:** 10,000 calls a month, applied as about 333 a day.
- **Premium you get free** through a partner (such as Axle Energy): 1,440 a month, applied as 48 a day.

The allowance is shared by everything using the account's personal keys, including your own scripts or dashboards. A
GivEnergy partner connection set up by Predbat.com (`ge_cloud_auth_method: oauth`) does not use a personal key.

Measured for one inverter with no EMS, Predbat uses:

| `ge_cloud_status_poll_minutes` | One inverter | One inverter and a GivEnergy EV charger |
| ------------------------------ | ------------ | --------------------------------------- |
| 5 (the default) | about 700 - **over the paid allowance** | about 1,560 |
| 15 | about 260-300 | about 550-590 - **over the paid allowance** |
| 30 | about 160-200 | about 300-350 - at the limit |

**With a personal API key, set `ge_cloud_status_poll_minutes`.** The default of 5 minutes, which matches how often the plan
runs, uses about twice the paid allowance, so the allowance runs out during the afternoon and Predbat loses control of the
inverter until midnight. Use 15 minutes for a single inverter. A GivEnergy EV charger costs three calls a poll (about 290 a day
at 15 minutes), each extra inverter or an EMS adds its own status and meter reads, and `ge_cloud_data` adds about 50 a day for
the history download. With any of these, use 30 minutes, and with an EV charger as well consider whether you need Predbat to
read it through GE Cloud at all.

The [control failure](output-data.md#control-failure-data) check waits 5 minutes after a charge or export starts before judging
it, or one minute longer than `ge_cloud_status_poll_minutes` when that is longer than 5 minutes, so a reading from before the
change is not taken as a failure. A charge or export that ends before that wait is over is not checked at all: at 30 minutes
that is every one that lasts a single 30-minute slot, and at 15 minutes one that starts more than 14 minutes into its slot.

Predbat's GE Cloud control does not fit in the 48 calls a day of free Premium: even without any status reads its writes, register reads and
device checks need more. If your inverter allows local access, [GivTCP](inverter-setup.md) uses no GivEnergy API calls at all.

When the allowance is used up GivEnergy refuses calls with HTTP 429 until midnight UK time. Predbat then stops calling
the API until just after midnight, logs GivEnergy's message, and shows it in Predbat's status; the `ge_cloud_data` history
download stops too. While it waits it cannot read or control the inverter, and a setting it would have written is logged
and not sent. Any other HTTP 429, or one in the first hour after midnight, is treated as a short-term limit: Predbat pauses
its calls for a minute, doubling each time it is refused again up to an hour.

Predbat reads the inverter's status one minute before each `ge_cloud_status_poll_minutes` boundary, so a fresh reading is
in hand as each half-hour slot starts. EV charger control is still checked every 5 minutes.

On Intelligent Octopus Go, when Predbat judges whether the car is charging from the house load (the car is inside the
inverter's CT clamp and has no `car_charging_now` sensor) and `ge_cloud_status_poll_minutes` is longer than 5 minutes, it
waits for a GE Cloud reading taken after each 5-minute load window began before treating low load as "not charging". Otherwise the reading from before a dispatch started would look
like a car that is not charging, and Predbat would cancel the dispatch's cheap rate for a car that is charging. So a car
that really is not charging has its dispatch cancelled at the second poll that sees it idle, about 30 minutes into the
dispatch at a 15-minute poll. While GE Cloud is not delivering readings at all (an allowance hold, say), low
load is not taken as evidence either way. It costs no extra API calls. A `car_charging_now` sensor avoids the wait.

#### Register reads (gecloud)

GivEnergy limits how many API calls an account can make each day, and the GE Cloud API reads an inverter's settings one
register at a time, so reading them all every 10 minutes used to be most of Predbat's calls. Predbat now reads them by what
they are for, for every device including an EMS or Gateway:

- **Control registers** — the ones Predbat drives, named in `apps.yaml` by `ge_cloud_automatic` or by hand, plus the AC
  charge gate it turns back on while force charging and, under an EMS, the battery inverters' slot 1 windows it watches.
  These are read at startup and every 12 hours.
- **All other registers** — read only when there is no full read in storage from the last 7 days, and straight away for
  a device the 6-hourly device check has just found. When Predbat restarts with an older stored copy it starts from that
  copy, so the inverter is configured and controlled straight away, and reads the rest within 10 minutes of starting.
- **Straight away** — the control registers are read again when Predbat leaves read only mode, and when a
  [control failure](output-data.md#control-failure-data) shows the inverter is not doing what Predbat asked (at most once every 4 hours).
  30 minutes after a control failure they are read once more if a slot is still failing, whatever the 4 hours, as a
  setting can revert after the first read; failures in between share that read. Predbat then rewrites anything that no
  longer matches its plan.

Predbat keeps its copy of each register up to date when it writes one, so its own changes need no re-read. If a read of a
register fails, Predbat keeps the value it last had but treats it as unconfirmed, and on its next cycle writes that value
back to the inverter once, so the two agree again. Only registers Predbat controls are written back, and nothing is written
while Predbat is in read only mode, with `ge_cloud_inverter_control` off, or while the inverter is held off after an error. A change made
elsewhere, such as in the GivEnergy app, can take up to 12 hours to be seen (7 days for a register Predbat does not control).
Set `ge_cloud_poll_settings: true` to go back to reading every register every 10 minutes.

Eco mode is left on during a force export for an inverter GE Cloud reports as discharging at full power in eco mode (its
`full-power-discharge-in-eco-mode` flag): `ge_cloud_automatic` gives it no `inverter_mode`, so Predbat never turns eco off and
an export costs no eco writes. Predbat turns eco back on if it finds it off, at startup, once a day and on leaving read only mode.
Other inverters still have eco turned off for an export.

The live data is budgeted the same way: the inverter status (power flows, SoC), meter totals and EV charger data are polled
every 5 minutes, in step with Predbat's 5 minute plan, and the device info (battery size, charge rate, model and battery
health) at startup, whenever the hardware changes, and otherwise once a day.

The inverter's own status as GivEnergy reports it is published as `sensor.predbat_gecloud_<serial>_status`, e.g. `Normal`.
An inverter in `Error` can stop charging and discharging altogether, so if it stays at `Error` for 30 minutes the component
is reported unhealthy: `predbat.status` names the inverter and when Predbat first saw the error, rather than showing a plan
the inverter may not be carrying out, `binary_sensor.predbat_components_healthy` turns off and Predbat's `/api/ping` health
check fails. Check the inverter's display or the GivEnergy app for the fault. A status poll that reads `Unknown` (Gateway
systems answer some polls with no data) leaves the report as it is, when the error was first seen is kept across restarts,
and the report clears on the next status poll after the inverter returns to normal.

#### Site export limits (gecloud)

Predbat reads your site's details from GivEnergy at startup, just after the device list,
and publishes any enforced grid export limit it finds as
`sensor.predbat_gecloud_<serial>_export_limit` alongside the other per-inverter sensors.
The API key needs site read permission for this optional lookup; without it the sensor is
simply not published and nothing else changes.

Only an export limit GivEnergy reports as enabled is applied. A site describes its
connection's declared capacity the same way it describes a curtailment, marked as
disabled, and that is no restriction on what you may export. A site with no limit at all
reports none rather than a zero, so an enforced zero is applied as a real zero-export
connection.

The site details are cached in Predbat's storage and re-read every 12 hours, so a restart
normally costs no extra API call and a limit changed in the GivEnergy portal is picked up
within half a day. A failed read retries after 30 minutes and keeps the cached value in
the meantime.

With `ge_cloud_automatic: true`, automatic configuration points `export_limit` at those
sensors when a limit was read. The site limit is divided between Predbat's logical
inverters so their total is the site limit, including the single logical controller a
Gateway presents. An `export_limit` you set in `apps.yaml` takes precedence, including a
zero limit, and a site with no limit leaves Predbat's unrestricted default in place.

Automatic detection requires all contributing inverters to belong to one known site;
otherwise configure `export_limit` explicitly.

This is the site's grid export limit, not its solar inverter rating. For an AC-coupled
solar inverter whose rating is not exposed by the API, configure `pv_ac_limit` separately
in watts. Neither limit changes the detected battery inverter power rating.

#### EV chargers (gecloud)

Every GivEnergy EV charger on the account is polled alongside the inverters and publishes
its meter readings as `sensor.predbat_gecloud_<serial>_evc_*` entities, plus two entities
describing the charger itself:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_gecloud_<serial>_evc_status` | The charger's status as GivEnergy reports it, e.g. `charging`, `idle`, `offline` |
| `binary_sensor.predbat_gecloud_<serial>_evc_car_connected` | `on` while a car is plugged in, from the status above |
| `binary_sensor.predbat_gecloud_<serial>_evc_car_plugged` | `on` while a car is plugged in, `off` only when the status is `available` or `idle`, and `unavailable` when the charger is offline, faulted or reports a status Predbat does not recognise |

Those entities are published whatever your settings say — they are new entities and
change nothing that already exists.

Setting `ge_cloud_automatic_evc` to `true` additionally wires the chargers into Predbat's
car planning, in serial order so charger N is car N:

- **car_charging_energy** — each charger's `_evc_energy_active_import_register`, so
  `car_charging_hold` subtracts the car charging from house load precisely instead of
  falling back to the `car_charging_threshold` heuristic
- **car_charging_planned** — each charger's `_evc_car_connected`, so Predbat only plans
  car charging when there is actually a car on the cable
- **car_charging_plugged** — each charger's `_evc_car_plugged`, which resets the
  [manual car SoC](car-charging.md#predbat-led-charging) when the car is unplugged, and lets
  Predbat track the SoC of a car with no **car_charging_soc**. A charger going offline is no
  reading rather than an unplug, so it does not reset the car
- **car_charging_now** — each charger's `_evc_power_active_import`, so a car counts as
  charging while its charger draws power. Predbat uses it to hold the house battery while the
  car charges (with **switch.predbat_car_charging_from_battery** off, the default), whether or
  not the charge is in a Predbat plan. A charger whose last data point is more than 20 minutes old
  (offline, say) publishes its import power as `unknown` at the next 5 minute poll, so its last
  reading does not keep the battery held. If you have set `car_charging_now` yourself in `apps.yaml`, Predbat keeps yours
- **num_cars** — raised to the number of chargers if it is currently lower, never reduced,
  since another component may have registered cars of its own

This is deliberately a separate setting from `ge_cloud_automatic` rather than part of it:
it registers a car and moves `num_cars`, which would change the plan for existing users
who had only ever asked for their inverter to be configured. It runs whether or not a
GivEnergy battery is present, so a GivEnergy charger alongside another manufacturer's
battery is configured too. Everything else about the car —
**car_charging_battery_size**, **car_charging_limit** and **car_charging_soc** — still
comes from `apps.yaml` as usual.

`car_charging_planned` is wired to a binary sensor rather than to the status sensor on
purpose: it answers `on`, which the default **car_charging_planned_response** already
matches, so this works without you having to add GivEnergy's status words to that list.
If your charger reports a status Predbat does not recognise it is treated as no car
connected and logged once, so please report the value from the log so it can be added.

#### Monitoring and control (gecloud)

GE Cloud Direct can serve your inverter, your EV charger, or both. Each has one setting to
monitor it and one to let Predbat control it:

| | Monitor | Control |
| - | ------- | ------- |
| Inverter | `ge_cloud_direct` | `ge_cloud_inverter_control` (default `true`) |
| EV charger | `ge_cloud_direct` or `ge_cloud_evc_direct` | `ge_cloud_evc_control` (default `false`) |

**EV charger only.** If your inverter is controlled by something else, such as GivTCP or the
GivEnergy app, leave `ge_cloud_direct` out and set `ge_cloud_evc_direct` instead. The
inverters on your account are then never read, written to or reported, and only the EV
charger is served:

```yaml
  ge_cloud_evc_direct: true
  ge_cloud_key: !secret ge_cloud_key
  ge_cloud_automatic_evc: true
  ge_cloud_evc_control: true
```

**Monitor the inverter without controlling it.** With `ge_cloud_direct: true` and
`ge_cloud_inverter_control: false`, the inverters are read and their `_gecloud_` entities
published, but Predbat does not control them: `ge_cloud_automatic` is ignored (with a warning
in the log), so Predbat's inverter controls are not wired to GE Cloud, and Predbat writes no
settings of its own. A change you make to one of the `_gecloud_` entities is still sent to
the inverter.

With it on, Predbat writes its default options to every inverter on the account once a day,
even with `ge_cloud_automatic` off: SoC limits to 4% and 100%, power percentages to 100%,
charge and discharge slots 2 to 10 cleared, and AC charge and real-time control turned on.
While a force charge is running it also turns the AC charge switch back on if something
else clears it.

#### Charger control (gecloud)

With `ge_cloud_evc_control` set to `true`, Predbat drives each charger from its own car's plan: `start-charge` inside a planned charging window, `stop-charge` outside one. Charger N
follows car N, in the same serial order the automatic configuration uses, so the two cannot
disagree about which charger is which car.

`ge_cloud_automatic_evc` must also be on, since it is that configuration which establishes
the charger to car mapping. If you set `ge_cloud_evc_control: true` without it, Predbat says so
in the log and leaves control off rather than guessing. On Octopus Intelligent, see
[Octopus Intelligent and charger control](car-charging.md#octopus-intelligent-and-charger-control).

- A command is only sent when the wanted state actually changes, so a charger already
  charging inside a window is left alone rather than commanded every minute
- A charger whose car has paused its session (`SuspendedEV`: the car is full, or its own
  timer or charge limit is holding it) is left alone too, since GE Cloud rejects a start while
  the session is open. It is still stopped at the end of the window, and started if the
  session ends and the charger goes back to `Preparing`. `SuspendedEVSE`, a session paused at
  the charger end, is still sent `start-charge`
- A charger with no car plugged in is never commanded — Predbat waits for
  `_evc_car_connected` to go `on`
- Nothing is commanded until Predbat has published a car plan, so a restart cannot stop a
  charge that is already running

A `switch.predbat_gecloud_evc_control` entity appears when control is enabled, on by
default, so you can hand the charger back without editing `apps.yaml`. Turning it off — or
putting Predbat into read only mode — **releases** rather than just going quiet: if Predbat
had stopped the charger it sends `start-charge` once on the way out, so a car is never left
stranded by a charger Predbat walked away from. The switch state is saved, so an off
survives a restart.

Unlike a Zappi, there is no previous mode to restore on release: `start-charge` and
`stop-charge` are commands rather than modes, so your charger's own mode (Grid, Hybrid,
Solar) still decides what happens once Predbat lets go.

#### How to get your API key (gecloud)

1. Log in to your GivEnergy account at <https://www.givenergy.cloud>
2. Go to Settings → API Keys
3. Generate a new API key
4. Copy the key into your `apps.yaml` configuration

---

### GivEnergy Cloud Data (gecloud_data)

**Can be restarted:** Yes

#### What it does (gecloud_data)

Downloads historical energy data from GivEnergy Cloud including consumption, generation, battery usage, and grid import/export. This provides accurate historical data for Predbat's calculations and predictions.

#### When to enable (gecloud_data)

- You have a GivEnergy system
- You want Predbat to use historical data from GivEnergy Cloud instead of from Home Assistant.

#### Important notes (gecloud_data)

- With GE Cloud (`gecloud`) running you need not set `ge_cloud_serial`: GE Cloud Data takes the serial from the inverter GE Cloud found in the lowest slot, or the first one it reported when GE Cloud is not configuring the inverters (its first battery behind a Gateway). A `ge_cloud_serial` you set is always used instead
- When GivEnergy Cloud Direct (`gecloud`) reports a GivEnergy EMS, GE Cloud Data does not run: it logs that once and Predbat takes its load history from `load_today`, exactly as if
  `ge_cloud_data` were off. It resumes by itself if the EMS is no longer reported. Your `ge_cloud_data` setting is not changed
- See [GE Cloud Data and ge_cloud_serial](discovery-catalogue.md#ge-cloud-data-and-ge_cloud_serial)

#### Configuration Options (gecloud_data)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `ge_cloud_data` | Boolean | Yes | - | `ge_cloud_data` | Set to `true` to enable historical data download |
| `ge_cloud_key` | String | Credentials | - | `ge_cloud_key` | Your GivEnergy Cloud API key (same as Cloud Direct). In OAuth mode (`ge_cloud_auth_method: oauth`) it instead holds the partner access token supplied by Predbat.com, and may be left out when `ge_cloud_token_hash` is set. Sensitive: keep it in `secrets.yaml` |
| `ge_cloud_serial` | String | No | From GE Cloud | `ge_cloud_serial` | Your inverter serial number. Leave unset to take it from the GE Cloud component's inverters |
| `auth_method` | String | No | `api_key` | `ge_cloud_auth_method` | `oauth` for a GivEnergy partner connection supplied by Predbat.com (same as Cloud Direct) |
| `token_expires_at` | String | No | - | `ge_cloud_token_expires_at` | Partner access token expiry, supplied by Predbat.com |
| `token_hash` | String | Credentials | - | `ge_cloud_token_hash` | Partner token version supplied by Predbat.com for coordinating refreshes. Used in `oauth` mode. Treat it as sensitive |
| `days_previous` | List | No | [7] | `days_previous` | List of days to download data for, e.g., `[7]` for last week |

"Credentials" needs either `ge_cloud_key`, or `ge_cloud_auth_method: oauth` with `ge_cloud_token_hash`, as well as `ge_cloud_data: true`.
If a partner connection cannot be authorised, the history download is abandoned without replacing the last good history,
the component is reported unhealthy, and the status asks you to reconnect GivEnergy in Predbat.com.

---

### Octopus Energy Direct (octopus)

**Can be restarted:** Yes

#### What it does (octopus)

Connects to your Octopus Energy account to automatically download your tariff rates, including support for dynamic tariffs like Agile and Intelligent Octopus. This ensures Predbat always has the most accurate and up-to-date energy pricing.

#### When to enable (octopus)

- You're an Octopus Energy customer
- You want automatic tariff updates
- You're on a variable tariff (Agile, Intelligent Octopus, etc.)
- You want to see your actual consumption data

#### Important notes (octopus)

- Works with all Octopus tariffs including Agile and Intelligent Octopus
- Automatically manages Intelligent Octopus smart charging slots
- Updates rates automatically, no manual intervention needed
- With `octopus_automatic` on (the default), the component sets `metric_octopus_import` and `metric_standing_charge` in Predbat, and also `metric_octopus_export` and `metric_octopus_gas` when it finds an export or gas tariff on your account. It replaces any `apps.yaml` lines for those settings (such as the Octopus Energy integration's `re:` patterns from a template), so you can delete them. Remove any `rates_import_octopus_url` / `rates_export_octopus_url` lines too, as they take precedence. With `octopus_automatic` off, set them yourself

#### Configuration Options (octopus)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | Yes | - | `octopus_api_key` | Your Octopus Energy API key |
| `account_id` | String | Yes | - | `octopus_api_account` | Your Octopus Energy account number (starts with A-) |
| `automatic` | Boolean | No | true | `octopus_automatic` | Set to `true` to automatically configure Predbat to use this Component (no need to update `apps.yaml`) |

#### How to get your API credentials (octopus)

1. Log in to your Octopus Energy account at <https://octopus.energy>
2. Go to your account dashboard
3. Find your API key (usually in Developer settings)
4. Your account number is shown on your dashboard (format: A-XXXXXXXX)

---

### Axle Energy VPP (axle)

**Can be restarted:** Yes

#### What it does (axle)

Connects to Axle Energy's Virtual Power Plant (VPP) [UK] service to receive and track demand response events.
When Axle schedules export events, this component will track them and store the history for up to 9 days.
The component publishes a binary sensor that turns on when an event is currently active.

If configured in Predbat's `apps.yaml` Predbat will control your inverter to export in response to the Axle event and adjusts the export energy rate to account for the extra payment from Axle.

Sign up with my referral code here: <https://vpp.axle.energy/landing/grid?ref=R-VWIICRSA>

*Please note you are not allowed to be on Octoplus at the same time, so contact Octopus if you need to be removed from this scheme.*

Select control my battery for 'Events Only'.

#### When to enable (axle)

- You're enrolled in Axle Energy's VPP program and want Predbat to be aware of the scheduled events and plan for them.

#### Important notes (axle)

- Polls the Axle API every 10 minutes for updates
- Stores event history for up to 9 days
- Events are added to history as soon as they start (become active)
- Binary sensor (default name `binary_sensor.predbat_axle_event`) is `on` when an event is currently active, `off` otherwise
- Current event details and event history are available as sensor attributes ('event_current' and 'event_history')
- Alert notification sent when Predbat adds a new Axle VPP event to the Predbat plan
- When **axle_control** is enabled (set to `true` in `apps.yaml`), Predbat will enter read-only mode during active VPP events (default is `false`)
    - Read-only mode prevents Predbat from controlling the inverter while VPP events are running
    - Predbat judges whether an event is running from its start and end times in `event_current`, rather than waiting for the binary sensor's state to change. With an API key (BYOK), read-only starts on the plan cycle at the event's start time and ends on the cycle at its end time
    - In managed mode, `event_current` only holds the half-hour price slot that was active at the last price-curve fetch (every 10 minutes). Read-only still ends on the cycle at that slot's end time, but it starts for a new slot only once a fetch has published that slot, which can be up to 10 minutes into it
    - Status will show as "Read-Only (Axle)" when this feature is active

#### Configuration Options (axle)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `api_key` | String | Yes, unless in managed mode | - | `axle_api_key` | Your Axle Energy API key from the VPP portal |
| `pence_per_kwh` | Integer | No | 100 | `axle_pence_per_kwh` | Payment rate in pence per kWh for VPP events |
| `automatic` | Bool | No | true | `axle_automatic` | When enabled use the default Axle event entity name (**binary_sensor.predbat_axle_event**) |
| `control` | Bool | No | false | `axle_control` | When enabled puts Predbat into Read-Only mode during Axle events |
| `managed_mode` | Bool | No | false | `axle_managed_mode` | Managed mode, for sites that Axle manages through a partner such as Predbat.com: events are read from the site's price curve using partner credentials instead of your own API key. Self-hosted users with an API key should leave this off |
| `site_id`, `partner_username`, `partner_password` | String | Managed mode only | - | `axle_site_id`, `axle_partner_username`, `axle_partner_password` | The Axle site and partner login used in managed mode. These are supplied by the partner, not something you get from the Axle VPP portal. Sensitive: keep them in `secrets.yaml` |
| `api_base_url` | String | No | `https://api.axle.energy` | `axle_api_base_url` | Address of the Axle API. Leave at the default |

#### How to get your API credentials (axle)

1. Log in to your Axle Energy VPP portal at <https://vpp.axle.energy>
2. Navigate to the Home Assistant integration section
3. Copy your API key
4. Paste it into **axle_api_key** in `apps.yaml`

#### Sensor Attributes (axle)

The binary sensor `binary_sensor.predbat_axle_event` provides the following attributes:

- `event_current`: List containing the current event (if any), with fields:
    - `start_time`: Event start time (timezone-aware datetime)
    - `end_time`: Event end time (timezone-aware datetime)
    - `import_export`: Event type ("import" or "export")
    - `updated_at`: Last update timestamp
    - `pence_per_kwh`: Payment rate for this event
- `event_history`: List of past events (up to 9 days) with the same fields as above

---

### SolaX Cloud API (solax)

**Can be restarted:** Yes

#### What it does (solax)

Connects directly to the SolaX Cloud API to control SolaX inverters and batteries.
This allows Predbat to automatically set charge/discharge schedules, power limits, target SOC, and read real-time data from your inverter without requiring local Home Assistant integrations.

The component polls your SolaX Cloud account every minute for real-time data and every 30 minutes for device and plant information.
It publishes comprehensive sensors for battery status, energy totals, and provides full control over charging and discharging schedules.

#### When to enable (solax)

- You have a SolaX inverter (X1, X3, X3-Hybrid, or other cloud-connected models)
- You want cloud-based control without local integrations
- You have SolaX Cloud API credentials (client ID and secret)
- You want automatic battery charge/discharge optimisation
- You want Predbat to read historical energy data directly from SolaX Cloud

#### Important notes (solax)

- Requires valid SolaX Cloud API credentials (client ID and client secret)
- Supports multiple plants/inverters with automatic discovery when `solax_automatic: true`
- With `solax_automatic: true` SolaX hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)): each plant with an inverter and a battery takes an inverter slot after any you configured by hand, and a plant that appears later is configured without a restart. If no plant has both, SolaX logs a warning and reports an error until one does, retrying with a growing wait (up to about two hours). A `SolaxCloud` slot you configured by hand with entities named by the plant id is taken over by discovery, with a warning. Any other inverter slot you configured by hand as `SX4` or `SOLAX` (left over from the SolaX Modbus template), or as `SolaxCloud`, is now kept rather than overwritten, and SolaX warns about it: if it is the same inverter, remove it from `apps.yaml`, or it is counted and driven twice
- With `solax_automatic: true` the inverter's residential model code now sets Predbat's `inverter_hybrid`: off for an AC-coupled model (X1-AC, A1-AC-G2), on for a Hybrid model, and left alone for any other model or a commercial unit (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself
- Region-specific API endpoints: EU, US, or CN
- Authentication tokens are automatically managed (30-day expiry with auto-refresh)
- Supports both residential and commercial installations
- Control commands use time-window based scheduling (similar to GivEnergy)
- Read-only mode available with `solax_enable_controls: false`
- Compatible with Predbat's standard optimisation algorithms

#### Configuration Options (solax)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `client_id` | String | Yes | - | `solax_client_id` | Your SolaX Cloud API client ID |
| `client_secret` | String | Yes | - | `solax_client_secret` | Your SolaX Cloud API client secret |
| `region` | String | No | 'eu' | `solax_region` | API region: 'eu', 'us', or 'cn' |
| `plant_id` | String | No | None | `solax_plant_id` | Optional: Filter to specific plant ID |
| `automatic` | Boolean | No | false | `solax_automatic` | Auto-configure all entities and inverters |
| `enable_controls` | Boolean | No | true | `solax_enable_controls` | Enable inverter control (false for read-only) |

**Security Note:** Store `solax_client_id` and especially `solax_client_secret` in `secrets.yaml`:

```yaml
solax_client_id: !secret solax_client_id
solax_client_secret: !secret solax_client_secret
```

#### How to get your API credentials (solax)

1. Log in to your SolaX Cloud account:
   - EU: <https://www.solaxcloud.com>
   - US: <https://www.solaxcloud.us>
   - CN: <https://www.solaxcloud.com.cn>
2. Navigate to Settings → API Management (or Developer Settings)
3. Create a new API application
4. Copy your **Client ID** and **Client Secret**
5. Add to your `secrets.yaml` file
6. Reference in `apps.yaml` using `!secret` notation

*Note:* Do not configure Predbat to reuse existing Solax Cloud API credentials that are being used for any other purpose (e.g. with the SolaX Developer Integration) as this will cause token key expiry errors if both Predbat and another service are trying to use the same credentials at the same time.

#### Published Entities (solax)

For each plant (replace `{plant_id}` with your actual plant ID), the component creates:

**Battery Sensors:**

- Battery SOC (kWh)
- Battery capacity (kWh)
- Battery temperature (°C)
- Battery max power (W)

Battery max power uses the battery's reported rated power when available. Otherwise it estimates
the limit from inverter ratings, excluding the residential X1-Boost/Air/Mini, X1-Boost-G4,
X1-Mini-G4, X1-MINI-G4 PLUS, X1-SMART-G2, X3-MIC/PRO-G2 and SolaX micro inverter PV-only
families. Missing or unrecognised model metadata retains the inverter fallback and can still
overestimate a mixed plant's battery capability. Use
`inverter_limit_charge` and `inverter_limit_discharge` to set known limits in that case. These can
only lower the estimate, not raise it. A fixed `battery_rate_max` in `apps.yaml` only takes effect
with `solax_automatic` off, as automatic configuration binds it to this sensor. This is
a rated-power estimate, not a measurement of the battery's DC limit. The inverter max power sensor
continues to include every inverter on the plant.

**System Sensors:**

- Inverter max power (W)
- PV capacity (kWp)
- Total PV yield (kWh)
- Total battery charged (kWh)
- Total battery discharged (kWh)
- Total grid imported (kWh)
- Total grid exported (kWh)
- Total load (kWh, calculated)
- Total earnings (currency)

**Power Sensors (per inverter):**

- Charge/discharge power (W)
- Grid power (W)
- PV power (W)
- AC load power (W)

**Control Entities:**

- Battery reserve SOC (number, %)
- Charge start/end times (select, HH:MM:SS format)
- Charge target SOC (number, %)
- Charge rate (number, W)
- Charge enable (switch)
- Export start/end times (select, HH:MM:SS format)
- Export target SOC (number, %)
- Export rate (number, W)
- Export enable (switch)

#### Testing your configuration (solax)

You can test your SolaX Cloud API connection independently:

```bash
cd /app_configs/6adb4f0d_predbat
python3 solax.py --client-id YOUR_CLIENT_ID --client-secret YOUR_CLIENT_SECRET --region eu
```

This will authenticate, fetch all plants, devices, and real-time data, helping diagnose any connection or configuration issues.

---

### Ohme Charger (ohme)

**Can be restarted:** Yes

#### What it does (ohme)

Integrates with Ohme EV chargers to monitor charging sessions and coordinate charging with your energy tariff. Works particularly well with Intelligent Octopus to optimise charging times and costs.

#### When to enable (ohme)

- You have an Ohme EV charger
- You want Predbat to factor in the charging plan within Ohme. On Octopus Intelligent GO the Ohme slots also bring the off-peak rate; on any other tariff they are used as car load only.

#### Important notes (ohme)

- Requires your Ohme account credentials
- Can automatically manage Intelligent Octopus charging slots
- Monitors real-time charging status and energy consumption
- Publishes `sensor.predbat_ohme_energy_today`, the energy delivered to the car today, and wires it to `car_charging_energy` when `ohme_automatic` is set.
  See [Ohme charge energy](car-charging.md#ohme-charge-energy)

#### Holding a charger off for an export (ohme)

With **car_charging_cancel_for_export** on, Predbat holds the Ohme off for a slot the plan cancels for an export, including a car Octopus Intelligent charges and with `ohme_control` off. It needs `ohme_automatic`, which registers the Ohme as car 0. It pauses the charger from 5 minutes before the slot, and resumes it at the end only if Predbat paused it. This has not been tested with Octopus Intelligent on real hardware; see [Holding the charger off](car-charging.md#holding-the-charger-off).

#### Configuration Options (ohme)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `email` | String | Yes | - | `ohme_login` | Your Ohme account email address |
| `password` | String | Yes | - | `ohme_password` | Your Ohme account password |
| `ohme_automatic` | Boolean | No | `False` | `ohme_automatic` | Set to `true` to register the Ohme charger with Predbat as a car. Unless Predbat controls the charger (`ohme_control`), the car charging plan is taken from Ohme's own schedule |
| `ohme_control` | Boolean | No | `False` | `ohme_control` | Set to `true` to let Predbat start and stop the charger from its own plan. Requires `ohme_automatic`; released by read only mode |
| `ohme_automatic_octopus_intelligent` | Boolean | No | unset (auto-detect) | `ohme_automatic_octopus_intelligent` | Take the Intelligent car slots from Ohme. Omit the setting entirely to auto-detect it when `ohme_automatic` is on (it is used when the Octopus Intelligent device is the Ohme charger, not when it is the car), or give it `true`/`false` to override. Do not write `auto` - any value other than `true`/`false` is read as true |

---

### myenergi (myenergi)

**Can be restarted:** Yes

#### What it does (myenergi)

Monitors myenergi Zappi EV chargers and Eddi hot water diverters, publishing their status, power and session energy as Predbat entities, and provides send-boost and cancel-boost controls.

Predbat supports both of myenergi's APIs:

- **Direct** (default) — HTTP digest authentication against `director.myenergi.net`, using your hub serial number and an API key you generate yourself. This is the same API the `ha-myenergi` Home Assistant integration uses, and any myenergi owner can set it up today.
- **Cloud OAuth** — the official 3rd party API at `api.s18.myenergi.net`. This needs credentials issued by myenergi through their partner registration process.

#### When to enable (myenergi)

- You have a Zappi or an Eddi and want Predbat to account for their energy use when planning
- You want Predbat to publish sensors for their status, power and session energy
- You want to trigger or cancel a boost from Home Assistant

#### Important notes (myenergi)

- With `myenergi_automatic` on (the default), Predbat sets these `apps.yaml` values for you:
    - `car_charging_energy` — every Zappi's session energy, so charging is subtracted from your house load rather than being learnt as base load. Ensure `switch.predbat_car_charging_hold` is on (it is by default) for that subtraction to take effect
    - `car_charging_planned` — every Zappi's plug status sensor, one entry per car, so Predbat knows when the car is plugged in and due to charge. The regex the `apps.yaml` templates ship for this key matches the third-party `ha-myenergi` integration's entity names, not the ones Predbat publishes, so without this Predbat would fall back to the `car_charging_threshold` heuristic
    - `car_charging_plugged` — every Zappi's `_plugged` binary sensor, one entry per car. It resets the [manual car SoC](car-charging.md#predbat-led-charging) when the car is unplugged, and lets Predbat track the SoC of a car with no `car_charging_soc`. It reads `unavailable` rather than `off` when the plug state is not known or is a fault, so a dropout does not reset the car
    - `car_charging_now` — every Zappi's power sensor, one entry per car, so a car counts as charging (or boosting) while its Zappi draws 500W or more. Predbat uses it to hold the house battery while the car charges and to check that Octopus Intelligent dispatches are really charging the car. If you have set `car_charging_now` yourself in `apps.yaml`, Predbat keeps yours
    - `iboost_energy_today` — the first Eddi's session energy (first by serial number). This feeds the iboost model, and it is also subtracted from your historical house load whenever `switch.predbat_iboost_energy_subtract` is on (the default), which happens whether or not iboost itself is enabled
- If you have an Eddi but charge your car with a different make of charger, set `myenergi_automatic_zappi` to `false`. It gates only the Zappi half, so `iboost_energy_today` is still wired from your Eddi while your Zappi contributes no car inputs and does not compete with the charger you actually use. The mirror case — a Zappi owner whose hot water diversion is handled elsewhere — is `myenergi_automatic_eddi: false`, which wires the Zappis but not `iboost_energy_today`. Turning `myenergi_automatic` off instead drops both halves
- Only Zappis that are online get a car. A Zappi that has died or been removed but is still listed on your myenergi account is left out, with a `Zappi ... is offline` warning in the log, so it cannot take car 0 from the Zappi you actually use. On the hub serial and API key connection, a Zappi counts as offline when it reports no plug state. On the OAuth connection, myenergi's own online flag decides
- Auto-configuration runs after the first poll that returns devices, and again whenever the set of online Zappis or the Eddi used for `iboost_energy_today` changes, so a Zappi that dies, comes back or is added, or an Eddi added later, re-wires without a restart. A Zappi that was online keeps its car for 8 hours after it stops reporting, so a Wi-Fi dropout or a myenergi outage does not renumber your cars, and gets it back as soon as it reports again. When each Zappi was last online is saved, so a restart during a dropout does not cost it its car either. A Zappi or Eddi that briefly drops out of myenergi's replies is likewise kept, with its last reading, for up to 8 hours, so one missed reply cannot move `iboost_energy_today` to a different Eddi
- If you set `car_charging_planned` yourself in `apps.yaml`, Predbat logs a note and auto-discovery still wins — remove your entry to silence it
- Predbat's shipped `car_charging_planned_response` list covers the plug states a Zappi reports when the car is connected, including `ev ready to charge`. If you maintain your own list, add that value or Predbat will treat a car that is plugged in and waiting as not planned to charge
- Boosting a Zappi is only accepted by myenergi while it is in Eco or Eco+ mode
- Set `myenergi_enable_controls` to `false` for monitor-only operation — the boost switches are still published but stop responding

#### Configuration Options (myenergi)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `auth_method` | String | No | `direct` | `myenergi_auth_method` | `direct` (local digest API) or `oauth` (official cloud API) |
| `hub_serial` | String | No | - | `myenergi_hub_serial` | Hub serial number — required when `auth_method` is `direct`. It is the API login rather than a device filter, so it cannot default to all devices; one serial reads every device on the account. With no hub, use the serial the API key was generated against |
| `api_key` | String | No | - | `myenergi_api_key` | API key generated at myaccount.myenergi.com — required when `auth_method` is `direct` |
| `key` | String | No | - | `myenergi_key` | OAuth access token, cloud transport |
| `token_hash` | String | No | - | `myenergi_token_hash` | OAuth refresh token hash, used to refresh `key` automatically. At least one of `key` or `token_hash` is required when `auth_method` is `oauth` |
| `token_expires_at` | String | No | - | `myenergi_token_expires_at` | OAuth access token expiry, used to trigger a refresh |
| `automatic` | Boolean | No | true | `myenergi_automatic` | Set to `false` to stop Predbat wiring the device sensors into `car_charging_energy`, `car_charging_planned`, `car_charging_plugged`, `car_charging_now` and `iboost_energy_today` automatically |
| `automatic_zappi` | Boolean | No | true | `myenergi_automatic_zappi` | Set to `false` to wire only the Eddi half of the automatic configuration, leaving your Zappis out of `car_charging_energy`, `car_charging_planned`, `car_charging_plugged`, `car_charging_now` and `car_charging_power`. Separate from `automatic` because the Zappi half registers a car |
| `automatic_eddi` | Boolean | No | true | `myenergi_automatic_eddi` | Set to `false` to wire only the Zappi half of the automatic configuration, leaving your Eddi out of `iboost_energy_today`. Separate from `automatic` so either device kind can be excluded on its own |
| `enable_controls` | Boolean | No | true | `myenergi_enable_controls` | Set to `false` for monitor-only operation |
| `poll_seconds` | Integer | No | 60 | `myenergi_poll_seconds` | Poll interval in seconds, rounded to the nearest whole multiple of 60, minimum 60 and maximum 1800 (a longer gap would make Predbat's own health check report the component as failed) |
| `zappi_control` | Boolean | No | false | `myenergi_zappi_control` | Set to `true` to let Predbat drive your Zappi from its car charging plan — see [Zappi charge control](#zappi-charge-control-myenergi) |

The component only starts when at least one of `myenergi_api_key`, `myenergi_key` or `myenergi_token_hash`
is set. That test is a plain any-of and does not look at `myenergi_auth_method`, so a credential belonging
to the transport you did not select still starts the component — it then logs which setting is missing
rather than failing silently.

Example for the direct transport:

```yaml
myenergi_hub_serial: '12345678'
myenergi_api_key: !secret myenergi_api_key
```

#### How to get your API key (myenergi)

1. Sign in at <https://myaccount.myenergi.com>.
2. Open **Advanced** then **API Key**.
3. Generate a key for your hub and copy it.
4. Your hub serial number is printed on the hub and shown in the myenergi app. If you have no hub, use the serial of the device
   acting as one — the Zappi or Eddi you generated the key against. Either way a single serial is enough, because it is the
   login for the account rather than a choice of which device to read: Predbat discovers every Zappi and Eddi behind it.

#### Published entities (myenergi)

Per Zappi (`{sn}` is the device serial number):

- `sensor.predbat_myenergi_zappi_{sn}_status`, `_mode`, `_plug_status`, `_power`, `_session_energy`
- `binary_sensor.predbat_myenergi_zappi_{sn}_charging`, `_plugged`
- `switch.predbat_myenergi_zappi_{sn}_boost`, `number.predbat_myenergi_zappi_{sn}_boost_energy`

Per Eddi:

- `sensor.predbat_myenergi_eddi_{sn}_status`, `_power`, `_session_energy`, `_temp_1`, `_temp_2`
- `switch.predbat_myenergi_eddi_{sn}_boost`, `number.predbat_myenergi_eddi_{sn}_boost_minutes`

The Eddi temperature sensors are only published when a probe is connected.

#### Controls (myenergi)

Turning a boost switch on sends a boost of the amount selected on the companion number entity — kWh for a Zappi, minutes for an Eddi. Turning it off cancels the boost. The switch state is read back from the device, so a boost started or stopped in the myenergi app is reflected here too.

myenergi only accepts a Zappi boost while the charger is in Eco or Eco+ mode. Predbat checks that one condition before calling, and logs a warning instead. Every other reason a boost can be refused — an Eddi already at its maximum tank temperature, for instance — is only discovered from myenergi's reply, so Predbat issues the call and logs `myenergi: control failed` when it comes back refused. The switch reverts to the device's real state on the next poll either way.

Not implemented in this release: priority, minimum green level, phase setting, and charging schedules. These exist on the transport interface as reserved methods, ready for a later release, and nothing in Predbat calls them — there is no entity or service that can reach them, so there is nothing for you to try. If a future release wires one up before it is implemented, it warns once per control rather than failing silently. Super schedules, managed mode and Libbi batteries are out of scope entirely for this release; the component only supports Zappi and Eddi devices and does not expose any control surface for them.

#### Zappi charge control (myenergi)

With Zappi control on, Predbat drives your Zappi from the car charging plan it has already worked out, instead of you scheduling the charge on the Zappi itself. It is off unless you set `myenergi_zappi_control: true`.

Inside a planned charging window Predbat puts the Zappi in **Fast**, and outside one it puts it in **Stopped**. Fast is used because the window was chosen for its electricity rate rather than for sunshine — Eco or Eco+ would only charge from surplus, and the car would not get what the plan assumed.

Each Zappi follows its own car. Online Zappis are matched to cars in serial number order, the same order `car_charging_energy` and `car_charging_planned` are wired in, so your first online Zappi follows car 0's plan, your second follows car 1's, and so on. An offline Zappi is skipped, as described under "Important notes (myenergi)" above.

Predbat re-checks the Zappi every minute. If the mode is changed in the myenergi app while Predbat is in control, it is put back — otherwise control would drift away silently.

##### The control switch

A `switch.predbat_myenergi_zappi_control` entity appears once Zappi control is on. It starts **on**, and turning it off hands your Zappi back without editing `apps.yaml`. The setting is remembered across restarts, so a restart will not quietly take control back.

##### When Predbat hands the Zappi back

Predbat releases the Zappi when the control switch is turned off, or when Predbat itself is put in read only mode. Releasing restores the mode the Zappi was in before Predbat first changed it, which is remembered across restarts, falling back to **Eco+** when there is nothing saved. It deliberately does not simply stop sending commands, because Predbat may have left the Zappi Stopped and walking away would leave the car unable to charge.

##### Two things to expect

Charge control needs `myenergi_automatic` and `myenergi_automatic_zappi`, because it is that configuration which establishes which Zappi belongs to which car. It also needs `myenergi_enable_controls`. If any of them is off, Predbat logs which one and leaves the Zappi alone.

While Predbat is in control the Zappi is in Fast or Stopped, and myenergi only accepts a boost in Eco or Eco+ — so the manual boost switch will refuse for as long as control is on. Turn the control switch off if you want to boost by hand.

Outside a planned window the Zappi is Stopped, which means it will not divert surplus solar to the car either. If you would rather keep solar diversion, leave `myenergi_zappi_control` off and let the Zappi run its own modes.

#### Holding a charger off for an export (myenergi)

With **car_charging_cancel_for_export** on, Predbat holds a Zappi off for a slot the plan cancels for an export, including a car Octopus Intelligent charges and with `myenergi_zappi_control` off. It needs `myenergi_automatic` with the Zappi and `myenergi_enable_controls`. It sets the Zappi to Stopped from 5 minutes before the slot, and puts back the mode it had at the end - Eco+ in place of Fast, which would start a grid charge outside a dispatch. A Zappi you had Stopped stays Stopped. This has not been tested with Octopus Intelligent on real hardware; see [Holding the charger off](car-charging.md#holding-the-charger-off).

#### Known limitation (myenergi)

The session energy sensors reset to zero when a charging or heating session ends. Predbat expects that: it treats these sensors as incrementing counters and rebases the series whenever it sees one reset, so both the per-minute load subtraction and the daily `iboost_today` total come out right across any number of sessions in a day.

The one case it cannot see is a small session. A drop of less than 1 kWh is smoothed over as a dip in the data rather than treated as a reset, so a session that finishes below roughly 1 kWh — a short top-up, or a brief Eddi diversion — can be missed and its energy left out of the day's figures. A reading of zero between the sessions does not help, because the dip is smoothed away before the reset is looked for. That applies equally to `car_charging_energy` and to `iboost_today`. In practice it is a fraction of a kWh, and the planner mostly cares about the larger sessions, but the daily totals can read slightly low if your Zappi or Eddi does a lot of very short sessions.

#### Testing your configuration (myenergi)

You can test either transport independently of Predbat:

```bash
cd /app_configs/6adb4f0d_predbat
python3 myenergi.py --hub-serial YOUR_HUB_SERIAL --api-key YOUR_API_KEY
```

Add `--boost zappi` or `--boost eddi` (with `--amount`) to send a test boost, or `--cancel-boost zappi`/`--cancel-boost eddi` to cancel one. Use `--token` in place of `--hub-serial`/`--api-key` to test the cloud OAuth transport instead.

To try the charge control commands against a real Zappi without enabling the feature, `--start-charge` puts it in Fast exactly as a planned window does, `--stop-charge` puts it in Stopped as being outside one does, and `--release` puts it back in Eco+ as handing it back does. Run the command again with no action to see the mode that took effect.

Note `--stop-charge` leaves the Zappi stopped, so remember to `--release` it afterwards or set the mode you want in the myenergi app.

---

### Wallbox Charger (wallbox)

Talks directly to the Wallbox cloud, so it works with or without Home Assistant. It monitors every charger on your Wallbox account, can register them with Predbat as cars, and can pause and resume them from Predbat's car charging plan.

#### Setting it up (wallbox)

1. You need the email address and password of your Wallbox account, the ones you use in the Wallbox app or at <https://my.wallbox.com>. Predbat signs in with a password, so an account that only signs in through Google or Apple needs a password set first.
2. Put the two values in `secrets.yaml`:

    ```yaml
    wallbox_username: "you@example.com"
    wallbox_password: "your-wallbox-password"
    ```

3. Add the component to `apps.yaml`:

    ```yaml
      wallbox_username: !secret wallbox_username
      wallbox_password: !secret wallbox_password
    ```

4. Restart Predbat. Within a minute the entities below appear for every charger on the account, and the log shows the **car_charging_** settings Predbat has made for you. If sign in fails, the log says `wallbox: sign in failed` and the component shows as failed.
5. Decide who controls charging:

    - **Monitoring only** (the default). Predbat sees the charger and removes car charging from its house load, but something else decides when the car charges: the Wallbox app's schedule, your car, or your energy supplier.
    - **Predbat-led charging.** Add `wallbox_control: True` and Predbat pauses and resumes the charger from its own car charging plan. See [Predbat-led charging](#predbat-led-charging-wallbox) below.
    - **Octopus Intelligent Go, or any other OCPP backend.** A charger an OCPP backend runs is left to it whatever `wallbox_control` says. If instead Octopus drives your car (a Volkswagen or BMW linked to Octopus, say), Predbat leaves the Wallbox alone by default, and in expert mode **switch.predbat_octopus_intelligent_charger_follows_car** has it let the car charge only during Octopus's dispatches. See [Octopus Intelligent and charger control](car-charging.md#octopus-intelligent-and-charger-control).

If you previously pointed **car_charging_energy**, **car_charging_planned** or **car_charging_now** at the Home Assistant Wallbox integration's sensors, you can remove those lines: with `wallbox_automatic` on, Predbat uses its own Wallbox entities and logs a note when it replaces a setting of yours.

#### Trying it from the command line (wallbox)

You can check your credentials and see exactly what Predbat would publish without changing your configuration. From the `apps/predbat` directory:

```bash
python3 wallbox.py --username you@example.com
```

It asks for your Wallbox password, so the password never appears in your shell history. For a script you can pass `--password` instead. It then signs in, runs one cycle and prints every entity, the **car_charging_** settings it would make, and a summary line per charger. Add `--raw` to print each charger's full status as Wallbox sends it, which is the most useful thing to attach to a bug report; remove serial numbers and names first.

To try a control by hand, add one of `--pause`, `--resume`, `--resume-schedule`, `--lock`, `--unlock`, `--max-current <amps>` or `--eco-smart <off|eco_mode|full_solar>`, with `--charger <id>` to choose a charger other than the first. The charger's state is printed again a few seconds later so you can see whether it took effect.

`--ocpp <on|off>` connects the charger to its OCPP backend or hands it to the Wallbox cloud, then prints the connection type and `connectionStatus` (4 is connected); the password is never printed.

`--force-hold <minutes>` runs the force hold described under [Holding a charger off for an export](#holding-a-charger-off-for-an-export-wallbox) by hand: it switches on **car_charging_cancel_for_export**, publishes one cancelled window of that length for the chosen charger and then polls every 30 seconds, printing the charger and the hold, until the charger is handed back. Press Ctrl-C once to end the window early and hand the charger back; Predbat keeps polling until the hand-back is confirmed, which can take a few minutes. A second Ctrl-C gives up, and a process that is killed cannot hand back (nothing is saved between runs), so if the charger is left off OCPP run `--ocpp on`. Try it with the car plugged in but outside an Octopus dispatch first.

#### What it publishes (wallbox)

For each charger, with `<id>` being the Wallbox charger id:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_wallbox_<id>_status` | Charger status, e.g. `Charging`, `Paused`, `Waiting for car demand`, `Ready`. Its `operation_mode` attribute reads `ocpp` when an OCPP backend, such as Octopus for Intelligent Octopus Go, is running the charger. The `timezone`, `country` and `zipcode` attributes give the charger's location as set in the Wallbox app. `software_version`, `software_latest_version` and `software_update_available` show the installed firmware and whether Wallbox has a newer one |
| `sensor.predbat_wallbox_<id>_power` | Charging power in W |
| `sensor.predbat_wallbox_<id>_session_energy` | Energy added in the current session in kWh; resets with each session |
| `binary_sensor.predbat_wallbox_<id>_connected` | On while a car is plugged in |
| `binary_sensor.predbat_wallbox_<id>_plugged` | On while a car is plugged in, off only when the status is `Ready` or `Locked` with no car, and `unavailable` for `Disconnected`, an error, an update or a status that is not known |
| `binary_sensor.predbat_wallbox_<id>_charging` | On while the car is charging |
| `switch.predbat_wallbox_<id>_charging` | Turn off to pause charging, on to resume a paused session |
| `switch.predbat_wallbox_<id>_locked` | Lock or unlock the charger |
| `switch.predbat_wallbox_<id>_ocpp` | Connect the charger to its OCPP backend (on) or hand it back to the Wallbox cloud (off) |
| `number.predbat_wallbox_<id>_max_charging_current` | Maximum charging current in A |
| `select.predbat_wallbox_<id>_eco_smart` | Eco-Smart mode: `off`, `eco_mode` or `full_solar`. Only on chargers with Eco-Smart |

Each entity's friendly name includes the name you gave the charger in the Wallbox app, for example `Wallbox Garage Power`, so two chargers are easy to tell apart. The entity ids use the charger id, which does not change if you rename the charger.

Wallbox chargers cannot report the car's state of charge, so there is no battery sensor.

A charger run by an OCPP backend is held locked by that backend, and unlocking it from Predbat or the Wallbox app has no effect: the controls below will not work on it, and the backend decides when the car charges.

A locked charger cannot be paused or resumed: Wallbox refuses both. Predbat therefore does not send them while the charger is locked, and logs a warning asking you to unlock it with `switch.predbat_wallbox_<id>_locked` or in the Wallbox app. Wallbox can also refuse a control for other reasons, such as a resume with nothing paused, or an account without admin rights over the charger. When that happens Predbat logs a warning with the reason Wallbox gave, and monitoring carries on.

#### Automatic configuration (wallbox)

With `wallbox_automatic` on (the default), Predbat sets **car_charging_energy**, **car_charging_planned**, **car_charging_plugged**, **car_charging_power** and **car_charging_now** to the Wallbox entities, and raises **num_cars** to the number of chargers. Chargers are taken in numeric order of their id, so the charger with the lowest id is car 0. A charger added to the account while Predbat is running becomes the next car. A **car_charging_now** you have set yourself is kept.

Predbat does not set **car_charging_soc**. If you want Predbat to plan to a target charge level, set it from your car's own integration.

#### Predbat-led charging (wallbox)

Set `wallbox_control: True` to let Predbat pause and resume each charger from its own car charging plan. It needs `wallbox_automatic`. While it is active Predbat publishes `switch.predbat_wallbox_control`, which you can turn off to hand the chargers back at any time; read only mode does the same.

- Inside a planned car charging slot a paused charger is resumed.
- Outside a slot a charging charger is paused.
- When control is released, any charger Predbat paused is resumed and returned to its own Wallbox schedule. This includes after a restart, and after `wallbox_control` is turned off.
- `switch.predbat_wallbox_guest_charging` hands the chargers back so a visitor's car can charge - see [Guest charging](car-charging.md#guest-charging).

Things to know:

- Wallbox can only pause a charger once it is charging, so a car plugged in outside a slot draws power until Predbat's next poll (two minutes by default).
- Clear any schedule set in the Wallbox app. A charger that Wallbox is holding in `Scheduled` will not charge in a Predbat slot.
- While Predbat-led charging is on, Predbat resumes a paused charger inside a planned slot even if you paused it yourself. Turn `switch.predbat_wallbox_control` off first if you want it to stay paused.
- Predbat-led charging is disabled for a charger run by an OCPP backend (its status sensor's `operation_mode` reads `ocpp`). The backend decides when that charger charges, so Predbat leaves it alone and logs a warning once. Other chargers on the account are still controlled.
- Predbat never unlocks a locked charger, and cannot pause or resume one. While a charger is locked Predbat-led charging leaves it alone and logs a warning once. A charger Predbat had paused is resumed once you unlock it.
- Some cars go to sleep when charging is paused and do not wake when it is resumed. If yours does, Predbat-led charging will not suit it.

#### Holding a charger off for an export (wallbox)

`switch.predbat_wallbox_<id>_ocpp` shows whether the charger is run by an OCPP backend, such as Octopus for Intelligent Octopus Go, and turning it off hands the charger to the Wallbox cloud. Predbat uses the same switch when it holds a charger off.

When **car_charging_cancel_for_export** is on and the plan cancels a car charging slot so the battery can export, Predbat holds that car's charger off for the cancelled slot, starting 5 minutes ahead. This works whoever would otherwise charge the car, Octopus included, and it does not need `wallbox_control`, but it does need `wallbox_automatic`, which is what makes each charger its own car. Telling Octopus to suspend does not stop a Pulsar, so Predbat does what stops it:

- A charger run by an OCPP backend is switched off OCPP first, then paused once it reports it has left OCPP mode. The backend can no longer start the charge.
- Any other charger is paused. One you had already paused is left paused, and is not resumed when the hold ends.
- At the end of the hold, or if the switch is turned off, Predbat goes read only or guest charging is turned on, an OCPP charger is switched back on and its backend restarts the charge by itself; any other charger Predbat paused is resumed and handed back to its own schedule and Eco-Smart, as at the end of Predbat-led charging. The hand-back is retried until the charger confirms it. Reconnecting to OCPP took about 2.5 minutes in testing, and Wallbox can answer the first attempt with an error, which is retried.

Things to know:

- Wallbox's cloud, and the Home Assistant Wallbox integration, can go on showing `Charging` for minutes after the charger has stopped. Predbat reads the charger afresh each cycle during a hold and tolerates this, but the sensor lags.
- **car_charging_cancel_for_export** is off by default. With it on, the plan cancels a slot only when the export over it is worth more than buying the car's energy back (at least a full-rate charge for the slot) at 1.1 times the peak import rate, which in practice means events such as saving sessions, so most days nothing is held. With **car_charging_cancel_export_rate** set, a slot under a high enough export rate can be cancelled on an ordinary day, see [Cancelling for a high export rate](car-charging.md#cancelling-for-a-high-export-rate). The cancelled slots are listed in the `cancelled_for_export` attribute of the car's slot sensor; see [Cancelling a car slot for an export](car-charging.md#cancelling-a-car-slot-for-an-export).
- While Predbat is in read only mode or guest charging is on, the plan does not count the car as one a Wallbox can hold, so its slots are not cancelled unless Predbat leads its charging.
- A car that is unplugged is not held, and nor is one while guest charging is on.

#### Configuration Options (wallbox)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | Yes | - | `wallbox_username` | Your Wallbox account email address |
| `password` | String | Yes | - | `wallbox_password` | Your Wallbox account password |
| `automatic` | Boolean | No | `True` | `wallbox_automatic` | Register the chargers with Predbat as cars |
| `wallbox_control` | Boolean | No | `False` | `wallbox_control` | Let Predbat pause and resume the chargers from its own plan. Requires `wallbox_automatic`; released by read only mode |
| `poll_seconds` | Integer | No | `120` | `wallbox_poll_seconds` | How often to poll Wallbox, 60 to 1800, in steps of 60 |

---

### Hypervolt Charger (hypervolt)

Talks directly to the Hypervolt cloud, so it works with or without Home Assistant. It monitors every charger on your Hypervolt account, can register them with Predbat as cars, and can stop and start them from Predbat's car charging plan.

Hypervolt publishes no API. This component uses the one the community [Home Assistant Hypervolt integration](https://github.com/gndean/home-assistant-hypervolt-charger) uses, so a change on Hypervolt's side can break both.

#### Setting it up (hypervolt)

1. You need the email address and password of your Hypervolt account, the ones you use in the Hypervolt app.
2. Put the two values in `secrets.yaml`:

    ```yaml
    hypervolt_username: "you@example.com"
    hypervolt_password: "your-hypervolt-password"
    ```

3. Add the component to `apps.yaml`:

    ```yaml
      hypervolt_username: !secret hypervolt_username
      hypervolt_password: !secret hypervolt_password
    ```

4. Restart Predbat. Within a minute the entities below appear for every charger on the account, and the log shows the **car_charging_** settings Predbat has made for you. If sign in fails, the log says `hypervolt: sign in failed` and the component shows as failed.
5. Decide who controls charging:

    - **Monitoring only** (the default). Predbat sees the charger and removes car charging from its house load, but the Hypervolt app's schedule, your car or your energy supplier decides when the car charges.
    - **Predbat-led charging.** Add `hypervolt_control: True` and Predbat stops and starts the charger from its own car charging plan. See [Predbat-led charging](#predbat-led-charging-hypervolt) below.
    - **Octopus Intelligent Go.** What `hypervolt_control` does depends on whether Octopus drives your Hypervolt or your car. If the Hypervolt is your Intelligent device, Predbat leaves it to Octopus - provided Predbat can tell, which needs Predbat's own Octopus or Kraken component: with the Octopus Energy integration, or while the component is still finding your devices after a restart, `hypervolt_control: True` is taken to mean the Hypervolt is not the Octopus device, so leave it off if it is. If your car is (a Volkswagen or BMW linked to Octopus, say), Predbat leaves the Hypervolt alone by default, and in expert mode **switch.predbat_octopus_intelligent_charger_follows_car** has it let the car charge only during Octopus's dispatches. See [Octopus Intelligent and charger control](car-charging.md#octopus-intelligent-and-charger-control).

If you previously pointed **car_charging_energy**, **car_charging_planned** or **car_charging_now** at the Home Assistant Hypervolt integration's sensors, you can remove those lines and the start/stop automation: with `hypervolt_automatic` on, Predbat uses its own Hypervolt entities and logs a note when it replaces a setting of yours.

#### Trying it from the command line (hypervolt)

From the `apps/predbat` directory:

```bash
python3 hypervolt.py --username you@example.com --raw
```

It asks for your Hypervolt password, so the password never appears in your shell history. It signs in, connects to every charger, listens for 20 seconds (`--wait` changes this) and prints a summary line per charger. `--raw` prints every message sent and received, with your access token hidden, which is the most useful thing to attach to a bug report; remove charger ids and names first.

To try a control by hand, add one of `--stop`, `--start`, `--max-current <amps>` or `--mode <boost|eco|super_eco|super_eco_battery_safe>`, with `--charger <id>` to choose a charger other than the first.

#### What it publishes (hypervolt)

For each charger, with `<id>` being the Hypervolt charger id:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_hypervolt_<id>_status` | `charging`, `connected` (a car is plugged in), `stopped` (charging has been stopped, by you or by Predbat), `disconnected` or `unknown`. Attributes give the model, name, firmware, charge mode details, the raw `release_state` and `pilot_status`, the lock state, and `stale`, which is true when the charger has sent nothing for four minutes |
| `sensor.predbat_hypervolt_<id>_power` | Charging power in W |
| `sensor.predbat_hypervolt_<id>_session_energy` | Energy added in the current session in kWh. Where the charger sends a session id (V2) it keeps the last session's value until the next session starts, rather than going `unknown`. A charger on the V3 API sends no session id and reports 0 when charging stops (seen on a Home 3 Pro, firmware 4009), so on the V3 API any reading below the held value starts a new session and the sensor returns to 0 at a stop. After Predbat restarts it reads `unavailable` until the charger next reports the session's energy (on an idle charger that sends nothing, until its next charge), rather than 0, so a restart part-way through a charge doesn't count the session's energy twice |
| `binary_sensor.predbat_hypervolt_<id>_connected` | On while a car is plugged in. A charger that has not yet reported its cable since Predbat started shows on while charging and `unavailable` otherwise |
| `binary_sensor.predbat_hypervolt_<id>_plugged` | The cable alone: on or off from the charger's report, `unavailable` until it has reported |
| `binary_sensor.predbat_hypervolt_<id>_charging` | On while the car is charging |
| `switch.predbat_hypervolt_<id>_charging` | Turn off to stop charging, on to let the charger charge again. With Predbat-led charging on, Predbat sets it from its plan within a minute |
| `number.predbat_hypervolt_<id>_max_charging_current` | Maximum charging current, 6 to 32 A |
| `select.predbat_hypervolt_<id>_charge_mode` | Charge mode: `boost`, `eco` or `super_eco`, plus `super_eco_battery_safe` on chargers that offer it |

Each entity's friendly name includes the name you gave the charger, so two chargers are easy to tell apart. The entity ids use the charger id, which does not change.

A Hypervolt cannot report the car's state of charge, so there is no battery sensor.

Hypervolt 2.0 chargers on older firmware cannot report a car that is plugged in but not charging, so their `_connected` sensor is on only while they charge. See [Hypervolt direct integration](car-charging.md#hypervolt-car-charger-direct-integration) for what to do about it.

#### Automatic configuration (hypervolt)

With `hypervolt_automatic` on (the default), Predbat sets **car_charging_energy**, **car_charging_planned**, **car_charging_plugged**, **car_charging_power** and **car_charging_now** to the Hypervolt entities, and raises **num_cars** to the number of chargers. Chargers are taken in numeric order of their id, so the charger with the lowest id is car 0. A charger added to the account while Predbat is running becomes the next car. A **car_charging_now** you have set yourself is kept.

Predbat does not set **car_charging_soc**. If you want Predbat to plan to a target charge level, set it from your car's own integration.

#### Predbat-led charging (hypervolt)

Set `hypervolt_control: True` to let Predbat stop and start each charger from its own car charging plan. It needs `hypervolt_automatic`. While it is active Predbat publishes `switch.predbat_hypervolt_control`, which you can turn off to hand the chargers back at any time; read only mode does the same.

- Inside a planned car charging slot, a stopped charger is let charge again.
- Outside a slot, a charger with a car plugged in is stopped, whether or not the car has started charging, so a car plugged in outside a slot is stopped within a minute.
- When control is released, every charger Predbat stopped is let charge again, which hands it back to its own charge mode and schedule. A charger Predbat stopped is also let charge again when the car is unplugged, so the next car is not held.
- `switch.predbat_hypervolt_guest_charging` hands the chargers back so a visitor's car can charge - see [Guest charging](car-charging.md#guest-charging).
- Keep the Hypervolt app closed while Predbat is in control. Opening it re-applies the charger's settings and can stop or start a charge, which Predbat then puts back.
- A charger Predbat has stopped reads as connected until it reports otherwise, so its car keeps its plan and is started in the next slot.

Things to know:

- Put the charger in `boost` mode and turn off any schedule in the Hypervolt app. A schedule makes the charger wait for its own times even inside a Predbat slot, and the Eco modes only charge from spare solar.
- While Predbat-led charging is on, Predbat follows its plan over the charge switch: it lets a stopped charger charge inside a planned slot even if you stopped it yourself, and stops a car you started outside a slot within a minute. Turn `switch.predbat_hypervolt_control` off first if you want to stop or start the charger by hand.
- Some cars go to sleep when charging is stopped and do not wake when it is allowed again. If yours does, Predbat-led charging will not suit it.

#### Holding a charger off for an export (hypervolt)

With **car_charging_cancel_for_export** on, Predbat holds a Hypervolt off for a slot the plan cancels for an export, including a car Octopus Intelligent charges and with `hypervolt_control` off. It needs `hypervolt_automatic`, which ties each charger to its car. It stops the charger from 5 minutes before the slot, and lets it charge again at the end only if Predbat stopped it. This has not been tested with Octopus Intelligent on real hardware; see [Holding the charger off](car-charging.md#holding-the-charger-off).

#### Configuration Options (hypervolt)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | Yes | - | `hypervolt_username` | Your Hypervolt account email address |
| `password` | String | Yes | - | `hypervolt_password` | Your Hypervolt account password |
| `automatic` | Boolean | No | `True` | `hypervolt_automatic` | Register the chargers with Predbat as cars |
| `hypervolt_control` | Boolean | No | `False` | `hypervolt_control` | Let Predbat stop and start the chargers from its own plan. Requires `hypervolt_automatic`; released by read only mode |

---

### Fox ESS API (fox)

**Can be restarted:** Yes

#### What it does (fox)

Integrates with Fox ESS inverters for monitoring and controlling Fox ESS battery systems. Similar to GivEnergy Cloud Direct, but for Fox ESS equipment.

#### When to enable (fox)

- You have a Fox ESS inverter
- You want direct API control of your Fox system
- You have your Fox ESS API key

#### Important notes (fox)

- Requires Fox ESS Cloud account and API key
- With `fox_automatic: true`, Fox configures its inverters through discovery, as GE Cloud does (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)). Each Fox device with a battery, the scheduler and a capacity is one Predbat inverter. An inverter you configured by hand in `apps.yaml` keeps its slot: if you moved from the Fox Modbus template to Fox Cloud, remove the old `FoxESS` inverter from `apps.yaml`, or the same inverter is counted and driven twice. Predbat logs a warning naming that slot
- A Fox device with PV and no battery is counted in `pv_today` and `pv_power` when some Fox battery inverter has no PV of its own, or when Fox has no battery inverter at all (Fox solar beside another make's battery, whether discovery or `apps.yaml` configures that battery). A Fox battery inverter that sees its own PV usually meters such a PV inverter already, so it is not counted twice
- A third-party generator a Fox inverter meters (its CT2 readings) is counted alongside the inverter's own PV
- Settings Fox does not configure, such as `battery_charge_today`, `battery_discharge_today` or `inverter_mode`, keep the value you set in `apps.yaml`. With more than one Fox inverter, give a list with one entry per inverter: a single value (not a list) is kept for the first inverter only, and the others fall back to Predbat's default (see [Settings a record does not bind](discovery-catalogue.md#automatic-configuration))
- When no Fox device has a battery, the scheduler and a capacity, Fox configures no inverter. If every Fox device is solar only, beside another make's battery, that is expected and logged as Info; otherwise Fox logs a warning. Predbat runs as long as another source, or `apps.yaml`, configures an inverter; otherwise it stops with its own "inverter_type is not set" error
- With `fox_automatic: true` the inverter's model now sets Predbat's `inverter_hybrid`: off for an AC1 or AC3, on for an H1, H3 or KH, and left alone for any other model or when the two model fields (`deviceType`, `productType`) disagree (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself

#### Configuration Options (fox)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | Yes | - | `fox_key` | Your Fox ESS API key |
| `automatic` | Boolean | No | false | `fox_automatic` | Set to `true` to automatically configured Predbat to use the Fox inverter (no manual `apps.yaml` updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `fox_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to leave `pv_power` and `pv_today` exactly as `apps.yaml` has them: Fox adds none of its PV entities to them. Useful for AC-coupled setups where PV is measured independently and Fox Cloud reports zero/absent PV data |
| `poll_seconds` | Integer | No | `300` | `fox_poll_seconds` | How often to fetch live (real time) data such as battery SoC and power flows, in seconds, rounded to the nearest whole minute, minimum 60 and maximum 1800. See [Polling interval](#polling-interval-fox) |

#### Polling interval (fox)

Predbat fetches the live data from Fox Cloud every 5 minutes by default. Fox Cloud itself only receives new data from the inverter about every 5 minutes, and the two cycles are not in step, so a reading can be close to 10 minutes old by the time Predbat uses it. On a large battery charging or discharging at high power that can put the reported SoC several percent behind the inverter. Setting `fox_poll_seconds` lower, for example to `120`, picks up each Fox Cloud update sooner:

```yaml
  fox_poll_seconds: 120
```

Only the live data follows this setting. Device settings and the scheduler are still read every hour, production totals every 15 minutes, and the device list and details once a day.

Each live poll is one request per inverter, so 2-minute polling raises that from 12 to 30 requests per inverter per hour. Fox Cloud limits how many API calls an account can make, so check your own headroom before going lower, especially with several inverters. Predbat logs its own request rate every minute (`Fox: API usage: ...`) and stops retrying failed requests while that rate is above 60 an hour. Polling faster than once every 5 minutes cannot make the data any fresher than Fox Cloud's own upload interval.

---

### Tesla Powerwall Teslemetry API (teslemetry)

**Can be restarted:** Yes

!!! warning "Beta"
    This component is in **beta** and under active development. It is not yet recommended for general use - expect issues and please report them on GitHub. For a proven setup today, use the [manual Home Assistant integration](inverter-setup.md#manual-configuration-via-home-assistant-integrations) instead.

#### What it does (teslemetry)

Integrates a Tesla Powerwall via the [Teslemetry](https://teslemetry.com) REST API (which mirrors Tesla Fleet API paths, so a direct Fleet API connection works by changing the base URL). Publishes live power flows, SOC and daily energy sensors, and exposes fox-style charge/discharge window entities that Predbat programs directly. Because the Powerwall has no native scheduler, the component translates the programmed windows into operation mode, backup reserve, grid-charging and export-rule commands each cycle, including the export tariff-trick needed to force the Powerwall to export.

#### When to enable (teslemetry)

- You have a Tesla Powerwall (developed against Powerwall 3)
- You want Predbat to control charging and export directly via the Tesla cloud
- You have a Teslemetry subscription and API token (or Tesla Fleet API access)

#### Important notes (teslemetry)

- Export freeze is not supported by the Powerwall hardware and is disabled automatically
- The Powerwall has no charge/discharge rate control. With `automatic` on, the limits Predbat plans with come from the site's own `site_info`: the discharge rate and AC limit from the nameplate power, the export limit from the site's metered export limit (0 meaning no export), and the charge limit as 5 kW per battery unit, expansion packs included, capped at the nameplate power. A `soc_max`, `battery_rate_max`, `inverter_limit`, `inverter_limit_charge` or `export_limit` set in `apps.yaml` takes precedence over the value from the device
- With `automatic` on, Predbat's discovery sets `inverter_hybrid` (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)): on for a Powerwall 3, whose solar on its own DC inputs shares the Powerwall's AC nameplate with the battery, and off for a Powerwall 2, other AC-coupled Powerwall or a model it does not recognise, whose solar is inverted separately. The component no longer writes the switch itself. `site_info` cannot tell a Powerwall 3 with its own solar apart from one installed beside an existing solar inverter, so set `teslemetry_hybrid: false` in the second case (or `true` to force it on). A value you set by hand is put back on the next changed report (including after every restart); set `teslemetry_hybrid`, or [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) above it, to manage it yourself
- With `automatic` on, `battery_min_soc` is set to 0%, the lowest backup reserve a Powerwall accepts (the percentage Tesla reports already hides the buffer it keeps below 0%). `input_number.predbat_set_reserve_min` keeps its 4% default, but you can now lower it to 0% without Predbat raising it straight back to 4%. A `battery_min_soc` you set yourself in `apps.yaml` is kept rather than replaced
- Tesla's installer-level export permission (Tesla One > Settings > Import & Export Limits) defaults to Solar Only and cannot be changed over the API. A Powerwall left at Solar Only accepts every export command and then only covers the house load. The component reads it from `site_info` (`components.net_meter_mode`, which reads `battery_ok` when battery export is allowed) and publishes `binary_sensor.predbat_teslemetry_battery_export_permitted`. With `automatic` on, Predbat stops planning export windows while it reads `off` and logs a warning saying what to ask the installer. The permission is re-read every hour, so the restriction lifts by itself once the installer sets it to "Solar and Battery". Tesla does not document the field, so set `teslemetry_battery_export: true` if your site does export battery energy despite the warning (or `false` to stop export planning)
- When enabled (and Predbat is not read-only) the component owns the device tariff. By default (`tbc_control` on) it pushes a control-signal tariff over the committed charge and export windows so Tesla's Time-Based Control runs the charge at full rate. When neither window is in that tariff it is a flat 50p, which gives Time-Based Control no reason to cover house load, so the Powerwall is put in Self-Powered mode until a window is committed - expect the Tesla app to move between the two modes during the day. With `tbc_control` set to `false` it instead publishes Predbat's real import/export rates (quantised into a few time-of-use bands) so they show correctly in the Tesla app, with a synthetic high-price `ON_PEAK` band over the committed discharge window to drive export
- Export start/stop is driven each cycle by the operation-mode and export-rule commands; to conserve Teslemetry's monthly API-call budget the tariff is pushed only when it actually changes (the committed windows, or with `tbc_control` off the rates), plus once every two hours with the forced re-assert of the device state, so a tariff the Powerwall has silently dropped is put back
- The four diagnostic control entities (operation mode, backup reserve, grid charging, allow export) mirror the emulator's asserted state; any manual change made to them is re-asserted away within about a minute while Predbat is not read-only
- Every hour, and once 5 minutes after Predbat starts, the component re-reads the Powerwall's own backup reserve, operation mode, export rule and grid-charging setting from `site_info`. If one differs from what Predbat last set - changed outside Predbat (in the Tesla app, by a home automation, or by a previous Predbat process still running while a new one starts), or not taken by the Powerwall - Predbat logs a warning and sets its own value again in the same cycle. A reserve left above the battery's charge would otherwise block every planned export until the two-hourly re-assert. If the Powerwall keeps reporting the same different value after Predbat has set it again, Predbat leaves it to that two-hourly re-assert rather than sending the command every hour

#### Configuration Options (teslemetry)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | Yes | - | `teslemetry_key` | Bearer token. In `api_key` mode this is your static Teslemetry token; in `oauth` mode it is the Tesla Fleet API access token (refreshed automatically) |
| `site_id` | String or String List | No | First account site | `teslemetry_site_id` | Optional Tesla energy site id (or list of ids) to filter the sites discovered from the account; leave unset to use the first site on the account automatically |
| `base_url` | String | No | `https://api.teslemetry.com` | `teslemetry_base_url` | REST base URL; for direct Fleet API set this to your regional Fleet endpoint (e.g. `https://fleet-api.prd.eu.vn.cloud.tesla.com`) |
| `automatic` | Boolean | No | false | `teslemetry_automatic` | Set to `true` to automatically configure Predbat to use the Powerwall (no manual apps.yaml inverter settings required) |
| `tbc_control` | Boolean | No | true | `teslemetry_tbc_control` | Drive the Powerwall through Tesla's Time-Based Control with a control-signal tariff (full-rate charging); set to `false` for the real-rate tariff and reserve-driven charging - see [Teslemetry component (beta)](inverter-setup.md#teslemetry-component-beta) for what it does and its known limitation |
| `hybrid` | Boolean | No | unset (auto) | `teslemetry_hybrid` | Override Predbat's `inverter_hybrid` setting with `automatic` on. Leave unset to have it on for a Powerwall 3 and off otherwise; set `false` for a Powerwall 3 whose solar is on a separate inverter |
| `battery_export` | Boolean | No | unset (auto) | `teslemetry_battery_export` | Override whether the Powerwall is treated as permitted to export battery energy. Leave unset to decide from `site_info`'s `net_meter_mode`; set `true` if your site exports battery energy although Predbat warns that it is not permitted |
| `auth_method` | String | No | `api_key` | `teslemetry_auth_method` | `api_key` (static Teslemetry token) or `oauth` (direct Tesla Fleet API). In `oauth` mode the OAuth flow and token refresh are handled for you by predbat.com - the same way the Fox integration works - so `oauth` requires connecting via predbat.com; self-hosted users use `api_key` |

---

### Enphase API (enphase)

**Can be restarted:** Yes

#### What it does (enphase)

Connects Predbat to the Enphase Enlighten cloud for monitoring and battery control of Enphase IQ Battery systems, with no local hardware access required. Predbat logs in through the same web endpoints used by the Enlighten app/web site, publishes monitoring sensors, and can write battery schedules to control charging and discharging.

#### When to enable (enphase)

- You have an Enphase IQ Battery system managed through the Enlighten app
- You want cloud-based monitoring and control without any local integration
- Your Enphase account does not have multi-factor authentication (MFA) enabled

#### Important notes (enphase)

- **EXPERIMENTAL**: this uses the unofficial Enlighten web-app API - there is no official Enphase API with battery control, and Enphase may change it without notice
- Accounts with multi-factor authentication (MFA) enabled are **not supported** - disable MFA on the Enphase account before use
- Predbat controls the battery by writing Enphase schedules: charge windows become charge-from-grid (CFG) schedules with a target SOC, export windows become discharge-to-grid (DTG) schedules, freeze-export windows use restrict-battery-discharge (RBD) schedules, and the reserve is set through the battery profile. Automatic configuration requires a battery and both CFG and DTG support: until the site has them, Enphase logs why and reports an error, retrying with a growing wait (up to about two hours)
- On a successful write, Predbat optimistically updates its local cache and moves on rather than waiting to re-read the cloud - the periodic schedule/profile re-read (every 30 minutes) corrects the cache later if a write didn't actually land
- The PV, grid, battery and load power sensors come from the Enlighten livestream: once per cycle Predbat connects to Enphase's AWS IoT broker over MQTT, takes one measured reading and disconnects. These are separately metered channels, so they are instantaneous and the house load is a real measurement rather than a calculation
- A livestream reading stays in use for up to 15 minutes, so a single failed connection does not disturb the sensors. Past that they fall back rather than keep presenting an old measurement as current, and readings are never carried across a restart
- In that fallback, all four come from the same 15-minute energy bucket of the cloud's intra-day data, so they still agree with each other and a power-flow display still balances. The cloud keeps back-filling a bucket for several minutes after it closes, so Predbat reads a bucket that has settled - which means the fallback values lag real time by roughly 15 to 30 minutes
- In that fallback, load power is the energy-balance residual (PV + grid + battery), which is how the Enphase cloud derives its own consumption figure. Because it is a small difference between much larger numbers, it becomes unreliable while the battery is charging or discharging hard - it is clamped at zero so it can never show a negative house load, but treat it as indicative only during battery activity. The energy (`*_today`) sensors are unaffected either way and remain accurate
- **Predbat owns the battery schedules**: it drives exactly one window per direction, so unless it is in read-only mode it deletes any other CFG/DTG/RBD schedule it finds on the site, including ones you created in the Enlighten app. Do not add your own battery schedules while Predbat is in write mode - the Enphase cloud rejects any overlapping schedule with an HTTP 409 conflict, which would stop Predbat from controlling the battery. Set Predbat to read-only mode if you want to manage schedules yourself
- A window that is no longer needed is deleted rather than disabled, because the Enphase cloud ignores a request to disable a schedule (it reports success but keeps enforcing the window)
- Repeated login failures back off automatically to protect the Enphase account from lockout: a 5 minute cooldown after each rejection, rising to a 24 hour suspension after 3 consecutive rejections. If the login fails while Predbat is starting, the component reports an error and retries with a growing wait (up to about two hours) until a login succeeds, even when it has sites cached from an earlier run
- With `enphase_automatic: true` Enphase hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once the site has a battery and both CFG and DTG scheduling. The site takes an inverter slot after any you configured by hand, `enphase_automatic_ignore_pv` still leaves `pv_today` and `pv_power` to you, and `export_limit` is never set. An `EnphaseCloud` slot you configured by hand with entities named by the site id (such as the old automatic configuration saved into `apps.yaml`) is taken over by discovery, with a warning. Any other inverter slot you configured by hand as `EnphaseCloud` is now kept rather than overwritten, and Enphase warns about it: if it is the same system, remove it from `apps.yaml`, or it is counted and driven twice
- With `enphase_automatic: true` a site that reports AC batteries (IQ Battery) now turns Predbat's `inverter_hybrid` off (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)); otherwise the switch is left alone. A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself

#### Configuration Options (enphase)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | Yes | - | `enphase_username` | Your Enphase Enlighten account e-mail address |
| `password` | String | Yes | - | `enphase_password` | Your Enphase Enlighten account password |
| `site_id` | String | No | First site found | `enphase_site_id` | Restrict Predbat to a single Enlighten site id |
| `automatic` | Boolean | No | false | `enphase_automatic` | Set to `true` to automatically configure Predbat to use the Enphase inverter (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `enphase_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent Enphase Cloud from overwriting `pv_power` and `pv_today` config |

#### Published Entities (enphase)

For each site (`{site_id}` in the entity names), the component creates:

**Battery Sensors:**

- Battery SOC (%)
- Battery available energy (kWh)
- Battery capacity (kWh)
- Battery max rate (W)
- Battery status
- Battery profile
- Battery reserve (%)
- Battery reserve minimum (%)

**Energy Sensors:**

- PV/load/import/export today (kWh)
- Battery charge/discharge today (kWh)

**Power Sensors (derived from the most recent completed 15-minute energy bucket):**

- PV power, grid power, battery power, load power (W)

**Control Entities (per site):**

- Battery schedule reserve (number, %) - written to Enphase immediately on change, like Fox
- Charge/export start and end time (select, HH:MM:SS format)
- Charge/export target SOC (number, %)
- Charge/export enable (switch)
- Charge/export write (switch) - triggers the cloud write for that schedule

A configured site always supports both charge and export control - `automatic_config` requires both
the charge-from-grid (CFG) and discharge-to-grid (DTG) schedule families to be available, so both sets
of controls are always published. There is no separate freeze control: freeze-export is derived
automatically (and written as a restrict-battery-discharge schedule) whenever the export target SOC is
set to exactly 99%; 100% already means export is disabled.

---

### Solis Cloud API (solis)

**Can be restarted:** Yes

#### What it does (solis)

Integrates with Solis inverters for monitoring and controlling Solis battery systems via the Solis Cloud API. Provides direct control of charge/discharge schedules, storage modes, and battery parameters.

#### When to enable (solis)

- You have a Solis hybrid inverter with battery storage
- You want direct API control of your Solis system
- You have your Solis Cloud API credentials

#### Important notes (solis)

- **EXPERIMENTAL**: This is a new integration and may have issues
- Requires Solis Cloud account with API access
- **Battery size configuration**: The Solis Cloud integration cannot automatically determine your battery size from the inverter. You can either:
    - Manually set `soc_max` in `apps.yaml` with your battery capacity in kWh, as a list with one entry per inverter (recommended), or
    - Leave `soc_max` unset and allow Predbat to automatically detect battery size from historical charging data (requires several days of data)
- Supports both V1 (older firmware) and V2 (newer firmware) time window formats
- **One direction per slot on V2 firmware**: Predbat programmes its charge and its export into slot 1, and a V2 inverter keeps only one of a slot's charge and discharge enables on - switching one on turns the other off. Predbat normally programmes the next window up to 30 minutes before it starts, but while a charge or export is running in slot 1 it leaves the next one off the inverter until the running window ends, then programmes it on the hand-over, which adds about a minute of cloud writes to its start. Otherwise slot 1 goes to whichever window starts first. While this happens the log shows `Solis API: Holding back discharge slot 1 (...) ... until the charge window (...) is over` (or the same for a charge waiting on an export). That is expected, and the Predbat plan and its slot controls still show both windows as planned
- **Reserve and holds**: Predbat's reserve is the inverter's **Battery Reserve SOC**, and Predbat keeps the inverter's Battery Reserve switched on so that SOC is always honoured as a discharge floor. With **switch.predbat_set_reserve_enable** on, Predbat also changes it - `set_reserve_min` normally, and just above the current SoC to hold the battery while a car or iBoost charges and for freeze or hold charging. With it off, Predbat leaves the Battery Reserve SOC as you set it and plans against it
- **Manual configuration** (`solis_automatic: false`): bind `reserve` to `number.predbat_solis_<serial>_reserve_soc`, not the over-discharge SOC. Predbat warns at startup if `reserve` still points at `..._over_discharge_soc`, as it would otherwise raise that safety floor to hold the battery
- **Freeze charging**: inside a charge slot with the battery already at the slot's target SOC, Predbat sets the storage mode to `Self-Use - No Grid Charging`, so the slot holds the battery without importing from the grid while solar can still charge it. It keeps the hold through a dip of 1% below the target before charging again. On V2 firmware this mode has the same register value as `Self-Use - No Timed Charge/Discharge`, which is how the storage mode select shows it
- With `solis_automatic: true`, Solis configures its inverters through discovery, as GE Cloud and Fox do (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)). Each Solis inverter with a battery is one Predbat inverter, and every inverter's PV counts in `pv_today` and `pv_power`, battery or not. An inverter joins the configuration once Solis Cloud has returned its details, which can be a cycle or two after start-up; until then the log says `Info: Solis API: inverter details not read yet`
- Settings Solis does not configure keep the value you set in `apps.yaml`, `soc_max` above all: leave it unset for Predbat to calculate each battery's size, or give a list with one entry per inverter (a single value applies to the first inverter only). The slot power caps Solis reports (`inverter_limit_charge`, `inverter_limit_discharge`) are written only where `apps.yaml` gives that inverter none, so a cap you state (an AC rating, a DNO limit) still wins
- An inverter you configured by hand in `apps.yaml` keeps its slot: if you moved from a Solis Modbus template (`GS`, `GS_fb00`, `solis_rc`) to Solis Cloud, remove the old inverter from `apps.yaml`, or the same inverter is counted and driven twice. Predbat logs a warning naming that slot
- With `solis_automatic: true` the inverter's model now sets Predbat's `inverter_hybrid`: on for the EH and RHI ranges, off for the AC-coupled EA and RAI ranges, and left alone for any other model (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself
- **Turning on read-only mode writes to the inverter once**: when **switch.predbat_set_read_only** is switched on (with `solis_control_enable` left on), Predbat hands the inverter back by switching off every timed charge/discharge slot (V2), or blanking the charge/discharge schedule (V1), and moving the storage mode to Self-Use, keeping your reserve, grid-charge permission and battery protection limits. Each change is confirmed by reading the register back, so a fully-programmed schedule can take a minute or two and uses around four Solis Cloud API requests per enabled slot from the daily allowance. Nothing is written again while read-only stays on, so a schedule you set by hand afterwards is left alone. If the cleanup cannot be confirmed, the Predbat status shows `Warn: Solis handover unconfirmed` until read-only is turned off again - check the inverter's schedule by hand, as it may still be charging or exporting on Predbat's last plan. A monitor-only setup (`solis_control_enable: false`) never wrote a schedule, so nothing is written or confirmed
- **PV-only inverters**: an inverter Solis Cloud reports as having no battery is never managed as a battery inverter and is never written to, but its generation is still included in `pv_today` and `pv_power` so the array total covers the whole roof. Its load and grid readings are left out, as those registers can overlap with the battery inverter's on a shared-CT installation - set `pv_today`/`pv_power`/`load_today` manually with `solis_cloud_pv_load_ignore: true` if you need something different
- **Inverter timezone must match Predbat's `timezone` setting**: charge/discharge slot times are written to the inverter as plain `HH:MM` values with no timezone attached. The inverter interprets these using its own configured timezone, not Predbat's. If your inverter's timezone is set to UTC (or anything other than Predbat's `timezone`, `Europe/London` by default), the resulting charge/discharge windows will be offset by the difference - for example, a full hour out whenever British Summer Time is in effect. Set the inverter's own timezone to match Predbat's `timezone` setting to avoid this.

#### Configuration Options (solis)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `api_key` | String | Yes | - | `solis_api_key` | Your Solis Cloud API Key (KeyId) |
| `api_secret` | String | Yes | - | `solis_api_secret` | Your Solis Cloud API Secret (KeySecret) |
| `inverter_sn` | String/List | No | - | `solis_inverter_sn` | Inverter serial number(s) - Leave unset to see all. Single string or list of strings for multiple inverters |
| `automatic` | Boolean | No | false | `solis_automatic` | Set to `true` to automatically configure Predbat to use the Solis inverter (no manual `apps.yaml` sensor updates required) |
| `base_url` | String | No | Auto-detected | `solis_base_url` | Solis Cloud API base URL (automatically selects correct region) |
| `control_enable` | Boolean | No | true | `solis_control_enable` | Enable/disable control commands (set to false for monitoring only) |
| `parallel_slaves` | Dict | No | - | `solis_parallel_slaves` | For inverters in parallel on one battery bank: each master's serial number mapped to its slave serial number(s). The master's slot current is written with the whole group's planned current, and with `solis_automatic` the slave's share of the battery is not counted twice: the master alone is configured for the group (set `soc_max` to the whole bank) - see [apps.yaml](apps-yaml.md#solis-cloud-api) |
| `parallel_slot_current_max` | Float | No | - | `solis_parallel_slot_current_max` | The most, in amps, a parallel master's slot current may be set to for the whole group, from the battery bank's rating. Without it the master's own battery limit applies - see [apps.yaml](apps-yaml.md#solis-cloud-api) |
| `nominal_voltage` | Float | No | - | `solis_nominal_voltage` | Your battery's nominal pack voltage (e.g. cell count x nominal cell voltage), used to convert the inverter's amp-based limits to watts - the capacity sensor, the max charge/discharge power sensors and `battery_rate_max`. Not the same as the live measured battery voltage. Without it, Predbat infers it - on an LV pack from the BMS-requested charge voltage, on an HV pack from the live reading - and the capacity sensor is flagged unreliable - see [apps.yaml](apps-yaml.md#solis-cloud-api) |

---

### Sigenergy Cloud API (sigenergy)

**Can be restarted:** Yes

#### What it does (sigenergy)

Integrates with Sigenergy (SigenStor) inverter and battery systems via the Sigenergy OpenAPI (REST) and MQTT broker.
No local Home Assistant integration is required — Predbat connects directly to the Sigenergy cloud, publishes all needed sensor entities, and can automatically wire itself to use them.

Supports real-time monitoring (SOC, power flows, operational mode) and full charge/discharge control including reserve, charge target, and export target SoC.

#### When to enable (sigenergy)

- You have a Sigenergy (SigenStor) inverter with battery storage
- You want cloud-based control without a local modbus

#### Important notes (sigenergy)

- **EXPERIMENTAL**: This is a new integration and may have issues
- The Sigenergy Developer Portal application must have **VPP Mode** enabled or charge/discharge commands will be rejected
- On first startup Sigenergy sends an **onboarding approval email** — you must click the approval link before live MQTT data starts flowing
- MQTT certificates (CA, client cert, client key) are required for TLS-authenticated connections to the broker
- With `automatic: true` Predbat models your grid export limit from `sensor.predbat_sigenergy_<system>_export_limit`: the plant's grid max backfeed power while export limiting (`antiReflux`) is on, including 0 W for zero export, and 99999 W (no limit) while it is off. Sigenergy only reports these when the plant's configuration changes, so the last reported values are cached across restarts; a plant that has never reported reads 99999 W and exports are capped by the inverter limit alone. An `export_limit` you set yourself in `apps.yaml` is kept rather than replaced
- With `automatic: true` Predbat takes the battery's minimum state of charge (`battery_min_soc`) from `sensor.predbat_sigenergy_<system>_battery_reserve_min`, the plant's backup cut-off SoC, its hard low limit. A plant set to 0% can therefore be planned down to 0% rather than Predbat's 4% default. As with the export limit it is only reported when the plant's configuration changes and is cached across restarts; until a plant has reported it the sensor is absent and the 4% default applies. A `battery_min_soc` you set yourself in `apps.yaml` is kept rather than replaced. Predbat raises `set_reserve_min` to match when the backup cut-off goes up, but never lowers it: if you later lower the Backup SOC on the plant, lower `set_reserve_min` as well or Predbat keeps planning to the old floor. The lowest value the `set_reserve_min` slider offers does follow the backup cut-off down, so you can lower it to the new cut-off
- With `automatic: true` Predbat plans charging and discharging at the battery's own rating for each direction. A Sigenergy battery module is often rated to discharge faster than it charges (an 8 kWh module is 4.2 kW charge and 4.8 kW discharge). The combined ratings, each capped at the inverter's maximum power in that direction, are published as `sensor.predbat_sigenergy_<system>_battery_charge_rate_max` and `..._battery_discharge_rate_max` and used for `inverter_limit_charge` and `inverter_limit_discharge`. `sensor.predbat_sigenergy_<system>_battery_rate_max` (`battery_rate_max`) is the larger of the two. An `inverter_limit_charge` or `inverter_limit_discharge` you set in `apps.yaml` is kept rather than replaced. If you bind the entities yourself (`sigenergy_automatic: false`) and set only `battery_rate_max`, set `inverter_limit_charge` to the charge rating as well, or Predbat plans charging at the higher discharge rating
- The inverter's maximum power (`sensor.predbat_sigenergy_<system>_inverter_limit`, used for `inverter_limit`) is its rated power from the device list, unless the plant reports a higher maximum feed-in or absorption power over MQTT. Some inverters deliver more than their rating, for example 6.6 kW from a 6.0 kW EC 6.0 SP. The reported figure is then used: the feed-in maximum for `inverter_limit` and when exporting, and the absorption maximum when charging. A reported figure lower than the rating, or more than one and a half times it, is ignored, as are the reports from a system whose device list gives no inverter rating. The reported figures are kept across restarts; until the plant has reported them, the rating applies
- Predbat's plan reaches the plant only through the component's own control entities (`switch.predbat_sigenergy_<system>_charge_enable`, `..._export_enable` and the matching start/end time selects, target SoC and rate numbers). `automatic: true` points the inverter controls at them for you. With `automatic: false` and controls enabled, your `apps.yaml` inverter controls must name them; if none does, the component logs a warning and sends no battery commands, rather than holding the plant in self-consumption while the plan's commands go elsewhere. Only `apps.yaml` counts: a Home Assistant automation that copies Predbat's plan entities into the component's controls is not seen, so name at least one of the component's entities in `apps.yaml` if you bridge the plan that way. It still keeps the plant in VPP mode (so does `enable_controls: false`); to hand the plant to another controller, turn on `switch.predbat_sigenergy_<system>_offboard`
- `number.predbat_sigenergy_<system>_reserve` shows the plant's discharge cut-off SoC, the floor for discharging to the grid. It is read-only: Predbat does not write the reserve on Sigenergy, and the value comes from the plant. Forced exports stop at the higher of Predbat's export target, the discharge cut-off and the backup cut-off
- With `automatic: true` discovery sets `switch.predbat_inverter_hybrid` from what each system reports (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A system is reported as AC-coupled (switch off) when its lifetime totals show PV from a third-party inverter (for example a SolarEdge array beside the battery) and no PV on the Sigenergy inverter's own strings, and as a hybrid (switch on) when they show any native PV, even if a third-party inverter is fitted as well. A system with no PV history yet reports neither. If you turn the switch back by hand, the next change in a report sets it again
- The Sigenergy REST energy-flow reading leaves out third-party PV, although its grid and load figures include it. On a system with a third-party inverter, Predbat works the PV power out from the balance of load, EV charger, battery and grid instead, so `sensor.predbat_sigenergy_<system>_pv_power` no longer drops to 0 between MQTT updates
- A Sigen EV AC charger's lifetime energy is published as `sensor.predbat_sigenergy_<system>_ac_ev_charge_lifetime`. Sigenergy counts it apart from the house load, although your grid import and the live load power include it, so `sensor.predbat_sigenergy_<system>_load_lifetime` (`load_today`) is the house load plus the charger, which keeps the load history in step with them. With `automatic: true`, once a system's AC charger has recorded energy in its lifetime totals, Predbat sets `car_charging_energy` to the charger's lifetime energy, so with `car_charging_hold` on the car's charging is taken out of the load history exactly rather than estimated from `car_charging_threshold`. This is checked at startup and again each time the lifetime totals are refreshed, so a new charger is picked up after its first charge without a restart. Leave `switch.predbat_car_energy_reported_load` on for a Sigen AC charger. A `car_charging_energy` you set yourself in `apps.yaml` is kept rather than replaced, but the Sigen AC charger is still counted in `load_today`, so add `sensor.predbat_sigenergy_<system>_ac_ev_charge_lifetime` to your `car_charging_energy` list next to your own entries, or that charger's energy stays in the load history (Predbat logs a reminder when it finds the charger). A Sigen DC charger is not covered yet

#### Configuration Options (sigenergy)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `app_key` | String | Yes | - | `sigenergy_app_key` | Your Sigenergy Application Key from the Developer Portal |
| `app_secret` | String | Yes, with `api_key` | - | `sigenergy_app_secret` | Your Sigenergy Application Secret. Self-hosted users always need it, as `oauth` is only available via predbat.com |
| `auth_method` | String | No | api_key | `sigenergy_auth_method` | `api_key` logs in with the app key and secret. `oauth` never logs in: predbat.com supplies and refreshes the access token, sharing one token between many installations of the same app key. `oauth` requires connecting via predbat.com; self-hosted users use `api_key` |
| `ca_cert` | String | No | System CAs | `sigenergy_ca_pem` | PEM text of the CA certificate for TLS verification |
| `client_cert` | String | No | - | `sigenergy_client_pem` | PEM text of the client certificate for mutual TLS |
| `client_key` | String | No | - | `sigenergy_client_key` | PEM text of the client private key for mutual TLS |
| `system_id` | String/List | Yes | n/a | `sigenergy_system_id` | Must be set to onboard systems. Find your System ID in the SigEnergy app under **Settings → System Settings → About → System ID** (tap to copy) |
| `automatic` | Boolean | No | false | `sigenergy_automatic` | Set to `true` to automatically configure Predbat sensors and controls (recommended) |
| `enable_controls` | Boolean | No | true | `sigenergy_enable_controls` | Set to `false` for monitoring only — no charge/discharge commands will be sent |
| `base_url` | String | No | EU endpoint | `sigenergy_base_url` | Override the REST API base URL (e.g. for non-EU regions) |
| `mqtt_host` | String | No | Derived from base_url | `sigenergy_mqtt_host` | Override the MQTT broker hostname |

#### Configuration example (sigenergy)

In `apps.yaml`:

```yaml
  sigenergy_app_key: !secret sigenergy_app_key
  sigenergy_app_secret: !secret sigenergy_app_secret
  sigenergy_ca_pem: !secret sigenergy_ca_pem
  sigenergy_client_pem: !secret sigenergy_client_pem
  sigenergy_client_key: !secret sigenergy_client_key
  sigenergy_automatic: true
  sigenergy_system_id: MY_SYSTEM_ID
```

In `secrets.yaml` (certificates use YAML literal block scalars — every line of the PEM must be indented):

```yaml
sigenergy_app_key: "your-app-key-here"
sigenergy_app_secret: "your-app-secret-here"

sigenergy_ca_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_key: |
  -----BEGIN RSA PRIVATE KEY-----
  ... note entire key must be indented 2 spaces
  -----END RSA PRIVATE KEY-----
```

See [Sigenergy Cloud setup](inverter-setup.md#sigenergy-cloud) for the full credential-acquisition walkthrough.

---

### DEYE Cloud API (deye)

**Can be restarted:** Yes

#### What it does (deye)

Integrates with DEYE (Sunsynk-family) hybrid inverters via the DeyeCloud OpenAPI, providing direct cloud-based monitoring and battery control - no local Modbus/RS485 access is required. Predbat discovers every battery inverter registered against the account, publishes monitoring sensors, and writes Fox-style schedule control entities that are combined into a single `strategy_dynamic_control` command each cycle.

#### When to enable (deye)

- You have a DEYE (or Sunsynk-family) hybrid inverter with battery storage registered on DeyeCloud
- You want direct cloud-based monitoring and control without local hardware access
- You have created a DeyeCloud developer app (App ID/Secret), or you are using Predbat.com

#### Important notes (deye)

- **EXPERIMENTAL**: This is a new integration and may have issues
- Two deployment modes are supported: the self-hosted Home Assistant add-on manages its own DeyeCloud token from developer app credentials (`deye_auth_method: 'app_credentials'`, the default), while Predbat.com injects and refreshes the token for you (`deye_auth_method: 'oauth'`)
- DEYE is mode-less like Enphase/Tesla: Predbat only owns the charge window, export window, reserve and target SOCs - the component derives the internal DEYE work mode (`SELLING_FIRST` for export, `ZERO_EXPORT_TO_CT` for charge/hold/idle) automatically from that intent. `ZERO_EXPORT_TO_CT` measures at the grid CT, so the battery serves the whole house without exporting; the stricter `ZERO_EXPORT_TO_LOAD` measures at the inverter's own output and would stop the battery serving anything not wired to it
- Solar Sell is always left on. It governs whether surplus PV reaches the grid, not what the battery does, so turning it off outside export windows would curtail spare solar for most daylight hours - export windows are driven by the work mode and the slot SOC targets instead
- Predbat never enables charging from an external generator. The per-slot generator flag is the owner's setting, not Predbat's: it is read from the inverter and carried through unchanged when Predbat rewrites the programme, and left off when it cannot be read
- Self-use TOU slots are written at the inverter's rated power. Zero slot power is how DEYE expresses a freeze (the battery neither charges nor discharges), so it is used only for freeze-charge and freeze-export; if neither the inverter rating nor the battery config is known, Predbat skips the control write rather than send a slot power it cannot justify
- Freeze-charge is implemented via the reserve, and freeze-export is signalled by setting the export target SOC to 99% (100% already means export is disabled)
- Writes are combined into one atomic `strategy_dynamic_control` call per cycle with change detection (no write when the payload is unchanged), and the resulting `orderId` is polled asynchronously until success
- The reserve control entity writes to DeyeCloud immediately on change, like Fox and Enphase

#### Configuration Options (deye)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `app_id` | String | No | - | `deye_app_id` | Your DeyeCloud developer app's App ID (self-hosted add-on only) |
| `app_secret` | String | No | - | `deye_app_secret` | Your DeyeCloud developer app's App Secret (self-hosted add-on only) |
| `username` | String | No | - | `deye_username` | Your DeyeCloud account e-mail address or username (self-hosted add-on only) |
| `password` | String | No | - | `deye_password` | Your DeyeCloud account password (self-hosted add-on only) |
| `data_center` | String | No | `eu` | `deye_data_center` | DeyeCloud region: `eu`, `am` or `india` |
| `company_id` | String | No | - | `deye_company_id` | Optional, only needed for installer/business accounts |
| `auth_method` | String | No | `app_credentials` | `deye_auth_method` | `app_credentials` (self-managed token, HA add-on) or `oauth` (token injected and refreshed by Predbat.com) |
| `inverter_sn` | String/List | No | All found | `deye_inverter_sn` | Restrict Predbat to specific inverter serial number(s) - single string or list |
| `automatic` | Boolean | No | false | `deye_automatic` | Set to `true` to automatically configure Predbat to use the discovered DEYE inverter(s) (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `deye_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent DEYE Cloud from overwriting the `pv_power` config |

See [DEYE Cloud setup](inverter-setup.md#deye-cloud) for the full credential-acquisition walkthrough.

---

### Sunsynk Cloud API (sunsynk)

**Can be restarted:** Yes

#### What it does (sunsynk)

Integrates with Sunsynk (DEYE-family) hybrid inverters via the Sunsynk Connect cloud API, providing cloud-based monitoring and, once confirmed against your own hardware, battery control - no local Modbus/RS485 access is required. Predbat discovers every inverter registered against the account, publishes monitoring sensors and derived battery ratings, and writes DEYE-style schedule control entities that are combined into a single settings write each cycle.

#### When to enable (sunsynk)

- You have a Sunsynk hybrid inverter with battery storage registered on Sunsynk Connect (the same account used by the Sunsynk phone app)
- You want cloud-based monitoring, with optional battery control, and no local hardware or Modbus dongle access
- You have your Sunsynk Connect account e-mail and password, or you are using Predbat.com

#### Important notes (sunsynk)

- **EXPERIMENTAL:** nobody on the Predbat project has a Sunsynk account, so the wire format is inferred from third-party open-source clients rather than from documentation. Every request and response is traced to the log (`api_debug`, on by default) with credentials redacted, so a tester can capture evidence for an issue report
- **Control is on by default**, the same as `solis_control_enable`. Set `sunsynk_control_enable: false` for monitoring only - Predbat then reads telemetry and settings but never writes to the inverter. Because the write format is inferred rather than documented, it is worth running the [diagnostics CLI](inverter-setup.md#sunsynk-cloud) against your own inverter first to confirm the settings layout, and switching control off if anything looks wrong
- **Three login methods.** `sunsynk_auth_method` selects `password` (RSA-encrypted login, the default), `password_legacy` (the pre-2025 plaintext login, opt-in) or `oauth` (Predbat.com injects and refreshes the token). `password` never falls back to `password_legacy` automatically - choosing the plaintext login is a deliberate decision by the user, not something Predbat does for you. `password_legacy` is still sent over TLS, but without the additional RSA encryption layer, so it exists only for regions whose API still serves the older login
- Sunsynk is mode-less like DEYE/Enphase: Predbat only owns the charge window, export window, reserve and target SOCs - the component derives the internal Sunsynk work mode automatically from that intent
- There is a single whole-object settings endpoint, so every write is a read-modify-write of the entire settings object rather than a partial update. Predbat re-reads the settings immediately before every write to keep the race window as small as possible, and logs when a field it does not own has changed since the last read
- Using the Sunsynk phone app while Predbat is running can overwrite Predbat's settings, and vice versa - there is one whole-object write endpoint, so the last writer wins
- A write reaching the cloud does not mean the inverter has applied it: the dongle collects new settings on its next poll, typically one to five minutes later. Predbat tolerates a few cycles of divergence before warning
- **Battery size is measured, not taken from the inverter.** Sunsynk reports capacity as the inverter's *Batt Capacity* setting (Ah), which is typed in at commissioning and is often wrong - for example a ~280Ah bank left set to 150Ah. Predbat therefore does not bind it to `soc_max`. It is bound to `soc_max_fallback` instead (as `sensor.predbat_sunsynk_<serial>_battery_capacity`), which Predbat plans with only until it has estimated the real size from charge history (see [battery_scaling_auto](apps-yaml.md#battery-size-scaling)), usually after the first night's charge. The estimate is made from the battery management system's own power (`sensor.predbat_sunsynk_<serial>_battery_power_bms`, bound as `battery_size_power`) rather than the inverter's battery power, whose current reads several percent high. To use a known size straight away, set `soc_max` in `apps.yaml` - it always wins. The estimate is published as `sensor.predbat_soc_max_calculated`; if it is far from the `battery_capacity` sensor, the Batt Capacity setting on your inverter is likely wrong
- **Parallel inverters (master + slaves on one shared battery)** are detected from the Sunsynk inverter list and modelled as **one** Predbat inverter, driven through the master. Predbat writes only to the master (it passes its settings on to the slaves), takes the battery SoC, capacity and limits from the master once, reads battery power for the whole bank from the master's battery-management link, and adds up the grid, PV and load power and daily energy of every unit in the group. The exception is daily export on a site with a grid CT: the CT already measures the whole site, so it is integrated once for the group (see [Sunsynk Cloud automatic configuration](inverter-setup.md#sunsynk-cloud-automatic-configuration)) rather than summing each unit's counter. Configuring just the master's serial in `sunsynk_inverter_sn` is enough - its slaves are polled automatically. Each slave's own readings are still published as `sensor.predbat_sunsynk_<serial>_*` for diagnosis, but nothing is bound to them. A slave that reports its own battery-management link is treated as a separate inverter with its own battery

#### Configuration Options (sunsynk)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | No | - | `sunsynk_username` | Your Sunsynk Connect account e-mail address (self-hosted add-on only) |
| `password` | String | No | - | `sunsynk_password` | Your Sunsynk Connect account password (self-hosted add-on only) |
| `key` | String | No | - | `sunsynk_key` | Injected OAuth access token (Predbat.com SaaS mode only) |
| `region` | String | No | `sunsynk` | `sunsynk_region` | API region: `sunsynk` (`api.sunsynk.net`) or `inteless` (`pv.inteless.com`) |
| `auth_method` | String | No | `password` | `sunsynk_auth_method` | `password` (RSA-encrypted login), `password_legacy` (pre-2025 plaintext login) or `oauth` (token injected by Predbat.com) |
| `token_expires_at` | String | No | - | `sunsynk_token_expires_at` | Injected OAuth token expiry timestamp (Predbat.com SaaS mode only) |
| `token_hash` | String | No | - | `sunsynk_token_hash` | Injected OAuth token refresh dedup handle (Predbat.com SaaS mode only) |
| `inverter_sn` | String/List | No | All found | `sunsynk_inverter_sn` | Restrict Predbat to specific inverter serial number(s) - single string or list |
| `automatic` | Boolean | No | false | `sunsynk_automatic` | Set to `true` to automatically configure Predbat to use the discovered Sunsynk inverter(s) (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `sunsynk_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent Sunsynk Cloud from overwriting the `pv_power` config |
| `control_enable` | Boolean | No | true | `sunsynk_control_enable` | Allow Predbat to write charge/export schedules to the inverter. Set to `false` for monitoring only |
| `battery_nominal_voltage` | Float | No | - | `sunsynk_battery_nominal_voltage` | Override for the battery pack's nominal voltage, only needed if it cannot be inferred from the reported charge target |

See [Sunsynk Cloud setup](inverter-setup.md#sunsynk-cloud) for the full walkthrough, including how to run the standalone diagnostics CLI.

---

### AlphaESS Cloud API (alphaess)

**Can be restarted:** Yes

#### What it does (alphaess)

Integrates with AlphaESS SMILE/Storion hybrid inverters via the AlphaESS Open API, providing cloud-based monitoring and timed charge control - no local Modbus/RS485 access is required. It cannot control export, see the notes below. Predbat discovers every battery system bound to the developer AppID, publishes monitoring sensors and derived ratings (including EV charger power and energy where one is fitted), and writes schedule control entities that map directly onto the AlphaESS charge and discharge schedule fields.

#### When to enable (alphaess)

- You have an AlphaESS hybrid inverter with battery storage registered on the AlphaESS cloud
- You want cloud-based monitoring, with optional battery control, and no local hardware access
- You have registered a developer account at <https://open.alphaess.com/> and have an AppID and AppSecret

#### Important notes (alphaess)

- **EXPERIMENTAL:** nobody on the Predbat project has AlphaESS hardware, so behaviour is inferred from AlphaESS's published Open API documentation and the Home Assistant AlphaESS integration rather than confirmed against real inverters. Every request and response is traced to the log (`api_debug`, on by default) with credentials redacted, so a tester can capture evidence for an issue report. Run the [diagnostics CLI](inverter-setup.md#alphaess-cloud) against your own system before trusting Predbat with control
- **Control is on by default**, the same as `sunsynk_control_enable`. Set `alphaess_control_enable: false` for monitoring only. `switch.predbat_set_read_only` additionally holds back Predbat's own automatic writes, including its periodic re-apply
- **Both write endpoints are documented as writable once per 24 hours.** Predbat therefore only writes when the payload actually changes, gates charge and discharge independently so one does not consume the other's budget, and paces writes with `alphaess_min_write_interval`
A schedule is committed in stages (window, then enable, then target SoC), so a small, capped number of corrections is allowed through within 60 seconds of a successful write - without it the inverter would run a schedule Predbat had already superseded until the interval expired
- **Export cannot be controlled at all.** The Open API has no forced-export, working-mode or dispatch endpoint, and AlphaESS document the discharge window as a *permission* window - during it the system runs in self-consumption, outside it the battery may only charge - so Force Export exports nothing beyond genuine solar surplus. Freeze Export is equally undeliverable, because nothing in the API stops the battery charging from solar. Set `select.predbat_mode` to `Control charge` on these systems, and see [AlphaESS cannot be used to control export](apps-yaml.md#alphaess-cannot-be-used-to-control-export)
- Predbat's controls map straight onto the schedule fields and the inverter does the timing. `batUseCap` carries the export target while an export window is programmed and the reserve otherwise, because the API has only one field for the discharge floor. The API rejects a floor below 10%, so a lower reserve or export target is written as 10%: set **input_number.predbat_set_reserve_min** to at least 10 so the plan doesn't count on discharging below where the inverter stops. A **zero** charge or discharge rate is how Predbat signals a freeze, since AlphaESS has no pause endpoint
- Times sit on a **15-minute grid** (`00:00` to `23:45`). Off-grid values are accepted by the API and then silently ignored by the inverter, so Predbat snaps windows inward and disables any window that snapping collapses
- Newer systems may be entitled to the periodic scheduling API (six windows a day, with a power setpoint per window). Predbat probes this once per system; a `6017` response means the account or hardware is not entitled and Predbat falls back to the universally available two-window endpoints. On that legacy path a non-zero charge rate is not honoured by the hardware
- **The API does not report a grid export limit.** On a G98/G99-capped site you must set `export_limit` in `apps.yaml` yourself, or Predbat will plan exports the connection clips. `battery_rate_max` is likewise not reported and is estimated from the inverter's nominal power - correct it with `battery_rate_max_scaling` or `alphaess_battery_rate_max`
- **An AlphaESS-connected EV charger is detected automatically.** `getLastPowerData` reports its per-charger power as `null` when no charger is fitted, which is the one documented signal that one physically exists. For a system that has one, Predbat publishes `ev_power` (W) and `ev_energy_today` (kWh) and, when `automatic` is enabled, points `car_charging_energy` at the charger energy of every system that has one. That mapping is inert on its own - Predbat only subtracts car energy from house load once `car_charging_hold` is enabled. Systems with no charger are left out, because their EV energy reads a permanent zero that is indistinguishable from a charger nobody uses. Controlling the charger is not supported
- Systems reporting no battery capacity (plug-in solar, such as the VT1000 family) are skipped by design - there is nothing for Predbat to control
- A system that does not serve live power data automatically falls back to five-minute history data and re-probes itself back to live if it recovers
- Using the AlphaESS phone app while Predbat is running can overwrite Predbat's settings, and vice versa - the charge and discharge endpoints are whole-object replacements, so the last writer wins. Predbat logs when a field it owns has changed since its last write
- A write reaching the cloud does not mean the inverter has applied it: it collects new settings on its next poll, typically one to five minutes later
- With `alphaess_automatic: true` discovery sets Predbat's `inverter_hybrid` from each system's AC-coupled detection (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)): off when a system is AC coupled, on when it is a hybrid. An undecided reading keeps the last decided verdict, which is kept across restarts; a system never decided leaves the switch alone. The component no longer writes the switch itself. A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself

#### Configuration Options (alphaess)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `app_id` | String | Yes | - | `alphaess_app_id` | Your AlphaESS developer AppID from <https://open.alphaess.com/> |
| `app_secret` | String | Yes | - | `alphaess_app_secret` | Your AlphaESS developer AppSecret |
| `inverter_sn` | String/List | No | All found | `alphaess_inverter_sn` | Restrict Predbat to specific system serial number(s) - single string or list |
| `automatic` | Boolean | No | false | `alphaess_automatic` | Set to `true` to automatically configure Predbat to use the discovered AlphaESS system(s) (no manual apps.yaml sensor updates required) |
| `automatic_ignore_pv` | Boolean | No | false | `alphaess_automatic_ignore_pv` | When `automatic` is enabled, set to `true` to prevent AlphaESS Cloud from overwriting the `pv_power` config |
| `control_enable` | Boolean | No | true | `alphaess_control_enable` | Allow Predbat to write charge/export schedules to the inverter. Set to `false` for monitoring only |
| `battery_rate_max` | Float | No | - | `alphaess_battery_rate_max` | Override, in Watts, for the battery's maximum charge/discharge rate. The API does not report one, so Predbat otherwise estimates it from the inverter's nominal power |
| `api_delay` | Float | No | 2 | `alphaess_api_delay` | Seconds to wait between API calls. AlphaESS advise a minimum 10-second polling interval |
| `min_write_interval` | Integer | No | 300 | `alphaess_min_write_interval` | Minimum spacing, in seconds, between writes to the same inverter and direction |

See [AlphaESS Cloud setup](inverter-setup.md#alphaess-cloud) for the full walkthrough, including how to run the standalone diagnostics CLI and how to bind or unbind a system.

---

### Growatt OpenAPI (growatt)

**Can be restarted:** Yes

#### What it does (growatt)

Connects to Growatt's public OAuth OpenAPI, discovers the inverter authorised during Predbat.com setup, publishes battery, grid, PV, load and daily-energy sensors, writes UTC charge time slots and sends timed export commands. No local dongle or Modbus connection is required.

#### When to enable (growatt)

- The customer has connected a Growatt account through the Predbat.com OAuth setup
- The selected inverter reports a battery through `getDeviceInfo`
- Cloud control is acceptable for this installation

#### Important notes (growatt)

- **EXPERIMENTAL:** the request shapes follow Growatt's published OpenAPI. On a live SPH 3600TL a charge slot charged the battery from the grid at the slot's power and stopped when the slot ended. An export time slot only let surplus out, the battery covering the house load, so Predbat exports with Growatt's timed discharge command instead: once the OpenAPI export limit was disabled, a `dischargeCommand` at 100% exported at the inverter's full 3.68 kW. While the export limit was enabled (`{"percentage": 0, "exportLimitEnabled": 1}`, and also at 100%) nothing was exported. If Predbat's export windows do nothing, check the discharge cut-off SoC sensor - it is the floor for forced export, so at 100% nothing is exported. API requests and responses are logged with credentials redacted while it beds in
- Growatt accepts charge/discharge power as a percentage of the reported battery rating. Predbat converts its watt targets before dispatch
- Growatt documents schedule times in UTC. Predbat converts its local `HH:MM:SS` controls to UTC and splits a window at UTC midnight rather than relying on undocumented wrap-around behaviour
- Telemetry is polled every two minutes. Growatt allows one `getDeviceData` request a minute per inverter, and its datalogger only uploads about every five minutes, so polling faster would only risk `TOO_MANY_REQUEST` (105) answers
- The public dispatch API has **no writable SoC target or reserve field**. Predbat keeps the charge target and export floor locally. When its telemetry, which Growatt updates about every five minutes, sees the charge target reached, the charge slot stays in place at 0% power so the battery holds (full power resumes if the charge level falls more than 1% below the target); when it sees the export floor reached, the export command is stopped. This is software enforcement and can react up to one telemetry interval (about five minutes) late. The inverter's own `dischargeCutOffSOC`, the floor for forced export, is never lowered by Predbat
- No reserve is claimed, so Predbat's reserve functions (Set Reserve Enable and the reserve-based holds) are off for this inverter: outside a slot the inverter's own self-consumption runs to its local minimum
- The OpenAPI export limit is read every eight hours (every 10 minutes after a failed read) - Growatt's percentage taken of the rated output (`nominalPower`). Before the first export command, Predbat claims control (`enable_control` 1), then disables the limit unless it already reads as disabled - reading it first if it has not been read yet - confirmed by read-back, and logs a warning saying so. It is left disabled: not set back on release or in read-only mode. A change that cannot be confirmed is retried after 10 minutes; after three attempts that read the limit back still enabled it is taken as locked, and Predbat stops trying and plans within it until a later read finds the setting changed. It is not changed while Predbat is read-only. Predbat's `export_limit` is bound to `sensor.predbat_growatt_<serial>_export_limit`, the limit it plans with: 99999 W while the inverter's limit is disabled, unknown or about to be disabled, and the inverter's own limit once it is locked or while Predbat is read-only. An `export_limit` set in `apps.yaml` is kept - set one if your grid connection is capped
- The inverter's discharge cut-off SoC (`dischargeCutOffSOC`) and backup cut-off SoC (`backupCutOffSOC`) are published as `sensor.predbat_growatt_<serial>_discharge_cutoff_soc` and `sensor.predbat_growatt_<serial>_backup_cutoff_soc`. The discharge cut-off is the floor for forced export (not a reserve), so Predbat's export commands stop at it; neither is used as Predbat's minimum reserve, and the OpenAPI cannot change them
- The control state is saved across restarts: the slot table last written, whether Predbat holds OpenAPI control and has confirmed `enable_control`, an unconfirmed write and its back-off, the export limit last read and whether it is locked, and the release and export-limit retry clocks. The device's own table is read back every 10 minutes into `sensor.predbat_growatt_<serial>_dispatch_slots`, and a table that differs from Predbat's plan is rewritten
- An export window is sent as a timed `dischargeCommand` (`duration_and_power_charge_discharge`) at the planned power, 10 minutes at a time, renewed about four minutes before it runs out while the window lasts, and stopped with a `selfConsumptionCommand` when the window ends early or its SoC floor is reached. If Predbat stops running, the inverter stops exporting by itself within 10 minutes. The running command is saved across restarts
- While `switch.predbat_set_read_only` is on, or `growatt_control_enable` is false, Predbat releases OpenAPI control by stopping a running export command - it keeps running even after `enable_control` 0 - and clearing the slot table it wrote, so the inverter follows its own settings. It does not send `enable_control` 0: a live SPH refused slot commands while it was 0 and switched itself back to 1 within minutes. A release that cannot be confirmed is retried every 10 minutes
- Growatt often answers a write with an error, or times out, yet applies it, and reads fail while the device is busy, so every write is judged by reading it back. When the read-back fails the write is treated as unknown and the next attempt reads first, writing again only if the device does not hold the table. A table that cannot be confirmed is retried after 1, 2, 4, 8 and then every 10 minutes; a changed plan is written straight away. A `TOO_MANY_REQUEST` (105) answer is retried once after the wait Growatt gives, when that wait is ten seconds or less
- If telemetry stops updating for more than twelve minutes - two missed uploads - (device offline, or Growatt repeating the same sample), Predbat can no longer enforce those SoC limits, so it withholds the charge slot and the export command until fresh telemetry returns
- Freeze Charge and Freeze Export are not advertised as capabilities. A zero percentage only applies inside a configured slot and cannot hold the battery in ordinary self-consumption
- Device dispatch is limited to one request per five seconds per device. Predbat changes only a differing slot table and keeps six seconds between requests
- `getDeviceData`'s endpoint page says one request per minute, while the rate-limit appendix says one per ten seconds. Predbat polls every two minutes, since a live SPH's datalogger uploads a new sample only about every five minutes
- The API reports the inverter and battery ratings, but not the site's grid export cap. Set `export_limit` manually when the DNO limit is below the inverter rating
- With `growatt_automatic: true` Growatt hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)): each inverter takes a slot after any you configured by hand, and one found later is configured without a restart. An energy total (`load_today`, `import_today`, `export_today`, `pv_today`) is set only when every inverter reports it, so Predbat never adds up a partial total; until then it is left as you set it in `apps.yaml`, and a total already set is kept through a poll where one inverter leaves it out. The battery size and power limits are set for each inverter that reports them; one that does not keeps your `apps.yaml` value for that inverter, and without one Predbat estimates the battery size from charge history. An `export_limit` you set in `apps.yaml` still wins, and `growatt_automatic_ignore_pv` still leaves `pv_today` and `pv_power` to you. A slot you configured by hand whose entities name the inverter's serial is taken over; any other `GrowattCloud` slot you configured by hand is kept and warned about
- With `growatt_automatic: true` the inverter's model now sets Predbat's `inverter_hybrid`: on for an SPH, off for an SPA, and left alone for any other model (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage it yourself

#### Configuration Options (growatt)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | No | - | `growatt_key` | OAuth access token injected by Predbat.com |
| `auth_method` | String | No | `oauth` | `growatt_auth_method` | Authentication mode, currently `oauth` |
| `token_expires_at` | String | No | - | `growatt_token_expires_at` | OAuth token expiry injected by Predbat.com |
| `token_hash` | String | No | - | `growatt_token_hash` | OAuth refresh dedup handle injected by Predbat.com |
| `inverter_sn` | String/List | No | All authorised | `growatt_inverter_sn` | Restrict discovery to the inverter selected during setup |
| `automatic` | Boolean | No | false | `growatt_automatic` | Automatically configure Predbat's monitoring and control entities |
| `automatic_ignore_pv` | Boolean | No | false | `growatt_automatic_ignore_pv` | Keep an existing `pv_power` and `pv_today` configuration when automatic setup is enabled |
| `control_enable` | Boolean | No | true | `growatt_control_enable` | Permit time-slot dispatch. Set false for monitoring only |
| `base_url` | String | No | `https://opencloud.growatt.com/prod-api` | `growatt_base_url` | OpenAPI base URL for the Growatt application registration. Must include the `/prod-api` path, not just the host; a trailing slash is ignored |
| `battery_rate_max` | Float | No | Reported rating | `growatt_battery_rate_max` | Optional battery charge/discharge rating override in W |
| `api_delay` | Float | No | 0.2 | `growatt_api_delay` | Courtesy pause between calls for different devices |
| `min_write_interval` | Integer | No | 6 | `growatt_min_write_interval` | Minimum seconds between dispatch requests for one inverter, never below 6 - Growatt's five-second limit plus a second of margin |

For a read-only check from the command line, `python3 growatt.py --config apps.yaml` (run from `apps/predbat`) runs one cycle with automatic configuration on and prints what it found. See [Growatt Cloud setup](inverter-setup.md#growatt-cloud-openapi) for the command-line options, setup and field-testing notes.

---

### Predbat Gateway (gateway)

**Can be restarted:** Yes

#### What it does (gateway)

Connects to a Predbat Gateway (called the Hub in some pages; its entities are named `predbat_gateway_*`), a device that reads and controls your inverter locally, through the MQTT broker (TLS) that the Gateway reports to. It publishes the inverters' battery, solar, grid and load readings as `predbat_gateway_*` entities, sends Predbat's charge and export plan back to the Gateway, and can show prices, costs and the plan on the Gateway's display.
For setting one up, see [Predbat Gateway](inverter-setup.md#predbat-gateway).
Predbat's [automatic configuration](discovery-catalogue.md#automatic-configuration) sets up each inverter the Gateway reports (or those listed in `gateway_inverter_serial`) as inverter type `GWMQTT`, unless `gateway_display_only` is on.
Per-inverter and site settings you give in `apps.yaml` are kept, except `inverter_type` and `num_inverters`, which automatic configuration always sets.
When it configures the inverters, it also clears `givtcp_rest` and turns off `ge_cloud_data` and `ge_cloud_direct`, so the same energy is not counted twice through GivTCP or GivEnergy Cloud. In display-only mode it configures nothing, so these settings stay as you set them.

#### When to enable (gateway)

- You use Predbat.com with a Predbat Gateway. The Gateway is for Predbat.com users: pairing it there supplies the device ID, MQTT host and access token

#### Configuration Options (gateway)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `gateway_device_id` | String | Yes | - | `gateway_device_id` | The Gateway's device ID, supplied at pairing (secret) |
| `mqtt_host` | String | Yes | - | `gateway_mqtt_host` | MQTT broker host, supplied at pairing |
| `mqtt_port` | Integer | No | 8883 | `gateway_mqtt_port` | MQTT broker port (TLS) |
| `mqtt_token` | String | Yes | - | `gateway_mqtt_token` | MQTT access token, supplied at pairing (secret) |
| `gateway_inverter_serial` | String/List | No | All | `gateway_inverter_serial` | Only configure the inverters with these serial numbers |
| `gateway_shared_ct` | Boolean | No | true | `gateway_shared_ct` | Several inverters share one grid CT clamp; see **gateway_shared_ct** in [GivEnergy Cloud Direct](apps-yaml.md#givenergy-cloud-direct) |
| `gateway_integrate_power` | Boolean | No | false | `gateway_integrate_power` | Work out today's import, export and load from power readings; see **gateway_integrate_power** in [GivEnergy Cloud Direct](apps-yaml.md#givenergy-cloud-direct) |
| `gateway_display_only` | Boolean | No | false | `gateway_display_only` | Only send prices, costs and the plan to the display while another integration controls the battery; turns off automatic configuration; see **gateway_display_only** in [GivEnergy Cloud Direct](apps-yaml.md#givenergy-cloud-direct) |
| `gateway_display_enabled` | Boolean | No | true | `gateway_display_enabled` | In display-only mode, whether to send display data to the Gateway; `false` turns the screen off and stops the live display |
| `gateway_live_display` | Boolean | No | false | `gateway_live_display` | Live power display; only takes effect with `gateway_display_only` and `gateway_display_enabled` on, `gateway_inverter_serial` set to the inverters shown (not left at its default, all), and a display binding issued by Predbat.com. The readings come from Predbat's GivEnergy Cloud component (`gecloud`), so it must be the only other inverter component, `gateway_inverter_serial` must list exactly the battery serials it reports for the site, and a site with an EMS, Gateway or PV device in GivEnergy Cloud is not supported |
| `gateway_display_visibility` | - | No | - | `gateway_display_visibility` | Set by Predbat.com; leave unset |
| `gateway_live_display_binding` | - | No | - | `gateway_live_display_binding` | Set by Predbat.com; leave unset |
| `gateway_evc_automatic` | Boolean | No | false | `gateway_evc_automatic` | Add an EV charger connected to the Predbat Gateway as a car; see [the Gateway's OCPP EV charger, titled "GivEnergy Gateway OCPP EV charger"](car-charging.md#givenergy-gateway-ocpp-ev-charger) |
| `gateway_evc_control` | Boolean | No | false | `gateway_evc_control` | Let Predbat start and stop that charger (needs `gateway_evc_automatic`) |

---

### Alert Feed (alert_feed)

**Can be restarted:** Yes

#### What it does (alert_feed)

Monitors weather alert feeds (MeteoAlarm) for severe weather warnings that might impact your energy usage or solar generation. Predbat can use this information to adjust its planning accordingly.

#### When to enable (alert_feed)

- You want Predbat to be aware of weather alerts
- You want to adjust battery strategy based on weather warnings
- You're in an area with frequent severe weather

#### How it works (alert_feed)

- Checks for alerts every 30 minutes
- Processes weather warnings for your area
- Can be configured with custom alert URLs and filters in `apps.yaml`

#### Configuration Options (alert_feed)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `alert_config` | Dictionary | Yes | {} | `alerts` | Alert configuration including URL and filters |

#### Configuration example

See the [Weather Alert](apps-yaml.md#weather-alert-system) for more details

---

### Carbon Intensity API (carbon)

**Can be restarted:** Yes

#### What it does (carbon)

Retrieves current and forecast carbon intensity data for the UK electricity grid. This allows Predbat to make environmentally-conscious decisions, charging your battery when grid electricity is greener and discharging when it's more carbon-intensive.

#### When to enable (carbon)

- You want to minimize your carbon footprint
- You're interested in carbon-aware energy management
- You're in the UK (uses UK National Grid data)
- You want to see carbon intensity alongside cost optimisation

#### How it works (carbon)

- Uses your postcode to get regional carbon intensity data
- Provides both current intensity and forecasts
- Updates automatically throughout the day

Note: To use the carbon data in Predbat you also have to turn on **switch.predbat_carbon_enable**. If you want to optimise your plan for carbon then you also need to adjust the carbon weighting.

#### Configuration Options (carbon)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `postcode` | String | Yes | - | `carbon_postcode` | Your UK postcode for regional carbon intensity data |
| `automatic` | Boolean | No | false | `carbon_automatic` | Set to `true` to automatically point Predbat to the carbon data |

---

### Temperature API (temperature)

**Can be restarted:** Yes

#### What it does (temperature)

Fetches temperature forecasts from the Open-Meteo API to provide accurate temperature predictions for the next 48+ hours.
This temperature data is used by the ML Load Prediction component to improve load forecasting accuracy, especially for homes with electric heating or air conditioning systems.

#### When to enable (temperature)

- You are using ML Load Prediction and want improved accuracy
- Your energy consumption is significantly affected by temperature (heating/cooling)
- You want temperature forecasts available for other automations

#### How it works (temperature)

- Fetches temperature data from Open-Meteo API every hour
- Uses your location coordinates (from `temperature_latitude`/`temperature_longitude` or defaults to `zone.home`)
- Provides current temperature and hourly forecasts
- Publishes data to `sensor.predbat_temperature` with forecasts in the `results` attribute
- Automatically retries on API failures with exponential backoff

**Important**: This component is **recommended** when using ML Load Prediction, as temperature data can improve prediction accuracy for households with electric/heat-pump heating.

#### Configuration Options (temperature)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `temperature_enable` | Boolean | Yes | false | `temperature_enable` | Set to `true` to enable temperature forecasts |
| `temperature_url` | String | No | Open-Meteo API URL | `temperature_url` | API URL with LATITUDE/LONGITUDE placeholders |
| `temperature_latitude` | Float | No | Uses zone.home | `temperature_latitude` | Latitude for temperature forecast location |
| `temperature_longitude` | Float | No | Uses zone.home | `temperature_longitude` | Longitude for temperature forecast location |

#### Configuration example (temperature)

```yaml
predbat:
  # Enable temperature forecasts (recommended for ML load prediction)
  temperature_enable: true

  # Optional: specify location (defaults to zone.home)
  # temperature_latitude: 51.5074
  # temperature_longitude: -0.1278
```

#### Accessing temperature data (temperature)

Temperature data is published to:

- `sensor.predbat_temperature` - Current temperature with forecast in `results` attribute

The `results` attribute contains a dictionary of timestamp strings (ISO format with timezone) to temperature values in °C.

---

### Kraken Energy (kraken)

**Can be restarted:** Yes

#### What it does (kraken)

Connects to the Kraken GraphQL API used by **EDF** and **E.ON Next** to automatically discover your electricity tariff and download import (and optionally export) rates. Once the tariff is discovered, rates are fetched from the provider's public REST API and wired directly into Predbat — no manual rate configuration needed.

On first run the component queries your account for active meter point agreements, identifies the correct tariff code and product code, then polls for fresh rates every 10 minutes and re-checks the tariff every 30 minutes so any mid-contract tariff changes are picked up automatically.

#### When to enable (kraken)

- You are an EDF or E.ON Next customer in the UK
- You want Predbat to automatically track your tariff rates (including time-of-use and half-hourly tariffs)
- You want export rates fetched automatically if you have a solar/battery export arrangement

#### Important notes (kraken)

- **EDF and E.ON Next only** — this component uses the Kraken GraphQL schema specific to those providers and will not work with Octopus Energy (use the `octopus` component instead)
- The component automatically sets `metric_octopus_import` and `metric_standing_charge` in Predbat, and will also set `metric_octopus_export` **when an export tariff is discovered** — no manual `apps.yaml` edits are needed for those settings once the relevant tariffs have been detected and the component is running
- E.ON Next customers who have solar export may have their import and export on **separate account numbers** — in this case the component will attempt to discover the export account automatically via an address-matching strategy, or you can provide `export_account_id` explicitly
- For OSS (self-hosted) installations you need to supply credentials — either an API key (`api_key` auth method) or email/password (`email` auth method). SaaS/cloud-managed installations use OAuth and have credentials managed automatically. If you can't find a way to generate a separate API key for your provider, use the `email` auth method with the same email/password you use to sign into your normal EDF or E.ON Next online account — no separate key is required for that method
- **E.ON Next customers currently need an API key.** E.ON Next stopped accepting email/password sign-in for the Kraken API in October 2026 (see [#5580](https://github.com/springfall2008/batpred/issues/5580)) and its website does not offer an API key. Generate one with the [Kraken API key generator](web-interface.md#kraken-api-key) in the Predbat web interface (**Advanced → Kraken API Key**), then set `kraken_auth_method: api_key` and `kraken_key`
- If the login is rejected, `sensor.predbat_kraken_<account>_account_status` turns to `error`, `binary_sensor.predbat_components_healthy` turns off and `predbat.status` reports the Kraken component error with the reason. Cached rates and dispatches carry on being published meanwhile; the `dispatches_fetched_at` attribute on the `intelligent_dispatch` sensor shows how old the dispatches are. Fix the credentials, then restart Predbat or the Kraken component
- For accounts with a SmartFlex-managed EV device, an `intelligent_dispatch` binary sensor is published per device (see [Published entities](#published-entities-kraken)) and automatically wired into `octopus_intelligent_slot`, exactly like Octopus Intelligent Go — no manual `apps.yaml` configuration is needed for this. Make sure **switch.predbat_octopus_intelligent_charging** (see [car charging docs](car-charging.md)) is turned On so Predbat actually uses the dispatch slots for planning

#### Configuration Options (kraken)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `provider` | String | Yes | - | `kraken_provider` | Energy provider: `edf` or `eon` |
| `account_id` | String | Yes | - | `kraken_account_id` | Your account number (shown on your bill or online account dashboard) |
| `auth_method` | String | No | `oauth` | `kraken_auth_method` | Authentication method: `oauth` (SaaS/managed), `api_key`, or `email` |
| `key` | String | No | - | `kraken_key` | API key — required when `auth_method` is `api_key` |
| `email` | String | No | - | `kraken_email` | Account email — required when `auth_method` is `email` |
| `password` | String | No | - | `kraken_password` | Account password — required when `auth_method` is `email` |
| `mpan` | String | No | Auto | `kraken_mpan` | Preferred import MPAN — only needed if you have multiple meter points and the wrong one is selected |
| `export_account_id` | String | No | Auto | `kraken_export_account_id` | Export account number — only needed for E.ON Next customers where import and export are on separate accounts and auto-discovery fails |
| `export_mpan` | String | No | Auto | `kraken_export_mpan` | Preferred export MPAN — only needed if auto-discovery selects the wrong export meter point |
| `base_url` | String | No | Auto | `kraken_base_url` | Override the API base URL — advanced use only (e.g. proxying GraphQL calls) |

**Security note:** Store credentials in `secrets.yaml`:

```yaml
# secrets.yaml
kraken_key: YOUR_REAL_API_KEY
kraken_password: YOUR_REAL_PASSWORD
```

#### apps.yaml configuration example (kraken)

**EDF — API key authentication:**

```yaml
  kraken_provider: edf
  kraken_account_id: A-12345678
  kraken_auth_method: api_key
  kraken_key: !secret kraken_key
```

**E.ON Next — API key authentication (recommended):**

```yaml
  kraken_provider: eon
  kraken_account_id: A-12345678
  kraken_auth_method: api_key
  kraken_key: !secret kraken_key
```

**E.ON Next — email/password authentication (being phased out by E.ON Next):**

```yaml
  kraken_provider: eon
  kraken_account_id: A-12345678
  kraken_auth_method: email
  kraken_email: myemail@example.com
  kraken_password: !secret kraken_password
```

**E.ON Next — with explicit export account (split accounts):**

```yaml
  kraken_provider: eon
  kraken_account_id: A-12345678        # import account
  kraken_export_account_id: A-87654321 # export account (different number)
  kraken_auth_method: api_key
  kraken_key: !secret kraken_key
```

#### How to find your account number (kraken)

Your account number is displayed on your bill and in your online account dashboard. It typically starts with `A-` followed by 8 digits.

#### Published entities (kraken)

All entities use the pattern `sensor.predbat_kraken_{account_id}_{suffix}` (account number with hyphens replaced by underscores). For example, account `A-12345678` produces:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_kraken_a_12345678_account_status` | Connection status: `discovering`, `connected`, or `error` (login rejected); `requests_total` / `failures_total` attributes count API calls since start |
| `sensor.predbat_kraken_a_12345678_tariff_code` | Active import tariff code (e.g. `E-1R-FLEX-22-11-25-A`) |
| `sensor.predbat_kraken_a_12345678_import_rates` | Import rate periods — consumed by Predbat automatically |
| `sensor.predbat_kraken_a_12345678_import_standing` | Daily standing charge in £/day |
| `sensor.predbat_kraken_a_12345678_export_rates` | Export rate periods — only present when an export tariff is found |
| `binary_sensor.predbat_kraken_a_12345678_intelligent_dispatch[_N]` | On when a SmartFlex dispatch slot is active for device `N` — only present for accounts with a SmartFlex-managed EV device. The `dispatches_fetched_at` attribute is when the dispatches were last fetched successfully |
| `sensor.predbat_kraken_a_12345678_free_electricity` | EDF Flextras free hours you have booked: `on` during a booked hour, `off` otherwise, with the booked hours in the `events` attribute - consumed by Predbat automatically and priced at 0p (see [EDF Flextras](energy-rates.md#kraken-integration-for-edf-or-eonnext)). EDF accounts only |

Predbat is automatically configured to use these energy rates once Kraken is enabled.

The `rates` attribute of the import and export rates sensors holds only the rate periods Predbat can use: those within N + 1 days either side of today's midnight, plus one spare day ahead, where N is `forecast_hours` (at least 24) rounded up to whole days - so at most 3 days back and 4 days ahead with the default 48 hours (fewer when the provider has not returned that many).
Older periods are left out, so a long fixed contract does not grow the attribute past Home Assistant's 16 KB recorder limit. The sensor's state is the number of periods in that attribute.

---

### ML Load Prediction (load_ml)

**Can be restarted:** Yes

#### What it does (load_ml)

Uses a neural network to predict your household energy consumption for the next 48 hours based on historical patterns, time-of-day, day-of-week, and optionally temperature and PV generation data.
This provides more accurate load predictions than simple averaging, especially for households with variable usage patterns.

#### When to enable (load_ml)

- You want more accurate load predictions than historical averages
- Your energy consumption has regular daily/weekly patterns
- You have at least 1 day of historical load data (7+ days recommended)
- You want Predbat to automatically adapt to changing consumption patterns

#### How it works (load_ml)

- Fetches historical load data from your configured `load_today` sensor
- Optionally incorporates PV generation and temperature forecast data
- Trains a multi-layer neural network on your historical patterns
- Makes autoregressive predictions for 48 hours ahead in 5-minute intervals
- Fine-tunes periodically (every 2 hours by default) to adapt to changing patterns
- Validates predictions and falls back gracefully if accuracy is poor
- Publishes predictions to `sensor.predbat_load_ml_forecast`

**Important**: For best results, enable the Temperature component (`temperature_enable: true`) as temperature data significantly improves prediction accuracy.

For a detailed explanation of how the neural network works and comprehensive configuration guidance, see the [ML Load Prediction documentation](load-ml.md).

#### Configuration Options (load_ml)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `load_ml_enable` | Boolean | Yes | false | `load_ml_enable` | Set to `true` to enable ML load prediction |
| `load_ml_source` | Boolean | No | false | `load_ml_source` | Set to `true` to use ML predictions in Predbat battery planning |
| `load_ml_max_days_history` | Integer | No | 28 | `load_ml_max_days_history` | Maximum days of load history to fetch from HA on each poll (bounded by HA recorder retention) |
| `load_ml_database_days` | Integer | No | 90 | `load_ml_database_days` | Days of history to accumulate in the on-disk database (`predbat_ml_history.npz`); set to 0 to disable the database |
| `load_ml_retrain_interval_hours` | Integer | No | 2 | `load_ml_retrain_interval_hours` | Hours between training cycles (1–48); use 24 for daily retraining. Predictions still update every 30 minutes |

Note: **load_today**, **pv_today** and **car_charging_energy** `apps.yaml` configuration items are also used, but these should already be set in Predbat.

#### Configuration example (load_ml)

```yaml
predbat:
  # Enable ML load prediction
  load_ml_enable: true
  # Use the data in Predbat, can be false while exploring the predictions but not using them
  load_ml_source: true

  # Optional: days of history to fetch from HA each poll (default 28, limited by HA retention)
  # load_ml_max_days_history: 28

  # Optional: days of history to accumulate on disk for training (default 90)
  # load_ml_database_days: 90

  # Optional: hours between training cycles (default 2, range 1-48)
  # load_ml_retrain_interval_hours: 24

  # Optional but recommended: enable temperature forecasts
  temperature_enable: true
```

#### Understanding model status (load_ml)

The ML component tracks several status indicators:

- **not_initialized**: Model has not been created yet
- **training**: Model is currently training on historical data
- **active**: Model is trained and making predictions
- **validation_failed**: Predictions are disabled due to high validation error
- **stale**: Model hasn't been trained in 48+ hours and needs retraining

Check Predbat logs for training progress and validation metrics:

```text
ML Component: Starting initial training
ML Predictor: Training complete, final val_mae=0.3245 kWh
ML Component: Model status: active
```

#### Accessing predictions (load_ml)

ML load predictions are published to:

- `sensor.predbat_load_ml_forecast` - Contains 48-hour prediction in `results` attribute

Predbat automatically uses these predictions when making battery charge/discharge decisions.

#### For more information (load_ml)

See the comprehensive [ML Load Prediction documentation](load-ml.md) for:

- Detailed explanation of neural network architecture
- Training process and parameters
- Expected accuracy metrics
- Troubleshooting guide
- Advanced configuration options

---

## Managing Components

### Checking Component Status

You can check the status of all components through the web interface:

1. Open the web interface (default: `http://your-ha-ip:5052`)
2. Navigate to the **Components** page (`/components`)
3. View the status of each component:
   - **Enabled/Disabled** - Whether the component is configured
   - **Running/Stopped** - Current operational status
   - **Healthy/Unhealthy** - Whether the component is working correctly
   - **Last Updated** - When the component last successfully updated

### Restarting Components

Most components can be restarted if they encounter problems:

- Use the 'Restart' button on the Components page in the web interface
- Or restart Predbat entirely to restart all components

**Note:** Core components (Database Manager, Home Assistant Interface, and Home Assistant History) cannot be restarted individually and require a full Predbat restart.

### Editing Component Configuration

Click the Pencil icon next to a component to change the component configuration, e.g.:

![image](images/web-interface-component-configuration.png)

Once you save the component configuration the changes will be written to `apps.yaml` and Predbat and all components will be restarted.

### Viewing what a component discovered

Components that report to the [discovery catalogue](discovery-catalogue.md) show a teal ⓘ button next to the Pencil icon, and a **Discovery** line summarising what they found (for example "1 inverter" or "2 meters, 1 car"). Click either to see that component's devices:

- An at-a-glance summary for each device: its serial and other identifiers, model, firmware, ratings such as battery size, what it is (solar, battery), its capabilities (struck through when it lacks one), and which settings Predbat controls on it
- The full record, entities included, folded beneath it
- A link to the full Discovery page

A component that should report but has not says so instead, for example "has not reported yet" or "failed to load". The pop-up shows the same view as a bug report: identifiers are readable and email addresses are removed.

### Component Health

A component is considered healthy when:

- Its task is running
- It has updated within the last 60 minutes
- It reports no errors

If a component becomes unhealthy:

1. Check your configuration in `apps.yaml`
2. Verify API keys and credentials are correct
3. Check network connectivity
4. Review Predbat logs for error messages
5. Try restarting the component

---
