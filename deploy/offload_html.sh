#!/usr/bin/env bash
# Move the saved raw-page archive (html/<ASSOC>/<shard>/*.html.gz) to S3 and
# free the disk. Resumable and safe to re-run: one shard directory at a time,
# and a local shard is deleted only after the uploaded object's size matches.
# Never touches data_*.jsonl or the frontier databases.
#
#   sudo -u ubuntu BUCKET=my-bucket bash deploy/offload_html.sh            # dry run
#   sudo -u ubuntu BUCKET=my-bucket bash deploy/offload_html.sh --go       # do it
#   ... --go ASSOC                                                        # one breed
#
# Needs the aws CLI signed in on the box (aws configure, typed by hand so the
# key never goes through chat). Pages younger than 10 minutes are left alone, so
# a crawler still writing is not disturbed. The archive is already gzipped, so
# there is nothing to gain from compressing it again; it only needs to leave.
set -euo pipefail
: "${BUCKET:?set BUCKET=<s3 bucket name>}"
ROOT="${HTML_ROOT:-/opt/cattle-graph/html}"
PREFIX="${S3_PREFIX:-cattle-graph/html}"
GO=0; ONLY=""
for a in "$@"; do case "$a" in --go) GO=1;; *) ONLY="$a";; esac; done
command -v aws >/dev/null || { echo "aws CLI not installed (sudo apt install awscli)"; exit 1; }
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
done_n=0; skip_n=0
for assoc_dir in "$ROOT"/*/; do
  assoc="$(basename "$assoc_dir")"
  [ -n "$ONLY" ] && [ "$assoc" != "$ONLY" ] && continue
  for shard_dir in "$assoc_dir"*/; do
    shard="$(basename "$shard_dir")"
    # anything still being written? leave this shard for the next run
    if [ -n "$(find "$shard_dir" -type f -mmin -10 -print -quit)" ]; then skip_n=$((skip_n+1)); continue; fi
    [ -z "$(find "$shard_dir" -type f -print -quit)" ] && continue
    if [ "$GO" = 0 ]; then
      echo "would upload $assoc/$shard ($(du -sh "$shard_dir" | cut -f1))"; continue
    fi
    tarf="$tmp/$assoc-$shard.tar"
    tar -C "$ROOT" -cf "$tarf" "$assoc/$shard"
    want="$(stat -c %s "$tarf")"
    key="$PREFIX/$assoc/$shard.tar"
    aws s3 cp --only-show-errors "$tarf" "s3://$BUCKET/$key"
    got="$(aws s3api head-object --bucket "$BUCKET" --key "$key" --query ContentLength --output text)"
    if [ "$got" = "$want" ]; then
      rm -rf "$shard_dir"; done_n=$((done_n+1))
    else
      echo "size mismatch for $key ($got vs $want): keeping local copy" >&2
    fi
    rm -f "$tarf"
  done
done
echo "shards moved: $done_n   skipped (still being written): $skip_n"
df -h / | tail -1
