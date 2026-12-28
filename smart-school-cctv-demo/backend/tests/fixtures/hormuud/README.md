# Hormuud fixtures

Recorded-contract fixtures for `app/smshormuud.py`. **No file here came from a call to Hormuud**: nothing was ever called. They are built only from the fields and structures that
Hormuud's public documentation lists (see `docs/HORMUUD_SMS_CONTRACT.md`); values are placeholders.

| File | Built from | Notes |
|---|---|---|
| token_response.json | Documentation.pdf (token example reads `access_token`) | only `access_token` is documented; other token fields, the lifetime and error responses are NOT STATED |
| send_success.json | Documentation.pdf "Response Formats" sample, Help SendSMS / sms-Send | `ResponseMessage` text differs between sources; it is never interpreted |
| send_code_201/203/204/205/206/207/500.json | Documentation.pdf "RESPOND CODES" | the document lists the codes and meanings only; **the body shape of an error response is UNVERIFIED** (`Data` is absent here) |
| delivery_response.json | Help POST-api-GetDelivery (DLResponse) | every value is a documented-sample placeholder; the real `Status` values are **NOT DOCUMENTED** (this file says UNVERIFIED-STATUS-VALUE) |
| synthetic_negative/* | **invented on purpose** | not Hormuud responses; they prove that anything undocumented is handled as UNKNOWN |

`tests/test_sms_hormuud.py` checks that no documented-fixture key is outside the documented field list.

Boundaries (see `docs/HORMUUD_SMS_CONTRACT.md`): fixtures prove how the adapter reads the documented structures. They do **not** confirm the number form, the delivery endpoints' authentication, or any status value; the delivery fixture's status word is a placeholder on purpose.
