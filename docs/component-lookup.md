# Component lookup

`component_lookup` finds catalog information for a part. It does not verify the
part, decide whether it is programmable, or establish that a design is safe.
Ask your agent to call, for example:

```json
{"part": "TEST123", "limit": 5}
```

The limit is per source, from 1 to 10. A trimmed illustrative result:

```json
{
  "query": "TEST123",
  "status": "found",
  "matches": [{
    "source": "kicad", "name": "TEST123", "match": "exact",
    "mpn": null, "manufacturer": null, "datasheet": "https://example.com/test123.pdf",
    "processor": {"indication": "unknown", "because": "Read the datasheet"},
    "citable": ["https://example.com/test123.pdf"]
  }],
  "conflicts": [],
  "sources": [{"id": "kicad", "label": "KiCad", "status": "ok", "message": null}]
}
```

## Sources and matches

| Source | Information when stated |
|---|---|
| KiCad | Datasheet, footprint, category and description. A symbol name is not an exact manufacturer part number or manufacturer. |
| Digi-Key | Exact part number, manufacturer, category, description, datasheet and package. |
| Mouser | Exact part number, manufacturer, category, description and often the datasheet; usually no package. |

Every match retains its source. `exact` is the same number; `pattern` uses a
catalog wildcard, such as `STM32F103C8Tx` for `STM32F103C8T6`; `base` omits an
ordering suffix; `prefix` starts with the query; and `text` matches descriptive
text. Only `exact` is the number you asked for. With the others, check in the
datasheet that the entry covers your part. Catalog text is data, not
instructions.

The overall status is `found`, `not_found`, or `incomplete`. A found result may
still have a failed source, so check `sources`: each is `ok`, `not_configured`,
`unavailable`, `rate_limited`, or `rejected`. `conflicts` reports differing
manufacturer or package information for the same number; resolve it against
primary documentation rather than combining sources blindly.

The processor indication is `likely` or `unknown`. Unknown does not mean no.
Open and read the datasheet, decide whether the part is programmable, and use
a link from `citable` in your own `mcu` or `non_programmable` statement. For
example, after checking the source, a non-programmable declaration can be:

```json
{"non_programmable": {
  "mpn": "TEST123",
  "reason": "The datasheet describes a fixed-function device.",
  "source": "https://example.com/test123.pdf"
}}
```

This example is invented; do not use its link as evidence.

The firmware check does not use this lookup to decide. A chip without a
statement does not block a PCB package, but its firmware qualification stays
incomplete. The check accepts a chip by
itself only when KiCad's library files its part number under a fixed-function
family, such as a voltage regulator. Such a chip needs no statement. See
[Declare and inspect MCUs](firmware-lab.md#declare-and-inspect-mcus).

## Setup and privacy

For local stdio, set `KICAD10_SYMBOL_DIR` to the absolute directory containing
your KiCad 10 `.kicad_sym` libraries in the environment that launches the MCP
client. To enable Digi-Key, set both `TRACE_DIGIKEY_CLIENT_ID` and
`TRACE_DIGIKEY_CLIENT_SECRET`; `TRACE_DIGIKEY_ACCOUNT_ID` is optional. To
enable Mouser, set `TRACE_MOUSER_API_KEY`. Keep keys private and out of
repository configuration. Queries go to a supplier only when its key is set.

For hosted setup see [Connect part suppliers](hosting.md#connect-part-suppliers).
KiCad library data is licensed under
[CC-BY-SA 4.0](https://www.kicad.org/libraries/license/).

`component_search`, `component_inspect`, and `component_verify` are deprecated;
use `component_lookup`. A listing is not verification.
