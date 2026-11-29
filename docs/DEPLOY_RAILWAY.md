# Deploying TradeGuard on Railway

Two Railway services from one GitHub repository:

| Service | Root directory | What it runs | Copies |
|---|---|---|---|
| `backend` | `backend` | FastAPI trading engine (`backend/Dockerfile`) | **exactly 1** (state lives in memory) |
| `frontend` | `frontend` | Next.js app (`frontend/Dockerfile`) | 1 or more |

Railway provides HTTPS addresses like `https://tradeguard-backend-production.up.railway.app`.
Keys go into each service's **Variables**, never into code or git.

---

## Before you start

1. **Create your login on your Mac first.** First-time account setup is switched off on Railway, by design. Open the app locally and use **"First time? Create your login"**.
2. **Run only one backend at a time.** Your Mac backend and the Railway backend share the same Supabase database. If both run, two engines write to the same paper-trading run. Stop the Mac backend (Ctrl+C in its terminal) once Railway's is live.
3. **Zerodha allows one Redirect URL per Kite app.** When you point it at Railway, "Log in with Zerodha" stops working on your Mac until you change it back.

## 1. Put the code on GitHub (private)

The repository's `.gitignore` keeps out `.env` files (keys), the local data cache, `node_modules` and `.venv`.

1. On github.com, click **New repository**, name it `tradeguard`, choose **Private**, and **don't** add a README or .gitignore.
2. In a terminal:

```bash
cd ~/Downloads/WORK/tradeguard
git remote add origin https://github.com/<your-username>/tradeguard.git
git push -u origin main
```

Before the first push, confirm no secrets are included: `git ls-files | grep -i env` should list only the `.env.example` / `.env.local.example` templates.

## 2. Create the Railway project

1. On railway.com, click **New Project → Deploy from GitHub repo** and pick `tradeguard`.
2. Add a second service from the same repo, so there are two.
3. In each service's **Settings**:
   - **backend:** Root Directory `backend`. It uses `backend/railway.json`: Dockerfile build, health check `/api/health`, 1 replica, restart on failure.
   - **frontend:** Root Directory `frontend`. It uses `frontend/railway.json`.
4. **backend:** Settings → Networking → **Generate Domain**. Copy the address (e.g. `https://tradeguard-backend-production.up.railway.app`).
5. **frontend:** Settings → Networking → **Generate Domain**. Copy it too.
6. **backend:** add a **Volume** mounted at `/data`. It keeps the price cache between deploys; without it, the cache refills from Supabase on each start, which works but is slower.

## 3. Variables

### backend

| Variable | Value |
|---|---|
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_SECRET_KEY` | your `sb_secret_…` key (same as in `backend/.env`) |
| `ALLOWED_EMAILS` | `<your login email>` |
| `TOKEN_ENCRYPTION_KEY` | copy from `backend/.env`. Keeps the saved Zerodha session readable; if you leave it out, the app makes a new one and you just log in to Zerodha again. |
| `KITE_API_KEY` | from your Kite Connect app |
| `KITE_API_SECRET` | from your Kite Connect app |
| `KITE_REDIRECT_URL` | `https://<backend-domain>/api/broker/zerodha/callback` |
| `FRONTEND_URL` | `https://<frontend-domain>` |
| `CORS_ORIGINS` | `https://<frontend-domain>` (no trailing slash) |

Optional: `TICK_SECONDS` (demo/replay speed, default 10).

### frontend

These are baked into the pages at build time, so **redeploy the frontend after changing them**.

| Variable | Value |
|---|---|
| `NEXT_PUBLIC_API_URL` | `https://<backend-domain>` |
| `NEXT_PUBLIC_SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | your `sb_publishable_…` key (the public one) |

## 4. Zerodha

1. developers.kite.trade → your **TradeGuard** app → set **Redirect URL** to `https://<backend-domain>/api/broker/zerodha/callback`.
2. **Static IP: only for live orders, later.** Railway offers static outbound IPs on its **Pro plan**. Enable it on the backend service, then register that IP on your Kite **Profile** page. Confirm with Zerodha first that this IP is accepted for your account. Paper trading and read-only account views don't need it.

## 5. Check it

1. Open `https://<backend-domain>/api/health`. It should show `{"ok": true, ...}` with `"database": true`.
2. Open `https://<frontend-domain>` and log in with your email and password.
3. The header should show **DB · saved**, and the Broker page should be able to log in to Zerodha.
4. Stop the backend on your Mac.

## Operating notes

- **Deploys restart the engine.** Live mode always switches off after a restart; stop-losses stay at Zerodha. Don't deploy during market hours while live positions are open.
- **Keep 1 backend replica.** More copies would each run their own engine.
- **Logs:** Railway → backend → Deployments → View logs.
- **Cost (approximate):** Hobby plan around $5–10/month for paper trading. Pro plan with a static IP around $20–30/month for live trading.
