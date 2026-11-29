# Hex Tile Works

Interlocking, 3D-printable hexagonal wall tiles made from AWS service icons,
plus the web app behind the re:Invent call to builders at
**https://hextile.snapa.click**.

- **Skeleton style.** Only a hexagon rim, the logo's line art and thin bridges
  remain; everything else is cut through, like a watch skeleton.
- **Two colours, one filament change.** The rim and logo stand 2 mm above the
  4 mm bridges.
- **Any tile locks to any other.** Dovetail tabs sit on three edges and slots
  on the other three, and once assembled the raised rims form one continuous
  hex grid.

Design decisions and trade-offs are in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

## Quick start

Requires [uv](https://docs.astral.sh/uv/) and Python 3.10+.

```sh
# 1. AWS icons (not in the repo; see "Icons" below)
#    Download the Icon package zip from https://aws.amazon.com/architecture/icons/
uv run import_icons.py ~/Downloads/Icon-package_XXXX.zip

# 2. Web app
uv run uvicorn app:app --reload          # http://127.0.0.1:8000

# 3. Or straight from the command line
uv run hex_tiles.py icons/aws/Compute/Arch_AWS-Lambda_64.svg     # → out/*.stl, *.3mf, preview .png
uv run hex_tiles.py --help
```

## Printing

| | |
|---|---|
| Size | 100 mm flat-to-flat (about 115 mm corner to corner) |
| Layers | base and bridges 0 to 4 mm; rim and logo 4 to 6 mm |
| Colour change | at **4.0 mm**. With 0.2 mm layers: before layer 21 in Prusa / Bambu / Orca, `Layer = 20` in Cura's *Filament Change* script |
| Files | **STL:** one mesh, add a pause at the change height. **3MF:** base and rim+logo as two parts, for AMS / MMU. |
| Assembly | same orientation for every tile; press neighbours together from above |

The web page works out the pause layer for any layer height.

## Web app

Pick a service (search understands short names: `s3`, `ddb`, `apigw`, `sfn`…),
preview it in 3D as a single tile or a 3-tile cluster, choose filament colours,
and download.

The shape is **locked to the standard tile** so every tile on the wall fits.
"Customize" unlocks it, after a warning that custom tiles won't match the wall.

### Call to builders (claims)

- **Claims.** One person can **claim** each service. Anyone else can say
  **"I'll print one too"**. Either can mark their tile **printed**, or release /
  withdraw.
- **No accounts.** The browser keeps a token for each entry it creates. The
  server stores only the token's hash.
- **Lost entries.** On a new browser or after clearing storage, the organiser
  opens the admin page and presses **Recovery link** for that entry. Opening
  the link hands the entry back and stops the old token working. To recover
  several entries at once, join the parts after `recover=` with commas.
- **My prints.** A panel lists every entry this browser holds, with one-tap
  **Mark printed**. **Use on another device** copies a link that moves the
  entries to another browser (the same format as recovery links).
- **Stale entries.** The admin page flags entries that share a service and a name;
  a "printing" entry whose twin is already printed is marked **likely stale**.
  **Fix it** merges them into one entry: the claim if any had it, printed if any
  was printed, kept by the browser that updated one most recently. **Delete**
  removes a single entry; deleting an owner frees the claim.
- **Leaderboard.** Top 10 builders by tiles printed, then tiles in progress.
  Names are grouped case-insensitively.
- **Privacy.** Names are public. The optional contact field is shown only to
  the organiser.

Locally, claims live in `data/claims.db` (SQLite). Admin page and CSV export:

```sh
open "http://127.0.0.1:8000/admin?key=$(cat data/admin_key)"
```

`HEX_ADMIN_KEY` sets the key; otherwise one is generated into `data/admin_key`
on first run. Writes are rate-limited per IP. Behind a proxy, run uvicorn with
`--proxy-headers`.

## Deploy (AWS)

Serverless, CloudFormation, all in `us-east-1` (CloudFront certificates must be):

```
CloudFront (custom domain, ACM cert)
  ├─ /, /api/icons/*  → S3 (page + icons)
  └─ /api/*, /admin*  → API Gateway HTTP API (50 rps, burst 100)
                          └─ Lambda "hex-tiles-app" (arm64 container, FastAPI via Lambda Web Adapter)
                               └─ DynamoDB "hex-tiles-claims"
```

```sh
./deploy.sh                                        # hextile.snapa.click
DOMAIN=tiles.example.com HOSTED_ZONE_ID=Z123… ./deploy.sh   # your own domain (Route 53 zone)
```

`deploy.sh` does the following:

1. Builds the arm64 image and pushes it to ECR.
2. Deploys `infra/ecr.yaml` and `infra/app.yaml`, pinning the image by digest.
3. Syncs `web/` and the icons to S3.
4. Invalidates CloudFront.

The first run takes about 5 to 10 minutes while the certificate and
distribution are created. You'll need Docker with `buildx` and AWS
credentials.

- **Secrets.** `data/prod_admin_key` and `data/prod_origin_secret` are
  generated on the first deploy and reused afterwards. Keep them; `data/` is
  git-ignored.
- **Admin.** `open "https://hextile.snapa.click/admin?key=$(cat data/prod_admin_key)"`
- **Origin lock.** CloudFront sends a secret header to the origin, and the app
  rejects requests that skip CloudFront. That way the per-IP rate limit can't
  be dodged through the raw API URL.
- **Concurrency.** Reserved concurrency is 20 (`RESERVED_CONCURRENCY=n ./deploy.sh`).
  The cap only applies when the account limit leaves at least 100 executions
  unreserved.

### Logs (kept 90 days)

| What | Where |
|---|---|
| Every viewer request (cache hits too): IP, referrer, user agent | S3 bucket in the `LogBucketName` stack output, `cloudfront/` |
| Requests that reach Lambda (claims, board, tile builds, admin), JSON | CloudWatch `/hex-tiles/api-access` |
| App output and errors | CloudWatch `/aws/lambda/hex-tiles-app` |

Claims per day, with CloudWatch Logs Insights on `/hex-tiles/api-access`:

```
filter method = "POST" and status = "201"
| stats count(*) by bin(1d), path
```

### Claims data protection

- **Deletion protection** is on, and the table is retained if the stack is deleted.
- **Point-in-time recovery** restores to any second in the last 35 days.
- **AWS Backup** (vault `hex-tiles`) takes a daily snapshot kept 35 days and a
  monthly one kept a year.
- Stack **termination protection** is on.

To restore into a new table, then point `HEX_TABLE` at it or copy the items back:

```sh
aws dynamodb restore-table-to-point-in-time --region us-east-1 \
  --source-table-name hex-tiles-claims --target-table-name hex-tiles-claims-restored \
  --restore-date-time 2026-11-26T18:00:00Z
```

## Icons

AWS Architecture Icons are © Amazon Web Services and used under the
[AWS Architecture Icons terms](https://aws.amazon.com/architecture/icons/). They
are **not committed** to this repository. Import them from the official package:

```sh
uv run import_icons.py ~/Downloads/Icon-package_XXXX.zip
```

The import does three things:

1. Copies the 64 px service icons into `icons/aws/<category>/`.
2. Writes `icons/aws/index.json`.
3. Test-builds every tile, so icons that don't convert cleanly are flagged in
   the UI.

### Custom artwork

Any SVG in the AWS icon format works: an 80×80 coloured square with white
filled artwork. `icons/custom/trace.py` turns black-on-white line art (PNG or
JPG) into one. It drops lines too thin to print and can trace one hue as a
third-colour accent:

```sh
uv run --with opencv-python-headless python icons/custom/trace.py art.png art.svg --title "Name"
uv run hex_tiles.py art.svg --accent 1.0          # accent stands 1 mm taller: a second colour change
```

### Big multi-cell tiles

`--cells` fuses several grid cells into one tile for large artwork: `2` (domino),
`3` (triangle, about 202 × 207 mm) or `7` (flower). Every outer edge keeps the
tab or slot its cell would have, so the big tile locks into the wall like that
many single tiles. `--logo` sets the artwork width and `--logo-dx/--logo-dy`
move it. For example, a three-colour logo with the accent artwork 1 mm taller:

```sh
uv run hex_tiles.py logo.svg --cells 3 --logo 122 --logo-dx 6 --logo-dy -6
```

Brand logos (trademarks) go in `icons/brand/`, which is git-ignored.

### Featured tiles on the site

`icons/featured.json` lists big tiles to offer on the web page, pinned above the
services in a **Featured** family. Each entry names its artwork (relative to
`icons/`), its fixed shape (`cells`, `logo`, `logo_dx`, `logo_dy`, in mm for a
100 mm tile, scaled with the tile size) and default colours (`colors`: base,
rim + logo, accent). An entry whose artwork file is missing is skipped, so a
fresh clone without `icons/brand/` just doesn't show it.

A featured tile can be claimed like a service. With an accent, the page adds a
third filament, a second colour change in the print guide and a three-part 3MF.

## Repository layout

| Path | What |
|---|---|
| `hex_tiles.py` | geometry: SVG → glyph → skeleton tile → meshes (`build_tile`), plus the CLI |
| `app.py` | FastAPI app: service list, icons, on-demand STL/3MF (cached) |
| `claims.py` | claims, board, leaderboard, admin and recovery (SQLite locally, DynamoDB in AWS) |
| `web/` | front end: vanilla JS + three.js, no build step |
| `import_icons.py` | imports an AWS icon package |
| `icons/custom/` | tools for non-AWS artwork |
| `infra/` | CloudFormation: `ecr.yaml` (image repo), `app.yaml` (everything else) |
| `deploy.sh`, `Dockerfile`, `requirements-lambda.txt` | build and deploy |
| `docs/ARCHITECTURE.md` | how it fits together and why |

## License

The code is [MIT](LICENSE). The AWS Architecture Icons are not part of this
repository or its license; they remain © Amazon Web Services under the
[AWS Architecture Icons terms](https://aws.amazon.com/architecture/icons/).
