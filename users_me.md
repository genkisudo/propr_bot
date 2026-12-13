# `GET /users/me`: Get the current user

Returns the profile of the user who owns the API key.

| | |
|---|---|
| **Method** | `GET` |
| **URL** | `https://api.propr.xyz/v1/users/me` |
| **Auth** | Required: `X-API-Key` header (`pk_live_...`) |
| **Rate limit** | 1,200 requests/min per key |
| **Body / params** | None |

## Request

```bash
curl -H "X-API-Key: $PROPR_API_KEY" https://api.propr.xyz/v1/users/me
```

```python
import os, requests

r = requests.get(
    "https://api.propr.xyz/v1/users/me",
    headers={"X-API-Key": os.environ["PROPR_API_KEY"]},
    timeout=10,
)
r.raise_for_status()
user_id = r.json()["userId"]
```

## Response: `200 OK`

Example (values redacted):

```json
{
  "userId": "urn:prp-user:XXXXXXXXXXXX",
  "role": "user",
  "status": "active",
  "isSystem": false,
  "apiRateLimitPerMinute": null,
  "stripeCustomerId": "cus_XXXXXXXX",
  "paysagiCustomerEmail": null,
  "onfidoApplicantId": "00000000-0000-0000-0000-000000000000",
  "createdAt": "2026-05-31T09:39:01.087Z",
  "updatedAt": "2026-07-12T17:09:18.129Z",
  "deletedAt": null,
  "avatar": {
    "fileId": null,
    "url": "https://cdn.propr.xyz/static/avatars/avatar-07.svg",
    "expiresAt": null
  },
  "profile": {
    "userId": "urn:prp-user:XXXXXXXXXXXX",
    "name": "Jane Doe",
    "firstName": "Jane",
    "lastName": "Doe",
    "email": "jane@example.com",
    "username": "janedoe",
    "isPublic": false
  },
  "reviewScopes": [],
  "reviewPolicies": []
}
```

### Fields

| Field | Type | Description |
|---|---|---|
| `userId` | string | User URN (`urn:prp-user:...`). Other endpoints use it as the user ID. |
| `role` | string | Account role, e.g. `user`. |
| `status` | string | Account status, e.g. `active`. |
| `isSystem` | boolean | Whether this is an internal system account. |
| `apiRateLimitPerMinute` | number \| null | Custom rate limit. `null` means the default (1,200/min). |
| `stripeCustomerId` | string \| null | Stripe customer ID used for billing. |
| `paysagiCustomerEmail` | string \| null | Email for the Paysagi payment provider, if linked. |
| `onfidoApplicantId` | string \| null | Onfido KYC applicant ID, if KYC was started. |
| `createdAt` / `updatedAt` | string (ISO 8601) | When the account was created and last updated. |
| `deletedAt` | string \| null | Deletion time. `null` if the account is active. |
| `avatar.fileId` | string \| null | ID of an uploaded avatar. `null` when using a default avatar. |
| `avatar.url` | string | Avatar image URL. |
| `avatar.expiresAt` | string \| null | Expiry time of the URL if it is signed. |
| `profile.userId` | string | Same as the top-level `userId`. |
| `profile.name` | string | Display name. |
| `profile.firstName` / `profile.lastName` | string | Name parts. |
| `profile.email` | string | Account email. |
| `profile.username` | string | Public handle. |
| `profile.isPublic` | boolean | Whether the profile is publicly visible. |
| `reviewScopes` | array | Review permissions (empty for normal users). |
| `reviewPolicies` | array | Review policies (empty for normal users). |

## Errors

| Status | Body | Cause |
|---|---|---|
| `401` | `{"code":10002,"message":"unauthorized"}` | Header missing, or key invalid or revoked. |
| `429` | n/a | Rate limit exceeded (documented limit, not tested). |

## Notes

- The response contains PII (email, KYC ID, Stripe ID), so don't log it in full.
- This is a cheap way to check that the key is valid when the bot starts, after `GET /health`.
- Tested live on 2026-12-13.
