# Workbench NET API protocol

The protocol implementation is independent of MCP. Its primary public source is
Bohemia Interactive's [Workbench NET API reference](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/Page_NetApi.html),
checked on 2026-09-05.

## Request frame

```text
signed int32 little-endian: protocol version 1
signed int32 byte length + UTF-8 bytes: client ID
signed int32 byte length + UTF-8 bytes: "JsonRPC"
signed int32 byte length + UTF-8 bytes: JSON payload
```

The JSON payload is a canonical object with trusted `APIFunc` inserted by the
client library. Supplying `APIFunc` inside params is rejected before a socket is
opened. Client ID is descriptive and is never treated as authentication.

JSON keys are sorted, separators are compact, Unicode is encoded directly, and
NaN/Infinity are rejected. Pascal lengths count UTF-8 bytes, not code points.

## Response frame

Every response is exactly two Pascal UTF-8 strings:

```text
status/error code
JSON payload
```

Both strings are read regardless of status. A non-success status preserves the
raw payload in `WorkbenchApiError`. Extra bytes after the second string are a
protocol error. Invalid UTF-8, negative or oversized lengths, truncated prefixes
or data, and a missing second string are protocol errors.

On successful frames each JSON object must have unique decoded member names.
This includes nested objects and escaped spellings of the same name. The same
field in separate objects is allowed. Reject unpaired Unicode surrogates
in keys and values, including escaped ones. Valid escaped pairs are accepted.
A repeated key causes a decoding error with a fixed diagnostic.
After mutation transmission this becomes
`UNKNOWN_OUTCOME`. No protocol error is retried.

The source describes `Error Code` but does not normatively identify a success
literal. `Ok` is retained as an upstream compatibility assumption until a later
permissioned live capture confirms it.

The documented `BringModuleWindowToFront` response has no body and is the only
NET API endpoint whose empty second string maps to `None`. Other empty responses fail
closed. This server does not expose that built-in as an MCP tool.

## Connections and timeout phases

The official protocol requires a fresh TCP connection for each transaction.
`NetApiClient` therefore never pools or reuses sockets.

Failures identify one of:

- `BEFORE_CONNECT`: local validation/encoding;
- `CONNECT`: TCP connection attempt;
- `PRE_SEND`: connected, no request write attempted;
- `SENDING`: the first request write has begun;
- `RESPONSE`: waiting/reading exact response bytes;
- `DECODING`: UTF-8, JSON, or response-schema interpretation.

Read-only retries are disabled by default and are explicitly bounded to three
attempts for selected connection/time errors. The transport never retries
creation. Malformed responses, invalid UTF-8/JSON, truncation, trailing data,
socket loss and timeouts after the first write boundary produce
`UNKNOWN_OUTCOME`. Reconcile under the same plan and key.

Explicit task cancellation propagates as `asyncio.CancelledError`, including
during response teardown. Cancellation in the transport call after a durable
claim makes the coordinator attempt to record `UNKNOWN`. If storage is
unavailable or the caller is interrupted during the claim, `SENDING` can
remain. Both states block further creates. A background transaction already
persisting a confirmed result may finish before cancellation propagates.
See [inspection and recovery](MULTI_AGENT.md#durable-operation-semantics).

## Limits

- maximum Pascal string: 16 MiB before allocation/read;
- TCP port: 1–65535;
- client/endpoint identifiers: bounded, printable, no NUL/control characters;
- request and response consist of one transaction per connection.

Tests use literal golden byte frames and fake servers bound to
`127.0.0.1:0`. They never address port 5775.
