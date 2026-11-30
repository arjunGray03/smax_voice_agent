# Org-scoped user email + org-selector login

## Problem

`users.email` has a global `UNIQUE` constraint (`backend/migrations/001_initial_schema.sql:16`). Inviting a member (`POST /org/members/invite`) inserts a new `users` row scoped to the inviting admin's org, but the insert is rejected by this global constraint whenever that email already exists as a user under *any* other organization — even though the two orgs are unrelated. The same global-uniqueness assumption underlies `/auth/register`.

Additionally, today's login flow (`POST /auth/login {email, password}`) resolves a user by email alone (`get_user_by_email` in `backend/api/services/org_service.py:66-74`), which only works because email is currently guaranteed globally unique. The JWT (`create_access_token` in `backend/api/services/auth_service.py`) embeds exactly one `org_id` per session — there is no multi-org-per-account concept anywhere in the schema.

## Decision

Allow the same email to exist as separate accounts (separate `users` rows, separate `id`/`password_hash`) under different organizations. Each org membership for a given email is an independent account with its own password. Login is extended with an explicit org-selection step so it stays unambiguous.

## 1. Database

New migration `backend/migrations/013_org_scoped_user_email.sql`:

```sql
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_email_key;
ALTER TABLE users ADD CONSTRAINT users_org_id_email_key UNIQUE (org_id, email);
```

- Safe to apply directly: loosening a constraint never invalidates existing data.
- `idx_users_email` (non-unique btree on `email`) is kept — it's needed for the new cross-org lookup-by-email query.

## 2. Backend

### `backend/api/services/org_service.py`
- `get_user_by_email(email)` → `get_user_by_email(email: str, org_id: str) -> dict | None`. Query becomes `WHERE email = %s AND org_id = %s`.
- New `get_orgs_for_email(email: str) -> list[dict]`: joins `users` to `organizations`, `SELECT u.org_id, o.name AS org_name FROM users u JOIN organizations o ON o.id = u.org_id WHERE u.email = %s`. Returns `[]` if no accounts match.
- `add_member`, `create_org_and_admin`: no code changes. The composite DB constraint alone changes what triggers `UniqueViolation` — it now only fires for a true duplicate within the same org.

### `backend/shared/schemas/auth.py`
- `LoginRequest` gains `org_id: str` (required).
- New `OrgLookupRequest { email: EmailStr }` and `OrgLookupResponse` (list of `{org_id: str, org_name: str}`).

### `backend/api/routers/auth.py`
- New endpoint `POST /auth/login/orgs`, unauthenticated, body `OrgLookupRequest`, returns `list[OrgOption]` from `get_orgs_for_email`. No error on empty result — returns `[]`.
- `login()`: calls `get_user_by_email(payload.email, payload.org_id)`. Not-found and wrong-password both raise the existing generic `401 "Incorrect email or password."` — behavior unchanged from today, just re-scoped.
- `register()`: unchanged. The `except psycopg2.errors.UniqueViolation` / `"email" in constraint` check (auth.py:44) still matches, since Postgres auto-names the new composite constraint `users_org_id_email_key`, which still contains the substring `"email"`.
- `invite_member` in `org.py`: unchanged code; the existing `except psycopg2.errors.UniqueViolation: raise HTTPException(400, "Email already exists")` now only fires for genuine within-org duplicates, which is the actual bug fix.

## 3. Frontend (`smax_frontend/app/login/page.tsx`, `smax_frontend/lib/api.ts`)

`api.auth`:
- add `lookupOrgs: (email: string) => request<{org_id: string; org_name: string}[]>("/auth/login/orgs", {method: "POST", body: JSON.stringify({email})})`
- `login` gains `org_id` in its payload type.

Login page becomes a two-step form on one page (no route change):

- **Step 1 — email**: email input + "Continue" button. On submit, calls `lookupOrgs(email)`.
  - 1 result → store `org_id`/`org_name`, auto-advance to Step 2 (no extra click).
  - 2+ results → render a simple radio/list of org names; picking one advances to Step 2.
  - 0 results → advance to Step 2 anyway with `org_id` left `undefined`; the follow-up `/auth/login` call will fail with the same generic "Incorrect email or password" as a genuinely wrong password would, so a nonexistent email isn't distinguishable from a wrong password.
- **Step 2 — password**: shows selected org name (read-only, or omitted if none was resolved) + password field + "Sign in", calls `api.auth.login({email, org_id, password})`. A "← back" link returns to Step 1 (keeps the typed email).

Existing single-org accounts (the overwhelming majority, including everything created via `/auth/register` today) see one extra network round-trip but no extra click, since the single-match case auto-advances.

## Out of scope

- No UI/API for a user to see or switch between multiple org accounts after logging in (each login is to exactly one resolved account, same as today).
- No rate-limiting/enumeration hardening added to `/auth/login/orgs` beyond what already exists on other public endpoints — this is an internal B2B tool, not a change in overall security posture from today's login endpoint.
- No dedup/backfill needed since the constraint change is a pure loosening.
