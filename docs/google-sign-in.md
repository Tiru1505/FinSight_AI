# Google sign-in

Until the two Google values below are set, the sign-in page shows email and password only.

## Set it up (about 5 minutes, free)

1. Open https://console.cloud.google.com/ and create or pick a project.
2. Open **Google Auth Platform** (APIs & Services → OAuth consent screen). Choose **External**, enter an app
   name and your email. While the app is in *Testing*, add each person's Google address under **Test users**.
3. Open **Clients → Create client**, type **Web application**. Under **Authorised redirect URIs** add exactly:
   - `http://localhost:5173/api/v1/auth/google/callback` for your own computer
   - `https://YOUR-DOMAIN/api/v1/auth/google/callback` if you deploy it
4. Copy the client ID and secret into `.env` (never commit this file or paste the secret into chat):

   ```
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   FINSIGHT_PUBLIC_URL=http://localhost:5173
   FINSIGHT_ADMIN_EMAILS=your.address@gmail.com
   ```

5. Restart the API, then open http://localhost:5173 (not 127.0.0.1) and choose **Continue with Google**.

## Who gets in

| `FINSIGHT_GOOGLE_SIGNUP` | What happens with a new Google account |
|---|---|
| `approval` (default) | The person waits until an admin approves them in **Admin → People** |
| `open` | They get a normal user account at once |
| `closed` | Refused; only existing accounts can sign in |

Addresses in `FINSIGHT_ADMIN_EMAILS` become admins when they sign in with Google. This works for Gmail and
Google Workspace addresses only, because Google doesn't run other mailboxes and can't prove who owns them now.
For the same reason, an existing password account is linked automatically only for those addresses.

## How it works and what is stored

- Server-side OpenID Connect code flow with `state`, `nonce` and PKCE. Google's scripts never load in the page.
- The ID token's signature, issuer, audience, expiry and nonce are checked, and the email must be verified.
- Stored: Google's account id, email and name. Google tokens are never stored, and only
  `openid email profile` is requested.
- An account an admin has turned off stays off, whatever the settings say.

## If it fails

- **redirect_uri_mismatch:** the URI in Google must match `FINSIGHT_PUBLIC_URL` + `/api/v1/auth/google/callback` exactly.
- **Access blocked:** the app is in Testing and that address isn't a test user.
- **"took too long or was interrupted":** open the app at the same address as `FINSIGHT_PUBLIC_URL`.
