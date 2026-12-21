#!/usr/bin/env bash
# Gets the pinned vLLM image (~27 GB): a pull by digest (Docker resumes layers that finished), or, when
# the registry no longer has it (Docker Hub deletes nightly tags after about two weeks), the tarball
# VLLM_IMAGE_TAR made with `docker save`. A loaded tarball must have the image ID VLLM_IMAGE_ID; it is
# tagged pilot-llm:<MODEL_FAMILY>, and phase 30 uses that tag when the digest reference is not there.
# Usage: phases/20-image.sh [get|save FILE]
source "$(dirname "$0")/lib.sh"
cmd="${1:-get}"

# A pull that retries a dropped connection, but not a registry that says the image is gone.
pull() {
  local i out
  for i in 1 2 3 4 5 6 7 8 9 10; do
    out=$(docker pull -q "$VLLM_IMAGE" 2>&1) && return 0
    echo "$out" | tail -2
    if echo "$out" | grep -qiE 'manifest unknown|not found|no such manifest'; then
      log "the registry no longer has $VLLM_IMAGE"; return 1
    fi
    [ "$i" -lt 10 ] && { log "retry $i/10 in $((i*15)) s: docker pull"; sleep $((i*15)); }
  done
  return 1
}

get() {
  if docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1; then ok "image $VLLM_IMAGE"; return 0; fi
  if docker image inspect "$LOCAL_IMAGE" >/dev/null 2>&1 && image_id_ok "$LOCAL_IMAGE"; then
    ok "image $LOCAL_IMAGE (loaded from a tarball, ID $VLLM_IMAGE_ID)"; return 0
  fi
  if pull; then ok "image $VLLM_IMAGE"; return 0; fi
  [ -n "${VLLM_IMAGE_TAR:-}" ] || fail "pull failed; run again, or set VLLM_IMAGE_TAR to a docker save of the image (RUNBOOK.md)"
  [ -f "$VLLM_IMAGE_TAR" ] || fail "pull failed and VLLM_IMAGE_TAR $VLLM_IMAGE_TAR does not exist"
  log "pull failed; loading $VLLM_IMAGE_TAR"
  local id
  id=$(docker load -q -i "$VLLM_IMAGE_TAR" | sed -n 's/^Loaded image ID: //p; s/^Loaded image: //p' | tail -1)
  [ -n "$id" ] || fail "docker load printed no image"
  docker tag "$id" "$LOCAL_IMAGE"
  image_id_ok "$LOCAL_IMAGE" || { docker rmi "$LOCAL_IMAGE" >/dev/null 2>&1; fail "the tarball's image ID is not VLLM_IMAGE_ID $VLLM_IMAGE_ID: wrong or damaged file"; }
  ok "image $LOCAL_IMAGE from $VLLM_IMAGE_TAR (ID $VLLM_IMAGE_ID)"
}

save() { # FILE: a copy for a site without the registry, or for after the nightly tag is gone
  local out="${1:?usage: $0 save FILE}"
  docker image inspect "$VLLM_IMAGE" >/dev/null 2>&1 || fail "image $VLLM_IMAGE is not here; run phase 20 first"
  docker save -o "$out" "$(docker image inspect -f '{{.Id}}' "$VLLM_IMAGE")"
  ok "saved $(du -h "$out" | cut -f1) to $out; on the target: VLLM_IMAGE_TAR=$out, then phase 20"
}

case "$cmd" in
  get) get ;;
  save) save "${2:-}" ;;
  *) fail "usage: $0 [get|save FILE]" ;;
esac
