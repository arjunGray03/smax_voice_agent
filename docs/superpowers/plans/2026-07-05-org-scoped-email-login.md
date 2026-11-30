# Org-scoped user email + org-selector login — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Allow the same email to be invited/registered under multiple organizations (fixing the invite-member bug where an email already used in another org is wrongly rejected), by moving the `users.email` uniqueness constraint from global to per-org, and adding an org-disambiguation step to login.

**Architecture:** A DB migration loosens `users.email UNIQUE` to `UNIQUE(org_id, email)`. `get_user_by_email` gains an optional `org_id` filter (backward compatible — omitted means "old" global-style lookup). A new `POST /auth/login/orgs` endpoint lets the frontend look up which org(s) an email belongs to; `LoginRequest` gains an optional `org_id` used to disambiguate when more than one org matches. The frontend login page becomes a two-step form (email → org picker if needed → password).

**Tech Stack:** FastAPI, psycopg2 (raw SQL, no ORM), pytest + `TestClient` against a real Postgres test DB, Next.js/React frontend, TypeScript.

---

## Design deviation from spec (noted for the record)

The spec (`docs/superpowers/specs/2026-07-05-org-scoped-email-login-design.md`) says `LoginRequest.org_id` is required. This plan makes it **optional** instead: when omitted, login falls back to the old single-match-by-email lookup, and returns a `409` only if that email is genuinely ambiguous (belongs to 2+ orgs). This is strictly backward compatible with every existing single-org account and test, and still satisfies the spec's actual goal (an org selector appears when — and only when — needed). The frontend still implements the full two-step flow from the spec.

---

### Task 1: Database migration — loosen email uniqueness to per-org

**Files:**
- Create: `backend/migrations/013_org_scoped_user_email.sql`

- [ ] **Step 1: Write the migration file**

```sql
-- Allow the same email to belong to separate accounts in different organizations.
-- Each org membership for a given email is an independent account with its own
-- password_hash — this is not a shared cross-org identity.
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_email_key;
ALTER TABLE users ADD CONSTRAINT users_org_id_email_key UNIQUE (org_id, email);
```

- [ ] **Step 2: Apply the migration to the dev/test database**

Run from `backend/`:
```bash
python migrations/run_migration.py
```
Expected output includes `Migration 013_org_scoped_user_email applied successfully.` (earlier migrations will print "already applied, skipping").

- [ ] **Step 3: Verify the constraint change in psql**

```bash
python -c "
import os
from pathlib import Path
from dotenv import load_dotenv
import psycopg2
load_dotenv(Path('.env'))
conn = psycopg2.connect(os.getenv('DATABASE_URL'))
cur = conn.cursor()
cur.execute(\"SELECT conname FROM pg_constraint WHERE conrelid = 'users'::regclass AND contype = 'u'\")
print(cur.fetchall())
"
```
Expected: `[('users_org_id_email_key',)]` — `users_email_key` must be gone, `users_org_id_email_key` present.

- [ ] **Step 4: Commit**

```bash
git add backend/migrations/013_org_scoped_user_email.sql
git commit -m "db: scope users.email uniqueness to org_id instead of global"
```

---

### Task 2: `get_user_by_email` — optional org_id filter, plus `get_orgs_for_email`

**Files:**
- Modify: `backend/api/services/org_service.py:66-74`
- Test: `backend/tests/test_org_service.py` (new file)

- [ ] **Step 1: Write the failing tests**

Create `backend/tests/test_org_service.py`:
```python
import pytest
from api.services.org_service import get_user_by_email, get_orgs_for_email


@pytest.fixture
def two_org_same_email(client):
    email = "sameemail@smax-test.com"
    reg1 = client.post("/api/v1/auth/register", json={
        "org_name": "First Org For Shared Email",
        "email": email,
        "password": "firstorgpass1",
    }).json()
    reg2 = client.post("/api/v1/auth/register", json={
        "org_name": "Second Org For Shared Email",
        "email": email,
        "password": "secondorgpass2",
    }).json()
    return email, reg1, reg2


def test_get_user_by_email_without_org_id_returns_a_match(client, two_org_same_email):
    email, _, _ = two_org_same_email
    user = get_user_by_email(email)
    assert user is not None
    assert user["email"] == email


def test_get_user_by_email_with_org_id_returns_that_orgs_account(client, two_org_same_email):
    from api.services.auth_service import decode_access_token
    email, reg1, reg2 = two_org_same_email
    org1_id = decode_access_token(reg1["access_token"])["org_id"]
    org2_id = decode_access_token(reg2["access_token"])["org_id"]

    user1 = get_user_by_email(email, org1_id)
    user2 = get_user_by_email(email, org2_id)
    assert str(user1["org_id"]) == org1_id
    assert str(user2["org_id"]) == org2_id
    assert user1["id"] != user2["id"]


def test_get_orgs_for_email_lists_every_matching_org(client, two_org_same_email):
    email, reg1, reg2 = two_org_same_email
    matches = get_orgs_for_email(email)
    assert len(matches) == 2
    names = {m["org_name"] for m in matches}
    assert names == {"First Org For Shared Email", "Second Org For Shared Email"}


def test_get_orgs_for_email_empty_for_unknown_email(client):
    assert get_orgs_for_email("nobody-at-all@smax-test.com") == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_org_service.py -v`
Expected: `test_get_user_by_email_with_org_id_returns_that_orgs_account` and both `get_orgs_for_email` tests FAIL — first two register calls will actually fail at the fixture level with `AssertionError`/`KeyError` or a 400, because today's global email constraint rejects the second registration; `get_orgs_for_email` doesn't exist yet (`ImportError`).

- [ ] **Step 3: Implement `get_user_by_email` (optional org_id) and `get_orgs_for_email`**

Replace `backend/api/services/org_service.py:66-74`:
```python
def get_user_by_email(email: str, org_id: str | None = None) -> dict | None:
    with get_db() as conn:
        cur = conn.cursor()
        if org_id:
            cur.execute(
                "SELECT id, org_id, email, password_hash, role, created_at FROM users "
                "WHERE email = %s AND org_id = %s",
                (email, org_id),
            )
        else:
            cur.execute(
                "SELECT id, org_id, email, password_hash, role, created_at FROM users WHERE email = %s",
                (email,),
            )
        row = cur.fetchone()
    return dict(row) if row else None


def get_orgs_for_email(email: str) -> list[dict]:
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT u.org_id, o.name AS org_name
            FROM users u
            JOIN organizations o ON o.id = u.org_id
            WHERE u.email = %s
            ORDER BY o.name
            """,
            (email,),
        )
        rows = cur.fetchall()
    return [dict(r) for r in rows]
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_org_service.py -v`
Expected: all 5 tests PASS (registering the same email twice now succeeds because Task 1's migration is already applied).

- [ ] **Step 5: Commit**

```bash
git add backend/api/services/org_service.py backend/tests/test_org_service.py
git commit -m "feat: scope get_user_by_email to org_id, add get_orgs_for_email lookup"
```

---

### Task 3: `POST /auth/login/orgs` endpoint + optional `org_id` on login

**Files:**
- Modify: `backend/shared/schemas/auth.py:17-19` (LoginRequest), add new schemas
- Modify: `backend/api/routers/auth.py:1-70`
- Test: `backend/tests/test_auth.py`

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_auth.py`:
```python
def test_login_orgs_returns_empty_list_for_unknown_email(client):
    resp = client.post("/api/v1/auth/login/orgs", json={"email": "nobody-x@smax-test.com"})
    assert resp.status_code == 200
    assert resp.json() == []


def test_login_orgs_lists_all_orgs_for_shared_email(client):
    email = "multiorg@smax-test.com"
    client.post("/api/v1/auth/register", json={
        "org_name": "Multi Org Alpha", "email": email, "password": "alphapass1",
    })
    client.post("/api/v1/auth/register", json={
        "org_name": "Multi Org Beta", "email": email, "password": "betapass12",
    })
    resp = client.post("/api/v1/auth/login/orgs", json={"email": email})
    assert resp.status_code == 200
    names = {o["org_name"] for o in resp.json()}
    assert names == {"Multi Org Alpha", "Multi Org Beta"}
    assert all("org_id" in o for o in resp.json())


def test_login_without_org_id_conflicts_when_email_is_ambiguous(client):
    email = "conflict@smax-test.com"
    client.post("/api/v1/auth/register", json={
        "org_name": "Conflict Org One", "email": email, "password": "onepassword1",
    })
    client.post("/api/v1/auth/register", json={
        "org_name": "Conflict Org Two", "email": email, "password": "twopassword2",
    })
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": "onepassword1"})
    assert resp.status_code == 409


def test_login_with_org_id_disambiguates_correctly(client):
    email = "pickorg@smax-test.com"
    reg1 = client.post("/api/v1/auth/register", json={
        "org_name": "Pick Org One", "email": email, "password": "onepassword1",
    }).json()
    client.post("/api/v1/auth/register", json={
        "org_name": "Pick Org Two", "email": email, "password": "twopassword2",
    })
    orgs = client.post("/api/v1/auth/login/orgs", json={"email": email}).json()
    org1_id = next(o["org_id"] for o in orgs if o["org_name"] == "Pick Org One")

    resp = client.post("/api/v1/auth/login", json={
        "email": email, "password": "onepassword1", "org_id": org1_id,
    })
    assert resp.status_code == 200
    assert "access_token" in resp.json()

    resp_wrong_org = client.post("/api/v1/auth/login", json={
        "email": email, "password": "onepassword1", "org_id": next(o["org_id"] for o in orgs if o["org_name"] == "Pick Org Two"),
    })
    assert resp_wrong_org.status_code == 401
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd backend && python -m pytest tests/test_auth.py -v -k "login_orgs or login_without_org_id or login_with_org_id"`
Expected: all 4 new tests FAIL — `/auth/login/orgs` doesn't exist (404), and `/auth/login` doesn't accept/require `org_id` disambiguation yet (no 409 raised).

- [ ] **Step 3: Add schemas**

In `backend/shared/schemas/auth.py`, replace the existing `LoginRequest` (lines 17-19) and add two new classes after it:
```python
class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    org_id: str | None = None


class OrgLookupRequest(BaseModel):
    email: EmailStr


class OrgOption(BaseModel):
    org_id: str
    org_name: str
```

- [ ] **Step 4: Implement the router changes**

In `backend/api/routers/auth.py`, update the imports (lines 2-21):
```python
from shared.schemas.auth import (
    RegisterRequest, LoginRequest, RefreshRequest,
    TokenResponse, AccessTokenResponse, UserMeResponse,
    UpdateProfileRequest, ChangePasswordRequest,
    OrgLookupRequest, OrgOption,
)
from api.services.auth_service import (
    verify_password,
    hash_password,
    create_access_token,
    create_refresh_token,
    hash_token,
    store_refresh_token,
    invalidate_refresh_token,
)
from api.services.org_service import (
    create_org_and_admin,
    get_user_by_email,
    get_user_by_id,
    get_org_by_id,
    get_orgs_for_email,
)
```

Replace the `login` function (lines 58-70):
```python
@router.post("/login/orgs", response_model=list[OrgOption])
def login_orgs(payload: OrgLookupRequest):
    matches = get_orgs_for_email(payload.email)
    return [OrgOption(org_id=str(m["org_id"]), org_name=m["org_name"]) for m in matches]


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest):
    if payload.org_id:
        user = get_user_by_email(payload.email, payload.org_id)
    else:
        matches = get_orgs_for_email(payload.email)
        if len(matches) > 1:
            raise HTTPException(
                status_code=409,
                detail="Multiple organizations found for this email. Please specify which organization to sign in to.",
            )
        user = get_user_by_email(payload.email)

    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Incorrect email or password.")

    access_token = create_access_token(str(user["id"]), str(user["org_id"]), user["role"])
    refresh_token, token_hash = create_refresh_token()

    with get_db() as conn:
        store_refresh_token(conn, str(user["id"]), token_hash)

    return TokenResponse(access_token=access_token, refresh_token=refresh_token)
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd backend && python -m pytest tests/test_auth.py -v`
Expected: all tests in the file PASS, including the 4 new ones and the pre-existing ones (`test_login_with_valid_credentials`, `test_login_wrong_password_returns_401`, etc. — these have no `org_id` in their payload and single-org accounts, so they hit the `else` branch with exactly one match).

- [ ] **Step 6: Run the full backend test suite to check for regressions**

Run: `cd backend && python -m pytest tests -v`
Expected: all tests PASS, including `backend/tests/test_org.py::test_patch_org_requires_admin` (logs in without `org_id`, single-org member account) and `backend/tests/test_provider_keys.py::test_get_decrypted_key_returns_plaintext` (calls `get_user_by_email("provkeys@smax-test.com")` with one positional arg — still valid since `org_id` is optional).

- [ ] **Step 7: Commit**

```bash
git add backend/shared/schemas/auth.py backend/api/routers/auth.py backend/tests/test_auth.py
git commit -m "feat: add /auth/login/orgs lookup and org_id disambiguation to login"
```

---

### Task 4: Verify the invite-member bug is actually fixed

**Files:**
- Modify: `backend/tests/test_org.py`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_org.py`:
```python
def test_invite_same_email_already_used_in_another_org_succeeds(client):
    shared_email = "crossorg@smax-test.com"

    admin_a = client.post("/api/v1/auth/register", json={
        "org_name": "Org A For Cross Invite", "email": "admin-a@smax-test.com", "password": "pass1234a",
    }).json()
    admin_a_headers = {"Authorization": f"Bearer {admin_a['access_token']}"}
    resp_a = client.post("/api/v1/org/members/invite", headers=admin_a_headers, json={
        "email": shared_email, "role": "member", "password": "memberpassA1",
    })
    assert resp_a.status_code == 201

    admin_b = client.post("/api/v1/auth/register", json={
        "org_name": "Org B For Cross Invite", "email": "admin-b@smax-test.com", "password": "pass1234b",
    }).json()
    admin_b_headers = {"Authorization": f"Bearer {admin_b['access_token']}"}
    resp_b = client.post("/api/v1/org/members/invite", headers=admin_b_headers, json={
        "email": shared_email, "role": "member", "password": "memberpassB1",
    })
    # Before the fix this returned 400 "Email already exists" even though
    # the email belongs to an unrelated org.
    assert resp_b.status_code == 201
    assert resp_a.json()["id"] != resp_b.json()["id"]
```

- [ ] **Step 2: Run the test to verify it fails (on a checkout *before* Task 1's migration) or passes now**

Run: `cd backend && python -m pytest tests/test_org.py::test_invite_same_email_already_used_in_another_org_succeeds -v`
Expected: PASSES now (Task 1's migration is already applied by this point in the plan) — this test's purpose is regression protection, confirming the original bug report is fixed end-to-end through the real invite endpoint.

- [ ] **Step 3: Run the full backend suite once more**

Run: `cd backend && python -m pytest tests -v`
Expected: all tests PASS.

- [ ] **Step 4: Commit**

```bash
git add backend/tests/test_org.py
git commit -m "test: verify inviting an email already used in another org succeeds"
```

---

### Task 5: Frontend — `api.auth.lookupOrgs` and updated `login`

**Files:**
- Modify: `smax_frontend/lib/api.ts:132-136`

- [ ] **Step 1: Update `api.auth` in `lib/api.ts`**

Replace lines 132-136:
```typescript
    login: (data: { email: string; password: string; org_id?: string }) =>
      request<{ access_token: string; refresh_token: string }>(
        "/auth/login",
        { method: "POST", body: JSON.stringify(data) },
      ),

    lookupOrgs: (email: string) =>
      request<{ org_id: string; org_name: string }[]>(
        "/auth/login/orgs",
        { method: "POST", body: JSON.stringify({ email }) },
      ),
```

- [ ] **Step 2: Type-check**

Run: `cd smax_frontend && npx tsc --noEmit -p .`
Expected: no errors (this is an additive change; no existing caller passes an `org_id` yet, and it's optional).

- [ ] **Step 3: Commit**

```bash
git add smax_frontend/lib/api.ts
git commit -m "feat(frontend): add lookupOrgs API call, allow org_id on login"
```

---

### Task 6: Frontend — two-step login form

**Files:**
- Modify: `smax_frontend/app/login/page.tsx:39-148` (`LoginForm` component)

- [ ] **Step 1: Replace the `LoginForm` component**

Replace lines 39-148 of `smax_frontend/app/login/page.tsx`:
```tsx
type Step = "email" | "org-picker" | "password";

function LoginForm() {
  const [step, setStep] = useState<Step>("email");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [orgOptions, setOrgOptions] = useState<{ org_id: string; org_name: string }[]>([]);
  const [selectedOrg, setSelectedOrg] = useState<{ org_id: string; org_name: string } | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const router = useRouter();

  const handleEmailSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const orgs = await api.auth.lookupOrgs(email);
      if (orgs.length > 1) {
        setOrgOptions(orgs);
        setStep("org-picker");
      } else {
        setSelectedOrg(orgs[0] ?? null);
        setStep("password");
      }
    } catch (err: unknown) {
      setError(friendlyError(err, "Something went wrong"));
    } finally {
      setLoading(false);
    }
  };

  const handleOrgPick = (org: { org_id: string; org_name: string }) => {
    setSelectedOrg(org);
    setStep("password");
  };

  const handlePasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setLoading(true);
    const toastId = toast.loading("Signing in…");
    try {
      const data = await api.auth.login({ email, password, org_id: selectedOrg?.org_id });
      saveToken(data.access_token, data.refresh_token);
      toast.success("Welcome back!", { id: toastId });
      router.push("/dashboard");
    } catch (err: unknown) {
      const msg = friendlyError(err, "Invalid credentials");
      setError(msg);
      toast.error(msg, { id: toastId });
    } finally {
      setLoading(false);
    }
  };

  const backToEmail = () => {
    setStep("email");
    setPassword("");
    setError("");
    setSelectedOrg(null);
    setOrgOptions([]);
  };

  return (
    <>
      <Suspense fallback={null}>
        <ExpiredBanner />
      </Suspense>

      <h1 className="text-2xl font-bold mb-1" style={{ color: "#FFFFFF", letterSpacing: "-0.03em" }}>
        Welcome back
      </h1>
      <p className="text-sm mb-8" style={{ color: "#A0A0A0" }}>
        Sign in to your workspace
      </p>

      {step === "email" && (
        <form onSubmit={handleEmailSubmit} className="space-y-4">
          <div className="space-y-1.5">
            <Label htmlFor="email" style={{ color: "#A0A0A0" }}>
              Email
            </Label>
            <Input
              id="email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
              required
              autoFocus
              style={{ backgroundColor: "#1A1A1A", borderColor: "#292929", color: "#FFFFFF" }}
            />
          </div>
          {error && <p className="text-sm text-red-400">{error}</p>}
          <Button type="submit" className="w-full" variant="gradient" disabled={loading}>
            {loading ? "Checking…" : "Continue"}
          </Button>
        </form>
      )}

      {step === "org-picker" && (
        <div className="space-y-4">
          <p className="text-sm" style={{ color: "#A0A0A0" }}>
            This email is used in multiple workspaces. Which one do you want to sign in to?
          </p>
          <div className="space-y-2">
            {orgOptions.map((org) => (
              <button
                key={org.org_id}
                type="button"
                onClick={() => handleOrgPick(org)}
                className="w-full text-left px-4 py-3 rounded-lg text-sm"
                style={{ backgroundColor: "#1A1A1A", border: "1px solid #292929", color: "#FFFFFF" }}
              >
                {org.org_name}
              </button>
            ))}
          </div>
          <button type="button" onClick={backToEmail} className="text-xs hover:underline" style={{ color: "#C47DE5" }}>
            ← back
          </button>
        </div>
      )}

      {step === "password" && (
        <form onSubmit={handlePasswordSubmit} className="space-y-4">
          {selectedOrg && (
            <p className="text-xs" style={{ color: "#A0A0A0" }}>
              Signing in to <span style={{ color: "#FFFFFF" }}>{selectedOrg.org_name}</span>
            </p>
          )}
          <div className="space-y-1.5">
            <div className="flex items-center justify-between">
              <Label htmlFor="password" style={{ color: "#A0A0A0" }}>
                Password
              </Label>
              <button type="button" className="text-xs hover:underline" style={{ color: "#C47DE5" }} suppressHydrationWarning>
                Forgot password?
              </button>
            </div>
            <Input
              id="password"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••"
              required
              autoFocus
              style={{ backgroundColor: "#1A1A1A", borderColor: "#292929", color: "#FFFFFF" }}
            />
          </div>
          {error && <p className="text-sm text-red-400">{error}</p>}
          <Button type="submit" className="w-full" variant="gradient" disabled={loading}>
            {loading ? "Signing in…" : "Sign in"}
          </Button>
          <button type="button" onClick={backToEmail} className="text-xs hover:underline" style={{ color: "#C47DE5" }}>
            ← back
          </button>
        </form>
      )}

      <p className="text-center text-sm mt-6" style={{ color: "#A0A0A0" }}>
        Don&apos;t have an account?{" "}
        <Link href="/register" style={{ color: "#C47DE5" }} className="hover:underline">
          Create workspace →
        </Link>
      </p>
    </>
  );
}
```

- [ ] **Step 2: Type-check**

Run: `cd smax_frontend && npx tsc --noEmit -p .`
Expected: no errors.

- [ ] **Step 3: Manual verification**

There is no frontend test runner in this project (`package.json` has no `test` script, no jest/vitest/playwright config) — verify by running the dev server and driving the flow in a browser:

Run: `cd smax_frontend && npm run dev`

Then in a browser:
1. Go to `/login`, enter an existing single-org account's email, click Continue → should skip straight to the password field (no org picker), sign in normally.
2. Using two accounts created in Task 4's test scenario (or manually register two orgs with the same email), enter that shared email, click Continue → should show both org names as clickable options; picking one advances to the password field labeled with that org's name; signing in with that org's correct password succeeds and lands on `/dashboard`; signing in with the *other* org's password (while this org is selected) fails with "Invalid credentials".
3. Enter a nonexistent email, click Continue → advances straight to password (no org picker, no error) — submitting any password shows the same generic "Invalid credentials" as a real wrong password would.

- [ ] **Step 4: Commit**

```bash
git add smax_frontend/app/login/page.tsx
git commit -m "feat(frontend): two-step login form with org picker for shared emails"
```

---

## Summary of what this plan does NOT change (explicitly out of scope)

- No UI/API for switching between multiple org accounts after login.
- No changes to `/auth/register`, `add_member`, or their existing `UniqueViolation` error handling — they already work correctly once Task 1's constraint change is live.
- No rate-limiting added to the new unauthenticated `/auth/login/orgs` endpoint.
- Does not touch the previously-identified (separate) bugs in `PATCH /auth/me` (silent field wipe) or the missing null-check in `update_me` — those are unrelated to this feature and were left for a separate task per the user's original request scope.
