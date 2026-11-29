#!/usr/bin/env bash
# Build the app image, push it to ECR and deploy the CloudFormation stacks.
#
#   ./deploy.sh
#
# Uses your current AWS credentials (AWS_PROFILE). Everything lives in us-east-1
# because CloudFront certificates must. Production secrets (admin key, origin
# secret) are generated once into data/ and reused on later deploys.
set -euo pipefail
cd "$(dirname "$0")"

REGION=us-east-1
DOMAIN=${DOMAIN:-hextile.snapa.click}
HOSTED_ZONE_ID=${HOSTED_ZONE_ID:-Z0949000L24627VU04C9}   # snapa.click
APP_STACK=hex-tiles
ECR_STACK=hex-tiles-ecr

secret() {  # secret <file>: create once, then reuse
  local f="data/$1"
  mkdir -p data
  if [[ ! -s "$f" ]]; then (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$f"); fi
  cat "$f"
}
out() {  # out <stack> <output key>
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text
}

echo "==> ECR repository"
aws cloudformation deploy --region "$REGION" --stack-name "$ECR_STACK" \
  --template-file infra/ecr.yaml --no-fail-on-empty-changeset
REPO=$(out "$ECR_STACK" RepositoryUri)

echo "==> Build + push image"
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "${REPO%%/*}" >/dev/null
TAG=$(date -u +%Y%m%d-%H%M%S)
# Lambda needs a single-platform image manifest (no attestation index).
if docker buildx version >/dev/null 2>&1; then
  docker buildx build --platform linux/arm64 --provenance=false --sbom=false -t "$REPO:$TAG" --push .
else
  docker build --platform linux/arm64 -t "$REPO:$TAG" .
  docker push "$REPO:$TAG"
fi
DIGEST=$(aws ecr describe-images --region "$REGION" --repository-name "${REPO##*/}" \
  --image-ids imageTag="$TAG" --query 'imageDetails[0].imageDigest' --output text)
IMAGE="$REPO@$DIGEST"
echo "    $IMAGE"

# Cap the app's Lambda concurrency so it can't starve the account's other functions.
# AWS keeps at least 100 executions unreserved, so the cap only applies once the
# account limit is above that (new accounts start at 10).
CAP=${RESERVED_CONCURRENCY:-20}
LIMIT=$(aws lambda get-account-settings --region "$REGION" --query 'AccountLimit.ConcurrentExecutions' --output text)
if (( LIMIT - CAP >= 100 )); then
  RESERVED=$CAP
else
  RESERVED=0
  echo "    !! Lambda concurrency limit is $LIMIT: can't reserve $CAP yet, deploying without a cap."
  echo "       Re-run ./deploy.sh once the quota increase is approved."
fi

echo "==> App stack (first run waits for the certificate + CloudFront: ~5-10 min)"
aws cloudformation deploy --region "$REGION" --stack-name "$APP_STACK" \
  --template-file infra/app.yaml --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --parameter-overrides \
    DomainName="$DOMAIN" HostedZoneId="$HOSTED_ZONE_ID" ImageUri="$IMAGE" \
    AdminKey="$(secret prod_admin_key)" OriginSecret="$(secret prod_origin_secret)" \
    ReservedConcurrency="$RESERVED"

echo "==> Upload page + icons to S3"
BUCKET=$(out "$APP_STACK" SiteBucketName)
aws s3 sync web/ "s3://$BUCKET/" --region "$REGION" --delete --exclude "api/*" \
  --cache-control "public, max-age=300" >/dev/null
STAGE=$(mktemp -d)
python3 - "$STAGE" <<'PY'
import json, shutil, sys
from pathlib import Path
out = Path(sys.argv[1]); src = Path("icons/aws")
for e in json.loads((src / "index.json").read_text()):
    shutil.copy(src / e["file"], out / f"{e['id']}.svg")
featured = Path("icons/featured.json")   # same rule as app.py: skipped if the artwork is missing
for e in json.loads(featured.read_text()) if featured.exists() else []:
    if (Path("icons") / e["file"]).is_file():
        shutil.copy(Path("icons") / e["file"], out / f"{e['id']}.svg")
PY
aws s3 sync "$STAGE/" "s3://$BUCKET/api/icons/" --region "$REGION" --delete \
  --content-type image/svg+xml --cache-control "public, max-age=86400" >/dev/null
rm -rf "$STAGE"

echo "==> Invalidate CloudFront cache"
aws cloudfront create-invalidation --distribution-id "$(out "$APP_STACK" DistributionId)" \
  --paths '/*' --query 'Invalidation.Id' --output text >/dev/null

echo
echo "Live:  https://$DOMAIN"
echo "Admin: open \"https://$DOMAIN/admin?key=\$(cat data/prod_admin_key)\""
