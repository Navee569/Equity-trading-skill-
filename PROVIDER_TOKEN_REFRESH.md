# Market-data token status and renewal (paper mode)

The dashboard shows each provider's credential source, expiry state, and last
observed authentication result. A saved credential is not proof that the
provider accepted it. Before a new paper buy, the app still requires fresh
broker candles, a fresh broker quote, and verified market status. If neither
Upstox nor FYERS has a configured, unexpired credential, pending paper buys
are cancelled and new paper buys are blocked. Public NSE data and Yahoo can
still support labeled research; they cannot authorize a paper buy.

## Entering expiry information

When saving a token in Settings, you may enter its **actual** expiry in your
computer's local time. The app stores an offset-aware timestamp and displays
it in India time. If the provider shows a date without an exact time, leave
the field blank instead of inventing an hour; the dashboard will say
`EXPIRY_UNKNOWN`. The app warns seven days before a known Upstox expiry and
two hours before a known FYERS expiry. A known expired token is never sent to
the data adapter. An unknown expiry is allowed to be checked, but only a
successful current provider response can pass the entry data gate.

For environment credentials, set `UPSTOX_ANALYTICS_EXPIRES_AT` or
`FYERS_ACCESS_EXPIRES_AT` to an offset-aware ISO timestamp, such as
`2026-11-02T15:30:00+05:30`. For mounted Compose secrets, place that timestamp
in `upstox_analytics_expires_at` or `fyers_access_expires_at` beside the
corresponding token files. Invalid expiry metadata fails closed. The selected
credential source's expiry takes precedence along with its token; sources are
never mixed. Do not put credentials in source files or commit them.

## Upstox Analytics Token

Upstox documents the **Analytics Token** as read-only, valid for one year from
generation, with one token permitted per account. Sign in to
[Upstox Developer Apps](https://account.upstox.com/developer/apps), open
**Analytics**, choose **Generate Token**, confirm, and copy the new token.
That page displays its creation and expiry dates. Replace the existing token
in Settings or in the same local external source currently taking priority.
If an old token must be revoked, use the page's **Revoke** control. This app
does not automate token generation or treat the ordinary Upstox OAuth access
token as an Analytics Token. [Official Upstox Analytics Token guide](https://upstox.com/developer/api-documentation/analytics-token/).

## FYERS access token

FYERS documents a user-app login flow: visit its Login API, complete the
login, receive an `auth_code` at the configured redirect URI, then validate
that code using `appIdHash` (SHA-256 of API ID plus app secret) to obtain an
access token. Replace the saved FYERS App ID and access token together in
Settings or the same local external source. FYERS also documents that a
refresh token can generate a new access token and that the refresh token is
valid for 15 days. This app does not store the app secret or refresh token and
does not implement automatic renewal. The linked official pages do not give
an exact universal access-token expiry timestamp, so enter one only if your
FYERS account or token response provides it; otherwise leave expiry unknown.
[Official FYERS login flow](https://support.fyers.in/portal/en/kb/articles/how-does-the-authentication-and-login-flow-work-for-user-apps-on-fyers) and
[official FYERS refresh-token guidance](https://support.fyers.in/portal/en/kb/articles/what-is-the-function-of-the-refresh-token-in-fyers).

Never paste a token, app secret, or refresh token into chat, a screenshot, or
a Git commit. The dashboard and provider audit contain status labels only.
