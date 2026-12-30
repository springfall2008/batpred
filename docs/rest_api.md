# Predbat REST API

Predbat supports a REST API operated via its Web Interface, this is normally intended for use when Predbat runs in a Docker or Standalone rather than in Home Assistant.

Current browsers mark every request with a `Sec-Fetch-Site` header, and Predbat refuses a change (any request other than GET, HEAD or OPTIONS) with HTTP 403 unless it comes from the same origin, so another site cannot make one through your browser (cross-site request forgery). This also refuses a page on the same domain but a different port or subdomain. A request with no header at all is allowed: that covers scripts and tools such as `curl` and HA `rest_command`, but also older browsers (Safari before 16.4, Firefox before 90, Chrome before 76) and a reverse proxy that strips the header, which this check therefore does not protect.

## /api/state - Method GET

entity_id -> The entity to get, if not specified all entities are returned

Example:

/api/state?entity_id=predbat.status

```json
{
  "state": "Demand",
  "attributes": {"friendly_name": "Status", "detail": "", "icon": "mdi:information", "last_updated": "2025-02-23 20:49:57.855074"}
}
```

## /api/state - Method POST

Sets the state of an entity, this is done by changing its value without calling the service API, this means Predbat will not notice the change
Not normally recommended

You must post in 'json' as follows

```json
{
   "entity_id": "predbat.status",
   "state": "Hello",
   "attributes": {"friendly_name" : "Fire"}
}
```

## /api/service - Method POST

This is the recommended way to change a Predbat value, it will either make the change via Home Assistant or directly via Predbat if not connected.

You must post in 'json' with the service name and the service data, as per Home Assistant services:

```json
{
    "service": "switch/turn_on",
    "data": {"entity_id": "switch.predbat_expert_mode"}
}
```

The response body is `true` on success, `false`/`null` on failure (via Home Assistant) or when the call was made in standalone mode against a service Predbat doesn't simulate itself.

When the call goes through Home Assistant, `true` means Home Assistant accepted it: Predbat may still be applying the value, so a read of `/api/state` straight afterwards can show the old one.
A control Predbat publishes itself, which Home Assistant has no platform for, is run by Predbat directly, and the response waits until it has been applied.
