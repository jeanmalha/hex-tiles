# Architecture

How Hex Tile Works is put together, and why. Each section states the decision,
the reason, and what we gave up.

```
              ┌──────────────────────── us-east-1 ─────────────────────────┐
 browser ──► CloudFront (hextile.snapa.click, ACM cert, logs → S3)
              │  /             → S3 (page: web/)          cached
              │  /api/icons/*  → S3 (icon SVGs)           cached 1 day
              │  /api/*        → API Gateway HTTP API ──► Lambda "hex-tiles-app"
              │  /admin*       → (same)                   (arm64 container image from ECR:
              │                                            FastAPI + Lambda Web Adapter)
              │                                                   │
              │                                                   ▼
              │                                     DynamoDB "hex-tiles-claims"
              │                                     (PITR + AWS Backup daily/monthly)
              └────────────────────────────────────────────────────────────┘
```

| Path | Code | Runs where |
|---|---|---|
| Tile geometry | `hex_tiles.py` | CLI, and inside the Lambda |
| HTTP app (tiles, services, icons) | `app.py` | `uvicorn` locally, Lambda in AWS |
| Claims, board, admin | `claims.py` | same app (FastAPI router) |
| Front end | `web/` | static files: S3 in AWS, served by `app.py` locally |
| Infrastructure | `infra/*.yaml`, `deploy.sh` | CloudFormation |

---

## 1. The tile

### 1.1 Everything is 2D polygons, extruded at the end

A tile is made of three flat footprints (`shapely`), each extruded to a fixed
height (`trimesh`):

| Part | Footprint | Height |
|---|---|---|
| base | frame + bridges + glyph strokes | `0 → base` (4 mm) |
| top | hexagon rim band + tab roots + glyph strokes | `base → base + relief` (4 → 6 mm) |
| accent (optional) | artwork tagged `class="accent"` | `base → base + relief + accent` |

**Why:** every feature on the tile is prismatic: nothing slopes, so a 2D
boolean followed by a straight extrusion is exact. Shapely gives robust
buffer/union/difference on arbitrary SVG artwork in a few lines; a CAD kernel
(OpenSCAD, CadQuery/OCCT) would be slower, heavier to ship in a Lambda, and
harder to debug.

**Trade-off:** no chamfers, fillets in Z, or overhangs. That's fine here: flat
parts print cleanly face down with no supports.

### 1.2 Two heights, so one filament change gives two colours

The rim and the logo stand 2 mm above the bridges. On a single-nozzle printer
you pause at the layer the page shows and swap filament. Multi-material
printers (AMS/MMU) get a 3MF with base and rim+logo as separate parts, so the
slicer assigns colours with no pause.

### 1.3 Skeleton style (`skeleton()`)

1. **Opening.** The outline shrunk by `rim`, intersected with the hexagon
   shrunk by `rim`. The frame wraps around the slots but stays solid inside the tabs.
2. **Glyph.** The SVG's white artwork is fitted to `logo` mm, thickened by
   `min_line` so hairlines survive, and clipped to the opening minus one bridge width.
3. **Bridges.** Up to six radial spokes from the hex corners stop at the first
   stroke they hit. Spokes that would dive deep into a pocket of the artwork
   are skipped. After that, any stroke still floating gets the shortest bar to
   the connected body, repeated until nothing is loose.
4. **Check.** `Tile.pieces` counts connected bodies in the base. The UI warns
   unless it's 1, and `import_icons.py` test-builds every icon so bad ones are
   flagged before anyone sees them.

**Why a greedy shortest-bridge pass instead of something smarter?** It is
predictable, it looks intentional on nearly every AWS icon, and when it
doesn't, the fix is per-icon artwork rather than a cleverer algorithm.

### 1.4 Joints: tabs on 0/2/4, slots on 1/3/5

Dovetails on alternating edges mean **every tile locks to every other tile in
the same orientation**. There are no left/right variants and no need to know
neighbours in advance, which suits a call where hundreds of people print
independently. The slot is the tab mirrored and grown by `clearance`
(0.15 mm per side by default).

Only the *root* of each tab (one rim width past the edge) is raised. Once
assembled, it fills the gap the slot leaves in the neighbour's rim, so the
raised rims read as one continuous hex grid line. The rest of the tab stays
at base height and hides under the neighbour's frame.

### 1.5 The shape is locked

The page builds only the standard tile (100 mm flat-to-flat, 4 + 2 mm, 58 mm
logo) unless someone deliberately unlocks **Customize**. That step shows a
warning, and a "Custom tile" notice stays visible afterwards.

**Why:** the point of the call to builders is one wall. A tile 2 mm off won't
lock to its neighbours. The options stay available for people printing for
themselves.

---

## 2. Serving tiles

### 2.1 Built on demand, cached twice

Tiles are generated per request (`/api/tile/{service}/{part}?options`) rather
than pre-built. The option space is continuous, and a build takes well under
a second.

- **In process:** `lru_cache(128)` on `(service, TileOptions)`. Options are rounded
  to 2 decimals so slider noise doesn't defeat the cache. A lock serialises
  builds: they're CPU-bound, and two identical requests shouldn't both build.
- **At the edge:** responses carry `Cache-Control: public, max-age=3600`, and
  the CloudFront cache policy keys on the full query string. Popular tiles are
  served without touching Lambda.

The 3D preview fetches `base.stl` and `top.stl` separately so it can colour
them. The downloads are `tile.stl` (one mesh) and `tile.3mf` (two parts).

### 2.2 Lambda, as a container image

- **Lambda, not a server:** traffic is spiky (a talk, a tweet, then nothing)
  and idle cost should be zero.
- **Container image (ECR), not a zip:** numpy, shapely (GEOS), trimesh and lxml
  are native, arm64 builds. A Dockerfile pins them reproducibly and sidesteps
  the 250 MB zip limit. ECR is only the image registry: there's no ECS or other
  long-running compute.
- **Lambda Web Adapter:** the same FastAPI app runs unchanged under `uvicorn`
  locally and inside Lambda. No handler shim, no framework lock-in.
- **arm64, 1769 MB:** 1769 MB is the memory size that buys one full vCPU, and
  geometry is CPU-bound. arm64 is cheaper per GB-second.
- **Reserved concurrency 20:** caps cost and keeps a traffic spike from taking
  concurrency from the account's other functions. API Gateway also throttles to
  50 rps with a burst of 100.

### 2.3 Static page on S3, API behind the same domain

The page and icons are plain files on S3 (private bucket, CloudFront OAC). Only
`/api/*` and `/admin*` reach Lambda. Serving one origin means no CORS and
simple relative URLs. Icons are copied to S3 as `<service-id>.svg` at deploy
time, so the most-requested assets never invoke Lambda.

**API Gateway HTTP API in front of Lambda** gives throttling and structured
access logs. A Lambda Function URL with CloudFront OAC would remove a hop and
is a reasonable future change (security review item #2).

### 2.4 Only CloudFront may call the API

CloudFront adds a secret `X-Origin-Verify` header. `app.py` rejects any request
without it. The per-IP rate limit reads `CloudFront-Viewer-Address`, which a
client could spoof on a direct hit, so this check is what keeps the rate limit
honest.

### 2.5 Front end: vanilla JS, no build step

The front end is `web/index.html`, `app.js` and `style.css`, plus three.js
from a pinned CDN import map. It has no bundler, no framework and no
`node_modules`.

**Why:** it's one page with one job. The deployed files are exactly the files
in the repo.

---

## 3. Claims (the call to builders)

### 3.1 No accounts: one token per entry

Claiming a service or joining as a builder returns a random token. The browser
keeps it in `localStorage`, and the server stores only its SHA-256. Updating or
withdrawing an entry means sending the token in `X-Entry-Token`.

**Why:** asking people to sign up to say "I'll print Lambda" would kill
participation. Names are public, and contact details are optional and only
shown to the organiser.

**Trade-off:** a new browser loses ownership. That's covered by recovery links
(3.3).

### 3.2 One owner per service, unlimited builders

DynamoDB, single table, partition key `pk`:

| Item | Meaning |
|---|---|
| `E#<id>` | one entry (owner or builder): service, name, status, token hash, times |
| `O#<service>` | owner lock |

The owner's entry and the lock are written in one `TransactWriteItems` call,
with `attribute_not_exists(pk)` on the lock, so two people claiming at the same
moment can't both win. Locally the same interface is backed by SQLite with a
partial unique index (`one_owner`). The `HEX_TABLE` env var picks the store.

**Why a scan for the board?** The board needs everything (progress bar,
badges, leaderboard). There are a few hundred items, so one strongly
consistent scan is cheap and always includes the write that just happened.
If this grew to tens of thousands of entries, a GSI or a cached aggregate
would replace it.

### 3.3 Recovery links

The admin page can issue a recovery link per entry. It rotates the token (the
old one stops working) and returns
`https://…/#recover=<id>.<token>[,<id>.<token>…]`.

The token sits in the URL **fragment**, which browsers never send to servers,
so it doesn't appear in CloudFront or API logs. The page adopts the entries
and then removes the fragment from the address bar.

### 3.4 Abuse controls

| Layer | Limit |
|---|---|
| API Gateway | 50 rps, burst 100 |
| Lambda | reserved concurrency 20 |
| App | 30 writes per IP per 10 min (in memory, per instance) |
| Input | Pydantic models, length limits, control characters stripped, HTML-escaped on output |

The in-memory limit isn't global across Lambda instances. With 20 instances at
most that's acceptable for a community board, and it avoids a DynamoDB write
per request.

### 3.5 Admin

The admin page is `/admin?key=…`, with CSV export. It is simple and works from
any browser.

**Known trade-off:** the key appears in URLs and therefore in CloudFront logs
(security review item #5). Moving it to a header or a signed cookie is the fix.

---

## 4. Operations

### 4.1 Infrastructure as code

There are two CloudFormation stacks: `hex-tiles-ecr` (image repository) and
`hex-tiles` (everything else). `deploy.sh` does the following:

1. Builds and pushes the image, then deploys it **by digest**, so a rollback is
   just redeploying an older digest.
2. Deploys the stacks.
3. Syncs `web/` and the icons to S3.
4. Invalidates CloudFront.

Everything is in `us-east-1` because CloudFront certificates must be.

`deploy.sh` applies template changes directly. For anything beyond a new
image, preview the change first:

```sh
aws cloudformation create-change-set --stack-name hex-tiles --change-set-name preview \
  --template-body file://infra/app.yaml --capabilities CAPABILITY_IAM \
  --parameters ParameterKey=DomainName,UsePreviousValue=true ...   # every parameter
aws cloudformation describe-change-set --stack-name hex-tiles --change-set-name preview \
  --query 'Changes[].ResourceChange.[LogicalResourceId,Action,Replacement]' --output table
```

Look twice at any `Replacement: True` on the table, the buckets or the
distribution.

### 4.2 Secrets

- `data/prod_admin_key` and `data/prod_origin_secret` are generated on the
  first deploy and reused afterwards.
- They're passed as `NoEcho` stack parameters and end up as Lambda environment
  variables.
- `data/` is git-ignored.
- Secrets Manager would be the next step (security review item #10). It wasn't
  worth the extra moving parts for two static values.

### 4.3 The claims data can't be lost by accident

- DynamoDB deletion protection is on, and the table is `Retain` on stack delete.
- Point-in-time recovery allows a restore to any second in the last 35 days.
- AWS Backup (vault `hex-tiles`) takes a daily snapshot kept 35 days and a
  monthly one kept 365 days. Snapshots survive deletion of the table.
- Stack termination protection is on.

### 4.4 Logs (90 days)

| What | Where |
|---|---|
| Every viewer request, including cache hits | S3 log bucket, `cloudfront/` |
| Requests that reach Lambda, as JSON | CloudWatch `/hex-tiles/api-access` |
| App output and errors | CloudWatch `/aws/lambda/hex-tiles-app` |

---

## 5. Not done yet (from the security review)

These items were reviewed and deliberately left for later:

- **CSV formula escaping on export (#4).** Names starting with `=` could run as
  formulas when the CSV is opened in a spreadsheet.
- **Admin delete/release buttons and spam clean-up tools (#3).**
- **A privacy note on the page (#9).** Logs hold IP addresses for 90 days.
- **Admin key in a header instead of the URL (#5).**
- **Lambda Function URL + OAC instead of API Gateway (#2).**
- **Base image CVE scanning cadence (#6).** Scan on push is already on.
- **CSP and SRI headers for the CDN script (#7).**
- **Secrets Manager for the two secrets (#10).**
