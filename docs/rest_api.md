# Predbat REST API

Predbat supports a REST API operated via its Web Interface, this is normally intended for use when Predbat runs in a Docker or Standalone rather than in Home Assistant.

Without a web login (`web_username` / `web_password`), or when not opened through Home Assistant ingress, the API only reaches the entities Predbat publishes itself or that `apps.yaml` points it at:
`/api/state` leaves the rest of Home Assistant out, and `/api/service`, a `/api/state` write and the entity page's `POST /entity` aimed at any other entity, a service call with no `entity_id`, or one whose domain differs from its entities' (such as `notify/...` aimed at a sensor) are refused with HTTP 403. `/component_entities` is filtered the same way.
A change sent by a web browser from another site (cross-site request forgery) is always refused with HTTP 403; scripts and tools such as `curl` are not affected.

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
