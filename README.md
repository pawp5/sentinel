# Sentinel

A lightweight (`<50 MB` RAM), real-time **3-plane Web3 bug bounty, scope & codebase monitor** (currently shipping with **Immunefi** and a pluggable `BountyProvider` interface for adding other platforms).

## Why This Beats Standard Immunefi Trackers

Most open-source Immunefi bots only poll `https://immunefi.com/public-api/bounties.json`, which has two major blind spots:
1. **45–60 minute CDN lag**: `bounties.json` is edge-cached (`x-vercel-cache: HIT`).
2. **Missing codebases**: `bounties.json` omits `programCodebases[]`, `programDocumentations[]`, `vaultBalance`, and `isPayToSubmit` — programs with `hideAssetsInScope: true` appear to have `assets: []`.

**Sentinel** solves both with a 3-plane engine:
- **Plane 1 — Uncached Next.js RSC (`Age: 0`) + Failover**: Polls `/bug-bounty/` (~28 KB gzip) and `/audit-competition/` (~18 KB gzip) every 75s ± 15s using `RSC: 1`, fetching `/<kind>/<slug>/scope/` (~14 KB gzip) **only** when `updatedDate`, `pausedAt`, or `maxBounty` changes. Automatically reconciles and fails over to `public-api/bounties.json` (`ETag`) + `sitemap-dynamic.xml`.
- **Plane 2 — GitHub Codebase & Org Watcher**: Tracks `programCodebases[]`, `assets[]`, and GitHub links inside `assetsBodyV2`. Uses GraphQL batching (up to 35 repos/call) for repo heads/tags, conditional `ETag` REST polling for monorepo subpaths (`/tree/main/contracts`), and org watchers for brand-new public repositories.
- **Plane 3 — On-Chain EVM Proxy Watcher**: Batches `eth_getStorageAt` (EIP-1967 impl/beacon, EIP-1822 UUPS, OZ legacy impl) across Ethereum, Arbitrum, Base, Optimism, Polygon, BSC, Avalanche, Blast, Scroll, Linea, and Gnosis to catch silent on-chain upgrades (`P0`).
- **SQLite WAL + Transactional Outbox**: Compresses every revision with `zlib` and guarantees zero lost or duplicate alerts across restarts.

---

## Alert Priority Tiers

| Tier | Examples |
| :--- | :--- |
| **P0 (Instant Ping)** | New Bug Bounty / Attackathon, new `programCodebases[]` or smart-contract/repo `assets[]`, in-scope asset URL swap, new repo/address in `assetsBodyV2`, on-chain proxy upgrade, program unpaused, major bounty bump |
| **P1 (Code & Scope)** | Git subpath commit touching `.sol`/`.rs`/`.move`/`.go` files, new Git tag/release, new public repo in tracked GitHub org, commit SHA/tag bump in scope prose (with auto-generated `compare/old...new` link) |
| **P2 (Policy & Rules)** | `knownIssues` updated, `outOfScopeAndRules` changed, new audit report linked, asset/program paused or removed |

---

## $0/Month Always-Free Cloud VM Deployment (Option 2)

Zero inbound ports are required (outbound HTTPS only). Pick either provider:

### A. Oracle Cloud Always-Free VM (`$0.00/mo`)
1. Create an Always-Free compute instance (`VM.Standard.E2.1.Micro` 1 GB RAM AMD, or `VM.Standard.A1.Flex` ARM Ampere) running Ubuntu 22.04/24.04.
   - *Tip*: Oracle can reclaim idle Always-Free VMs if CPU stays `<20%`; upgrading to PAYG while staying strictly inside Always-Free shapes keeps your bill at **$0.00/mo** and disables idle reclamation.
2. SSH into the VM and run:
   ```bash
   git clone https://github.com/pawp5/sentinel.git
   cd sentinel
   cp .env.example .env
   nano .env   # Add DISCORD_WEBHOOK_URL (or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID) & optional GITHUB_TOKEN
   bash deploy/setup-vm.sh --mode systemd   # or --mode docker
   ```

### B. Google Cloud (`gcp`) `e2-micro` Always-Free VM (`$0.00/mo`)
1. Create an `e2-micro` VM in `us-central1`, `us-west1`, or `us-east1`.
2. **Important**: Select **Standard Persistent Disk** (`<= 30 GB`), *not* Balanced Persistent Disk (Balanced costs ~$1/mo).
3. Inbound traffic is free; outbound alert webhook traffic is `<60 MB/mo` (well inside GCP's `1 GB/mo` free egress tier).
4. SSH in and run the same `git clone` + `bash deploy/setup-vm.sh --mode systemd` commands above.

---

## Adding Other Bounty Protocols

Sentinel's diff engine, markdown SHA/address extractor, GitHub watcher, EVM proxy watcher, SQLite WAL store, and Discord/Telegram outbox are protocol-agnostic. To add another platform (e.g., Cantina, Sherlock, Code4rena, Hats Finance, HackenProof), implement the `BountyProvider` protocol (`fetch_index` + `fetch_detail` returning normalized `ProgramSnapshot` objects with `platform="<name>"`) in [src/sentinel/ingest/provider.py](src/sentinel/ingest/provider.py).

---

## CLI Reference

```bash
# 1. Silently snapshot baseline (0 alert spam)
sentinel seed --fast

# 2. Verify Discord/Telegram formatting immediately
sentinel test-alert --priority P0

# 3. Run one dry-run check and print any detected diffs
sentinel check-once --dry-run --print

# 4. Run 24/7 daemon
sentinel run

# 5. Inspect stored diff or compare against live Immunefi RSC
sentinel diff sbtc --live

# 6. Check database & health stats
sentinel stats
sentinel healthcheck
```
