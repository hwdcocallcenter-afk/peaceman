# Hormuud SMS API - the contract this project implements (Phase 2b-2)

Read on 2026-11-04 from Hormuud's own public documentation, **reading only: no API call was made, no account or credential was used, no message was sent.**
Every statement below is either taken from those pages or marked **UNKNOWN / UNVERIFIED**. Nothing is guessed. Wording is summarised, not copied.

## Boundaries of this phase (binding until Hormuud confirms otherwise)
Phase 2b-2 is a **fixture-only** implementation. These five boundaries apply to it and to every later step until each is changed deliberately, in the code, in this document and in the tests together:

1. **Undocumented behaviour stays UNKNOWN / UNVERIFIED.** Every behaviour the adapter relies on that the documentation does not confirm is listed in `smshormuud.UNVERIFIED`, tracked by the flags in `smshormuud.VERIFICATION` (all `False`), and shown in every configuration report (`/api/notification-outbox/config-check`, `scripts/check_incident_sms.py`). A test fails if any flag is set to `True` without that deliberate change.
2. **The `+252` to nine-digit conversion is NOT a confirmed Hormuud rule.** It is a reading of the single documented sample `61xxxxxxx` (flag `number_form_252_to_9_digits`). Whether Hormuud also accepts `252...` or `+252...`, and whether this form reaches a phone, is unknown and can only be learned in a separately approved live test. Numbers of any other country are refused without a request.
3. **The authentication of the delivery endpoints is an ASSUMPTION, not verified.** The documentation names none for `api/GetDelivery` or the delivery callback URL; the adapter would reuse the method configured for sending (flag `delivery_endpoints_authentication`). Polling is therefore **off** by default (`INCIDENT_SMS_HORMUUD_POLL`) and must not be relied on until Hormuud confirms it.
4. **The delivery status mapping stays empty** (`smshormuud.STATUS_VOCABULARY == {}`) until Hormuud confirms the actual `Status` / `DLRStatus` values (flag `delivery_status_values`). Nothing is ever reported as delivered or undelivered by this adapter; Hormuud's own word is recorded as reported, and the message ends as "no delivery report" after the timeout.
5. **No network transport exists, and nothing else changes.** The adapter's transport is a placeholder that refuses to connect (`smsprovider.NoTransport`), so `live_test` and `live` stay in dry run (the configuration check names the missing transport), the runtime switch still starts paused, consent, the single-number guard, the circuit breaker, the watchdog and the audit trail are unchanged, and no credential is read except by the provider that declares it.

Also not Hormuud's statement but **this project's decisions**, to be reviewed with Hormuud: which documented code is treated as account-level (201, 203, 204, 205), message-level (206, 207) or "may or may not have been accepted" (500) (flag `code_to_decision_mapping`), and the choice of the stricter reading where the help site and the 2022 PDF differ.

## The network transport (Phase 2b-3a): implemented, LOCKED, not activated
`backend/app/smstransport.py` is the real, production-grade HTTPS transport (Python standard library only). **In this stage it is never installed and never contacts Hormuud**; it was exercised only against a TLS server that exists inside the tests.

| Property | Implementation |
|---|---|
| Destination | fixed constants `smsapi.hormuud.com`, port 443; a request for anything else is refused before a socket exists |
| Endpoints | only `/token`, `/api/SendSMS`, `/api/sms/Send`, `/api/GetDelivery`, only `POST`; the bulk and legacy endpoints and the callback URL are not allowed |
| Request limits | three headers only (Content-Type, Accept, Authorization), no CR/LF/NUL in values, body <= 16 KiB |
| TLS | the system's default verifying context, TLS 1.2 or newer, certificate **and** host name checked; built when the transport is created, so a TLS problem (for example antivirus software refusing it) is a configuration problem found before any send |
| Proxies, redirects | no proxy from the environment is used or read; a redirect is never followed (its status is returned, and the adapter does not understand it) |
| Timeouts | connect 10 s, each read 25 s, whole request 40 s; the answer is capped at 64 KiB; one new connection per request, always closed |
| Silence | nothing is logged; failures carry only a state and a stable kind, never an address, header, number, secret or network text |

### What is known about a send (the states recorded with every message)
| State | Meaning | Who decides | Consequence |
|---|---|---|---|
| NOT_SENT | **measured at the socket**: no request byte was written | transport | safe to retry; counted by the circuit breaker |
| POSSIBLY_SENT | request bytes were written, the answer is missing or broken | transport | message is "unconfirmed"; **never re-sent** |
| PROVIDER_ACCEPTED | a documented success (code 200 with a message id) | adapter | accepted |
| PROVIDER_REFUSED | a documented refusal code (201, 203-207) | adapter | failed; account-level codes also count toward the breaker |
| UNKNOWN | an answer arrived but is not a documented Hormuud response (including code 500) | adapter | "unconfirmed"; **never re-sent** |

### Activation (fail closed, two independent locks plus conditions)
The real transport is installed only if ALL hold: the program constant `NETWORK_ACTIVATION_APPROVED` is `True` (**it is `False`; it is changed only by the separately approved live-test step**), `INCIDENT_SMS_NETWORK=enabled`, the requested mode is `live_test` or `live`, and the tests are not running. Otherwise the placeholder that refuses to connect is used, and the configuration check says why. The boundaries listed above (number form unconfirmed, delivery authentication assumed, no status mapping) are unchanged by this stage.

### A finding about this computer
Avast "Web/Mail Shield" intercepts TLS on this machine (a probe on 127.0.0.1 received a certificate issued by "Avast Web/Mail Shield Self-signed Root", not the server's own). Consequences for the live step: (1) a real connection to Hormuud would pass through the antivirus's inspection, and the antivirus would see the credentials; HTTPS scanning should be switched off for the server process before any real send; (2) a connection that the antivirus cuts appears as Windows error 10053 and is reported as `aborted_by_local_software`; (3) the socket-based TLS tests are skipped here (the in-memory TLS tests cover the same behaviour).

## Sources
| # | Source | What it is | Date |
|---|---|---|---|
| S1 | https://smsapi.hormuud.com/Help | API help index (endpoint list) | undated (footer 2026) |
| S2 | .../Help/Api/POST-api-SendSMS | `api/SendSMS` reference (Bearer) | undated |
| S3 | .../Help/Api/POST-api-sms-Send | `api/sms/Send` reference (Basic) | undated |
| S4 | .../Help/Api/POST-api-GetDelivery | `api/GetDelivery` reference | undated |
| S5 | .../Help/Api/GET-api-Delivery-GetDelivery_MessageId | delivery callback URL reference | undated |
| S6 | https://smsapi.hormuud.com/Documentation.pdf | "SMS API Documentation", 9 pages, **file created 2022-09-12** | 2022 |
| S7 | https://mysms.hormuud.com/guide | "How to use the Customer Portal" v1.0.0: a **portal user guide, not an API document** | undated |

### Current versus older documentation
* S1-S5 are the live help site. S6 is the older PDF (2022). Where they overlap they agree on endpoints, the request fields and the response shape.
* They differ in places (decisions in the right-hand column):

| Topic | S2/S3 (help site) | S6 (PDF 2022) | Decision |
|---|---|---|---|
| `senderid` | Required | Optional | **Always sent** (the stricter reading). A sender ID must be approved in the portal (S7). |
| `mType`, `eType` | Required, "set it -1" | not listed | **Sent as -1** (documented guidance). The JSON sample on S3 shows `"mType": 0`; the description is followed, the sample is not. |
| Bearer endpoint | `api/SendSMS` | `api/SendSMS` **and** `api/Outbound/SendSMS` | **`api/SendSMS` only.** `api/Outbound/SendSMS` is not on the help site: UNVERIFIED, not used. |
| `ResponseMessage` text | - | sample "Success"; its Postman image "SUCCESS!." | **Never relied on.** Only `ResponseCode` is interpreted. |
| Basic header text | - | prose "username: password" (with a space) next to a code sample using `CURLOPT_USERPWD` | Standard Basic form `username:password`, no space. The spacing in the PDF is an inconsistency: UNVERIFIED. |
| Portal for credentials | - | `business.hormuud.com` ("API PASSWORD" under the profile; one link is spelt `bussiness`) | S7 describes a different portal (`mysms.hormuud.com`) with "API keys". **Whether those keys are the username/password or token of S6 is NOT STATED: UNVERIFIED.** |

## Two authentication methods (never combined)
S6 states that the API accepts two. This project uses **exactly one, chosen explicitly** in `INCIDENT_SMS_HORMUUD_AUTH` (`bearer` or `basic`; empty or anything else = not configured). There is no fallback from one to the other.

**Bearer (S6)**
* `POST https://smsapi.hormuud.com/token`, `Content-Type: application/x-www-form-urlencoded`, body `grant_type=password&username=...&password=...` (values URL-encoded).
* The response is JSON; the documented field is `access_token` (S6 code sample and Postman image). **Token lifetime, `token_type`, `expires_in` and the error response: NOT STATED.**
* Then `Authorization: Bearer <access_token>` on every request. Endpoint: `POST api/SendSMS` (S1, S2).
* **Decision:** because the lifetime is not stated, **no token is cached or reused**: one token request precedes each send or status request.

**Basic (S6)**
* `Authorization: Basic <base64 of username:password>` on `POST api/sms/Send` (S1, S3). No token request.

## Send (`api/SendSMS` for Bearer, `api/sms/Send` for Basic): S2, S3, S6
Request (JSON, `Content-Type: application/json`; the help pages misspell it "appication/json"):

| Field | Type | Documented use | What this project sends |
|---|---|---|---|
| refid | string, optional | reference id "to refer for delivery reports" | the outbox message key (`<incident>:<kind>:<officer>`) |
| mobile | string, required | receiver number | see "Number format" |
| message | string, required | message content | the text |
| senderid | string (required per S2/S3, optional per S6) | sender/display name | `INCIDENT_SMS_HORMUUD_SENDER_ID` |
| mType | SMSType, required | "set it -1" | -1 |
| eType | EncodingType, required | "set it -1" | -1 |
| validity | integer, optional | "set it zero if you don't care" | 0 |
| delivery | integer, optional | "delivery time ... zero if you don't care" | 0 |
| UDH | string, optional | "set it empty string" | "" |
| RequestDate | string, optional | no description | not sent |

Response (JSON): `ResponseCode` (string), `ResponseMessage` (string), `Data`: `MessageID`, `Description`, `DeliveryCallBack`, `Details` (`TextLength`, `TotalCharacters`, `TotalSMS`, `IsGMS7Bit`, `ContainsUnicode`, `IsMultipart`, `ExtensionSet`, `UnicodeSet`, `MessageParts`). The pages give no types or descriptions for these.

### Documented response codes (S6 "RESPOND CODES")
| Code | Documented meaning | Interpretation in this project (a DECISION, not documentation) |
|---|---|---|
| 200 | SUCCESS | accepted, **only if `Data.MessageID` is a non-empty string**; otherwise UNKNOWN |
| 201 | Authentication Failed | refused, account-level (counts toward the circuit breaker) |
| 203 | Invalid Sender ID | refused, account-level (it will repeat for every message) |
| 204 | Zero Balance (Prepaid Account) | refused, account-level |
| 205 | Insufficient Balance (Prepaid Account) | refused, account-level |
| 206 | The allowed message parts are exceeded | refused, this message only |
| 207 | Wrong mobile number | refused, this message only |
| 500 | Unknown Error | **unknown whether the message was accepted: never re-sent** (the outbox marks it unconfirmed) |
| any other | not documented | UNKNOWN: unconfirmed, never re-sent |

Where these codes appear (the `ResponseCode` field, an HTTP status, or both) is **NOT STATED**. **No HTTP status code is documented anywhere**, so none is interpreted: only the JSON body is.

## Delivery reports
**Polling (S4):** `POST api/GetDelivery`, JSON body `{"MessageId": "<id>"}` (field `MessageId`; whether it is required is not stated). Response `DLResponse`: `ResponseCode`, `ResponseMessage`, `Data` = `MessageID`, `SMSCID`, `Org`, `Dest`, `Status` (all strings).
**S5** documents `GET api/Delivery/GetDelivery?MessageId={MessageId}` with the same response shape and describes it as a "delivery callback url". The `DeliveryCallBack` value in a send response points at it.
**Push (S6):** a callback URL is registered in the portal; Hormuud then calls it (POST or GET, your choice) with parameters `MessageID`, `Origin`, `Destination`, `Message`, `DLRStatus`, `DLRTime`; parameter names can be customised. **This needs a public address, which this project does not have and does not build.**

* **The values of `Status` / `DLRStatus` are NOT DOCUMENTED ANYWHERE.** Therefore **no value is mapped to "delivered" or "undelivered"**: the mapping table is empty (`smshormuud.STATUS_VOCABULARY`), a status is recorded as Hormuud's own word, and the message never becomes "delivered" on this adapter until real values are observed and added deliberately.
* **Authentication of the two delivery endpoints is NOT STATED.** The adapter would use the same configured method as for sending: an **ASSUMPTION, UNVERIFIED**. Polling is **off** unless `INCIDENT_SMS_HORMUUD_POLL=true`.

## Number format (UNVERIFIED: not a confirmed Hormuud rule)
The only documented example is `"mobile": "61xxxxxxx"` (nine digits, local form). Whether `252...` or `+252...` is accepted is **NOT STATED**. The adapter therefore converts a Somali international number `+252` + 9 digits to the nine-digit sample form, and **refuses any other number** without sending ("not documented for this country"). If the API wants another form it answers code 207 (documented), which is a safe failure.

## Other things the documentation does not say (all UNKNOWN)
Rate limits; message length limits (only that code 206 exists); whether `refid` is de-duplicated (so the adapter claims **no** idempotency and never retries an unclear send); sender-ID format rules (only that it must be approved); how errors look for the token endpoint; whether an HTTP error status accompanies the codes; response time limits (one Postman image shows 18.16 s for a send: an observation, not a promise); the exact meaning of `TotalSMS` (so it is not recorded as "billed").

## Configuration (all start with `INCIDENT_SMS_`; none shared with the Twilio identity-alert path)
`INCIDENT_SMS_PROVIDER=hormuud` selects it. `INCIDENT_SMS_HORMUUD_AUTH`, `INCIDENT_SMS_HORMUUD_USERNAME`, `INCIDENT_SMS_HORMUUD_PASSWORD`, `INCIDENT_SMS_HORMUUD_SENDER_ID` are required; `INCIDENT_SMS_HORMUUD_POLL` is optional. The base address `https://smsapi.hormuud.com/` is a constant, not configurable.
**This version has no network transport**, so the configuration check reports a problem and live_test / live stay in dry run. The real transport is Phase 2b-3 and needs your explicit approval.
